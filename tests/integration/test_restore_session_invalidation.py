# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para invalidação de sessão e compatibilidade de schemas no restore."""

import tempfile
from pathlib import Path

import pytest

from coopera.application.backup_service import BackupService
from coopera.application.dtos import UserDTO
from coopera.application.restore_coordinator import RestoreCoordinator
from coopera.application.session_context import SessionContext
from coopera.domain.backup_exceptions import IncompatibleSchemaError, RestoreFailedError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.backup.archive import BackupArchive


class TestRestoreSessionInvalidation:
    """Valida a invalidação obrigatória de sessão pós-restore e a rejeição amigável de backups v0.6."""

    def test_restore_invalidates_current_session_completely(
        self,
        backup_service: BackupService,
        restore_coordinator: RestoreCoordinator,
        temp_db_path: Path,
    ):
        admin = UserDTO(
            id="admin-restore-id",
            username="admin.restaurador",
            full_name="Admin Restaurador",
            role=UserRole.ADMINISTRADOR,
            must_change_password=False,
        )
        SessionContext.set_current_user(admin)

        with tempfile.TemporaryDirectory() as bkp_dir:
            backup_dto = backup_service.create_backup(destination_dir=bkp_dir)
            assert SessionContext.is_authenticated() is True

            # Executa restauração
            result = restore_coordinator.restore_backup(backup_dto.file_path)
            assert result.success is True

            # Após restauração, a sessão DEVE estar compulsoriamente limpa
            assert SessionContext.is_authenticated() is False

    def test_restore_rejects_v06_schema_backup_friendly_message(
        self,
        backup_service: BackupService,
        restore_coordinator: RestoreCoordinator,
    ):
        admin = UserDTO(
            id="admin-restore-id",
            username="admin.restaurador",
            full_name="Admin Restaurador",
            role=UserRole.ADMINISTRADOR,
            must_change_password=False,
        )
        SessionContext.set_current_user(admin)

        # 1. Cria backup normal
        with tempfile.TemporaryDirectory() as tmp_dir:
            bkp_pkg = Path(tmp_dir) / "legado_v06.coopera-backup"
            normal_dto = backup_service.create_backup(destination_dir=tmp_dir)

            # 2. Extrai e adultera o schema_version no metadata para simular v0.6
            extract_dir = Path(tmp_dir) / "extracted"
            extract_dir.mkdir()
            metadata, db_file = BackupArchive.extract_package(normal_dto.file_path, extract_dir)

            # Simula backup gerado na versão 0.6
            metadata["schema_version"] = "004_production_costs"
            metadata["app_version"] = "0.6.0"

            # Reempacota com schema 004
            BackupArchive.create_package(db_file, metadata, bkp_pkg)

            # 3. Tenta inspecionar e restaurar o backup com schema v0.6
            with pytest.raises(IncompatibleSchemaError, match="diferente da versão atualmente suportada"):
                restore_coordinator.inspect_backup(bkp_pkg)

            with pytest.raises((IncompatibleSchemaError, RestoreFailedError)):
                restore_coordinator.restore_backup(bkp_pkg)
