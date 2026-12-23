# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Decisões do responsável pelo produto de 23/12/2026: margem, Balanço de Oferta e parcelas mensais."""

import random
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication

from coopera.application.dtos import (
    CommercialContractCreateDTO,
    ContractItemCreateDTO,
    FinancialTitleCreateDTO,
    InventoryMovementCreateDTO,
    MemberSupplyCommitmentCreateDTO,
    ProductionCostCreateDTO,
    ProductionRecordCreateDTO,
    SaleCreateDTO,
    SaleDeliveryCreateDTO,
    SaleItemCreateDTO,
)
from coopera.domain.calculations import calculate_cost_of_sold
from coopera.domain.money_dates import add_months
from coopera.domain.value_objects import (
    AllocationMethod,
    CostCategory,
    MovementType,
    SaleDeliveryType,
    TitleOriginType,
    TitleType,
)
from coopera.presentation.views.contracts_supply_panel import ContractsSupplyPanel
from coopera.presentation.views.economic_view import EconomicView
from coopera.presentation.views.titles_panel import TitleDialog
from tests.integration.test_numbers_on_paper_r6 import _Coop

D = Decimal
TODAY = date.today()
JAN, FEB = (date(2026, 1, 10), date(2026, 1, 31)), (date(2026, 2, 10), date(2026, 2, 28))


class _Shop(_Coop):
    def harvest_on(self, product, quantity, day):
        self.svcs.production_service.record_production(
            ProductionRecordCreateDTO(
                production_date=day, member_id=self.member, product_id=product, quantity=D(quantity), unit="kg"
            )
        )

    def cost_on(self, product, amount, day):
        self.svcs.cost_service.create_cost(
            ProductionCostCreateDTO(
                cost_date=day, category=CostCategory.INPUTS, amount=D(amount), description="Custo", product_id=product,
                allocation_method=AllocationMethod.DIRECT if product else AllocationMethod.PROPORTIONAL,
            )
        )

    def sell_on(self, product, quantity, price, day, *, later=False):
        return self.svcs.sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=self.buyer, sale_date=day,
                items=[SaleItemCreateDTO(product_id=product, quantity=D(quantity), unit_price=D(price), unit="kg")],
            ),
            **({"defer_stock_exit": True} if later else {}),
        )

    def stock_up(self, product, quantity):
        self.deliver(product, quantity)
        self.release(product, quantity)

    def month(self, product, period):
        start = period[0].replace(day=1)
        return self.svcs.economic_service.get_indicators_by_product(product, start, period[1])

    def contract(self, product, quantity):
        return self.svcs.contract_supply_service.create_contract(
            CommercialContractCreateDTO(
                buyer_id=self.buyer, title="Merenda", start_date=TODAY, end_date=TODAY + timedelta(days=60),
                items=[ContractItemCreateDTO(product_id=product, committed_quantity=D(quantity), unit="kg")],
            )
        ).items[0].id

    def promise(self, product, quantity, days=10):
        self.svcs.contract_supply_service.create_member_commitment(
            MemberSupplyCommitmentCreateDTO(
                member_id=self.member, product_id=product, expected_date=TODAY + timedelta(days=days),
                expected_quantity=D(quantity), unit="kg",
            )
        )

    def supply(self):
        [row] = self.svcs.contract_supply_service.get_supply_overview(
            TODAY - timedelta(days=30), TODAY + timedelta(days=90)
        )
        return row.contracted_remaining, row.in_stock, row.member_planned_supply, row.supply_gap


@pytest.fixture
def coop(db_session):
    app = QApplication.instance() or QApplication([])
    yield _Shop()
    app.processEvents()


