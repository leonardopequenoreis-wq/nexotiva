# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Decisões do responsável pelo produto de 23/12/2026: margem, Balanço de Oferta e parcelas mensais."""

import random
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication
from sqlalchemy import text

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
from coopera.domain.calculations import MonthlyCostFlow, charge_cost_of_sold
from coopera.domain.exceptions import ValidationError
from coopera.domain.money_dates import add_months
from coopera.domain.value_objects import (
    AllocationMethod,
    CostCategory,
    MovementType,
    SaleDeliveryType,
    TitleOriginType,
    TitleType,
)
from coopera.presentation.dialogs.inventory_dialog import InventoryDialog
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

    def stock_up(self, product, quantity, day=date(2026, 1, 1)):
        """O padrão é antes de toda venda destes testes: não se vende o que ainda não chegou (L-05)."""
        self.deliver(product, quantity, day)
        self.release(product, quantity, day)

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
    assert (shown["Custo do Vendido"], shown["Margem Bruta"], shown["Situação"]) == ("R$ 200,00", "R$ 120,00", "Lucrativo")
    assert view.card_total_cost.sub_label.text() == "R$ 300,00 ainda não vendido"


def _margins(coop, product, *periods):
    rows = [coop.month(product, period) for period in periods]
    return [(row.cost_of_sold, row.unsold_cost) for row in rows]


@pytest.mark.parametrize(
    ("january", "february"), [("500", "1000"), ("1000", "100")], ids=["custo sobe", "custo cai"]
)
def test_each_harvest_is_charged_once(coop, january, february):
    """Colheu e vendeu tudo em cada mês: cada mês desconta o seu custo, nem mais nem menos (juiz, casos A e B)."""
    product = coop.product("Cacau")
    for (day, _), cost in ((JAN, january), (FEB, february)):
        coop.stock_up(product, "100", day)
        coop.harvest_on(product, "100", day)
        coop.cost_on(product, cost, day)
        coop.sell_on(product, "100", "20", day)
    assert _margins(coop, product, JAN, FEB) == [(D(january), 0), (D(february), 0)]
    assert coop.indicator(product).cost_of_sold == D(january) + D(february)


def test_cost_of_the_next_harvest_waits_and_is_pointed_out(coop):
    """Janeiro vendeu tudo; o adubo de fevereiro é da próxima safra e não vira custo de janeiro (juiz, caso C)."""
    product = coop.product("Cacau")
    coop.stock_up(product, "100")
    coop.harvest_on(product, "100", JAN[0])
    coop.cost_on(product, "500", JAN[0])
    coop.sell_on(product, "100", "20", JAN[0])
    assert coop.svcs.economic_service.get_economic_report_summary().reconciliation_notes == []
    coop.cost_on(product, "1000", FEB[0])
    assert _margins(coop, product, JAN, FEB) == [(D(500), 0), (0, D(1000))]
    total = coop.svcs.economic_service.get_economic_report_summary()
    assert (total.global_margin, total.unsold_cost) == (D(1500), D(1000))
    [note] = total.reconciliation_notes
    assert "R$ 1.000,00 de custo sem produto para vender" in note and "corrija a data" in note


def test_cost_paid_days_after_the_sale_belongs_to_the_same_month(coop):
    product = coop.product("Cacau")
    coop.stock_up(product, "100")
    coop.harvest_on(product, "100", JAN[0])
    coop.sell_on(product, "100", "20", JAN[0])
    coop.cost_on(product, "90", JAN[1])
    assert _margins(coop, product, JAN) == [(D(90), 0)]


def test_period_that_starts_in_the_middle_of_the_month(coop):
    product = coop.product("Cacau")
    coop.stock_up(product, "100")
    coop.harvest_on(product, "100", date(2026, 1, 2))
    coop.cost_on(product, "500", date(2026, 1, 2))
    coop.sell_on(product, "30", "8", date(2026, 1, 10))
    coop.sell_on(product, "20", "8", date(2026, 1, 20))
    get = coop.svcs.economic_service.get_indicators_by_product
    halves = [get(product, date(2026, 1, a), date(2026, 1, b)).cost_of_sold for a, b in ((1, 15), (16, 31))]
    assert halves == [D(150), D(100)]


def _movement(coop, product, quantity, day, kind=MovementType.ENTRY_INVENTORY_ADJUSTMENT):
    coop.svcs.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=product, movement_type=kind, quantity=D(quantity), unit="kg", movement_date=day
        )
    )


def test_opening_stock_does_not_push_cost_to_the_next_harvest(coop):
    """Começou com 100 kg guardados e vendeu em janeiro; a safra de fevereiro custa só o dela (juiz, 2-A)."""
    product = coop.product("Cacau")
    _movement(coop, product, "100", JAN[0])
    coop.sell_on(product, "100", "8", JAN[0])
    _movement(coop, product, "100", FEB[0], MovementType.ENTRY_PRODUCTION)
    coop.cost_on(product, "500", FEB[0])
    coop.sell_on(product, "40", "8", FEB[0])
    assert _margins(coop, product, JAN, FEB) == [(0, 0), (D(200), D(300))]


def test_adjustment_window_asks_for_the_date(coop):
    """Estoque inicial lançado hoje pela janela, com a data de antes das vendas (juiz, conferência final)."""
    product = coop.product("Cacau")
    dialog = InventoryDialog([p for p in coop.svcs.product_service.list_products() if p.id == product])
    assert dialog.date_input.date().toPython() == TODAY
    dialog.type_combo.setCurrentIndex(dialog.type_combo.findData(MovementType.ENTRY_INVENTORY_ADJUSTMENT))
    dialog.qty_input.setText("100")
    dialog.date_input.setDate(QDate(2026, 1, 2))
    dialog._on_save()
    assert dialog.result() == dialog.DialogCode.Accepted
    saved = coop.svcs.inventory_service.register_movement(dialog.get_create_dto())
    assert saved.movement_date == date(2026, 1, 2)


