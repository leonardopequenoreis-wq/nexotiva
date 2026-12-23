# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Acabamento das telas, planilhas e papéis (rodada 6 de qualidade, 22/12/2026)."""

import ast
import re
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import openpyxl
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QTableWidget, QVBoxLayout, QWidget

import coopera.presentation
from coopera.application.dtos import (
    FinancialTitleCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    TransactionCreateDTO,
)
from coopera.application.report_service import ReportService
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import CostCategory, TitleOriginType, TitleType, TransactionType
from coopera.infrastructure.database.models import UserModel
from coopera.presentation.components.table_utils import configure_responsive_table
from coopera.presentation.views.costs_view import CostsView
from coopera.presentation.views.dashboard_view import DashboardView
from coopera.presentation.views.finance_view import FinanceView
from coopera.presentation.views.inventory_view import InventoryView
from coopera.presentation.views.management_view import ManagementView
from coopera.presentation.views.members_view import MembersView
from coopera.presentation.views.titles_panel import TitlesPanel
from tests.integration.test_numbers_on_paper_r6 import _Coop, _Renderer, _sell_everything
from tests.open_tabs import open_every_tab

D = Decimal
TODAY = date.today()
FULL_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-", re.IGNORECASE)


@pytest.fixture
def coop(db_session):
    app = QApplication.instance() or QApplication([])
    yield _Coop()
    app.processEvents()


def _cells(table):
    return [
        [table.item(r, c).text() if table.item(r, c) else "" for c in range(table.columnCount())]
        for r in range(table.rowCount())
    ]


def _cash(coop, kind, amount, text, member=None):
    return coop.svcs.finance_service.record_transaction(
        TransactionCreateDTO(TODAY, text, D(amount), kind, member_id=member)
    )


# --- C11: Tab sai da tabela ------------------------------------------------------------------------
def _table_classes(trees):
    """QTableWidget e as classes do programa que derivam dela."""
    names = {"QTableWidget", "QTableView"}
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and any(ast.unparse(b) in names for b in node.bases):
                names.add(node.name)
    return names


def test_every_table_lets_tab_leave():
    """Toda tabela criada passa por configure_responsive_table ou desliga o Tab interno ali mesmo."""
    root = Path(coopera.presentation.__file__).parent
    trees = {path: ast.parse(path.read_text(encoding="utf-8")) for path in root.rglob("*.py")}
    classes = _table_classes(trees.values())
    created, stuck = 0, []
    for path, tree in trees.items():
        for scope in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
            released = set()
            for call in (n for n in ast.walk(scope) if isinstance(n, ast.Call)):
                name = ast.unparse(call.func)
                if name == "configure_responsive_table" and call.args:
                    released.add(ast.unparse(call.args[0]))
                elif name.endswith(".setTabKeyNavigation") and ast.unparse(call.args[0]) == "False":
                    released.add(name.rsplit(".", 1)[0])
            for node in ast.walk(scope):
                if (
                    isinstance(node, ast.Assign)
                    and isinstance(node.value, ast.Call)
                    and ast.unparse(node.value.func) in classes
                ):
                    created += 1
                    if ast.unparse(node.targets[0]) not in released:
                        stuck.append(f"{path.name}:{node.lineno}")
    assert created >= 40
    assert not stuck, f"Tab fica preso nestas tabelas: {stuck}"


def test_tab_goes_from_table_to_next_button(coop):
    page = QWidget()
    layout = QVBoxLayout(page)
    table, button = QTableWidget(3, 3), QPushButton("Conciliar")
    configure_responsive_table(table, {0: 80, 1: 80, 2: 80})
    layout.addWidget(table)
    layout.addWidget(button)
    page.show()
    page.activateWindow()
    table.setFocus()
    table.setCurrentCell(0, 0)
    QTest.keyClick(table, Qt.Key.Key_Tab)
    assert page.focusWidget() is button


# --- C13: Análise Gerencial em janela pequena ------------------------------------------------------
def test_management_buttons_fit_small_window(coop):
    view = ManagementView(coop.svcs.management_service)
    width = 580  # área útil da janela mínima, 860×480 com o menu aberto
    view.resize(width, 400)
    view.show()
    QApplication.processEvents()
    assert view.width() == width, "a barra não pode exigir uma janela mais larga"
    for button in (view.apply, view.export_button):
        assert button.width() >= button.sizeHint().width(), button.text()
        assert button.geometry().right() <= width
    assert not view.end.geometry().intersects(view.apply.geometry())


