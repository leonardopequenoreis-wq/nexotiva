# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O mesmo número em lugares diferentes (investigação de números, 22/12/2026)."""

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import openpyxl
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from coopera.application.dtos import (
    ContributionPolicyCreateDTO,
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    MemberCreateDTO,
    ProductionRecordCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    TransactionCreateDTO,
)
from coopera.application.report_service import ReportService
from coopera.domain.value_objects import (
    CommercialModality,
    CostCategory,
    TitleOriginType,
    TitleType,
    TransactionType,
)
from tests.integration.test_numbers_on_paper_r6 import _Coop, _Renderer, _sell_everything
from tests.open_tabs import open_every_tab

D = Decimal
TODAY = date.today()
AGO = TODAY - timedelta(days=40)


@pytest.fixture
def coop(db_session):
    app = QApplication.instance() or QApplication([])
    yield _Coop()
    app.processEvents()


def _title(coop, amount, *, kind=TitleType.PAYABLE, origin=TitleOriginType.MANUAL, issued=TODAY, text="Título"):
    return coop.svcs.title_service.create_title(
        FinancialTitleCreateDTO(
            title_type=kind, issue_date=issued, first_due_date=issued, total_amount=D(amount),
            origin_type=origin, member_id=coop.member, description=text,
        )
    )[0]


def _settle(coop, title_id, amount, day=TODAY):
    return coop.svcs.title_service.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=title_id, command_id=str(uuid4()), settlement_date=day, amount=D(amount)
        )
    )


def _assess(coop, base):
    return coop.svcs.contribution_service.assess_contribution(
        member_id=coop.member, base_amount=D(base), operation_date=TODAY,
        modality=CommercialModality.COOP_LED, command_id=str(uuid4()),
        operation_type="MANUAL", operation_id=str(uuid4()),
    )


# --- C1: contribuição recebida pelo título -------------------------------------------------------
def test_received_contribution_is_collected_in_the_accountability_report(coop):
    service = coop.svcs.contribution_service
    service.create_policy(ContributionPolicyCreateDTO(name="Taxa", applicable_modality="ALL", rate_percent=D("7.5"), effective_from=AGO))
    first, second = _assess(coop, "2000"), _assess(coop, "333.33")
    title_id = service.recognize_assessment(first.id, create_receivable_title=True).title_id

    def report():
        r = service.build_accountability_report(TODAY, TODAY)
        assert r.total_collected == sum(p.total_collected_amount for p in r.by_policy)
        assert r.total_pending == sum(p.total_pending_amount for p in r.by_policy)
        return r.total_collected, r.total_pending

    assert report() == (D("0.00"), D("175.00"))
    _settle(coop, title_id, "50")
    assert report() == (D("50.00"), D("125.00"))
    assert service.get_assessment(first.id).status.value == "RECOGNIZED"
    last = _settle(coop, title_id, "100")
    assert report() == (D("150.00"), D("25.00"))
    assert {a.id: a.status.value for a in service.list_assessments()} == {first.id: "PAID", second.id: "CALCULATED"}
    coop.svcs.title_service.reverse_settlement(last.id, command_id=str(uuid4()), reason="Cheque devolvido")
    assert report() == (D("50.00"), D("125.00"))


# --- C3: posição no fim do período ---------------------------------------------------------------
def test_member_position_belongs_to_the_end_of_the_period(coop):
    title = _title(coop, "1000", issued=AGO)
    settlement = _settle(coop, title.id, "300", TODAY - timedelta(days=5))

    def position(start, end):
        st = coop.svcs.member_account_service.get_member_account_statement(coop.member, start, end)
        return st.total_payable_original, st.total_payable_settled, st.total_payable_open, st.net_payable_balance

    recent = (TODAY - timedelta(days=10), TODAY)
    old = (AGO, TODAY - timedelta(days=20))
    assert position(*recent) == (D(1000), D(300), D(700), D(700))  # a dívida anterior não some
    assert position(*old) == (D(1000), D(0), D(1000), D(1000))  # nem aparece paga antes da hora
    assert position(None, None) == (D(1000), D(300), D(700), D(700))

    coop.svcs.title_service.reverse_settlement(settlement.id, command_id=str(uuid4()), reason="Banco devolveu")
    assert position(*recent)[2] == D(1000)
    assert position(TODAY - timedelta(days=10), TODAY - timedelta(days=2))[2] == D(700)
    _settle(coop, title.id, "1000", TODAY - timedelta(days=1))
    assert position(TODAY, TODAY) == (D(1000), D(1000), D(0), D(0))  # o estorno é de hoje


def test_statement_pdf_keeps_the_old_debt_and_says_the_date(coop, tmp_path):
    _title(coop, "1000", issued=AGO)
    renderer = _Renderer()
    ReportService(pdf_renderer=renderer).generate_member_statement_pdf(coop.member, TODAY, TODAY, tmp_path / "e.pdf")
    assert f"Posição em {TODAY:%d/%m/%Y}, com os títulos anteriores em aberto ou com movimento no período." in renderer.text
    assert "A Pagar em Aberto: R$ 1.000,00" in renderer.text


