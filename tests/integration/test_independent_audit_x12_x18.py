# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Auditoria independente de 27/12/2026, achados médios e leves.

X-12: a perda em outra estação conta também quando a unidade tem espaço.
X-13: a devolução não tem data anterior à entrega do que volta.
X-14: o extrato de um período passado mostra a contribuição como ela estava no fim dele.
X-15: o ponto de coleta com nome comprido gera o recebimento.
X-16: contrato e oferta pedem cadastros ativos, e "KG" e "kg" são a mesma unidade.
X-17: o código repetido diz de quem é, e a unidade em branco vira kg.
X-18: a venda por R$ 0,00 não deixa contribuição presa, e a venda nova só nasce pendente ou paga.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox
from sqlalchemy import update

from coopera.application import dtos as d
from coopera.application.automatic_contribution_service import NO_PRICE
from coopera.application.deliveries_elsewhere import moved_by_other_stations
from coopera.application.report_service import ReportService
from coopera.domain.entities import utc_now
from coopera.domain.exceptions import DuplicateEntityError, ValidationError
from coopera.domain.stock_notes import DELIVERY_NOTE, lost_note
from coopera.domain.value_objects import (
    ContributionAssessmentStatus,
    MovementType,
    PaymentMethod,
    PaymentStatus,
    SaleDeliveryType,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    CommercialContractItemModel,
    ContributionAssessmentModel,
    FinancialTitleModel,
    InventoryMovementModel,
    MemberSupplyCommitmentModel,
    ProductModel,
    SaleItemModel,
)
from coopera.presentation.dialogs.sale_deliveries_dialog import SaleItemOriginsDialog
from coopera.presentation.views.contracts_supply_panel import LinkSaleItemDialog
from tests.integration.test_independent_audit_x06_x10 import TODAY, Coop, ago

RETURN, DELIVERY = SaleDeliveryType.RETURN, SaleDeliveryType.DELIVERY
STATUS = ContributionAssessmentStatus


@pytest.fixture
def coop(test_engine, monkeypatch):
    def unexpected(_parent, title, text, *_args, **_kwargs):  # um aviso aberto pararia o teste em vez de reprová-lo
        raise AssertionError(f"{title}: {text}")

    for kind in ("critical", "warning", "question"):
        monkeypatch.setattr(QMessageBox, kind, unexpected)
    QApplication.instance() or QApplication([])
    return Coop()


def _event(coop, sale, quantity, day, kind=DELIVERY, accepted=None):
    return coop.svcs.sale_delivery_service.record_event(d.SaleDeliveryCreateDTO(
        command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id, delivery_type=kind,
        quantity=Decimal(quantity), delivery_date=day,
        accepted_quantity=Decimal(accepted or quantity) if kind == DELIVERY else None))


# --- X-12 -----------------------------------------------------------------------------------------


def test_the_loss_written_by_another_station_counts_in_a_unit_with_spaces(coop):
    unit = "saca 50 kg"
    product = coop.svcs.product_service.create_product(d.ProductCreateDTO(name="Café", default_unit=unit))
    sale = coop.svcs.sale_service.create_sale(d.SaleCreateDTO(
        coop.buyer.id, TODAY, [d.SaleItemCreateDTO(product.id, Decimal(10), unit, Decimal(20))]), defer_stock_exit=True)
    with get_session_factory()() as s:
        s.add(InventoryMovementModel(
            id=str(uuid4()), product_id=product.id, movement_type=MovementType.EXIT_SALE.value, quantity=Decimal(10),
            unit=unit, movement_date=TODAY, reference_type="SALE_DELIVERY", reference_id=str(uuid4()),
            notes=f"{DELIVERY_NOTE} {sale.id[:8]} (NF 1){lost_note(Decimal(2), Decimal(0), unit)}",
            custody_regime="OWN", device_id="outra-estacao"))
        s.commit()
        moved = moved_by_other_stations(s, sale.id)[product.id]
    assert (moved.moved, moved.lost, moved.with_buyer) == (10, 2, 8)
    summary = coop.svcs.sale_delivery_service.get_delivery_summary(sale.id)[0]
    assert (summary.elsewhere_quantity, summary.pending_quantity) == (8, 2)


# --- X-13 -----------------------------------------------------------------------------------------