# --- C14: arquivo aberto em outro programa ---------------------------------------------------------
@pytest.mark.skipif(sys.platform != "win32", reason="só o Windows trava o arquivo aberto")
@pytest.mark.parametrize("name", ["planilha.xlsx", "auditoria.csv", "auditoria.xlsx", "relatorio.pdf"])
def test_open_file_says_what_to_do(coop, tmp_path, name):
    target = tmp_path / name
    target.write_bytes(b"conteudo antigo")
    export = {
        "planilha.xlsx": lambda: coop.svcs.management_service.export(TODAY, TODAY, target),
        "auditoria.csv": lambda: coop.svcs.audit_service.export_audit_csv(None, target),
        "auditoria.xlsx": lambda: coop.svcs.audit_service.export_audit_xlsx(None, target),
        "relatorio.pdf": lambda: ReportService().generate_financial_statement_pdf(TODAY, TODAY, target),
    }[name]
    with target.open("rb"), pytest.raises(ValidationError) as caught:
        export()
    message = str(caught.value)
    assert name in message
    assert "Feche o arquivo" in message
    assert "tente de novo" in message
    assert "WinError" not in message
    assert ".tmp" not in message
    assert target.read_bytes() == b"conteudo antigo"
    assert [p.name for p in tmp_path.iterdir()] == [name], "sobrou arquivo temporário"
    export()
    assert target.read_bytes() != b"conteudo antigo"


# --- C15: número da parcela uma vez só -------------------------------------------------------------
def test_installment_number_appears_once(coop):
    coop.svcs.title_service.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE, issue_date=TODAY, first_due_date=TODAY, total_amount=D("100.00"),
            origin_type=TitleOriginType.MANUAL, description="Frete", installments=3,
        )
    )
    panel = TitlesPanel(coop.svcs.title_service, coop.svcs.member_service)
    panel.refresh()
    assert [row[2] for row in _cells(panel.table)] == ["Frete (1/3)", "Frete (2/3)", "Frete (3/3)"]


# --- C16: histórico do estoque sem depender da cor -------------------------------------------------
def _inventory(coop):
    view = InventoryView(coop.svcs.inventory_service, coop.svcs.product_service)
    view.refresh()
    open_every_tab(view)
    return view


def test_stock_history_shows_direction_and_hides_internal_ids(coop):
    product = coop.product("Castanha")
    coop.deliver(product, "100")
    coop.release(product, "60")
    sale = coop.sell(product, "10", "5")
    coop.svcs.sale_service.cancel_sale(sale.id)
    view = _inventory(coop)
    rows = {row[2]: row for row in _cells(view.table_kardex)}
    assert rows["Saída por Venda"][3] == "-10,0 kg"
    assert rows["Estorno de Venda"][3] == "+10,0 kg"
    assert rows["Liberação de Custódia (Entrada Próprio)"][3] == "+60,0 kg"
    assert rows["Liberação de Custódia (Saída Custódia)"][3] == "-60,0 kg"
    assert rows["Estorno de Venda"][5] == "Estorno por cancelamento da venda"
    assert not FULL_ID.search(str(rows))
    assert view.btn_regularize.isHidden(), "sem registro antigo pendente, o botão não aparece"


def test_operation_type_column_is_not_cut(coop):
    product = coop.product("Castanha")
    coop.deliver(product, "100")
    coop.release(product, "60")
    view = _inventory(coop)
    table = view.table_kardex
    widest = max(
        table.fontMetrics().horizontalAdvance(table.item(r, 2).text()) for r in range(table.rowCount())
    )
    assert table.columnWidth(2) > widest


