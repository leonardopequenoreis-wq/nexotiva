# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários de RBAC para o Protocolo de Sincronização Local v0.9."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.application.sync.batch_export_service import SyncBatchExportService
from coopera.application.sync.contracts import SyncBatchV1
from coopera.application.sync.device_recovery_service import DeviceRecoveryService
from coopera.application.sync.inbox_service import SyncInboxService
from coopera.application.sync.reconciliation_service import SyncReconciliationService
from coopera.domain.exceptions import PermissionDeniedError, UnauthenticatedError
from coopera.domain.value_objects import SyncResolutionStrategy, UserRole


def _user(role: UserRole) -> UserDTO:
    return UserDTO(
        id=f"u-{role.value.lower()}",
        username=role.value.lower(),
        full_name=f"Operador {role.value}",
        role=role,
    )


def _dummy_batch() -> SyncBatchV1:
    return SyncBatchV1(
        protocol_version=1,
        schema_version="007_sync_v09_foundation",
        app_version="0.9.0",
        batch_id="batch-1",
        sync_generation_id="gen-1",
        sender_device_id="dev-1",
        origin_device_id="dev-1",
        created_at_utc=datetime.now(UTC),
        first_sequence=0,
        last_sequence=0,
        events_count=0,
        events=(),
    )


def test_unauthenticated_blocked_from_sync_v09_services(tmp_path: Path):
    """Sessão não autenticada deve ser bloqueada em todos os serviços v0.9."""
    SessionContext.clear()
    with pytest.raises(UnauthenticatedError):
        SyncBatchExportService(None).export_batch_for_peer(peer_id="p1")
    with pytest.raises(UnauthenticatedError):
        SyncInboxService(None).ingest_batch(_dummy_batch())
    with pytest.raises(UnauthenticatedError):
        SyncReconciliationService(None).reconcile_origin_stream("dev-1")
    with pytest.raises(UnauthenticatedError):
        SyncReconciliationService(None).resolve_conflict("c1", SyncResolutionStrategy.KEEP_LOCAL)
    with pytest.raises(UnauthenticatedError):
        DeviceRecoveryService(None).reset_and_revoke_for_re_pairing(tmp_path / "device_id", reason="teste")


def test_consulta_cannot_execute_sync_or_resolve_conflicts(tmp_path: Path):
    """Perfil CONSULTA não possui SYNC_EXECUTE, SYNC_RESOLVE_CONFLICT nem SYNC_MANAGE_DEVICE."""
    SessionContext.set_current_user(_user(UserRole.CONSULTA))
    try:
        with pytest.raises(PermissionDeniedError):
            SyncBatchExportService(None).export_batch_for_peer(peer_id="p1")
        with pytest.raises(PermissionDeniedError):
            SyncInboxService(None).ingest_batch(_dummy_batch())
        with pytest.raises(PermissionDeniedError):
            SyncReconciliationService(None).reconcile_origin_stream("dev-1")
        with pytest.raises(PermissionDeniedError):
            SyncReconciliationService(None).resolve_conflict("c1", SyncResolutionStrategy.KEEP_LOCAL)
        with pytest.raises(PermissionDeniedError):
            DeviceRecoveryService(None).recover_existing_device_id(tmp_path / "device_id", "uuid")
    finally:
        SessionContext.clear()


def test_tecnico_and_gestor_rbac_boundaries(tmp_path: Path):
    """TECNICO não resolve conflitos nem gerencia device_id; GESTOR não executa Device Recovery administrativo."""
    SessionContext.set_current_user(_user(UserRole.TECNICO))
    try:
        with pytest.raises(PermissionDeniedError):
            SyncReconciliationService(None).resolve_conflict("c1", SyncResolutionStrategy.KEEP_REMOTE)
        with pytest.raises(PermissionDeniedError):
            DeviceRecoveryService(None).reset_and_revoke_for_re_pairing(tmp_path / "device_id", reason="troca")
    finally:
        SessionContext.clear()

    SessionContext.set_current_user(_user(UserRole.GESTOR))
    try:
        with pytest.raises(PermissionDeniedError):
            DeviceRecoveryService(None).reset_and_revoke_for_re_pairing(tmp_path / "device_id", reason="troca")
    finally:
        SessionContext.clear()
