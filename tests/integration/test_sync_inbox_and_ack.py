# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração da Fase 9.2: SyncInboxService, idempotência, lacunas, equívoco e ACK."""

import hashlib
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.batch_export_service import SyncBatchExportService
from coopera.application.sync.contracts import (
    SyncBatchV1,
    SyncEventV1,
    compute_event_fingerprint_v1,
    jcs_canonical_bytes,
)
from coopera.application.sync.inbox_service import SyncInboxService
from coopera.config import config
from coopera.domain.exceptions import SyncCausalError
from coopera.domain.value_objects import (
    SyncOperation,
    SyncOriginStreamStatus,
    SyncPeerRole,
    SyncPeerStatus,
)
from coopera.infrastructure.database.models import (
    SyncOriginStateModel,
    SyncPeerModel,
    SyncPeerStreamCheckpointModel,
)
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository


def _make_v1_event(
    *,
    gen_id: str,
    origin_device_id: str,
    sequence: int,
    entity_id: str,
    name: str,
    base_version: int = 0,
    new_version: int = 1,
    base_state_hash: str | None = None,
    operation: SyncOperation = SyncOperation.CREATE,
) -> SyncEventV1:
    payload = {"id": entity_id, "name": name, "is_active": True}
    new_state_hash = hashlib.sha256(jcs_canonical_bytes(payload)).hexdigest()
    ev_id = str(uuid.uuid4())
    created = datetime.now(UTC)
    fp = compute_event_fingerprint_v1(
        event_id=ev_id,
        protocol_version=1,
        sync_generation_id=gen_id,
        origin_device_id=origin_device_id,
        sequence=sequence,
        entity_type="Member",
        entity_id=entity_id,
        operation=operation,
        base_version=base_version,
        new_version=new_version,
        base_state_hash=base_state_hash,
        new_state_hash=new_state_hash,
        payload=payload,
        created_at_utc=created,
    )
    return SyncEventV1(
        event_id=ev_id,
        protocol_version=1,
        sync_generation_id=gen_id,
        origin_device_id=origin_device_id,
        sequence=sequence,
        entity_type="Member",
        entity_id=entity_id,
        operation=operation,
        base_version=base_version,
        new_version=new_version,
        base_state_hash=base_state_hash,
        new_state_hash=new_state_hash,
        payload=payload,
        event_fingerprint=fp,
        created_at_utc=created,
    )


