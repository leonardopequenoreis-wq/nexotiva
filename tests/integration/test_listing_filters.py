# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Filtros das listagens: cada um traz só o que promete, sozinho e junto com os outros."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from coopera.application import dtos as d
from coopera.domain.value_objects import (
    BankReconciliationStatus,
    CommercialModality,
    ContributionAssessmentStatus,
    CustodyAuthorizationStatus,
    DocumentEntityType,
    DocumentStatus,
    StockReservationStatus,
    TitleOriginType,
    TitleStatus,
    TitleType,
)
from tests.integration import test_refused_commands_leave_no_trace as scenario

w = scenario.w
DAY, NONE = scenario.DAY, scenario.NONE
BEFORE, AFTER = date(2026, 1, 1), date(2027, 1, 1)


def _ids(rows):
    return {row.id for row in rows}


def test_operation_and_schedule_filters(w):
    operations = w.s.commercial_operation_service.list_operations
    assert _ids(operations(start_date=DAY, end_date=DAY)) == {w.operation.id}
    assert operations(start_date=AFTER) == operations(end_date=BEFORE) == operations(member_id=w.other.id) == []
    assert operations(modality=CommercialModality.PRIVATE_MEMBER) == []
    schedules = w.s.logistics_service.list_schedules
    both = {w.schedule.id, w.off_schedule.id}
    assert _ids(schedules(start_date=DAY, end_date=DAY, collection_point_id=w.point.id)) == both
    assert _ids(schedules(status="CANCELLED")) == {w.off_schedule.id}
    assert schedules(start_date=AFTER) == schedules(end_date=BEFORE) == schedules(collection_point_id=NONE) == []
    assert _ids(w.s.logistics_service.list_collection_points(active_only=False)) == {w.point.id}


def test_custody_reservation_and_fixation_filters(w):
    authorizations = w.s.custody_authorization_service.list_authorizations
    assert _ids(authorizations(status=CustodyAuthorizationStatus.REVOKED)) == {w.revoked.id}
    assert len(authorizations(product_id=w.cocoa.id, member_id=w.member.id)) == 2
    assert authorizations(product_id=w.acai.id) == authorizations(member_id=w.other.id) == []
    reservations = w.s.stock_reservation_service.list_reservations
    assert _ids(reservations(product_id=w.cocoa.id, status=StockReservationStatus.ACTIVE)) == {w.reservation.id}
    assert reservations(product_id=w.acai.id) == reservations(status=StockReservationStatus.CONSUMED) == []
    released = w.s.stock_reservation_service.release_reservation(w.reservation.id, reason="  ")
    assert released.status == StockReservationStatus.RELEASED and not (released.notes or "").strip()
    fixations = w.s.price_fixation_service.list_fixations
    assert _ids(fixations(member_id=w.member.id, product_id=w.cocoa.id, status="CONFIRMED")) == {w.fixation.id}
    assert fixations(member_id=w.other.id) == fixations(status="CANCELLED") == []


def test_contract_and_commitment_filters(w):
    service = w.s.contract_supply_service
    assert _ids(service.list_contracts(buyer_id=w.buyer.id, status="ACTIVE")) == {w.contract.id}
    assert service.list_contracts(buyer_id=NONE) == service.list_contracts(status="CANCELLED") == []
    loose = service.create_member_commitment(d.MemberSupplyCommitmentCreateDTO(w.member.id, w.acai.id, DAY, Decimal(5)))
    linked = service.create_member_commitment(
        d.MemberSupplyCommitmentCreateDTO(w.member.id, w.cocoa.id, DAY, Decimal(50), contract_id=w.contract.id)
    )
    assert _ids(service.list_member_commitments()) == {loose.id, linked.id}
    assert _ids(service.list_member_commitments(contract_id=w.contract.id)) == {linked.id}
    assert _ids(service.list_member_commitments(product_id=w.acai.id)) == {loose.id}
    assert service.list_member_commitments(contract_id=w.contract.id, product_id=w.acai.id) == []
    done = service.record_item_delivery(w.contract.items[0].id, Decimal(500), notes="Entrega única")
    assert done.status == "FULFILLED"


