# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração da Fase 9.3: Reconciliação causal, fast-forward e resolução de conflitos."""

import hashlib
import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.contracts import (
    SyncBatchV1,
    SyncEventV1,
    compute_event_fingerprint_v1,
    jcs_canonical_bytes,
)
from coopera.application.sync.inbox_service import SyncInboxService
from coopera.application.sync.projections import project_sync_payload
from coopera.application.sync.reconciliation_service import SyncReconciliationService
from coopera.config import config
from coopera.domain.value_objects import (
    SyncConflictStatus,
    SyncInboxStatus,
    SyncOperation,
    SyncResolutionStrategy,
)
from coopera.infrastructure.database.models import (
    AuditLogModel,
    MemberModel,
    SyncEntityHeadModel,
    SyncEventModel,
    SyncInboxEventModel,
)


def _make_member_event(
    *,
    gen_id: str,
    origin_device_id: str,
    sequence: int,
    member_id: str,
    name: str,
    operation: SyncOperation,
    base_version: int,
    new_version: int,
    base_state_hash: str | None,
) -> SyncEventV1:
    now = datetime.now(UTC)
    raw = {
        "id": member_id,
        "name": name,
        "internal_code": None,
        "cpf": None,
        "phone": None,
        "address": None,
        "community": "Comunidade Teste",
        "admission_date": None,
        "is_active": True,
        "notes": None,
        "version": new_version,
        "deleted_at": None,
        "created_at": now,
        "updated_at": now,
    }
    payload = project_sync_payload("Member", raw)
    new_state_hash = hashlib.sha256(jcs_canonical_bytes(payload)).hexdigest()
    ev_id = str(uuid.uuid4())
    fp = compute_event_fingerprint_v1(
        event_id=ev_id,
        protocol_version=1,
        sync_generation_id=gen_id,
        origin_device_id=origin_device_id,
        sequence=sequence,
        entity_type="Member",
        entity_id=member_id,
        operation=operation,
        base_version=base_version,
        new_version=new_version,
        base_state_hash=base_state_hash,
        new_state_hash=new_state_hash,
        payload=payload,
        created_at_utc=now,
    )
    return SyncEventV1(
        event_id=ev_id,
        protocol_version=1,
        sync_generation_id=gen_id,
        origin_device_id=origin_device_id,
        sequence=sequence,
        entity_type="Member",
        entity_id=member_id,
        operation=operation,
        base_version=base_version,
        new_version=new_version,
        base_state_hash=base_state_hash,
        new_state_hash=new_state_hash,
        payload=payload,
        event_fingerprint=fp,
        created_at_utc=now,
    )


def _ingest(db_session, gen_id: str, origin: str, events: list[SyncEventV1]):
    batch = SyncBatchV1(
        protocol_version=1,
        schema_version=config.sync.schema_version,
        app_version=config.version,
        batch_id=str(uuid.uuid4()),
        sync_generation_id=gen_id,
        sender_device_id=origin,
        origin_device_id=origin,
        created_at_utc=datetime.now(UTC),
        first_sequence=events[0].sequence,
        last_sequence=events[-1].sequence,
        events_count=len(events),
        events=tuple(events),
    )
    return SyncInboxService(db_session).ingest_batch(batch)


def test_reconcile_fast_forward_create_and_update_member(db_session):
    """Aplica CREATE e UPDATE encadeados em fast-forward, materializando Member e atualizando head."""
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    remote = "spoke-ff-01"
    member_id = str(uuid.uuid4())

    ev1 = _make_member_event(
        gen_id=gen_id,
        origin_device_id=remote,
        sequence=1,
        member_id=member_id,
        name="Raimunda Costa",
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        base_state_hash=None,
    )
    ev2 = _make_member_event(
        gen_id=gen_id,
        origin_device_id=remote,
        sequence=2,
        member_id=member_id,
        name="Raimunda Costa Lima",
        operation=SyncOperation.UPDATE,
        base_version=1,
        new_version=2,
        base_state_hash=ev1.new_state_hash,
    )

    _ingest(db_session, gen_id, remote, [ev1, ev2])
    summary = SyncReconciliationService(db_session).reconcile_origin_stream(remote)

    assert summary.applied_count == 2
    assert summary.conflict_count == 0
    assert summary.last_applied_contiguous_sequence == 2

    member = db_session.get(MemberModel, member_id)
    assert member is not None
    assert member.name == "Raimunda Costa Lima"
    assert member.version == 2

    head = db_session.execute(
        select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == member_id,
        )
    ).scalar_one()
    assert head.entity_version == 2
    assert head.state_hash == ev2.new_state_hash