def _make_batch(gen_id: str, origin: str, events: list[SyncEventV1]) -> SyncBatchV1:
    return SyncBatchV1(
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


def test_inbox_handles_out_of_order_gaps_and_idempotent_replay(db_session):
    """Lacunas seguram custody_contiguous_sequence; fechamento da lacuna e replay são idempotentes."""
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    remote = "spoke-remote-01"
    e1 = _make_v1_event(gen_id=gen_id, origin_device_id=remote, sequence=1, entity_id=str(uuid.uuid4()), name="Ana")
    e2 = _make_v1_event(gen_id=gen_id, origin_device_id=remote, sequence=2, entity_id=str(uuid.uuid4()), name="Bia")
    e3 = _make_v1_event(gen_id=gen_id, origin_device_id=remote, sequence=3, entity_id=str(uuid.uuid4()), name="Caio")

    inbox = SyncInboxService(db_session)

    # Chegam seq 1 e seq 3 (lacuna na seq 2)
    ack1 = inbox.ingest_batch(_make_batch(gen_id, remote, [e1, e3]))
    assert ack1.acknowledged_custody_sequence == 1
    assert ack1.highest_seen_sequence == 3
    assert set(ack1.accepted_event_ids) == {e1.event_id, e3.event_id}
    assert ack1.duplicate_event_ids == ()

    # Replay idempotente do mesmo lote
    ack_dup = inbox.ingest_batch(_make_batch(gen_id, remote, [e1, e3]))
    assert ack_dup.acknowledged_custody_sequence == 1
    assert ack_dup.accepted_event_ids == ()
    assert set(ack_dup.duplicate_event_ids) == {e1.event_id, e3.event_id}

    # Chega seq 2 fechando a lacuna: custody_contiguous salta para 3!
    ack2 = inbox.ingest_batch(_make_batch(gen_id, remote, [e2]))
    assert ack2.acknowledged_custody_sequence == 3
    assert ack2.highest_seen_sequence == 3
    assert ack2.accepted_event_ids == (e2.event_id,)


def test_inbox_detects_equivocation_and_suspends_origin_fail_closed(db_session):
    """Mesmo slot (gen, origin, seq) com fingerprint distinto suspende a origem em sync_origin_state."""
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    remote = "spoke-equiv-01"
    ent_id = str(uuid.uuid4())
    e1_legit = _make_v1_event(gen_id=gen_id, origin_device_id=remote, sequence=1, entity_id=ent_id, name="Original")
    e1_evil = _make_v1_event(gen_id=gen_id, origin_device_id=remote, sequence=1, entity_id=ent_id, name="Forjado")

    inbox = SyncInboxService(db_session)
    ack = inbox.ingest_batch(_make_batch(gen_id, remote, [e1_legit]))
    assert ack.acknowledged_custody_sequence == 1

    with pytest.raises(SyncCausalError, match="EQUIVOCATION_DETECTED"):
        inbox.ingest_batch(_make_batch(gen_id, remote, [e1_evil]))

    origin_state = db_session.execute(
        select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == remote,
        )
    ).scalar_one()
    assert origin_state.status == SyncOriginStreamStatus.SUSPENDED.value
    assert origin_state.suspension_reason == "EQUIVOCATION_DETECTED"

    # Novos lotes da origem suspensa são recusados fail-closed
    e2 = _make_v1_event(gen_id=gen_id, origin_device_id=remote, sequence=2, entity_id=str(uuid.uuid4()), name="Outro")
    with pytest.raises(SyncCausalError, match="não está ACTIVE"):
        inbox.ingest_batch(_make_batch(gen_id, remote, [e2]))


def test_export_ingest_and_apply_ack_roundtrip(db_session):
    """Fluxo completo export -> ingest -> apply_ack avança checkpoint no emissor."""
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    peer_id = "peer-hub-ack"
    now = datetime.now(UTC)
    db_session.add(
        SyncPeerModel(
            peer_id=peer_id,
            device_name="Hub ACK",
            role=SyncPeerRole.HUB.value,
            public_identity_key="pub-hub",
            status=SyncPeerStatus.PAIRED.value,
            paired_at_utc=now,
            created_at_utc=now,
            updated_at_utc=now,
        )
    )
    db_session.commit()

    repo = SyncEventRepository(db_session)
    for idx in range(2):
        eid = str(uuid.uuid4())
        repo.record_event(
            entity_type="Member",
            entity_id=eid,
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            raw_payload={"id": eid, "name": f"Cooperado {idx}", "is_active": True},
            sync_generation_id=gen_id,
        )
    db_session.commit()

    export_svc = SyncBatchExportService(db_session)
    batch = export_svc.export_batch_for_peer(peer_id=peer_id)
    assert batch.events_count == 2

    inbox_svc = SyncInboxService(db_session)
    ack = inbox_svc.ingest_batch(batch, responder_device_id=peer_id)
    assert ack.acknowledged_custody_sequence == 2

    cp = inbox_svc.apply_ack(ack, peer_id=peer_id)
    assert isinstance(cp, SyncPeerStreamCheckpointModel)
    assert cp.last_acknowledged_custody_sequence == 2
    assert cp.last_sent_sequence == 2

    # Próxima exportação retorna 0 eventos pendentes
    batch_empty = export_svc.export_batch_for_peer(peer_id=peer_id)
    assert batch_empty.events_count == 0
