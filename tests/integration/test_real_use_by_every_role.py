# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O que o teste de uso real, com os cinco perfis no executável, encontrou em 23/12/2026."""

import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QFocusEvent
from PySide6.QtWidgets import QApplication, QMessageBox
from sqlalchemy import text

from coopera.application.books_check_service import BooksCheckService
from coopera.application.dtos import (
    CategoryDTO,
    CommercialContractCreateDTO,
    ContractItemCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    ProductionCostCreateDTO,
    ProductionCostUpdateDTO,
    ProductionRecordCreateDTO,
    SaleCreateDTO,
    SaleDeliveryCreateDTO,
    SaleItemCreateDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.calculations import MonthlyCostFlow, charge_cost_of_sold
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    AllocationMethod,
    CostCategory,
    MovementType,
    RejectionDestination,
    SaleDeliveryType,
    TransactionType,
    UserRole,
)
from coopera.infrastructure.database.connection import get_db_session
from coopera.presentation.dialogs.audit_details_dialog import format_audit_details_summary
from coopera.presentation.dialogs.physical_count_dialog import PhysicalCountDialog
from coopera.presentation.dialogs.sale_dialog import SaleDialog
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
from coopera.presentation.views import receiving_view
from tests.integration.test_contribution_on_accepted_delivery import (
    _assessments,
    _coop_setup,
    _policy,
    _sale_delivery,
)
from tests.integration.test_corrections_r6 import _last_audit
from tests.integration.test_numbers_on_paper_r6 import _Coop

D = Decimal
TODAY = date.today()


class _Shop(_Coop):
    def sale(self, product, quantity, *, in_parts=False, day=TODAY):
        return self.svcs.sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=self.buyer, sale_date=day,
                items=[SaleItemCreateDTO(product_id=product, quantity=D(quantity), unit_price=D(8), unit="kg")],
            ),
            defer_stock_exit=in_parts,
        )

    def event(self, sale, kind, quantity, accepted=None, day=TODAY):
        return self.svcs.sale_delivery_service.record_event(
            SaleDeliveryCreateDTO(
                command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id, delivery_type=kind,
                quantity=D(quantity), delivery_date=day, accepted_quantity=None if accepted is None else D(accepted),
            )
        )

    def stocked(self, quantity="100", cost="500", name="Cacau"):
        product = self.product(name)
        self.deliver(product, quantity)
        self.release(product, quantity)
        self.cost(product, cost)
        return product

    def own(self, product):
        return self.svcs.inventory_service.get_product_balance(product).own_balance


@pytest.fixture
def coop(db_session):
    app = QApplication.instance() or QApplication([])
    yield _Shop()
    app.processEvents()


# ------------------------------------------------------------------ devolução e reentrega
@pytest.mark.parametrize("in_parts", [False, True])
def test_goods_returned_and_sent_again_do_not_become_extra_goods(coop, in_parts):
    """Colheu 100 kg por R$ 500 e vendeu 40: custo do vendido R$ 200, com ou sem ida e volta no meio."""
    product = coop.stocked()
    sale = coop.sale(product, "40", in_parts=in_parts)
    if in_parts:
        coop.event(sale, SaleDeliveryType.DELIVERY, "40", accepted="40")
    assert coop.indicator(product).cost_of_sold == D("200.00")
    coop.event(sale, SaleDeliveryType.RETURN, "40")
    coop.event(sale, SaleDeliveryType.DELIVERY, "40", accepted="40")
    row = coop.indicator(product)
    assert (row.cost_of_sold, row.unsold_cost) == (D("200.00"), D("300.00"))
    assert coop.own(product) == D(60)


@pytest.mark.parametrize(
    ("destination", "sold_cost"),
    # Recusou 10 dos 40 e recebeu 10 depois. Voltou ao estoque e saiu de novo: nada muda.
    # Perdeu: a perda não é mercadoria nova nem a menos na conta, como as outras perdas.
    [(RejectionDestination.RETURNED_TO_STOCK, "200.00"), (RejectionDestination.LOSS_OR_DISCARD, "200.00")],
)
def test_replacing_what_was_refused_keeps_the_cost_of_the_sale(coop, destination, sold_cost):
    product = coop.stocked()
    sale = coop.sale(product, "40", in_parts=True)
    first = coop.event(sale, SaleDeliveryType.DELIVERY, "40", accepted="30")
    coop.svcs.sale_delivery_service.register_rejection_destination(
        command_id=str(uuid4()), delivery_id=first.id, destination=destination, quantity=D(10), destination_date=TODAY
    )
    coop.event(sale, SaleDeliveryType.DELIVERY, "10", accepted="10")
    assert coop.indicator(product).cost_of_sold == D(sold_cost)