@pytest.fixture
def two_deliveries(coop):
    """100 kg vendidos há 20 dias: 10 entregues há 15 dias e 90 há 5."""
    coop.move("200", ago(30))
    sale = coop.sell("100", ago(20), in_parts=True)
    _event(coop, sale, "10", ago(15))
    _event(coop, sale, "90", ago(5))
    return sale


def test_nothing_comes_back_before_it_was_delivered(coop, two_deliveries):
    own = coop.own()
    with pytest.raises(ValidationError, match=f"a partir de {ago(15):%d/%m/%Y}"):
        _event(coop, two_deliveries, "5", ago(16), RETURN)
    with pytest.raises(ValidationError, match=f"não tinha 50,0 kg.*a partir de {ago(5):%d/%m/%Y}"):
        _event(coop, two_deliveries, "50", ago(10), RETURN)
    assert coop.own() == own
    _event(coop, two_deliveries, "10", ago(15), RETURN)
    _event(coop, two_deliveries, "90", ago(5), RETURN)
    assert coop.own() == own + 100


def test_a_return_does_not_take_what_a_later_one_already_took(coop, two_deliveries):
    _event(coop, two_deliveries, "95", ago(3), RETURN)
    with pytest.raises(ValidationError, match="excede o total líquido"):
        _event(coop, two_deliveries, "6", TODAY, RETURN)
    _event(coop, two_deliveries, "5", ago(15), RETURN)
    assert coop.with_buyer(two_deliveries) == 0


def test_the_goods_of_a_later_delivery_do_not_cover_a_day_without_them(coop):
    coop.move("200", ago(30))
    sale = coop.sell("100", ago(20), in_parts=True)
    _event(coop, sale, "10", ago(15))
    _event(coop, sale, "10", ago(8), RETURN)
    _event(coop, sale, "90", ago(5))
    # Em 12 dias atrás ele ainda tinha os 10, mas são os mesmos que já voltaram no oitavo.
    with pytest.raises(ValidationError, match=f"a partir de {ago(5):%d/%m/%Y}"):
        _event(coop, sale, "10", ago(12), RETURN)
    _event(coop, sale, "10", ago(5), RETURN)


def test_a_later_refusal_does_not_reduce_what_he_had_before(coop):
    coop.move("200", ago(30))
    sale = coop.sell("100", ago(20), in_parts=True)
    _event(coop, sale, "50", ago(10))
    _event(coop, sale, "50", ago(2), accepted="20")
    _event(coop, sale, "50", ago(9), RETURN)
    assert coop.with_buyer(sale) == 20


def test_only_what_the_buyer_accepted_can_come_back(coop):
    coop.move("200", ago(30))
    sale = coop.sell("100", ago(20), in_parts=True)
    _event(coop, sale, "50", ago(10), accepted="20")
    _event(coop, sale, "50", ago(2))
    with pytest.raises(ValidationError, match=f"a partir de {ago(2):%d/%m/%Y}"):
        _event(coop, sale, "30", ago(9), RETURN)
    _event(coop, sale, "20", ago(9), RETURN)


def test_a_sale_that_left_at_once_can_be_returned_from_its_own_date(coop):
    coop.move("100", ago(30))
    sale = coop.sell("100", ago(20))
    _event(coop, sale, "30", ago(20), RETURN)
    _event(coop, sale, "70", TODAY, RETURN)
    assert coop.own() == 100


# --- X-14 -----------------------------------------------------------------------------------------

DAY, CUT, AFTER = ago(40), ago(30), ago(10)


@pytest.fixture
def owed(coop):
    """Contribuição de R$ 20,00 do dia ``DAY`` e um acerto a pagar de R$ 100,00 do mesmo dia."""
    coop.svcs.contribution_service.create_policy(d.ContributionPolicyCreateDTO("Taxa", "ALL", Decimal(10), ago(60)))
    receipt = coop.deliver(coop.ana, "10", DAY)
    fixed = coop.svcs.price_fixation_service.create_fixation(d.PriceFixationCreateDTO(
        command_id=str(uuid4()), member_id=coop.ana.id, product_id=coop.product.id, fixation_date=DAY,
        fixed_quantity=Decimal(10), unit_price=Decimal(10), unit="kg", receiving_id=receipt.id))
    release = coop.release(coop.ana, "10", DAY, receipt)
    sale = coop.sell("10", DAY, in_parts=True)
    coop.svcs.automatic_contribution_service.register_sale_item_origin(
        command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=coop.ana.id, quantity=Decimal(10),
        custody_authorization_id=release.id)
    _event(coop, sale, "10", DAY)
    assessment, = coop.svcs.contribution_service.list_assessments(member_id=coop.ana.id)
    assert assessment.computed_amount == 20
    return assessment, fixed.payable_title_id