# ---------------------------------------------------------------- decisão 3: margem
@pytest.mark.parametrize("how", ["colheita", "só entrega", "as duas", "entrada avulsa"])
def test_margin_uses_the_cost_of_what_was_sold(coop, how):
    """Colheu 100 kg por R$ 500 e vendeu 40 kg por R$ 320: margem de R$ 120, com R$ 300 ainda não vendidos."""
    product = coop.product("Cacau")
    if how in ("só entrega", "as duas"):
        coop.stock_up(product, "100")
    if how == "entrada avulsa":
        coop.svcs.inventory_service.register_movement(
            InventoryMovementCreateDTO(
                product_id=product, movement_type=MovementType.ENTRY_PRODUCTION, quantity=D(100), unit="kg"
            )
        )
    if how in ("colheita", "as duas"):
        coop.harvest(product, "100")
    if how == "colheita":
        coop.stock_up(product, "40")
    coop.cost(product, "500")
    coop.sell(product, "40", "8")
    row, total = coop.indicator(product), coop.svcs.economic_service.get_economic_report_summary()
    assert (row.gross_margin, row.gross_margin_pct, row.cost_of_sold) == (D("120.00"), D("37.50"), D("200.00"))
    assert (row.total_cost, row.unsold_cost, row.status_label) == (D("500.00"), D("300.00"), "Lucrativo")
    assert (total.global_margin, total.cost_of_sold, total.unsold_cost) == (D("120.00"), D("200.00"), D("300.00"))


def test_cost_follows_the_product_to_the_month_it_is_sold(coop):
    product = coop.product("Cacau")
    coop.stock_up(product, "100")
    coop.harvest_on(product, "100", JAN[0])
    coop.cost_on(product, "500", JAN[0])
    coop.sell_on(product, "40", "8", JAN[0])
    coop.sell_on(product, "60", "8", FEB[0])
    january, february = coop.month(product, JAN), coop.month(product, FEB)
    assert (january.gross_margin, january.unsold_cost) == (D("120.00"), D("300.00"))
    assert (february.total_cost, february.gross_margin, february.unsold_cost) == (0, D("180.00"), 0)
    assert january.gross_margin + february.gross_margin == coop.indicator(product).gross_margin


def test_nothing_sold_is_not_a_loss_and_indirect_costs_are_still_charged(coop):
    product = coop.product("Cacau")
    coop.harvest(product, "100")
    coop.cost(product, "500")
    row = coop.indicator(product)
    assert (row.gross_margin, row.unsold_cost, row.status_label) == (0, D("500.00"), "Sem venda")
    coop.cost(None, "50")
    assert coop.svcs.economic_service.get_economic_report_summary().global_margin == D("-50.00")


def test_screen_shows_the_new_columns(coop):
    product = coop.product("Cacau")
    coop.stock_up(product, "100")
    coop.cost(product, "500")
    coop.sell(product, "40", "8")
    view = EconomicView(coop.svcs.economic_service)
    view.refresh()
    shown = {view.table.horizontalHeaderItem(c).text(): view.table.item(0, c).text() for c in range(view.table.columnCount())}
    assert (shown["Custo do Vendido"], shown["Margem Bruta"], shown["Status"]) == ("R$ 200,00", "R$ 120,00", "Lucrativo")
    assert view.card_total_cost.sub_label.text() == "R$ 300,00 ainda não vendido"


def test_cost_of_sold_never_exceeds_the_cost_that_exists():
    draw = random.Random(7)  # noqa: S311 - sorteio de teste
    for _ in range(2000):
        cost, supplied = D(draw.randrange(10**7)) / 100, D(draw.randrange(10**6)) / 1000
        before, now = D(draw.randrange(10**6)) / 1000, D(draw.randrange(10**6)) / 1000
        value = calculate_cost_of_sold(cost, supplied, before + now, now)
        assert 0 <= value <= cost and value == value.quantize(D("0.01"))
    assert calculate_cost_of_sold(D(500), D(0), D(40), D(40)) == D(500)
    assert calculate_cost_of_sold(D(500), D(0), D(0), D(0)) == 0


# ---------------------------------------------------------------- decisão 4: Balanço de Oferta
def test_supply_shows_the_shortage_after_goods_were_delivered(coop):
    """Contrato de 1.000 kg, 600 recebidos e entregues ao comprador: faltam 400, antes mostrava sobra de 200."""
    product = coop.product("Cacau")
    item = coop.contract(product, "1000")
    coop.stock_up(product, "600")
    assert coop.supply() == (1000, 600, 0, -400)
    sale = coop.sell_on(product, "600", "5", TODAY, later=True)
    coop.svcs.contract_fulfillment_service.link_sale_item(
        command_id=str(uuid4()), contract_item_id=item, sale_item_id=sale.items[0].id
    )
    assert coop.supply() == (1000, 600, 0, -400)
    delivery = coop.svcs.sale_delivery_service.record_event(
        SaleDeliveryCreateDTO(
            command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id,
            delivery_type=SaleDeliveryType.DELIVERY, quantity=D(600), delivery_date=TODAY,
        )
    )
    assert coop.supply() == (400, 0, 0, -400)  # saiu e espera o aceite: não está no armazém nem falta
    coop.svcs.sale_delivery_service.register_acceptance(delivery.id, D(600))
    assert coop.supply() == (400, 0, 0, -400)