def test_goods_never_come_back_before_they_left(coop):
    product = coop.stocked()
    sale = coop.sale(product, "40", day=TODAY)
    with pytest.raises(ValidationError, match="anterior à venda"):
        coop.event(sale, SaleDeliveryType.RETURN, "10", day=TODAY - timedelta(days=1))
    assert coop.own(product) == D(60)


# ------------------------------------------------------------------ venda entregue em partes
def test_the_screen_offers_a_sale_delivered_in_parts(coop, monkeypatch):
    """Sem esta opção na tela não havia como registrar o aceite, e a contribuição nunca nascia."""
    svcs = coop.svcs
    coop.stocked()
    dialog = SaleDialog(buyers=svcs.buyer_service.list_buyers(), products=svcs.product_service.list_products())
    assert not dialog.in_parts_check.isChecked()
    dialog.in_parts_check.setChecked(True)
    assert dialog.save_btn.text() == "Confirmar Venda"
    dialog.deleteLater()


@pytest.mark.parametrize(
    ("delivered", "returned", "refused"), [("0", "0", "0"), ("25", "0", "0"), ("40", "15", "0"), ("40", "0", "10")]
)
def test_cancelling_a_sale_in_parts_returns_only_what_left(coop, delivered, returned, refused):
    product = coop.stocked()
    sale = coop.sale(product, "40", in_parts=True)
    assert coop.own(product) == D(100)
    if D(delivered):
        row = coop.event(sale, SaleDeliveryType.DELIVERY, delivered, accepted=D(delivered) - D(refused))
        if D(refused):
            coop.svcs.sale_delivery_service.register_rejection_destination(
                command_id=str(uuid4()), delivery_id=row.id, destination=RejectionDestination.RETURNED_TO_STOCK,
                quantity=D(refused), destination_date=TODAY,
            )
    if D(returned):
        coop.event(sale, SaleDeliveryType.RETURN, returned)
    coop.svcs.sale_service.cancel_sale(sale.id)
    assert coop.own(product) == D(100)
    assert BooksCheckService().run().problems == 0


# ------------------------------------------------------------------ preço que o Técnico não vê
@pytest.mark.parametrize(("quantity", "total"), [("100", "600.00"), ("30", "180.00")])
def test_correction_by_who_cannot_see_prices_keeps_the_price(coop, quantity, total):
    product = coop.product("Castanha")
    dto = ProductionRecordCreateDTO(
        production_date=TODAY, member_id=coop.member, product_id=product, quantity=D(100), unit="kg", unit_price=D(6)
    )
    record = coop.svcs.production_service.record_production(dto)
    _become(UserRole.TECNICO)
    coop.svcs.production_service.correct_production(
        record.id, replace(dto, quantity=D(quantity), unit_price=None, notes="Pesada de novo"), reason="Balança"
    )
    _become(UserRole.ADMINISTRADOR)
    [saved] = coop.svcs.production_service.list_records()
    assert (saved.quantity, saved.unit_price, saved.total_value) == (D(quantity), D("6.00"), D(total))


def test_who_sees_prices_can_still_erase_one(coop):
    product = coop.product("Castanha")
    dto = ProductionRecordCreateDTO(
        production_date=TODAY, member_id=coop.member, product_id=product, quantity=D(100), unit="kg", unit_price=D(6)
    )
    record = coop.svcs.production_service.record_production(dto)
    saved = coop.svcs.production_service.correct_production(record.id, replace(dto, unit_price=None), reason="Sem preço")
    assert (saved.unit_price, saved.total_value) == (None, None)


def _become(role):
    user = SessionContext.get_current_user()
    SessionContext.set_current_user(replace(user, role=role))


# ------------------------------------------------------------------ a mesma entrega duas vezes
def test_asks_before_registering_the_same_delivery_again(coop, monkeypatch):
    product = coop.product("Cacau")
    service = coop.svcs.receiving_service
    assert service.same_day_deliveries(coop.member, product, TODAY) == []
    coop.deliver(product, "120")
    assert service.same_day_deliveries(coop.member, product, TODAY) == [D("120.000")]
    assert service.same_day_deliveries(coop.member, product, TODAY - timedelta(days=1)) == []

    view = receiving_view.ReceivingView(service, coop.svcs.member_service, coop.svcs.product_service)
    form = receiving_view._ProposalDialog(view)
    form.member.setCurrentIndex(form.member.findData(coop.member))
    form.origin.setCurrentIndex(form.origin.findData(coop.origin))
    form.product.setCurrentIndex(next(i for i in range(form.product.count()) if (form.product.itemData(i) or ("",))[0] == product))
    form.mode.setCurrentIndex(next(i for i in range(form.mode.count()) if form.mode.itemData(i) != "WEIGHED"))
    form.measured.setText("120")
    asked = []
    answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or next(answers))
    form._submit()
    assert "120" in asked[0] and len(service.list_receipts()) == 1
    form._submit()
    assert len(service.list_receipts()) == 2
    view.deleteLater()