# --- A3: categoria do caixa ----------------------------------------------------------------------
def test_settlement_without_a_clear_origin_goes_to_other_category(coop):
    from coopera.presentation.views.titles_panel import SettleTitleDialog

    finance = coop.svcs.finance_service

    def category_of(title):
        tx_id = _settle(coop, title.id, "10").financial_transaction_id
        tx = next(t for t in finance.list_transactions() if t.id == tx_id)
        return next(c.name for c in finance.list_categories() if c.id == tx.category_id)

    energy = _title(coop, "100", text="Conta de energia")
    rent = _title(coop, "70", kind=TitleType.RECEIVABLE, text="Aluguel do barco")
    assert category_of(energy) == "Outras Despesas Operacionais"
    assert category_of(rent) == "Outras Receitas"

    finance.record_transaction(TransactionCreateDTO(TODAY, "Saldo inicial", "100", TransactionType.ENTRADA))
    dialog = SettleTitleDialog(coop.svcs.title_service, energy)
    assert dialog.category_combo.currentText() == "Outras Despesas Operacionais"
    names = [dialog.category_combo.itemText(i) for i in range(dialog.category_combo.count())]
    assert "Outras Receitas" not in names and len(names) > 2
    chosen = next(n for n in names if "Insumos" in n)
    dialog.category_combo.setCurrentText(chosen)
    dialog.amount_input.setText("5,00")
    dialog._on_confirm()
    latest = next(t for t in finance.list_transactions() if t.amount == D("5.00"))
    assert next(c.name for c in finance.list_categories() if c.id == latest.category_id) == chosen


# --- A1, M1, A7: Produção ------------------------------------------------------------------------
def test_production_cards_follow_the_product_filter_and_name_missing_prices(coop):
    from coopera.presentation.views.production_view import ProductionView

    acai, nuts = coop.product("Açaí", "lata"), coop.product("Castanha")
    for product, unit, quantity, price in ((acai, "lata", "30", "40"), (nuts, "kg", "81", None), (nuts, "kg", "2", "5")):
        coop.svcs.production_service.record_production(
            ProductionRecordCreateDTO(
                production_date=TODAY, member_id=coop.member, product_id=product, quantity=D(quantity), unit=unit,
                unit_price=D(price) if price else None,
            )
        )
    coop.svcs.product_service.deactivate_product(acai)
    view = ProductionView(coop.svcs.production_service, coop.svcs.member_service, coop.svcs.product_service)
    view.refresh()

    def cards():
        return view.card_count.value_label.text(), view.card_volume.value_label.text(), view.card_value.value_label.text()

    assert cards()[0] == "3" and cards()[2] == "R$ 1.210,00"
    assert view.card_value.sub_label.text() == "Parcial: 1 colheita sem preço"
    view.filter_product_combo.setCurrentText("Açaí (Inativo)")
    assert cards() == ("1", "30,0 lata", "R$ 1.200,00")
    assert view.card_value.sub_label.text() == "Estimativa calculada"
    view.refresh()
    assert view.filter_product_combo.currentText() == "Açaí (Inativo)"
    assert view.table.rowCount() == 1


# --- A4: ordenar pelo valor ----------------------------------------------------------------------
def test_tables_sort_by_value_and_date(coop):
    from coopera.presentation.views.costs_view import CostsView
    from coopera.presentation.views.inventory_view import InventoryView
    from coopera.presentation.views.sales_view import SalesView

    product = coop.product("Cacau")
    for amount in ("90", "1000", "7", "100"):
        coop.cost(product, amount)
    coop.deliver(product, "2000")
    coop.release(product, "2000")
    for quantity in ("9", "1020", "100"):
        coop.sell(product, quantity, "1")
    small = coop.product("Mel")
    coop.deliver(small, "9")

    def column(table, col, order=Qt.SortOrder.DescendingOrder):
        table.sortItems(col, order)
        return [table.item(row, col).text() for row in range(table.rowCount())]

    costs = CostsView(coop.svcs.cost_service, coop.svcs.product_service)
    costs.refresh()
    assert column(costs.table, 5) == ["R$ 1.000,00", "R$ 100,00", "R$ 90,00", "R$ 7,00"]
    sales = SalesView(coop.svcs.sale_service, coop.svcs.buyer_service, coop.svcs.product_service)
    sales.refresh()
    assert column(sales.table, 3) == ["R$ 1.020,00", "R$ 100,00", "R$ 9,00"]
    stock = InventoryView(coop.svcs.inventory_service, coop.svcs.product_service)
    stock.refresh()
    open_every_tab(stock)
    assert column(stock.table_balances, 4) == ["871,0 kg", "9,0 kg"]
    assert column(stock.table_kardex, 3)[0] == "+2.000,0 kg"

    day = TODAY.replace(day=1)
    from coopera.presentation.components.table_utils import SortableTableItem

    older, newer = day - timedelta(days=1), day
    assert SortableTableItem(f"{older:%d/%m/%Y}", older) < SortableTableItem(f"{newer:%d/%m/%Y}", newer)