def test_receipt_has_no_long_codes_in_the_body(coop, tmp_path, db_session):
    db_session.add(
        UserModel(
            id=str(uuid4()), username="sessao.numeros", full_name="Sessão de Teste", password_hash="x",
            role="GESTOR", is_active=True,
        )
    )
    db_session.commit()
    row = coop.deliver(coop.product("Castanha"), "100")
    coop.svcs.receiving_service.pdf_renderer = _Renderer()
    coop.svcs.receiving_service.export_receipt(row.id, tmp_path / "comprovante.pdf")
    html = coop.svcs.receiving_service.pdf_renderer.html
    body, footer = html.split("Cooperado(a) titular")
    assert row.id[:8].upper() in body
    assert not FULL_ID.search(body)
    assert row.id in footer, "o código completo segue no rodapé, para conferência"
    assert re.search(r"Conferente</b></td><td>Sessão de Teste<", body), "nome da pessoa, não o login"


# --- num_entrada M8: o cartão diz o que soma -------------------------------------------------------
def test_finance_cards_say_they_ignore_type_and_link(coop):
    _cash(coop, TransactionType.ENTRADA, "500", "Venda", coop.member)
    _cash(coop, TransactionType.ENTRADA, "30", "Avulsa")
    view = FinanceView(coop.svcs.finance_service, coop.svcs.member_service)
    view.refresh()
    view.link_combo.setCurrentIndex(view.link_combo.findData("linked"))
    assert view.table.rowCount() == 1
    assert view.card_income.raw_value == "R$ 530,00"
    for card in (view.card_income, view.card_expenses, view.card_balance):
        assert "todo o período" in card.sub_label.text().lower(), card.sub_label.text()


def test_title_cards_say_they_ignore_filters(coop):
    panel = TitlesPanel(coop.svcs.title_service, coop.svcs.member_service)
    panel.refresh()
    for card in (panel.card_realized, panel.card_receivable, panel.card_payable, panel.card_projected):
        assert "sem os filtros" in card.sub_label.text(), card.sub_label.text()


# --- num_estoque E14: uma regra só para estoque baixo ----------------------------------------------
def test_panel_and_stock_screen_agree_on_low_stock(coop):
    only_custody = coop.product("Só em custódia")
    coop.deliver(only_custody, "500")
    few = coop.product("Pouco")
    coop.deliver(few, "8")
    coop.release(few, "8")
    plenty = coop.product("Bastante")
    coop.deliver(plenty, "300")
    coop.release(plenty, "300")
    coop.product("Nunca entrou")

    alerts = coop.svcs.dashboard_service.get_metrics().low_stock_alerts
    flagged = {p.product_id for p in coop.svcs.inventory_service.get_stock_position() if p.is_low_stock}
    assert {a.product_id for a in alerts} == flagged == {only_custody, few}
    assert _inventory(coop).card_low_stock.raw_value == "2"

    panel = DashboardView(coop.svcs.dashboard_service)
    panel.refresh()
    assert "Só em custódia: 0,0 kg" in panel.alerts_label.toolTip()
    assert "para vender" in panel.alerts_label.toolTip()


# --- num_relatorios B2, B3, B5 e B8 ----------------------------------------------------------------
def test_management_workbook_has_real_dates_and_readable_kind(coop, tmp_path):
    _cash(coop, TransactionType.SAIDA, "20", "Energia")
    path = tmp_path / "gerencial.xlsx"
    start = TODAY - timedelta(days=1)
    coop.svcs.management_service.export(start, TODAY, path)
    book = openpyxl.load_workbook(path)
    summary = {row[0]: row[1:] for row in book["Resumo"].iter_rows(values_only=True)}
    assert [v.date() for v in summary["Período"]] == [start, TODAY]
    assert summary["Início anterior"][0].year == start.year - 1
    entry = list(book["Lançamentos"].iter_rows(values_only=True))[-1]
    assert entry[1].date() == TODAY
    assert entry[4] == "Saída"
    month = list(book["Evolução mensal"].iter_rows(values_only=True))[-1][0]
    assert re.fullmatch(r"[a-z]{3}/\d{4}", month)