def _statement(coop, end=CUT):
    return coop.svcs.member_account_service.get_member_account_statement(coop.ana.id, ago(50), end)


def _status(coop, end=CUT):
    row, = _statement(coop, end).contributions
    return row.status


def _settle(coop, title_id, day, amount="20"):
    return coop.svcs.title_service.settle_title(d.FinancialTitleSettlementCreateDTO(
        title_id=title_id, command_id=str(uuid4()), settlement_date=day, amount=Decimal(amount),
        payment_method=PaymentMethod.DINHEIRO))


def _charge(coop, assessment):
    return coop.svcs.contribution_service.recognize_assessment(
        assessment.id, create_receivable_title=True, due_date=DAY).title_id


def test_a_later_payment_does_not_show_in_the_old_statement(coop, owed):
    title = _charge(coop, owed[0])
    assert _status(coop) == STATUS.RECOGNIZED
    _settle(coop, title, AFTER)
    old = _statement(coop)
    assert old.total_receivable_open == 20 and old.contributions[0].status == STATUS.RECOGNIZED
    assert _status(coop, AFTER) == STATUS.PAID and _status(coop, None) == STATUS.PAID


def test_a_later_reversal_does_not_reopen_the_old_statement(coop, owed):
    paid = _settle(coop, _charge(coop, owed[0]), CUT)
    coop.svcs.title_service.reverse_settlement(
        paid.id, command_id=str(uuid4()), reason="Engano", reversal_date=AFTER)
    old = _statement(coop)
    assert old.total_receivable_open == 0 and old.contributions[0].status == STATUS.PAID
    assert _status(coop, AFTER) == STATUS.RECOGNIZED


def test_part_of_the_payment_is_not_paid(coop, owed):
    title = _charge(coop, owed[0])
    _settle(coop, title, CUT, "5")
    _settle(coop, title, AFTER, "15")
    assert (_status(coop), _status(coop, AFTER)) == (STATUS.RECOGNIZED, STATUS.PAID)


@pytest.mark.parametrize("charged", [False, True])
def test_a_later_retention_and_its_reversal_follow_their_own_dates(coop, owed, charged):
    assessment, payable = owed
    before = STATUS.CALCULATED
    if charged:
        _charge(coop, assessment)
        before = STATUS.RECOGNIZED
    service = coop.svcs.contribution_service
    service.retain_in_settlement(
        command_id=str(uuid4()), assessment_id=assessment.id, payable_title_id=payable, retention_date=ago(20))
    assert _statement(coop).total_payable_open == 100 and _status(coop) == before
    assert _statement(coop, ago(20)).total_payable_open == 80 and _status(coop, ago(20)) == STATUS.RETAINED
    service.reverse_retention(
        command_id=str(uuid4()), assessment_id=assessment.id, reason="Engano", reversal_date=AFTER)
    assert _status(coop, ago(20)) == STATUS.RETAINED
    assert _status(coop) == _status(coop, AFTER) == before


def test_a_retention_after_a_reversed_payment_does_not_change_the_old_statement(coop, owed):
    assessment, payable = owed
    paid = _settle(coop, _charge(coop, assessment), ago(35))
    coop.svcs.title_service.reverse_settlement(
        paid.id, command_id=str(uuid4()), reason="Engano", reversal_date=ago(20))
    coop.svcs.contribution_service.retain_in_settlement(
        command_id=str(uuid4()), assessment_id=assessment.id, payable_title_id=payable, retention_date=ago(15))
    old = _statement(coop)
    assert old.total_receivable_open == 0 and old.contributions[0].status == STATUS.PAID
    assert (_status(coop, ago(18)), _status(coop, ago(15))) == (STATUS.RECOGNIZED, STATUS.RETAINED)


def test_a_recognized_one_without_a_charge_stays_recognized_before_the_retention(coop, owed):
    assessment, payable = owed
    service = coop.svcs.contribution_service
    service.recognize_assessment(assessment.id)
    service.retain_in_settlement(
        command_id=str(uuid4()), assessment_id=assessment.id, payable_title_id=payable, retention_date=AFTER)
    assert (_status(coop), _status(coop, AFTER)) == (STATUS.RECOGNIZED, STATUS.RETAINED)


