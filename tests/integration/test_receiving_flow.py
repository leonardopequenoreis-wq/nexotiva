# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.database.models import MemberModel
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from tests.synthetic_products import seed_synthetic_products


def ids():
    return str(uuid4())


def test_receiving_is_idempotent_and_separate_from_saleable_stock(db_session):
    from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
    from coopera.application.receiving_service import ReceivingService

    db_session.add(MemberModel(id=ids(), name="Cooperado teste", cpf="52998224725"))
    db_session.commit()
    member = db_session.query(MemberModel).first()
    products = ProductRepository(session=db_session)
    seed_synthetic_products(products)
    product = next(item for item in products.list_all() if item.default_unit.lower() == "kg")
    service = ReceivingService()
    origin = service.create_origin(member.id, "Comunidade São Pedro")
    command = ReceivingProposalDTO(
        command_id=ids(),
        receipt_id=ids(),
        member_id=member.id,
        origin_id=origin.id,
        product_id=product.id,
        unit=product.default_unit,
        occurred_on=date(2025, 4, 5),
        measurement_mode="WEIGHED",
        gross_quantity=Decimal("120.000"),
        tare_quantity=Decimal("20.000"),
        notes="Lançamento sintético de data antiga",  # D-07: data fixa antiga exige motivo
    )

    pending = service.submit_proposal(command)
    assert pending.status == "PENDING"
    assert service.submit_proposal(command) == pending
    decision = ReceivingDecisionDTO(
        pending.id,
        ids(),
        pending.version,
        Decimal("90.000"),
        "Umidade acima do limite",
    )
    accepted = service.confirm(decision)
    assert accepted.status == "PARTIALLY_ACCEPTED"
    assert accepted.accepted_quantity == Decimal("90.000")
    assert accepted.rejected_quantity == Decimal("10.000")
    assert accepted.custody_balance == Decimal("90.000")
    assert service.confirm(decision) == accepted
    with pytest.raises(ValidationError, match="outros dados"):
        service.confirm(replace(decision, expected_version=22))
    assert InventoryRepository(session=db_session).get_balance_by_product(product.id, custody_regime="OWN") == 0
    assert InventoryRepository(session=db_session).get_balance_by_product(product.id, custody_regime="CUSTODY") == Decimal("90.000")

    reverse_id = ids()
    reversed_receipt = service.reverse(
        accepted.id, reverse_id, accepted.version, "Devolução integral"
    )
    assert reversed_receipt.custody_balance == 0
    assert reversed_receipt.accepted_quantity == Decimal("90.000")
    assert (
        service.reverse(accepted.id, reverse_id, accepted.version, "Devolução integral")
        == reversed_receipt
    )
    with pytest.raises(ValidationError):
        service.reverse(accepted.id, reverse_id, accepted.version, "Outro motivo")
    corrected = service.submit_proposal(
        replace(command, command_id=ids(), receipt_id=ids(), previous_receipt_id=accepted.id)
    )
    assert corrected.previous_receipt_id == accepted.id
    assert corrected.status == "PENDING"


def test_receiving_reconciles_once_in_independent_database(db_session, temp_db_path, tmp_path):
    import sqlite3

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from coopera.application.receiving_contracts import (
        ReceivingDecisionDTO,
        parse_receiving_proposal,
    )
    from coopera.application.receiving_service import ReceivingService
    from coopera.application.sync.activation_service import SyncActivationService
    from coopera.application.sync.batch_export_service import SyncBatchExportService
    from coopera.application.sync.inbox_service import SyncInboxService
    from coopera.application.sync.reconciliation_service import SyncReconciliationService
    from coopera.config import config
    from coopera.infrastructure.database.models import ReceivingModel

    member = MemberModel(id=ids(), name="Produtor de teste")
    db_session.add(member)
    db_session.commit()
    products = ProductRepository(session=db_session)
    seed_synthetic_products(products)
    product = products.list_all()[0]
    origin_device = config.sync.device_id
    SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=origin_device)

    destination = tmp_path / "receiving_replica.sqlite"
    with sqlite3.connect(temp_db_path) as source, sqlite3.connect(destination) as copied:
        source.backup(copied)
    source.close()
    copied.close()

    service = ReceivingService()
    origin = service.create_origin(member.id, "Origem de teste")
    payload = {
        "schema_version": 1,
        "command_id": ids(),
        "receipt_id": ids(),
        "member_id": member.id,
        "origin_id": origin.id,
        "product_id": product.id,
        "unit": product.default_unit,
        "measurement_mode": "DIRECT",
        "occurred_on": "2025-04-05",
        "measured_quantity": "15.500",
        "notes": "Lançamento sintético de data antiga",  # D-07: data fixa antiga exige motivo
    }
    pending = service.submit_proposal(parse_receiving_proposal(payload))
    expected = service.confirm(
        ReceivingDecisionDTO(pending.id, ids(), pending.version, Decimal("15.500"))
    )
    batch = SyncBatchExportService(db_session).export_batch_from_sequence(
        origin_device_id=origin_device
    )
    assert [event.entity_type for event in batch.events] == [
        "ProductionOrigin",
        "Receiving",
        "Receiving",
        "InventoryMovement",
    ]

    replica = create_engine(f"sqlite:///{destination.as_posix()}")
    try:
        with Session(replica) as session:
            inbox = SyncInboxService(session)
            receiver = ids()
            first = inbox.ingest_batch(batch, responder_device_id=receiver)
            assert len(first.accepted_event_ids) == 4
            summary = SyncReconciliationService(session).reconcile_origin_stream(origin_device)
            assert summary.applied_count == 4
            again = inbox.ingest_batch(batch, responder_device_id=receiver)
            assert len(again.duplicate_event_ids) == 4
            rows = session.scalars(select(ReceivingModel)).all()
            assert len(rows) == 1
            assert service._dto(rows[0]).custody_balance == expected.custody_balance
    finally:
        replica.dispose()


def test_receiving_decision_rolls_back_with_audit_failure(db_session, monkeypatch):
    from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
    from coopera.application.receiving_service import ReceivingService
    from coopera.infrastructure.repositories.audit_repo import AuditRepository

    member = MemberModel(id=ids(), name="Cooperado teste")
    db_session.add(member)
    db_session.commit()
    products = ProductRepository(session=db_session)
    seed_synthetic_products(products)
    product = products.list_all()[0]
    service = ReceivingService()
    origin = service.create_origin(member.id, "Origem de teste")
    row = service.submit_proposal(
        ReceivingProposalDTO(
            command_id=ids(),
            receipt_id=ids(),
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit=product.default_unit,
            occurred_on=date(2025, 4, 5),
            measurement_mode="DIRECT",
            measured_quantity=Decimal("15.500"),
            notes="Lançamento sintético de data antiga",  # D-07: data fixa antiga exige motivo
        )
    )
    decision = ReceivingDecisionDTO(row.id, ids(), row.version, Decimal("15.500"))

    def error(*args, **kwargs):
        raise RuntimeError("falha sintética na auditoria")

    with monkeypatch.context() as patch:
        patch.setattr(AuditRepository, "log", error)
        with pytest.raises(RuntimeError, match="falha sintética"):
            service.confirm(decision)
    assert service.get(row.id).status == "PENDING"
    assert service.get(row.id).custody_balance == 0
    assert service.confirm(decision).custody_balance == Decimal("15.500")
