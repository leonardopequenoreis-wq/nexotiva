# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ensaios com três estações: dependência entre origens e estação sem campos históricos.

A estação local é C (hub). A e B são estações remotas que enviam eventos assinados pela
própria cadeia causal. Os eventos são montados como as estações os produziriam.
"""

import hashlib
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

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
from coopera.domain.entities import InventoryMovement
from coopera.domain.value_objects import SyncInboxStatus, SyncOperation
from coopera.infrastructure.database.models import (
    InventoryMovementModel,
    MemberModel,
    ReceivingModel,
    SyncEntityHeadModel,
    SyncInboxEventModel,
)
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from tests.synthetic_products import seed_synthetic_products


def _state_hash(entity_type: str, raw: dict) -> str:
    return hashlib.sha256(jcs_canonical_bytes(project_sync_payload(entity_type, raw))).hexdigest()


def _event(
    *,
    gen_id: str,
    origin: str,
    sequence: int,
    entity_type: str,
    raw: dict,
    operation: SyncOperation = SyncOperation.CREATE,
    base_version: int = 0,
    base_state_hash: str | None = None,
) -> SyncEventV1:
    now = datetime.now(UTC)
    payload = project_sync_payload(entity_type, raw)
    new_state_hash = hashlib.sha256(jcs_canonical_bytes(payload)).hexdigest()
    fields = {
        "event_id": str(uuid.uuid4()),
        "protocol_version": 1,
        "sync_generation_id": gen_id,
        "origin_device_id": origin,
        "sequence": sequence,
        "entity_type": entity_type,
        "entity_id": raw["id"],
        "operation": operation,
        "base_version": base_version,
        "new_version": raw["version"],
        "base_state_hash": base_state_hash,
        "new_state_hash": new_state_hash,
        "payload": payload,
        "created_at_utc": now,
    }
    return SyncEventV1(**fields, event_fingerprint=compute_event_fingerprint_v1(**fields))


def _ingest(session, gen_id: str, origin: str, events: list[SyncEventV1]) -> None:
    SyncInboxService(session).ingest_batch(
        SyncBatchV1(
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
    )


def _inbox_status(session, event: SyncEventV1) -> str:
    return session.scalar(
        select(SyncInboxEventModel.status).where(SyncInboxEventModel.event_id == event.event_id)
    )


def test_receipt_from_b_waits_for_origin_created_on_a(db_session):
    """C-10: B registra entrega usando origem criada em A; C recebe o pacote de B antes do de A."""
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(
        local_device_id=config.sync.device_id
    )
    member = MemberModel(id=str(uuid.uuid4()), name="Cooperada Comum")
    db_session.add(member)
    db_session.commit()
    products = ProductRepository(session=db_session)
    seed_synthetic_products(products)
    product = products.list_all()[0]
    now = datetime.now(UTC)

    origin_raw = {
        "id": str(uuid.uuid4()),
        "member_id": member.id,
        "description": "Comunidade do Rio Acará",
        "version": 1,
        "deleted_at": None,
        "created_at": now,
        "updated_at": now,
    }
    receipt_raw = {
        "id": str(uuid.uuid4()),
        "member_id": member.id,
        "origin_id": origin_raw["id"],
        "product_id": product.id,
        "member_name": member.name,
        "origin_description": origin_raw["description"],
        "product_name": product.name,
        "unit": product.default_unit,
        "occurred_on": date(2026, 3, 10),
        "measurement_mode": "DIRECT",
        "status": "PENDING",
        "gross_quantity": None,
        "tare_quantity": None,
        "net_quantity": Decimal("15.500"),
        "accepted_quantity": None,
        "notes": "",
        "proposal_command_id": str(uuid.uuid4()),
        "proposal_digest": "0" * 64,
        "collected_by_id": "tecnico-estacao-b",
        "decision_command_id": None,
        "decision_base_version": None,
        "decision_by": None,
        "decision_at": None,
        "decision_reason": None,
        "reverse_command_id": None,
        "reversal_base_version": None,
        "reversed_by": None,
        "reversed_at": None,
        "reversal_reason": None,
        "previous_receipt_id": None,
        "version": 1,
        "deleted_at": None,
        "created_at": now,
        "updated_at": now,
    }
    station_a, station_b = "estacao-a", "estacao-b"
    origin_event = _event(
        gen_id=gen_id, origin=station_a, sequence=1, entity_type="ProductionOrigin", raw=origin_raw
    )
    receipt_event = _event(
        gen_id=gen_id, origin=station_b, sequence=1, entity_type="Receiving", raw=receipt_raw
    )
    reconciliation = SyncReconciliationService(db_session)

    _ingest(db_session, gen_id, station_b, [receipt_event])
    early = reconciliation.reconcile_origin_stream(station_b)
    assert early.applied_count == 0
    assert early.rejected_count == 0
    assert _inbox_status(db_session, receipt_event) == SyncInboxStatus.PENDING_DEPENDENCY.value
    assert db_session.get(ReceivingModel, receipt_raw["id"]) is None

    _ingest(db_session, gen_id, station_a, [origin_event])
    assert reconciliation.reconcile_origin_stream(station_a).applied_count == 1
    reconciliation.reconcile_pending_origins(exclude_origin_device_id=station_a)

    assert _inbox_status(db_session, receipt_event) == SyncInboxStatus.APPLIED.value
    receipt = db_session.get(ReceivingModel, receipt_raw["id"])
    assert receipt is not None
    assert (receipt.origin_id, receipt.net_quantity, receipt.status) == (
        origin_raw["id"],
        Decimal("15.500"),
        "PENDING",
    )
    head = db_session.scalar(
        select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.entity_type == "Receiving",
            SyncEntityHeadModel.entity_id == receipt_raw["id"],
        )
    )
    assert head.state_hash == receipt_event.new_state_hash


def test_station_without_history_fields_cannot_erase_a_known_unit(db_session):
    """C-11: estação antiga envia atualização sem unidade para um movimento que C já conhece."""
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(
        local_device_id=config.sync.device_id
    )
    products = ProductRepository(session=db_session)
    seed_synthetic_products(products)
    product = products.list_all()[0]
    movement = InventoryMovement(
        product_id=product.id,
        quantity=Decimal("3.500"),
        unit=product.default_unit,
        movement_date=date(2026, 3, 10),
        responsible_user="Conferente",
    )
    InventoryRepository(session=db_session).add_movement(movement)
    db_session.expire_all()
    model = db_session.get(InventoryMovementModel, movement.id)
    head = db_session.scalar(
        select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.entity_type == "InventoryMovement",
            SyncEntityHeadModel.entity_id == movement.id,
        )
    )
    assert head is not None

    # A estação antiga só conhece as colunas anteriores à revisão 010.
    old_view = {
        "id": model.id,
        "product_id": model.product_id,
        "movement_type": model.movement_type,
        "quantity": model.quantity,
        "unit_cost": model.unit_cost,
        "total_cost": model.total_cost,
        "reference_type": model.reference_type,
        "reference_id": model.reference_id,
        "notes": model.notes,
        "version": model.version,
        "created_at": model.created_at,
        "updated_at": model.updated_at,
    }
    assert _state_hash("InventoryMovement", old_view) != head.state_hash
    old_update = _event(
        gen_id=gen_id,
        origin="estacao-antiga",
        sequence=1,
        entity_type="InventoryMovement",
        raw=dict(old_view, notes="Editado na estação antiga", version=model.version + 1),
        operation=SyncOperation.UPDATE,
        base_version=model.version,
        base_state_hash=_state_hash("InventoryMovement", old_view),
    )
    _ingest(db_session, gen_id, "estacao-antiga", [old_update])
    summary = SyncReconciliationService(db_session).reconcile_origin_stream("estacao-antiga")

    assert summary.applied_count == 0
    assert summary.conflict_count == 1
    db_session.expire_all()
    kept = db_session.get(InventoryMovementModel, movement.id)
    assert (kept.unit, kept.movement_date, kept.responsible_user) == (
        product.default_unit,
        date(2026, 3, 10),
        "Conferente",
    )
    assert kept.notes != "Editado na estação antiga"