def test_rejected_goods_are_missing_again(coop):
    product = coop.product("Cacau")
    item = coop.contract(product, "100")
    coop.stock_up(product, "100")
    sale = coop.sell_on(product, "100", "5", TODAY, later=True)
    coop.svcs.contract_fulfillment_service.link_sale_item(
        command_id=str(uuid4()), contract_item_id=item, sale_item_id=sale.items[0].id
    )
    coop.svcs.sale_delivery_service.record_event(
        SaleDeliveryCreateDTO(
            command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id,
            delivery_type=SaleDeliveryType.DELIVERY, quantity=D(100), delivery_date=TODAY, accepted_quantity=D(70),
        )
    )
    assert coop.supply() == (30, 0, 0, -30)


def test_counter_sale_counts_after_the_delivery_is_recorded_in_the_contract(coop):
    product = coop.product("Cacau")
    item = coop.contract(product, "100")
    coop.stock_up(product, "100")
    coop.sell(product, "60", "5")
    assert coop.supply() == (100, 40, 0, -60)  # o programa ainda não sabe que a venda é do contrato
    coop.svcs.contract_supply_service.record_item_delivery(item, D(60))
    assert coop.supply() == (40, 40, 0, 0)


def test_promised_goods_are_not_counted_again_when_they_arrive(coop):
    product = coop.product("Cacau")
    coop.contract(product, "300")
    coop.promise(product, "180")
    assert coop.supply() == (300, 0, 180, -120)
    coop.deliver(product, "150")
    assert coop.supply() == (300, 150, 30, -120)
    coop.promise(product, "50", days=20)
    coop.deliver(product, "40")  # 30 fecham a promessa mais antiga, 10 abatem a seguinte
    assert coop.supply() == (300, 190, 40, -70)
    coop.deliver(product, "100")  # chegou mais do que o prometido
    assert coop.supply() == (300, 290, 0, -10)


def test_supply_screen_follows_the_service(coop):
    product = coop.product("Cacau")
    coop.contract(product, "300")
    coop.promise(product, "180")
    coop.deliver(product, "150")
    panel = ContractsSupplyPanel(coop.svcs.contract_supply_service, coop.svcs.buyer_service, coop.svcs.product_service, coop.svcs.member_service)
    panel.refresh()
    assert [panel.table_balance.item(0, c).text() for c in range(5)] == [
        "Cacau", "300,0 kg", "150,0 kg", "30,0 kg", "-120,0 kg"
    ]


# ---------------------------------------------------------------- decisão 6: parcelas
def test_same_day_every_month():
    assert [add_months(date(2026, 1, 31), n) for n in range(4)] == [
        date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 30)
    ]
    assert add_months(date(2027, 11, 29), 3) == date(2028, 2, 29)
    assert add_months(date(2026, 12, 15), 119) == date(2036, 11, 15)


@pytest.mark.parametrize(("monthly", "last"), [(True, date(2027, 12, 10)), (False, date(2027, 12, 6))])
def test_twelve_installments(coop, monthly, last):
    titles = coop.svcs.title_service.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE, issue_date=TODAY, first_due_date=date(2027, 1, 10), total_amount=D(1200),
            origin_type=TitleOriginType.MANUAL, description="Aluguel", installments=12, monthly_installments=monthly,
        )
    )
    assert (titles[0].due_date, titles[-1].due_date) == (date(2027, 1, 10), last)
    assert sum(title.original_amount for title in titles) == 1200


def test_form_starts_monthly_and_keeps_the_interval_as_an_option(coop):
    form = TitleDialog(coop.svcs.title_service, [])
    assert form.monthly_combo.currentData() is True and form.interval_spin.isHidden()
    form.desc_input.setText("Aluguel")
    form.amount_input.setText("300,00")
    form.installments_spin.setValue(3)
    form._on_save()
    days = [title.due_date for title in form.created_titles]
    assert days == [add_months(days[0], n) for n in range(3)]
    form.monthly_combo.setCurrentIndex(1)
    assert not form.interval_spin.isHidden()