@pytest.mark.parametrize("day", [date(26, 1, 2), TODAY + timedelta(days=40)])
def test_adjustment_refuses_a_date_that_makes_no_sense(coop, day):
    with pytest.raises(ValidationError, match="da movimentação"):
        _movement(coop, coop.product("Cacau"), "1", day)


@pytest.mark.parametrize("cancelled", [False, True])
def test_returned_goods_are_sold_again_without_new_cost(coop, cancelled):
    """100 kg vendidos, 30 devolvidos e revendidos (juiz, 2-B); se a venda é cancelada, eles contam uma vez só."""
    product = coop.product("Cacau")
    _movement(coop, product, "100", JAN[0], MovementType.ENTRY_PRODUCTION)
    coop.cost_on(product, "500", JAN[0])
    sale = coop.sell_on(product, "100", "8", JAN[0], later=not cancelled)

    def event(kind, quantity, **extra):
        return coop.svcs.sale_delivery_service.record_event(
            SaleDeliveryCreateDTO(
                command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id, delivery_type=kind,
                quantity=D(quantity), delivery_date=JAN[0], **extra,
            )
        )

    if not cancelled:
        event(SaleDeliveryType.DELIVERY, "100", accepted_quantity=D(100))
    event(SaleDeliveryType.RETURN, "30")
    if cancelled:
        coop.svcs.sale_service.cancel_sale(sale.id)
    coop.sell_on(product, "30", "8", JAN[1])
    january = (D(150), D(350)) if cancelled else (D(500), D(0))
    assert _margins(coop, product, JAN) == [january]
    if not cancelled:
        _movement(coop, product, "100", FEB[0], MovementType.ENTRY_PRODUCTION)
        coop.cost_on(product, "1000", FEB[0])
        coop.sell_on(product, "70", "8", FEB[0])
        assert _margins(coop, product, FEB) == [(D(700), D(300))]


def test_old_movement_without_date_or_unit(coop, db_session):
    """Entrada anterior à versão 010: sem data não derruba a tela, e sem unidade a tela avisa (juiz, 1 e 3)."""
    product = coop.product("Cacau")
    _movement(coop, product, "100", TODAY)
    coop.cost(product, "500")
    coop.sell(product, "40", "8")
    economic = coop.svcs.economic_service
    db_session.execute(text("UPDATE inventory_movements SET movement_date = NULL WHERE quantity = 100"))
    db_session.commit()
    assert coop.indicator(product).cost_of_sold == D(200)
    assert economic.get_indicators_by_product(product, TODAY, TODAY).cost_of_sold == D(200)
    assert economic.get_economic_report_summary().reconciliation_notes == []
    db_session.execute(text("UPDATE inventory_movements SET unit = NULL WHERE quantity = 100"))
    db_session.commit()
    summary = economic.get_economic_report_summary()
    assert (summary.cost_of_sold, summary.unsold_cost) == (D(500), 0)
    assert "unidades diferentes ou sem unidade" in summary.reconciliation_notes[0]
    # O aviso também sai no mês que só tem a venda: a margem dele não mostra o custo dos outros meses.
    db_session.execute(text("UPDATE production_costs SET cost_date = '2026-01-05'"))
    db_session.commit()
    [note] = economic.get_economic_report_summary(TODAY.replace(day=1), TODAY).reconciliation_notes
    assert "unidades diferentes" in note


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_months_add_up_to_the_whole_history(coop, seed):
    """Colheitas, custos e vendas sorteados: a soma dos meses é o histórico, e nenhum centavo some."""
    draw = random.Random(seed)  # noqa: S311 - sorteio de teste
    product = coop.product("Cacau")
    coop.stock_up(product, "2000")
    months = [(date(2026, m, 1), add_months(date(2026, m, 1), 1) - timedelta(days=1)) for m in range(1, 7)]
    spent = D(0)
    for first, _ in months:
        for _ in range(3):
            day = first + timedelta(days=draw.randrange(28))
            kind = draw.choice(["colheita", "custo", "venda"])
            if kind == "colheita":
                coop.harvest_on(product, str(draw.randrange(1, 90)), day)
            elif kind == "custo":
                amount = D(draw.randrange(1, 90000)) / 100
                spent += amount
                coop.cost_on(product, str(amount), day)
            else:
                coop.sell_on(product, str(draw.randrange(1, 60)), "7.77", day)
    get = coop.svcs.economic_service.get_indicators_by_product
    rows, last = [get(product, *month) for month in months], get(product, None, months[-1][1])
    assert sum(row.gross_margin for row in rows) == last.gross_margin
    assert last.cost_of_sold + last.unsold_cost == spent and rows[-1].unsold_cost == last.unsold_cost
    assert all(row.cost_of_sold >= 0 and row.unsold_cost >= 0 for row in rows)


def test_monthly_charge_never_loses_a_cent():
    draw = random.Random(7)  # noqa: S311 - sorteio de teste
    for _ in range(1500):
        months = [
            MonthlyCostFlow(
                cost=D(draw.choice([0, draw.randrange(10**6)])) / 100,
                available=D(draw.choice([0, draw.randrange(-2000, 10**5)])) / 1000,
                sold=D(draw.choice([0, draw.randrange(10**5)])) / 1000,
            )
            for _ in range(8)
        ]
        left, _ = charge_cost_of_sold(months)
        assert sum(month.charged for month in months) + left == sum(month.cost for month in months)
        assert left >= 0 and all(month.charged >= 0 for month in months)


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