def test_a_charge_made_after_the_period_is_not_in_it(coop, owed):
    title = _charge(coop, owed[0])
    with get_session_factory()() as s:
        s.execute(update(FinancialTitleModel).where(FinancialTitleModel.id == title).values(issue_date=AFTER))
        s.commit()
    row, = _statement(coop).contributions
    assert (row.status, row.title_id) == (STATUS.CALCULATED, None)
    assert _status(coop, AFTER) == STATUS.RECOGNIZED


def test_the_printed_statement_says_the_same(coop, owed, monkeypatch, tmp_path):
    _settle(coop, _charge(coop, owed[0]), AFTER)
    printed = []
    monkeypatch.setattr(ReportService, "render_html_to_pdf", lambda self, html, *a, **k: printed.append(html))
    coop.svcs.report_service.generate_member_statement_pdf(coop.ana.id, ago(50), CUT, tmp_path / "extrato.pdf")
    table = printed[0].split("Total das contribuições")[0].rsplit("<tbody>", 1)[1]
    assert "Reconhecida" in table and "Paga" not in table


# --- X-15 -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("length", [133, 134, 140])
def test_a_collection_point_with_a_long_name_gives_a_receipt(coop, length):
    logistics = coop.svcs.logistics_service
    receipts = []
    for last in "AB":  # nomes que só mudam na última letra não viram a mesma origem
        name = "Porto da Comunidade ".ljust(length - 1, "x") + last
        point = logistics.create_collection_point(d.CollectionPointCreateDTO(name, "Moju"))
        plan = logistics.create_schedule(d.CollectionScheduleCreateDTO(
            point.id, TODAY, Decimal(5), "kg", product_id=coop.product.id))
        logistics.complete_schedule(plan.id, "5")
        done = logistics.create_receiving_from_collection(plan.id, member_id=coop.ana.id)
        receipts += [r for r in coop.svcs.receiving_service.list_receipts() if r.id == done.receiving_id]
        assert receipts[-1].origin_description.endswith(name)
    assert receipts[0].origin_description != receipts[1].origin_description
    assert receipts[0].origin_description.startswith("Ponto de coleta: ") == (length == 133)


# --- X-16 -----------------------------------------------------------------------------------------


def _contract(coop, unit="kg", quantity="100"):
    return coop.svcs.contract_supply_service.create_contract(d.CommercialContractCreateDTO(
        coop.buyer.id, "Merenda", TODAY, [d.ContractItemCreateDTO(coop.product.id, Decimal(quantity), unit)]))


def _offer(coop, unit="kg", quantity="30"):
    return coop.svcs.contract_supply_service.create_member_commitment(d.MemberSupplyCommitmentCreateDTO(
        coop.ana.id, coop.product.id, TODAY, Decimal(quantity), unit))


def _inactivate_product(coop):
    p = coop.svcs.product_service.get_product(coop.product.id)
    coop.svcs.product_service.update_product(d.ProductUpdateDTO(
        id=p.id, name=p.name, code=p.code, category=p.category, default_unit=p.default_unit, is_active=False))


def test_contract_and_offer_ask_for_active_records(coop):
    coop.svcs.buyer_service.deactivate_buyer(coop.buyer.id)
    with pytest.raises(ValidationError, match="comprador 'Feira' está inativo"):
        _contract(coop)
    coop.svcs.member_service.deactivate_member(coop.ana.id)
    with pytest.raises(ValidationError, match="cooperado 'Ana' está inativo"):
        _offer(coop)
    assert coop.svcs.contract_supply_service.list_contracts() == []


def test_contract_and_offer_refuse_an_inactive_product(coop):
    _inactivate_product(coop)
    for create in (_contract, _offer):
        with pytest.raises(ValidationError, match="produto 'Mel' está inativo"):
            create(coop)


def test_new_records_take_the_spelling_of_the_product(coop):
    assert _contract(coop, "KG").items[0].unit == "kg"
    assert _offer(coop, " Kg ").unit == "kg"
    assert _offer(coop, "  ").unit == "kg"
    assert _offer(coop, "saca").unit == "saca"