def test_reconcile_detects_conflict_and_resolves_with_resolution_update_and_audit(db_session):
    """Divergência concorrente abre conflito OPEN sem sobrescrever local e resolve via RESOLUTION_UPDATE."""
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    remote_a = "spoke-a"
    remote_b = "spoke-b"
    member_id = str(uuid.uuid4())

    # 1. Spoke A cria o cooperado (v1) e Hub aplica
    ev_create = _make_member_event(
        gen_id=gen_id,
        origin_device_id=remote_a,
        sequence=1,
        member_id=member_id,
        name="José Original",
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        base_state_hash=None,
    )
    # 2. Spoke A atualiza para v2 (base v1) e Hub aplica
    ev_a_v2 = _make_member_event(
        gen_id=gen_id,
        origin_device_id=remote_a,
        sequence=2,
        member_id=member_id,
        name="José Editado A",
        operation=SyncOperation.UPDATE,
        base_version=1,
        new_version=2,
        base_state_hash=ev_create.new_state_hash,
    )
    _ingest(db_session, gen_id, remote_a, [ev_create, ev_a_v2])
    recon = SyncReconciliationService(db_session)
    assert recon.reconcile_origin_stream(remote_a).applied_count == 2

    # 3. Spoke B também edita a partir de v1 (concorrente com A!)
    ev_b_v2 = _make_member_event(
        gen_id=gen_id,
        origin_device_id=remote_b,
        sequence=1,
        member_id=member_id,
        name="José Editado B",
        operation=SyncOperation.UPDATE,
        base_version=1,
        new_version=2,
        base_state_hash=ev_create.new_state_hash,
    )
    _ingest(db_session, gen_id, remote_b, [ev_b_v2])
    res_b = recon.reconcile_origin_stream(remote_b)
    assert res_b.applied_count == 0
    assert res_b.conflict_count == 1
    assert res_b.last_applied_contiguous_sequence == 0

    # Local permanece intacto (sem sobrescrita silenciosa)
    assert db_session.get(MemberModel, member_id).name == "José Editado A"

    open_conflicts = recon.list_open_conflicts()
    assert len(open_conflicts) == 1
    conflict = open_conflicts[0]
    assert conflict.status == SyncConflictStatus.OPEN.value

    # 4. Gestor resolve escolhendo KEEP_REMOTE
    resolved = recon.resolve_conflict(conflict.conflict_id, SyncResolutionStrategy.KEEP_REMOTE)
    assert resolved.status == SyncConflictStatus.RESOLVED.value
    assert resolved.resolved_by_event_id is not None

    # Entidade local atualizada para v3 com nome de B
    member = db_session.get(MemberModel, member_id)
    assert member.name == "José Editado B"
    assert member.version == 3

    # Evento RESOLUTION_UPDATE emitido na outbox
    res_ev = db_session.execute(
        select(SyncEventModel).where(SyncEventModel.event_id == resolved.resolved_by_event_id)
    ).scalar_one()
    assert res_ev.operation == SyncOperation.RESOLUTION_UPDATE.value
    assert res_ev.resolution_metadata_json is not None

    # Inbox do evento conflitante marcada como SUPERSEDED
    inbox_row = db_session.execute(
        select(SyncInboxEventModel).where(SyncInboxEventModel.event_id == ev_b_v2.event_id)
    ).scalar_one()
    assert inbox_row.status == SyncInboxStatus.SUPERSEDED.value
    assert inbox_row.resolution_event_id == resolved.resolved_by_event_id

    # Trilha de auditoria gravada
    audit = db_session.execute(
        select(AuditLogModel).where(
            AuditLogModel.entity_name == "SyncConflict",
            AuditLogModel.entity_id == conflict.conflict_id,
        )
    ).scalar_one()
    assert audit is not None