def test_title_and_contribution_filters(w):
    titles = w.s.title_service.list_titles
    assert w.dead_title.id in _ids(titles(status=TitleStatus.CANCELLED))
    assert {w.title.id, w.dead_title.id} <= _ids(titles(title_type=TitleType.PAYABLE, origin_type=TitleOriginType.MANUAL))
    assert titles(buyer_id=NONE) == titles(member_id=NONE) == titles(origin_id=NONE) == []
    assert w.title.id in _ids(titles(overdue_as_of=AFTER)) and titles(overdue_as_of=BEFORE) == []
    policies = w.s.contribution_service.list_policies
    assert _ids(policies(active_only=True, modality="COOP_LED")) == {w.policy.id}
    assert policies(modality="PRIVATE_MEMBER") == []
    closed = w.s.contribution_service.close_policy(w.policy.id, effective_to=DAY)
    assert closed.effective_to == DAY
    assessments = w.s.contribution_service.list_assessments
    assert _ids(assessments(member_id=w.member.id, status=ContributionAssessmentStatus.CALCULATED)) == {w.assessment.id}
    assert assessments(status=ContributionAssessmentStatus.PAID) == assessments(member_id=w.other.id) == []


def test_document_filters_and_expiry(w):
    service = w.s.document_service
    valid = service.create_document(w.document_dto)
    late = service.create_document(scenario._change(w.document_dto, title="Licença", expires_on=DAY))
    marked = service.create_document(scenario._change(w.document_dto, title="Antiga", status=DocumentStatus.EXPIRED.value))
    of_sale = service.create_document(
        scenario._change(w.document_dto, entity_type=DocumentEntityType.SALE, entity_id=w.sale.id, title="Nota")
    )
    of_operation = service.create_document(scenario._change(
        w.document_dto, entity_type=DocumentEntityType.COMMERCIAL_OPERATION, entity_id=w.operation.id, title="Recibo"
    ))
    assert of_sale.entity_label.startswith("Venda ") and of_operation.entity_label == "Op. Feirante"
    assert _ids(service.list_documents(entity_type="SALE", entity_id=w.sale.id)) == {of_sale.id}
    alerts = {row.id for row in service.list_documents(only_alerts=True, reference_date=AFTER)}
    assert {late.id, marked.id} <= alerts and valid.id in _ids(service.list_documents(status="PENDING"))
    changed = service.update_status(
        valid.id, DocumentStatus.VALIDATED, reference_code="123", file_reference="pasta 1", notes="Conferido"
    )
    assert (changed.status, changed.reference_code, changed.file_reference, changed.notes) == (
        DocumentStatus.VALIDATED.value, "123", "pasta 1", "Conferido",
    )


def test_quality_filters_and_partial_data(w):
    service = w.s.quality_inspection_service
    plain = service.record_inspection(w.inspection_dto)
    full = service.record_inspection(scenario._change(
        w.inspection_dto, product_id=w.acai.id, sample_quantity=Decimal(2), impurity_pct=Decimal("1.5"),
        moisture_pct=Decimal(8), receiving_id=None,
    ))
    assert _ids(service.list_inspections(product_id=w.acai.id)) == {full.id}
    assert _ids(service.list_inspections(verdict="PENDING")) == {plain.id, full.id}
    assert service.list_inspections(receiving_id=NONE) == service.list_inspections(verdict="REJECTED") == []


def test_statement_filters_and_the_whole_reconciliation_path(w):
    service = w.s.bank_reconciliation_service
    content = "Data;Valor;Descrição\n10/12/2026;-30,00;Frete\n05/01/2026;15,00;Depósito"
    service.import_statement(content, source_format="CSV")
    entries = service.list_entries()
    assert len(entries) == 2
    [freight] = service.list_entries(start_date=DAY, end_date=DAY)
    assert service.list_entries(start_date=AFTER) == service.list_entries(end_date=date(2025, 1, 1)) == []
    transaction = w.settlement.financial_transaction_id
    assert transaction in {m.target_id for m in service.suggest_matches(freight.id)}
    matched = service.reconcile_entry(freight.id, transaction_id=transaction)
    assert _ids(service.list_entries(status=BankReconciliationStatus.MATCHED.value)) == {matched.id}
    again = w.s.bank_reconciliation_service
    other = next(e for e in entries if e.id != freight.id)
    for command, message in (
        (lambda: again.reconcile_entry(freight.id, transaction_id=transaction), "já"),
        (lambda: again.reconcile_entry(other.id, transaction_id=transaction), "."),
        (lambda: again.reconcile_entry(other.id, transaction_id=NONE), "não encontrad"),
    ):
        with scenario.pytest.raises(scenario.CooperaDomainError, match=message):
            command()
    assert transaction not in {m.target_id for m in service.suggest_matches(other.id)}
    assert service.unmatch_entry(freight.id, "Lançado errado").reconciliation_status != "MATCHED"