def test_delivery_made_in_the_collection_tab_appears_in_deliveries(coop):
    view = receiving_view.ReceivingView(coop.svcs.receiving_service, coop.svcs.member_service, coop.svcs.product_service)
    view.filter.setCurrentIndex(next(i for i in range(view.filter.count()) if not view.filter.itemData(i)))
    view.tabs.setCurrentIndex(1)
    coop.deliver(coop.product("Cacau"), "10")
    view.tabs.setCurrentIndex(0)
    assert view.table.rowCount() == 1
    view.deleteLater()


# ------------------------------------------------------------------ contagem física
@pytest.mark.parametrize("confirm", [False, True])
def test_physical_count_shows_the_change_before_saving(coop, monkeypatch, confirm):
    product = coop.stocked(quantity="50")
    dialog = PhysicalCountDialog(coop.svcs.inventory_service, coop.svcs.inventory_service.get_stock_position())
    field = dialog._count_inputs[0]
    QApplication.sendEvent(field, QFocusEvent(QFocusEvent.Type.FocusIn, Qt.FocusReason.MouseFocusReason))
    QApplication.processEvents()
    assert field.selectedText() == field.text()  # o que for digitado substitui, e não vira 4950

    shown = []

    def answer(box):
        shown.append(box.text())
        monkeypatch.setattr(QMessageBox, "clickedButton", lambda b: b.buttons()[0] if confirm else b.escapeButton())

    monkeypatch.setattr(QMessageBox, "exec", answer)
    field.setText("4950")
    dialog.reason_input.setText("Contagem do dia")
    dialog._on_apply()
    assert "50,0 kg para 4.950,0 kg (+4.900,0 kg)" in shown[0]
    assert coop.own(product) == (D(4950) if confirm else D(50))


# ------------------------------------------------------------------ custos
def test_a_cost_is_corrected_or_annulled_only_with_a_reason(coop):
    service = coop.svcs.cost_service
    coop.cost(None, "1234.56")
    [cost] = service.list_costs()
    fixed = ProductionCostUpdateDTO(
        id=cost.id, category=CostCategory.INPUTS, allocation_method=AllocationMethod.PROPORTIONAL,
        description=cost.description, amount=D("88.50"), cost_date=cost.cost_date,
    )
    for call in (lambda: service.update_cost(fixed, reason=" "), lambda: service.delete_cost(cost.id, reason="")):
        with pytest.raises(ValidationError, match="Escreva o motivo"):
            call()
    service.update_cost(fixed, reason="Nota trocada")
    details = _last_audit(coop, "ProductionCost")[1]
    assert (details["reason"], details["changes"]) == ("Nota trocada", {"amount": {"before": "1234.56", "after": "88.50"}})
    with pytest.raises(ValidationError, match="Nada foi alterado"):
        service.update_cost(fixed, reason="De novo")
    service.delete_cost(cost.id, reason="Lançado duas vezes")
    details = _last_audit(coop, "ProductionCost")[1]
    assert (details["operation"], details["reason"], details["amount"]) == ("Anulação", "Lançado duas vezes", "88.50")
    assert service.list_costs() == [] and service.get_period_totals()["total"] == 0


# ------------------------------------------------------------------ o que a tela diz e aceita
def test_member_cannot_join_in_the_future(coop):
    service = coop.svcs.member_service
    with pytest.raises(ValidationError, match="futuro"):
        service.create_member(MemberCreateDTO(name="Bia Fictícia", admission_date=TODAY + timedelta(days=400)))
    assert service.create_member(MemberCreateDTO(name="Bia Fictícia", admission_date=date(1995, 3, 1))).name == "Bia Fictícia"


def test_cash_category_is_a_choice_and_not_the_first_of_the_list(coop, monkeypatch):
    dialog = TransactionDialog(
        members=coop.svcs.member_service.list_members(), categories=[CategoryDTO(id=str(uuid4()), name="Transporte", category_type=kind) for kind in TransactionType],
    )
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: said.append(a[2]))
    dialog.desc_input.setText("Combustível")
    dialog.amount_input.setText("150,00")
    dialog.date_input.setDate(QDate.currentDate())
    dialog._on_save()
    assert said == ["Escolha a categoria do lançamento."] and dialog.result() == 0
    dialog.category_combo.setCurrentIndex(0)
    dialog._on_save()
    assert dialog.result() == 1 and dialog.get_dto().category_id
    assert dialog.get_dto().transaction_type in (TransactionType.ENTRADA, TransactionType.SAIDA)


