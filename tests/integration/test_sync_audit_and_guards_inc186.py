# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 186 — A-N08 e A-N09 (rodada 3, ainda abertos na rodada 4).

A-N08: três escritas de sincronização não deixavam linha em ``audit_logs``: o avanço do ponto de
controle de envio (exportação de lote), o avanço da confirmação recebida (ACK) e a adoção do
snapshot na adesão (bootstrap). Cada uma agora grava a trilha na mesma transação da mudança.

A-N09: rotinas de leitura e de escrita da sincronização, do backup e do perfil da cooperativa
dependiam só da checagem do chamador. Agora cada uma confere a permissão por conta própria, a mesma
que a tela ou o serviço que a chama já exige.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from coopera.application.backup_service import BackupService
from coopera.application.cooperative_profile_service import CooperativeProfileService
from coopera.application.dtos import BackupHealthDTO, UserDTO
from coopera.application.session_context import SessionContext
from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.batch_export_service import SyncBatchExportService
from coopera.application.sync.bootstrap_service import SyncBootstrapService
from coopera.application.sync.device_recovery_service import DeviceRecoveryService
from coopera.application.sync.inbox_service import SyncInboxService
from coopera.application.sync.management_service import SyncManagementService
from coopera.application.sync.reconciliation_service import SyncReconciliationService
from coopera.config import config
from coopera.domain.exceptions import PermissionDeniedError, UnauthenticatedError
from coopera.domain.value_objects import SyncOperation, SyncPeerRole, SyncPeerStatus, UserRole
from coopera.infrastructure.database.models import AuditLogModel, SyncPeerModel
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository
from tests.integration import test_generation_ancestry as _ancestry

PEER = "peer-i186"


def _trail(session, entity_name: str) -> list[dict]:
    session.expire_all()
    rows = session.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_name == entity_name).order_by(AuditLogModel.timestamp)
    ).all()
    return [json.loads(row.details_json) for row in rows]


def _paired_hub_with_events(db_session, count: int = 2) -> str:
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    now = datetime.now(UTC)
    db_session.add(SyncPeerModel(
        peer_id=PEER, device_name="Hub i186", role=SyncPeerRole.HUB.value, public_identity_key="pub",
        status=SyncPeerStatus.PAIRED.value, paired_at_utc=now, created_at_utc=now, updated_at_utc=now,
    ))
    db_session.commit()
    repo = SyncEventRepository(db_session)
    for idx in range(count):
        eid = str(uuid.uuid4())
        repo.record_event(
            entity_type="Member", entity_id=eid, operation=SyncOperation.CREATE, base_version=0, new_version=1,
            raw_payload={"id": eid, "name": f"Cooperado {idx}", "is_active": True}, sync_generation_id=gen_id,
        )
    db_session.commit()
    return gen_id


# --- A-N08: trilha das escritas de sincronização -----------------------------------------------------


def test_export_and_ack_checkpoints_are_audited(db_session):
    gen_id = _paired_hub_with_events(db_session)
    batch = SyncBatchExportService(db_session).export_batch_for_peer(peer_id=PEER)
    sent = _trail(db_session, "SyncPeerStreamCheckpoint")
    assert len(sent) == 1
    assert sent[0]["event"] == "batch_exported" and sent[0]["peer_id"] == PEER
    assert sent[0]["sync_generation_id"] == gen_id
    assert (sent[0]["previous_last_sent_sequence"], sent[0]["last_sent_sequence"]) == (0, 2)

    inbox = SyncInboxService(db_session)
    ack = inbox.ingest_batch(batch, responder_device_id=PEER)
    inbox.apply_ack(ack, peer_id=PEER)
    acked = _trail(db_session, "SyncPeerStreamCheckpoint")[-1]
    assert acked["event"] == "ack_applied" and acked["ack_id"] == ack.ack_id
    assert (acked["previous_last_acknowledged_custody_sequence"], acked["last_acknowledged_custody_sequence"]) == (0, 2)


def test_failed_ack_leaves_no_trail(db_session):
    _paired_hub_with_events(db_session)
    batch = SyncBatchExportService(db_session).export_batch_for_peer(peer_id=PEER)
    inbox = SyncInboxService(db_session)
    ack = inbox.ingest_batch(batch, responder_device_id=PEER)
    db_session.get(SyncPeerModel, PEER).status = SyncPeerStatus.REVOKED.value
    db_session.commit()
    with pytest.raises(Exception, match="REVOKED"):
        inbox.apply_ack(ack, peer_id=PEER)
    assert [d["event"] for d in _trail(db_session, "SyncPeerStreamCheckpoint")] == ["batch_exported"]


def test_spoke_bootstrap_is_audited(db_session):
    _ancestry.test_gen_ancestry_01_spoke_bootstrap_g1_success(db_session)
    trail = _trail(db_session, "SyncDatasetMetadata")
    assert trail and trail[-1]["event"] == "spoke_bootstrap"
    assert trail[-1]["current_generation_id"] == "gen-g1" and trail[-1]["dataset_id"] == "ds-test-01"
    assert trail[-1]["local_device_id"] == "spoke-01"


# --- A-N09: guardas próprias -------------------------------------------------------------------------


def _as(role: UserRole | None):
    if role is None:
        SessionContext.clear()
    else:
        SessionContext.set_current_user(UserDTO(id=f"u-{role.value}", username=f"u.{role.value.lower()}",
                                                full_name="Pessoa", role=role))


GUARDED = {
    "bootstrap": lambda s: SyncBootstrapService(s).execute_joining_spoke_bootstrap("spoke-x", object()),
    "conflitos": lambda s: SyncReconciliationService(s).list_open_conflicts(),
    "readesao": lambda s: SyncManagementService(s).join_needs_data_replacement(),
    "identidade": lambda s: DeviceRecoveryService(s).resolve_validated_device_id(),
    "saude_backup": lambda s: BackupService.inspect_backup_health(),
}


@pytest.mark.parametrize("name", sorted(GUARDED))
def test_routines_refuse_a_profile_without_the_permission(db_session, name):
    _as(UserRole.CONSULTA)
    try:
        with pytest.raises(PermissionDeniedError):
            GUARDED[name](db_session)
    finally:
        _as(UserRole.ADMINISTRADOR)


@pytest.mark.parametrize("name", sorted(GUARDED))
def test_routines_refuse_without_login(db_session, name):
    _as(None)
    try:
        with pytest.raises(UnauthenticatedError):
            GUARDED[name](db_session)
    finally:
        _as(UserRole.ADMINISTRADOR)


def test_routines_still_work_for_the_administrator(db_session):
    _as(UserRole.ADMINISTRADOR)
    assert SyncReconciliationService(db_session).list_open_conflicts() == []
    assert SyncManagementService(db_session).join_needs_data_replacement() in (True, False)
    assert isinstance(BackupService.inspect_backup_health(), BackupHealthDTO)


def test_cooperative_profile_needs_a_login(db_session):
    _as(None)
    try:
        with pytest.raises(UnauthenticatedError):
            CooperativeProfileService().get_profile()
    finally:
        _as(UserRole.ADMINISTRADOR)
    _as(UserRole.CONSULTA)
    try:
        assert CooperativeProfileService().get_profile() is not None  # qualquer perfil logado lê
    finally:
        _as(UserRole.ADMINISTRADOR)


def test_internal_tasks_still_run_in_system_scope(db_session):
    _as(None)
    try:
        with SessionContext.system_scope():
            assert SyncReconciliationService(db_session).list_open_conflicts() == []
    finally:
        _as(UserRole.ADMINISTRADOR)
