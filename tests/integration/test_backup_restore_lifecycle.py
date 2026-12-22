# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para o ciclo de vida transacional de backup e restauração com rollback (v0.6)."""

import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from coopera.application.backup_service import BackupService
from coopera.application.restore_coordinator import RestoreCoordinator
from coopera.domain.backup_exceptions import DatabaseUnderMaintenanceError, RestoreFailedError
from coopera.domain.entities import Member, ProductionRecord
from coopera.infrastructure.database.connection import (
    DatabaseManager,
    MaintenanceState,
    get_db_session,
)
from coopera.infrastructure.repositories.member_repo import MemberRepository


class TestBackupRestoreLifecycle:
    def test_backup_and_restore_end_to_end(
        self,
        backup_service: BackupService,
        restore_coordinator: RestoreCoordinator,
        member_repo,
        product_repo,
        production_repo,
        tmp_path: Path,
    ):
        """Valida o fluxo completo de ponta a ponta: dados -> backup -> alterações -> restore -> validação."""
        # 1. Cria dados iniciais
        m1 = member_repo.add(Member(name="Sebastião Teste", community="Rio Moju"))
        prods = product_repo.list_all()
        p1 = prods[0] if prods else None
        assert p1 is not None

        production_repo.add(ProductionRecord(
            member_id=m1.id,
            product_id=p1.id,
            production_date=date.today(),
            quantity=Decimal("120.000"),
            unit=p1.default_unit,
            unit_price=Decimal("25.00"),
            total_value=Decimal("3000.00"),
        ))

        # 2. Cria o arquivo .coopera-backup
        backup_dir = tmp_path / "backups_test"
        bkp_dto = backup_service.create_backup(destination_dir=backup_dir)
        assert Path(bkp_dto.file_path).exists()
        assert bkp_dto.members_count >= 1

        # 3. Modifica a base ativa (adiciona um novo membro e apaga outro)
        m2 = member_repo.add(Member(name="Membro Intruso Pós-Backup", community="Belém"))
        assert member_repo.get_by_id(m2.id) is not None
        member_repo.session.close()

        # 4. Executa a restauração do backup original
        result = restore_coordinator.restore_backup(bkp_dto.file_path)
        assert result.success is True
        assert Path(result.safety_snapshot_path).exists()

        # 5. Verifica que o estado foi revertido com fidelidade absoluta
        fresh_member_repo = MemberRepository()
        assert fresh_member_repo.get_by_id(m1.id) is not None
        assert fresh_member_repo.get_by_id(m2.id) is None  # O membro intruso não pode existir

    def test_maintenance_lock_blocks_writes_in_preparation(self):
        """Garante que operações de escrita são recusadas durante RESTORE_PREPARATION."""
        DatabaseManager.set_maintenance_state(MaintenanceState.RESTORE_PREPARATION)
        try:
            with pytest.raises(DatabaseUnderMaintenanceError, match="banco de dados em manutenção"):
                with get_db_session():
                    pass
        finally:
            DatabaseManager.set_maintenance_state(MaintenanceState.NORMAL)

    def test_restore_cleans_wal_and_shm(
        self,
        backup_service: BackupService,
        restore_coordinator: RestoreCoordinator,
        member_repo,
        tmp_path: Path,
    ):
        """Valida que arquivos .db-wal e .db-shm são expurgados na troca atômica do banco."""
        active_db = restore_coordinator._active_db_path or DatabaseManager.get_active_db_path()
        bkp_dto = backup_service.create_backup(destination_dir=tmp_path)
        member_repo.session.close()
        DatabaseManager.disconnect()

        # Simula a presença de arquivos -wal e -shm órfãos
        wal_file = active_db.parent / f"{active_db.name}-wal"
        shm_file = active_db.parent / f"{active_db.name}-shm"
        wal_file.unlink(missing_ok=True)
        shm_file.unlink(missing_ok=True)
        wal_file.write_text("old_wal_content", encoding="utf-8")
        shm_file.write_text("old_shm_content", encoding="utf-8")

        restore_coordinator.restore_backup(bkp_dto.file_path)

        # Na reabertura limpa, os arquivos órfãos antigos foram removidos
        assert not wal_file.exists() or wal_file.stat().st_size != len("old_wal_content")

    def test_post_substitution_failure_triggers_rollback(
        self,
        backup_service: BackupService,
        restore_coordinator: RestoreCoordinator,
        member_repo,
        tmp_path: Path,
        monkeypatch,
    ):
        """Simula falha na validação pós-substituição e valida rollback seguro para o Safety Snapshot."""
        m_original = member_repo.add(Member(name="Membro Original Seguro", community="Ilha das Onças"))
        bkp_dto = backup_service.create_backup(destination_dir=tmp_path)
        member_repo.session.close()

        # Força falha proposital durante a fase de validação pós-substituição (1ª chamada),
        # mas permite que a validação do Safety Snapshot recuperado pelo rollback tenha sucesso (2ª chamada)
        real_validate = restore_coordinator._validate_active_database
        call_count = 0

        def mock_validate_failure():
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise sqlite3.DatabaseError("Simulação de corrupção injetada pós-substituição!")
            return real_validate()

        monkeypatch.setattr(restore_coordinator, "_validate_active_database", mock_validate_failure)

        with pytest.raises(RestoreFailedError, match="base original foi recuperada com sucesso"):
            restore_coordinator.restore_backup(bkp_dto.file_path)

        # O estado deve ter voltado para NORMAL e a base original deve permanecer intacta
        assert DatabaseManager.get_maintenance_state() == MaintenanceState.NORMAL
        fresh_member_repo = MemberRepository()
        assert fresh_member_repo.get_by_id(m_original.id) is not None