def test_entry_without_category_has_one_name(coop, tmp_path, db_session):
    from sqlalchemy import text

    _cash(coop, TransactionType.SAIDA, "20", "Energia")
    db_session.execute(text("UPDATE financial_transactions SET category_id = NULL"))
    db_session.commit()
    names = set()
    view = FinanceView(coop.svcs.finance_service, coop.svcs.member_service)
    view.refresh()
    names.add(_cells(view.table)[0][3])
    names.add(coop.svcs.management_service.analyze(TODAY, TODAY).entries[0].category)
    path = tmp_path / "financeiro.xlsx"
    ReportService().export_financial_xlsx(TODAY, TODAY, path)
    sheet = openpyxl.load_workbook(path).active
    names.update(row[2] for row in sheet.iter_rows(values_only=True) if row[3] == "Energia")
    assert names == {"Sem categoria"}

    renderer = _Renderer()
    report = ReportService(pdf_renderer=renderer)
    report.generate_financial_statement_pdf(TODAY, TODAY, tmp_path / "f.pdf")
    assert "Sem categoria" in renderer.text


def test_unit_written_in_capitals_is_the_same_unit(coop, tmp_path, db_session):
    from sqlalchemy import text

    product = coop.product("Castanha")
    coop.harvest(product, "10")
    coop.harvest(product, "5")
    db_session.execute(text("UPDATE production_records SET unit = 'KG' WHERE quantity = 5"))
    db_session.commit()
    renderer = _Renderer()
    report = ReportService(pdf_renderer=renderer)
    report.generate_production_report_pdf(TODAY, TODAY, tmp_path / "p.pdf")
    assert re.search(r"\b15,00? kg", renderer.text), renderer.text
    report.generate_member_statement_pdf(coop.member, TODAY, TODAY, tmp_path / "e.pdf")
    assert re.search(r"\b15,00? kg", renderer.text), renderer.text
    path = tmp_path / "producao.xlsx"
    report.export_production_xlsx(TODAY, TODAY, path)
    total = list(openpyxl.load_workbook(path).active.iter_rows(values_only=True))[-1]
    assert (total[3], total[4]) == (15, "kg")


def test_billions_do_not_squeeze_the_bulletin(coop, tmp_path):
    normal, huge = _Renderer(), _Renderer()
    product = coop.product("Castanha")
    _sell_everything(coop, product, "10", "20")
    ReportService(pdf_renderer=normal).generate_economic_indicators_pdf(TODAY, TODAY, tmp_path / "n.pdf")
    coop.cost(product, "9999999999.99", CostCategory.INPUTS)
    ReportService(pdf_renderer=huge).generate_economic_indicators_pdf(TODAY, TODAY, tmp_path / "g.pdf")
    assert "font-size: 6pt" not in normal.html
    assert "font-size: 6pt" in huge.html


# --- Cooperados e Estoque: o código ordena como número ---------------------------------------------
def test_member_code_and_date_sort_by_value(coop):
    for code, day in (("100", date(2024, 1, 31)), ("9", date(2025, 2, 1)), ("F2", None), ("10", date(2023, 12, 5))):
        coop.svcs.member_service.create_member(
            MemberCreateDTO(name=f"Pessoa {code}", internal_code=code, admission_date=day)
        )
    view = MembersView(coop.svcs.member_service)
    view.refresh()  # já abre pelo código, do menor para o maior
    codes = [c for c in (row[0] for row in _cells(view.table)) if c in {"9", "10", "100", "F2"}]
    assert codes == ["9", "10", "100", "F2"]
    view.table.sortItems(5, Qt.SortOrder.AscendingOrder)
    days = [c for c in (row[5] for row in _cells(view.table)) if c in {"05/12/2023", "31/01/2024", "01/02/2025"}]
    assert days == ["05/12/2023", "31/01/2024", "01/02/2025"]


def test_product_code_sorts_as_number(coop):
    for code in ("10", "9", "100"):
        coop.svcs.product_service.create_product(ProductCreateDTO(name=f"P{code}", default_unit="kg", code=code))
    view = _inventory(coop)
    table = view.table_balances
    assert [row[0] for row in _cells(table)] == ["9", "10", "100"]


def test_allocation_column_is_not_cut(coop):
    coop.cost(None, "100", CostCategory.INDIRECT)
    view = CostsView(coop.svcs.cost_service, coop.svcs.product_service)
    view.refresh()
    text = view.table.item(0, 3).text()
    assert text == "Proporcional (Rateio)"
    assert view.table.columnWidth(3) > view.table.fontMetrics().horizontalAdvance(text)
