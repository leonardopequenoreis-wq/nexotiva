# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes adversariais da Fase B2: drenagem de BaseRepository, locks Win32, auditoria pós-reconexão e rotação de snapshots."""

import gc
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from coopera.application.backup_service import BackupService
from coopera.application.restore_coordinator import RestoreCoordinator
from coopera.application.session_context import SessionContext
from coopera.domain.backup_exceptions import DatabaseUnderMaintenanceError, RestoreFailedError
from coopera.domain.entities import Member
from coopera.domain.value_objects import AuditAction
from coopera.infrastructure.database.connection import DatabaseManager, MaintenanceState
from coopera.infrastructure.repositories.member_repo import MemberRepository


class TestBackupRestoreAdversarial:
    def test_base_repository_direct_write_blocked_during_maintenance_and_drained(self, member_repo):
        """RISCO-B-06: Escritas diretas via BaseRepository respeitam MaintenanceLock e drenagem."""
        # 1. Durante RESTORE_PREPARATION, escrita direta via BaseRepository deve falhar fechado
        DatabaseManager.set_maintenance_state(MaintenanceState.RESTORE_PREPARATION)
        try:
            with pytest.raises(DatabaseUnderMaintenanceError, match="banco de dados em manutenção"):
                member_repo.add(Member(name="Bloqueado em Manutenção", community="Rio Guamá"))
        finally:
            DatabaseManager.set_maintenance_state(MaintenanceState.NORMAL)

        # 2. Escrita em voo (sem commit) mantém contador ativo e impede drenagem até commit/rollback
        factory = DatabaseManager.get_session_factory()
        s = factory()
        try:
            repo = MemberRepository(session=s)
            repo.add(Member(name="Escrita Em Voo", community="Abaetetuba"), commit=False)
            assert DatabaseManager.wait_for_active_writes_to_drain(timeout=0.05) is False
            s.rollback()
            assert DatabaseManager.wait_for_active_writes_to_drain(timeout=1.0) is True
        finally:
            s.close()

        # 3. Também libera corretamente após commit
        s2 = factory()
        try:
            repo2 = MemberRepository(session=s2)
            repo2.add(Member(name="Escrita Comitada", community="Cametá"), commit=False)
            assert DatabaseManager.wait_for_active_writes_to_drain(timeout=0.05) is False
            s2.commit()
            assert DatabaseManager.wait_for_active_writes_to_drain(timeout=1.0) is True
        finally:
            s2.close()

    def test_replace_file_and_unlink_retry_with_gc_and_exponential_backoff(self, tmp_path: Path):
        """RISCO-B-04: _replace_file_with_retry e _unlink_with_retry acionam gc.collect e backoff exponencial."""
        src = tmp_path / "staged.db"
        dest = tmp_path / "active.db"
        src.write_bytes(b"new-db")
        dest.write_bytes(b"old-db")

        real_replace = os.replace
        replace_attempts = 0
        sleeps: list[float] = []
        gc_calls = 0

        def flaky_replace(a, b):
            nonlocal replace_attempts
            replace_attempts += 1
            if replace_attempts <= 3:
                raise PermissionError(13, "Sharing violation simulada")
            return real_replace(a, b)

        def spy_gc():
            nonlocal gc_calls
            gc_calls += 1
            return 0

        with (
            patch.object(os, "replace", side_effect=flaky_replace),
            patch.object(gc, "collect", side_effect=spy_gc),
            patch.object(time, "sleep", side_effect=lambda d: sleeps.append(d)),
        ):
            RestoreCoordinator._replace_file_with_retry(src, dest, max_attempts=6, delay=0.01, max_delay=0.05)

        assert replace_attempts == 4
        assert gc_calls == 3
        assert sleeps == [0.01, 0.02, 0.04]
        assert dest.read_bytes() == b"new-db"

        # Agora testa _unlink_with_retry sob PermissionError transitório
        wal = tmp_path / "active.db-wal"
        wal.write_bytes(b"wal-data")
        real_unlink = Path.unlink
        unlink_attempts = 0
        unlink_sleeps: list[float] = []

        def flaky_unlink(self_path, missing_ok=False):
            nonlocal unlink_attempts
            unlink_attempts += 1
            if unlink_attempts <= 2:
                raise PermissionError(13, "WAL lock simulado")
            return real_unlink(self_path, missing_ok=missing_ok)

        with (
            patch.object(Path, "unlink", autospec=True, side_effect=flaky_unlink),
            patch.object(time, "sleep", side_effect=lambda d: unlink_sleeps.append(d)),
        ):
            RestoreCoordinator._unlink_with_retry(wal, max_attempts=5, delay=0.01, max_delay=0.05)

        assert unlink_attempts == 3
        assert unlink_sleeps == [0.01, 0.02]
        assert not wal.exists()

    def test_restore_persists_audit_on_fresh_session_clears_context_and_rotates_snapshots(
        self,
        backup_service: BackupService,
        member_repo,
        tmp_path: Path,
    ):
        """Auditoria BACKUP_RESTORED é comitada em sessão fresca pós-reconexão e snapshots antigos são rotacionados."""
        member_repo.add(Member(name="Cooperado Base B2", community="Breves"))
        bkp_dto = backup_service.create_backup(destination_dir=tmp_path)
        member_repo.session.close()

        active_db = DatabaseManager.get_active_db_path()
        recovery_dir = active_db.parent / "recovery"
        recovery_dir.mkdir(parents=True, exist_ok=True)

        # Pré-cria 4 snapshots antigos para exercitar a rotação com limite = 2 (RISCO-B-08)
        old_snaps = []
        for idx in range(4):
            snap = recovery_dir / f"coopera_pre_restore_20250101_00000{idx}_000000.db"
            snap.write_bytes(b"old-snap")
            os.utime(snap, (1700000000 + idx, 1700000000 + idx))
            old_snaps.append(snap)

        coordinator = RestoreCoordinator(active_db_path=active_db, max_safety_snapshots=2)
        result = coordinator.restore_backup(bkp_dto.file_path, user="admin_b2")
        assert result.success is True
        # Sessão deve ser compulsoriamente invalidada após restauração
        assert SessionContext.is_authenticated() is False

        # Verifica que o evento BACKUP_RESTORED foi comitado no banco restaurado (leitura independente)
        with closing(sqlite3.connect(str(active_db))) as conn:
            actions = [
                row[0]
                for row in conn.execute(
                    "SELECT action FROM audit_logs WHERE action = ?",
                    (AuditAction.BACKUP_RESTORED.value,),
                ).fetchall()
            ]
        assert AuditAction.BACKUP_RESTORED.value in actions

        # Verifica que a rotação preservou exatamente 2 snapshots, incluindo o recém-criado
        remaining = list(recovery_dir.glob("coopera_pre_restore_*.db"))
        assert len(remaining) == 2
        assert Path(result.safety_snapshot_path) in remaining

    def test_restore_fails_post_validation_and_recovers_via_safety_snapshot_with_retry(
        self,
        backup_service: BackupService,
        member_repo,
        tmp_path: Path,
        monkeypatch,
    ):
        """Falha pós-substituição dispara rollback automático preservando dados originais e estado NORMAL."""
        m_orig = member_repo.add(Member(name="Original Pós-Falha", community="Óbidos"))
        bkp_dto = backup_service.create_backup(destination_dir=tmp_path)
        member_repo.session.close()

        active_db = DatabaseManager.get_active_db_path()
        coordinator = RestoreCoordinator(active_db_path=active_db, max_safety_snapshots=3)
        real_validate = coordinator._validate_active_database
        calls = 0

        def fail_once():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RestoreFailedError("PRAGMA integrity_check falhou (injetado)")
            return real_validate()

        monkeypatch.setattr(coordinator, "_validate_active_database", fail_once)

        with pytest.raises(RestoreFailedError, match="base original foi recuperada com sucesso"):
            coordinator.restore_backup(bkp_dto.file_path)

        assert DatabaseManager.get_maintenance_state() == MaintenanceState.NORMAL
        assert DatabaseManager.wait_for_active_writes_to_drain(timeout=1.0) is True
        fresh_repo = MemberRepository()
        assert fresh_repo.get_by_id(m_orig.id) is not None