@pytest.mark.parametrize(
    ("details", "shown"),
    [
        ({"action": "CANCEL_SALE", "sale_id": "abc"}, "Ação: Cancelamento da venda"),
        ({"sale_item_id": "abc", "delivery_type": "RETURN", "quantity": "10.000"}, "Tipo: Devolução · Quantidade: 10,0"),
        ({"contract_id": "abc", "added_quantity": "100.000"}, "Quantidade acrescentada: 100,0"),
    ],
)
def test_audit_speaks_portuguese(details, shown):
    assert format_audit_details_summary(json.dumps(details)) == shown


# ------------------------------------------------------------------ avaliação do juiz (23/12/2026)
def test_a_return_alone_never_changes_the_cost_of_the_sale(coop):
    """100 kg por R$ 500, todos vendidos por R$ 800: custo 500 e margem 300, com qualquer devolução."""
    whole = coop.stocked()
    sale = coop.sale(whole, "100")
    coop.event(sale, SaleDeliveryType.RETURN, "30")
    _all_cost_sold(coop, whole)

    parts = coop.stocked(name="Açaí")
    sale = coop.sale(parts, "100", in_parts=True)
    coop.event(sale, SaleDeliveryType.DELIVERY, "60", accepted="60")
    coop.event(sale, SaleDeliveryType.RETURN, "20")
    _all_cost_sold(coop, parts)


def _all_cost_sold(coop, product):
    row = coop.indicator(product)
    assert (row.cost_of_sold, row.gross_margin, row.unsold_cost) == (D("500.00"), D("300.00"), D("0.00"))


def test_goods_returned_in_one_month_and_sent_again_in_the_next(coop):
    product, first, second = coop.product("Cacau"), date(2026, 10, 5), date(2026, 11, 5)
    coop.svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=first, member_id=coop.member, product_id=product, quantity=D(100), unit="kg"
        )
    )
    coop.svcs.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=product, movement_type=MovementType.ENTRY_PRODUCTION, quantity=D(100), unit="kg", movement_date=first
        )
    )
    coop.svcs.cost_service.create_cost(
        ProductionCostCreateDTO(
            cost_date=first, category=CostCategory.INPUTS, amount=D(500), description="Adubo", product_id=product,
            allocation_method=AllocationMethod.DIRECT,
        )
    )
    sale = coop.sale(product, "100", day=first)
    coop.event(sale, SaleDeliveryType.RETURN, "40", day=first + timedelta(days=5))
    coop.event(sale, SaleDeliveryType.DELIVERY, "40", day=second)
    _all_cost_sold(coop, product)
    assert not any("sem produto" in note for note in coop.svcs.economic_service.get_economic_report_summary().reconciliation_notes)


@pytest.mark.parametrize(("sold", "charged", "left"), [(50, "500.00", "500.00"), (100, "1000.00", "0.00")])
def test_goods_sent_again_do_not_share_the_cost_of_the_new_harvest(sold, charged, left):
    """Outubro: 100 por R$ 500, vendeu tudo, voltaram 40. Novembro: mais 100 por R$ 1.000 e os 40 reentregues."""
    october = MonthlyCostFlow(cost=D(500), available=D(100), sold=D(100), returned=D(40))
    november = MonthlyCostFlow(cost=D(1000), available=D(100), sold=D(sold), returned=D(-40))
    assert charge_cost_of_sold([october, november]) == (D(left), D(100 - sold))
    assert (october.charged, november.charged) == (D("500.00"), D(charged))


def _contract(coop, product, quantity):
    contract = coop.svcs.contract_supply_service.create_contract(
        CommercialContractCreateDTO(
            buyer_id=coop.buyer, title="Merenda", start_date=TODAY, end_date=TODAY + timedelta(days=60),
            items=[ContractItemCreateDTO(product_id=product, committed_quantity=D(quantity), unit="kg")],
        )
    )
    return contract.items[0].id


def _gap(coop):
    [row] = coop.svcs.contract_supply_service.get_supply_overview(TODAY, TODAY + timedelta(days=90))
    return row.contracted_remaining, row.in_stock, row.supply_gap