# --- A5: produto inativo com saldo ---------------------------------------------------------------
def test_deactivated_product_with_stock_stays_visible(coop):
    from coopera.presentation.views.inventory_view import InventoryView

    kept, empty = coop.product("Cacau"), coop.product("Vazio")
    coop.deliver(kept, "60")
    for product in (kept, empty):
        coop.svcs.product_service.deactivate_product(product)
    rows = coop.svcs.inventory_service.get_stock_position()
    assert [(r.product_name, r.balance, r.is_active) for r in rows] == [("Cacau", D("60.000"), False)]
    view = InventoryView(coop.svcs.inventory_service, coop.svcs.product_service)
    view.refresh()
    assert view.table_balances.item(0, 1).text() == "Cacau (Inativo)"


# --- A7: extrato de quem saiu --------------------------------------------------------------------
def test_former_member_is_still_available_for_reports(coop):
    from coopera.presentation.views.reports_view import ReportsView

    gone = coop.svcs.member_service.create_member(MemberCreateDTO(name="Caio Fictício", community="Vila"))
    coop.svcs.member_service.deactivate_member(gone.id)
    view = ReportsView(ReportService(), coop.svcs.member_service)
    view.refresh()
    labels = [view.individual_member_combo.itemText(i) for i in range(view.individual_member_combo.count())]
    assert any("Caio Fictício" in label and label.endswith("(Inativo)") for label in labels)


# --- C2, M7, M8, M9: indicadores -----------------------------------------------------------------
def test_break_even_is_not_rounded_halfway(coop):
    product = coop.product("Mandioca")
    coop.harvest(product, "3000")
    coop.cost(product, "1000")
    coop.cost(product, "1000", CostCategory.INDIRECT)
    _sell_everything(coop, product, "3000", "0.34")
    # 1000 / (0,34 - 1000/3000) = 150.000; arredondar 0,3333 no meio dava 149.253,731
    assert coop.indicator(product).break_even == D("150000.000")


def test_harvest_of_another_month_does_not_erase_the_variable_cost(coop):
    product = coop.product("Cupuaçu")
    coop.svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=AGO, member_id=coop.member, product_id=product, quantity=D(10), unit="kg"
        )
    )
    coop.cost(product, "90")
    coop.cost(product, "20", CostCategory.INDIRECT)
    _sell_everything(coop, product, "10", "10")
    get = coop.svcs.economic_service.get_indicators_by_product
    assert get(product, TODAY, TODAY).formatted_break_even == "Sem colheita"  # antes: 2,000 kg
    assert get(product).formatted_break_even == "20,0 kg"


def test_percentage_without_revenue_and_total_that_adds_up(coop, tmp_path):
    product = coop.product("Andiroba")
    coop.cost(product, "50")
    coop.cost(None, "100")
    row = coop.indicator(product)
    assert (row.formatted_gross_margin, row.formatted_gross_margin_pct) == ("R$ 0,00", "—")
    path = ReportService().export_economic_indicators_xlsx(TODAY, TODAY, tmp_path / "i.xlsx")
    sheet = openpyxl.load_workbook(path).active
    rows = [r for r in sheet.iter_rows(values_only=True) if isinstance(r[3], (int, float))]
    total = next(r for r in rows if r[0] == "Total Consolidado")
    assert D(str(total[3])) == D(150) == sum(D(str(r[3])) for r in rows if r is not total)
    assert D(str(total[6])) == D(-100) == sum(D(str(r[6])) for r in rows if r is not total)  # margem
    assert D(str(total[10])) == D(50) == sum(D(str(r[10])) for r in rows if r is not total)  # não vendido
    assert any(str(r[0]).startswith("Fora das linhas acima") for r in rows)


def test_sale_price_note_uses_real_items(coop):
    """Duas linhas com preços diferentes: preço médio ponderado pela quantidade, não pela venda."""
    product = coop.product("Banana")
    coop.harvest(product, "100")
    coop.cost(product, "100")
    coop.cost(product, "60", CostCategory.INDIRECT)
    coop.deliver(product, "100")
    coop.release(product, "100")
    coop.svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=coop.buyer, sale_date=TODAY,
            items=[
                SaleItemCreateDTO(product_id=product, quantity=D(75), unit_price=D(2), unit="kg"),
                SaleItemCreateDTO(product_id=product, quantity=D(25), unit_price=D(10), unit="kg"),
            ],
        )
    )
    # médio = (150 + 250) / 100 = 4; variável = 1; PE = 60 / 3
    assert coop.indicator(product).formatted_break_even == "20,0 kg"