def test_the_balance_joins_the_same_unit_written_in_two_ways(coop):
    """Registros da versão anterior: o estoque aparecia inteiro nas duas linhas."""
    coop.move("40")
    first, second, offer = _contract(coop), _contract(coop, quantity="20"), _offer(coop)
    with get_session_factory()() as s:
        s.execute(update(CommercialContractItemModel).where(
            CommercialContractItemModel.contract_id == second.id).values(unit="KG"))
        s.execute(update(CommercialContractItemModel).where(
            CommercialContractItemModel.contract_id == first.id).values(unit=" Kg"))
        s.execute(update(MemberSupplyCommitmentModel).where(
            MemberSupplyCommitmentModel.id == offer.id).values(unit="Kg "))
        s.commit()
    coop.deliver(coop.ana, "10")
    line, = coop.svcs.contract_supply_service.get_supply_overview(TODAY - timedelta(1), TODAY + timedelta(1))
    assert (line.unit, line.contracted_remaining, line.member_planned_supply, line.in_stock, line.supply_gap) == (
        "kg", 120, 20, 50, -50)


def test_an_old_contract_in_capitals_takes_the_sale(coop):
    contract = _contract(coop)
    with get_session_factory()() as s:
        s.execute(update(CommercialContractItemModel).values(unit="KG"))
        s.commit()
    coop.move("100")
    sale = coop.sell("10", in_parts=True)
    item = coop.svcs.contract_supply_service.list_contracts()[0].items[0]
    assert (item.id, item.unit) == (contract.items[0].id, "KG")
    window = LinkSaleItemDialog(
        coop.svcs.contract_fulfillment_service, coop.svcs.sale_service, item, coop.buyer.id)
    assert window.sale_combo.currentData() == sale.items[0].id and window.btn_save.isEnabled()
    window._on_save()
    assert window.created_link is not None
    window.close()
    _event(coop, sale, "10", TODAY)
    row, = coop.svcs.contract_supply_service.list_contracts()
    assert row.items[0].delivered_quantity == 10


# --- X-17 -----------------------------------------------------------------------------------------


def test_a_repeated_code_says_whose_it_is(coop):
    products = coop.svcs.product_service
    owner = products.create_product(d.ProductCreateDTO(name="Açaí", code=" AC-1 "))
    with pytest.raises(DuplicateEntityError, match="código 'AC-1' já é do produto 'Açaí'"):
        products.create_product(d.ProductCreateDTO(name="Cupuaçu", code="AC-1"))
    other = products.create_product(d.ProductCreateDTO(name="Cupuaçu", code="CP-1"))
    change = d.ProductUpdateDTO(id=other.id, name="Cupuaçu", code="AC-1", default_unit="kg", is_active=True)
    with pytest.raises(DuplicateEntityError, match="já é do produto 'Açaí'"):
        products.update_product(change)
    products.update_product(replace(change, code="CP-1", name="Cupuaçu fino"))  # o próprio código não é repetido
    products.update_product(d.ProductUpdateDTO(id=owner.id, name="Açaí", code="AC-1", default_unit="kg", is_active=False))
    with pytest.raises(DuplicateEntityError, match="'Açaí', que está inativo"):
        products.update_product(change)


def test_a_deleted_product_still_holds_its_code(coop):
    products = coop.svcs.product_service
    gone = products.create_product(d.ProductCreateDTO(name="Bacuri", code="BC"))
    with get_session_factory()() as s:
        s.execute(update(ProductModel).where(ProductModel.id == gone.id).values(deleted_at=utc_now()))
        s.commit()
    with pytest.raises(DuplicateEntityError, match="já é do produto 'Bacuri'"):
        products.create_product(d.ProductCreateDTO(name="Outro", code="BC"))


def test_blank_unit_and_code_are_not_stored_empty(coop):
    products = coop.svcs.product_service
    made = [products.create_product(d.ProductCreateDTO(name=n, code="  ", default_unit="  ")) for n in ("Um", "Dois")]
    assert {(p.code, p.default_unit) for p in made} == {(None, "kg")}
    changed = products.update_product(
        d.ProductUpdateDTO(id=made[0].id, name="Um", code=" ", default_unit=" ", is_active=True))
    assert (changed.code, changed.default_unit) == (None, "kg")


# --- X-18 -----------------------------------------------------------------------------------------


