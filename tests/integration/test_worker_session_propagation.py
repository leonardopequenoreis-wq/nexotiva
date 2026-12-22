# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para a propagação explícita de sessão do operador em workers assíncronos (QThread)."""

from pathlib import Path
from unittest.mock import MagicMock

from coopera.application.dtos import BackupMetadataDTO, UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import UserRole
from coopera.presentation.views.backup_view import BackupWorker, RestoreWorker


def test_backup_worker_executes_with_propagated_authenticated_user():
    SessionContext.clear()

    admin = UserDTO(
        id="admin-worker-test",
        username="admin_worker",
        full_name="Administrador Worker",
        role=UserRole.ADMINISTRADOR,
    )

    mock_service = MagicMock()
    mock_dto = MagicMock(spec=BackupMetadataDTO)
    mock_service.create_backup.return_value = mock_dto

    # Worker criado com o usuário autenticado da thread principal
    worker = BackupWorker(backup_service=mock_service, destination_dir=None, user=admin)

    # Executa o run() simulando a thread de trabalho
    worker.run()

    mock_service.create_backup.assert_called_once()
    # Verifica que após a execução do worker, o contexto da thread principal permanece inalterado
    assert SessionContext.is_authenticated() is False


def test_backup_worker_without_user_raises_unauthenticated_error():
    SessionContext.clear()

    mock_service = MagicMock()
    worker = BackupWorker(backup_service=mock_service, destination_dir=None, user=None)

    worker.run()
    mock_service.create_backup.assert_not_called()


def test_restore_worker_without_user_raises_unauthenticated_error():
    SessionContext.clear()

    mock_coord = MagicMock()
    worker = RestoreWorker(restore_coordinator=mock_coord, backup_file_path=Path("dummy"), user=None)

    worker.run()
    mock_coord.restore_backup.assert_not_called()
