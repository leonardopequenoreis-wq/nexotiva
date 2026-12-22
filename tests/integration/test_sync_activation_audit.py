# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A ativação da sincronização fica registrada na trilha de auditoria.

Achado do ensaio de atualização pelas telas (4/12/2026): "Ativar Sincronização
v0.9" criava a geração, mas não gravava nada em ``audit_logs``. A tela de
Auditoria não mostrava quem ativou, quando nem qual geração. O AGENTS.md exige
auditoria de toda mudança de estado.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from sqlalchemy import func, select

from coopera.application.dtos import AuditLogDTO
from coopera.application.session_context import SessionContext
from coopera.application.sync.activation_service import ActivationStateError, SyncActivationService
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.management_service import (
    SYNC_ACTIVATION_ENTITY,
    SyncManagementService,
)
from coopera.config import config
from coopera.domain.value_objects import AuditAction
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SyncDatasetMetadataModel,
    SyncGenerationModel,
)


def _activation_rows(session):
    return session.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_name == SYNC_ACTIVATION_ENTITY)
    ).all()


def test_activation_records_who_when_and_which_generation(db_session):
    svc = SyncManagementService(session=db_session, keystore=FakeSecureChannelKeyStore())

    gen_id = svc.activate_local_generation()

    rows = _activation_rows(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert row.action == AuditAction.CREATE
    assert row.entity_id == gen_id
    assert row.user == SessionContext.get_current_username()
    assert row.user_id == SessionContext.get_current_user_id()
    assert isinstance(row.timestamp, datetime)

    generation = db_session.get(SyncGenerationModel, gen_id)
    details = json.loads(row.details_json)
    assert details["event"] == "INITIAL_HUB_ACTIVATION"
    assert details["generation_number"] == 1
    assert details["dataset_id"] == generation.dataset_id
    assert details["local_device_id"] == config.sync.device_id
    assert details["baseline_state_hash"] == generation.baseline_state_hash
    assert isinstance(details["baseline_entities"], int)


def test_audit_screen_names_the_activation_in_portuguese(db_session):
    svc = SyncManagementService(session=db_session, keystore=FakeSecureChannelKeyStore())
    gen_id = svc.activate_local_generation()
    row = _activation_rows(db_session)[0]

    dto = AuditLogDTO(
        id=row.id,
        timestamp=row.timestamp,
        user=row.user,
        action=row.action,
        entity_name=row.entity_name,
        entity_id=row.entity_id,
        user_id=row.user_id,
        details_json=row.details_json,
    )
    assert dto.entity_label == "Ativação da Sincronização"
    assert dto.entity_id == gen_id


def test_refused_second_activation_writes_no_audit(db_session):
    svc = SyncManagementService(session=db_session, keystore=FakeSecureChannelKeyStore())
    svc.activate_local_generation()

    with pytest.raises(ActivationStateError):
        svc.activate_local_generation()
    db_session.rollback()

    assert len(_activation_rows(db_session)) == 1


def test_activation_and_its_audit_are_one_transaction(db_session):
    """Se o registro de auditoria falhar, a ativação não fica gravada."""

    def failing_audit(generation_id: str, details: dict) -> None:
        raise RuntimeError("falha simulada ao gravar a auditoria")

    with pytest.raises(RuntimeError, match="falha simulada"):
        SyncActivationService(db_session).execute_initial_hub_activation(
            local_device_id=config.sync.device_id, audit=failing_audit
        )
    db_session.rollback()

    assert db_session.scalar(select(func.count()).select_from(SyncDatasetMetadataModel)) == 0
    assert db_session.scalar(select(func.count()).select_from(SyncGenerationModel)) == 0
    assert _activation_rows(db_session) == []


def test_audit_receives_the_generation_before_commit(db_session):
    """O registro é chamado com a geração já criada e antes do commit."""
    seen: list[tuple[str, dict]] = []

    def capture(generation_id: str, details: dict) -> None:
        assert db_session.get(SyncGenerationModel, generation_id) is not None
        seen.append((generation_id, details))

    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(
        local_device_id=config.sync.device_id, audit=capture
    )
    assert [g for g, _ in seen] == [gen_id]


def test_activation_without_audit_hook_still_works_for_internal_callers(db_session):
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(
        local_device_id=config.sync.device_id
    )
    assert db_session.get(SyncGenerationModel, gen_id) is not None