def _free_sale(coop):
    """Produto liberado da Ana vendido por R$ 0,00, para entregar depois."""
    coop.policy()
    coop.deliver(coop.ana, "10", ago(5))
    release = coop.release(coop.ana, "10", ago(4))
    sale = coop.svcs.sale_service.create_sale(d.SaleCreateDTO(
        coop.buyer.id, ago(3), [d.SaleItemCreateDTO(coop.product.id, Decimal(10), "kg", Decimal(0))]),
        defer_stock_exit=True)
    return sale, release


def _origin(coop, sale, release):
    return coop.svcs.automatic_contribution_service.register_sale_item_origin(
        command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=coop.ana.id, quantity=Decimal(10),
        custody_authorization_id=release.id)


def test_a_free_sale_refuses_the_origin_and_is_delivered_without_warning(coop):
    sale, release = _free_sale(coop)
    with pytest.raises(ValidationError, match="vendido por R\\$ 0,00"):
        _origin(coop, sale, release)
    service = coop.svcs.automatic_contribution_service
    assert service.missing_origin_on_first_delivery(sale.items[0].id, TODAY) is None
    window = SaleItemOriginsDialog(service, coop.svcs.sale_delivery_service, sale, member_service=coop.svcs.member_service)
    assert window.hint_label.text() == NO_PRICE and not window.btn_register.isEnabled()
    window.close()
    _event(coop, sale, "10", TODAY)
    assert coop.svcs.contribution_service.list_assessments() == []


def test_a_free_sale_at_once_does_not_ask_for_the_origin_it_would_refuse(coop):
    coop.policy()
    coop.deliver(coop.ana, "10", ago(5))
    coop.release(coop.ana, "10", ago(4))
    service, paid = coop.svcs.automatic_contribution_service, coop.sale_dto("5")
    assert service.contribution_skipped_at_once(paid) is not None
    free = replace(paid, items=[replace(paid.items[0], unit_price=Decimal(0))])
    assert service.contribution_skipped_at_once(free) is None


def _with_an_old_origin(coop):
    """A origem gravada pela versão anterior, que aceitava a venda por R$ 0,00."""
    sale, release = _free_sale(coop)
    with get_session_factory()() as s:
        s.execute(update(SaleItemModel).where(SaleItemModel.sale_id == sale.id).values(unit_price=Decimal(1)))
        s.commit()
    origin = _origin(coop, sale, release)
    with get_session_factory()() as s:
        s.execute(update(SaleItemModel).where(SaleItemModel.sale_id == sale.id).values(unit_price=Decimal(0)))
        s.commit()
    return sale, origin


def test_an_old_origin_gives_a_zero_contribution_and_not_a_stuck_one(coop):
    sale, _origin_row = _with_an_old_origin(coop)
    _event(coop, sale, "10", TODAY)
    row, = coop.svcs.contribution_service.list_assessments()
    assert (row.status, row.base_amount, row.computed_amount) == (STATUS.CALCULATED, 0, 0)
    assert coop.problems() == []


def test_the_stuck_contribution_of_the_previous_version_has_a_way_out(coop):
    sale, _origin_row = _with_an_old_origin(coop)
    delivery = _event(coop, sale, "10", TODAY)
    with get_session_factory()() as s:
        s.execute(update(ContributionAssessmentModel).values(status=STATUS.PENDING_PRICE.value))
        s.commit()
    problem, = coop.problems()
    assert "pendente de preço" in problem and "Desfazer Aceite" in problem
    assert _status_now(coop) == [STATUS.PENDING_PRICE]
    coop.undo(delivery)
    coop.accept(delivery, "10")
    assert sorted(_status_now(coop)) == [STATUS.CALCULATED, STATUS.CANCELLED]
    assert coop.problems() == []
    coop.undo(delivery)
    coop.svcs.sale_service.cancel_sale(sale.id)
    assert coop.problems() == []


def _status_now(coop):
    return [row.status for row in coop.svcs.contribution_service.list_assessments()]


@pytest.mark.parametrize("status", [PaymentStatus.CANCELLED, PaymentStatus.OVERDUE])
def test_a_new_sale_is_only_waiting_or_paid(coop, status):
    coop.move("10")
    with pytest.raises(ValidationError, match="aguardando pagamento ou paga"):
        coop.svcs.sale_service.create_sale(replace(coop.sale_dto("1"), payment_status=status))
    for good in (PaymentStatus.PENDING, PaymentStatus.PAID):
        made = coop.svcs.sale_service.create_sale(replace(coop.sale_dto("1"), payment_status=good))
        assert made.payment_status == good
