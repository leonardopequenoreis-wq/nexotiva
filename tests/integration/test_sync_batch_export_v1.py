# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração da Fase 9.1: Contratos SyncBatchV1/SyncAckV1 e SyncBatchExportService."""

import json
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text

from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.batch_export_service import SyncBatchExportService
from coopera.application.sync.contracts import SyncAckV1, SyncBatchV1
from coopera.config import config
from coopera.domain.exceptions import SyncCausalError, ValidationError
from coopera.domain.value_objects import SyncOperation, SyncPeerRole, SyncPeerStatus
from coopera.infrastructure.database.models import (
    SyncEventModel,
    SyncPeerModel,
    SyncPeerStreamCheckpointModel,
)
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository


def _activate_v09(db_session, device_id: str | None = None) -> str:
    dev_id = device_id or config.sync.device_id
    svc = SyncActivationService(db_session)
    return svc.execute_initial_hub_activation(local_device_id=dev_id)


def _register_peer(db_session, peer_id: str, status: SyncPeerStatus = SyncPeerStatus.PAIRED) -> SyncPeerModel:
    now = datetime.now(UTC)
    peer = SyncPeerModel(
        peer_id=peer_id,
        device_name=f"Peer {peer_id}",
        role=SyncPeerRole.SPOKE.value,
        public_identity_key="pub-key-" + peer_id,
        status=status.value,
        paired_at_utc=now if status == SyncPeerStatus.PAIRED else None,
        revoked_at_utc=now if status == SyncPeerStatus.REVOKED else None,
        revocation_reason="TEST_REVOKED" if status == SyncPeerStatus.REVOKED else None,
        created_at_utc=now,
        updated_at_utc=now,
    )
    db_session.add(peer)
    db_session.commit()
    return peer


def test_sync_batch_v1_export_advances_checkpoint_and_roundtrips_jcs(db_session):
    """Exporta eventos v1 para peer pareado, valida JCS roundtrip e atualiza last_sent_sequence."""
    gen_id = _activate_v09(db_session)
    peer_id = f"peer-{uuid.uuid4().hex[:8]}"
    _register_peer(db_session, peer_id)

    repo = SyncEventRepository(db_session)
    entity_id = str(uuid.uuid4())
    ev1 = repo.record_event(
        entity_type="Member",
        entity_id=entity_id,
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        raw_payload={"id": entity_id, "name": "Maria Silva", "is_active": True},
        sync_generation_id=gen_id,
    )
    db_session.commit()

    # Busca state hash do evento 1 para encadear evento 2
    m1 = db_session.execute(select(SyncEventModel).where(SyncEventModel.event_id == ev1.event_id)).scalar_one()
    repo.record_event(
        entity_type="Member",
        entity_id=entity_id,
        operation=SyncOperation.UPDATE,
        base_version=1,
        new_version=2,
        raw_payload={"id": entity_id, "name": "Maria Silva Souza", "is_active": True},
        sync_generation_id=gen_id,
        base_state_hash=m1.new_state_hash,
    )
    db_session.commit()

    export_svc = SyncBatchExportService(db_session)
    batch = export_svc.export_batch_for_peer(peer_id=peer_id)

    assert batch.protocol_version == 1
    assert batch.sync_generation_id == gen_id
    assert batch.events_count == 2
    assert batch.first_sequence == 1
    assert batch.last_sequence == 2

    # Roundtrip canônico JCS
    raw_bytes = batch.canonical_bytes()
    parsed = SyncBatchV1.from_dict(json.loads(raw_bytes.decode("utf-8")))
    assert parsed == batch
    for ev in parsed.events:
        ev.verify_integrity()

    # Checkpoint persistido com last_sent_sequence == 2 e ACK == 0
    cp = db_session.execute(
        select(SyncPeerStreamCheckpointModel).where(
            SyncPeerStreamCheckpointModel.peer_id == peer_id,
            SyncPeerStreamCheckpointModel.sync_generation_id == gen_id,
        )
    ).scalar_one()
    assert cp.last_acknowledged_custody_sequence == 0
    assert cp.last_sent_sequence == 2

    # Simula ACK até sequence 1 e reexporta: deve retornar apenas sequence 2
    cp.last_acknowledged_custody_sequence = 1
    db_session.commit()

    batch2 = export_svc.export_batch_for_peer(peer_id=peer_id)
    assert batch2.events_count == 1
    assert batch2.first_sequence == 2
    assert batch2.last_sequence == 2


def test_sync_batch_export_rejects_revoked_peer_and_tampered_event(db_session):
    """Recusa fail-closed exportação para peer REVOKED ou com evento local adulterado."""
    gen_id = _activate_v09(db_session)
    revoked_peer = f"peer-rev-{uuid.uuid4().hex[:6]}"
    active_peer = f"peer-ok-{uuid.uuid4().hex[:6]}"
    _register_peer(db_session, revoked_peer, status=SyncPeerStatus.REVOKED)
    _register_peer(db_session, active_peer, status=SyncPeerStatus.PAIRED)

    export_svc = SyncBatchExportService(db_session)
    with pytest.raises(SyncCausalError, match="REVOKED"):
        export_svc.export_batch_for_peer(peer_id=revoked_peer)

    repo = SyncEventRepository(db_session)
    entity_id = str(uuid.uuid4())
    ev = repo.record_event(
        entity_type="Member",
        entity_id=entity_id,
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        raw_payload={"id": entity_id, "name": "João", "is_active": True},
        sync_generation_id=gen_id,
    )
    db_session.commit()

    # Adultera payload diretamente no SQLite
    db_session.execute(
        text("UPDATE sync_events SET payload_json = :p WHERE event_id = :eid"),
        {"p": json.dumps({"id": entity_id, "name": "Adulterado", "is_active": True}), "eid": ev.event_id},
    )
    db_session.commit()

    with pytest.raises(ValidationError, match="Integridade violada"):
        export_svc.export_batch_for_peer(peer_id=active_peer)


def test_sync_ack_v1_roundtrip_and_watermark_validation():
    """Valida contrato SyncAckV1 e rejeita marcas d'água fora de ordem."""
    ack = SyncAckV1(
        protocol_version=1,
        ack_id=str(uuid.uuid4()),
        batch_id=str(uuid.uuid4()),
        sync_generation_id=str(uuid.uuid4()),
        responder_device_id="hub-1",
        origin_device_id="spoke-1",
        acknowledged_custody_sequence=5,
        applied_contiguous_sequence=4,
        highest_seen_sequence=7,
        created_at_utc=datetime.now(UTC),
        accepted_event_ids=("ev-1", "ev-2"),
        duplicate_event_ids=("ev-0",),
    )
    parsed = SyncAckV1.from_dict(json.loads(ack.canonical_bytes().decode("utf-8")))
    assert parsed == ack

    with pytest.raises(ValidationError, match="Marcas d'água"):
        SyncAckV1(
            protocol_version=1,
            ack_id=str(uuid.uuid4()),
            batch_id=str(uuid.uuid4()),
            sync_generation_id=str(uuid.uuid4()),
            responder_device_id="hub-1",
            origin_device_id="spoke-1",
            acknowledged_custody_sequence=3,
            applied_contiguous_sequence=5,
            highest_seen_sequence=7,
            created_at_utc=datetime.now(UTC),
        )