def test_a_sale_accepted_for_a_contract_is_not_cancelled(coop):
    product = coop.stocked()
    item, sale = _contract(coop, product, "100"), coop.sale(product, "40", in_parts=True)
    link = coop.svcs.contract_fulfillment_service.link_sale_item
    link(command_id=str(uuid4()), contract_item_id=item, sale_item_id=sale.items[0].id)
    assert _gap(coop) == (100, 100, 0)  # vendido e vinculado: conta uma vez só
    coop.event(sale, SaleDeliveryType.DELIVERY, "40", accepted="40")
    assert _gap(coop) == (60, 60, 0)
    with pytest.raises(ValidationError, match="contam no contrato"):
        coop.svcs.sale_service.cancel_sale(sale.id)
    assert _gap(coop) == (60, 60, 0) and coop.own(product) == D(60)

    # Antes do aceite, cancelar ainda é possível e nada fica para trás.
    other = coop.sale(product, "20", in_parts=True)
    link(command_id=str(uuid4()), contract_item_id=item, sale_item_id=other.items[0].id)
    coop.svcs.sale_service.cancel_sale(other.id)
    assert _gap(coop) == (60, 60, 0) and BooksCheckService().run().problems == 0


def test_a_sale_that_created_a_contribution_is_not_cancelled(coop):
    svcs = coop.svcs
    _policy(svcs, "COOP_LED", "7.50", date(2026, 1, 1))
    member, _product, authorization, sale = _coop_setup(svcs)
    svcs.automatic_contribution_service.register_sale_item_origin(
        command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=member.id, quantity=D(200),
        custody_authorization_id=authorization.id,
    )
    _sale_delivery(svcs, sale, "200.000", "200.000", str(uuid4()))
    [before] = _assessments(svcs, member.id)
    with pytest.raises(ValidationError, match="contribuição"):
        svcs.sale_service.cancel_sale(sale.id)
    assert _assessments(svcs, member.id) == [before] and BooksCheckService().run().problems == 0
    with get_db_session() as session:  # venda cancelada por outro caminho: a conferência acusa
        session.execute(text("UPDATE sales SET status = 'CANCELLED' WHERE id = :id"), {"id": sale.id})
        session.commit()
    said = [p for item in BooksCheckService().run().items for p in item.problems]
    assert any("continua valendo" in p for p in said)


def test_goods_sold_for_later_delivery_are_promised_goods(coop, monkeypatch):
    product = coop.stocked()
    _contract(coop, product, "100")
    sale = coop.sale(product, "100", in_parts=True)
    assert _gap(coop) == (200, 100, -100)
    order = SaleCreateDTO(
        buyer_id=coop.buyer, sale_date=TODAY,
        items=[SaleItemCreateDTO(product_id=product, quantity=D(10), unit_price=D(8), unit="kg")],
    )
    [warning] = coop.svcs.sale_service.promise_warnings(order)
    assert "100,0 kg já vendidos e não entregues" in warning and "esta venda é de 10,0 kg" in warning
    coop.event(sale, SaleDeliveryType.DELIVERY, "70", accepted="70")
    assert _gap(coop) == (130, 30, -100)
    coop.event(sale, SaleDeliveryType.DELIVERY, "30", accepted="30")
    assert _gap(coop) == (100, 0, -100)
    coop.event(sale, SaleDeliveryType.RETURN, "20")  # voltou: está no armazém e continua devido ao comprador
    assert _gap(coop) == (120, 20, -100)


def test_a_sale_whose_exit_lost_its_reference_is_not_taken_as_delivered_in_parts(coop):
    product = coop.stocked()
    sale = coop.sale(product, "40")
    with get_db_session() as session:
        session.execute(text("UPDATE inventory_movements SET reference_id = NULL WHERE reference_id = :id"), {"id": sale.id})
        session.commit()
    with pytest.raises(ValidationError, match="Concilie as saídas"):
        coop.svcs.sale_service.cancel_sale(sale.id)
    _contract(coop, product, "50")
    assert _gap(coop) == (50, 60, 10)


def test_a_harvest_with_only_the_total_keeps_its_value_per_kilo(coop):
    product = coop.product("Castanha")
    dto = ProductionRecordCreateDTO(
        production_date=TODAY, member_id=coop.member, product_id=product, quantity=D(100), unit="kg", total_value=D(600)
    )
    record = coop.svcs.production_service.record_production(dto)
    _become(UserRole.TECNICO)
    coop.svcs.production_service.correct_production(record.id, replace(dto, quantity=D(50), total_value=None), reason="Balança")
    _become(UserRole.ADMINISTRADOR)
    [saved] = coop.svcs.production_service.list_records()
    assert (saved.quantity, saved.total_value) == (D(50), D("300.00"))
