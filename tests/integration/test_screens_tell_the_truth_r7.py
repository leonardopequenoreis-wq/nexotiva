# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A tela diz se gravou e se conseguiu ler (22/12/2026).

O banco falha de propósito: na leitura logo depois de gravar, na leitura ao abrir a tela ou na gravação.
"""

import ast
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QInputDialog,
    QLineEdit,
    QMessageBox,
)
from sqlalchemy import event, func, select

from coopera.application import dtos as d
from coopera.domain.value_objects import (
    AllocationMethod,
    BuyerType,
    CostCategory,
    MovementType,
    PaymentMethod,
    TransactionType,
    UserRole,
)
from coopera.infrastructure.database import models as m
from coopera.infrastructure.database.connection import get_db_session
from coopera.presentation.components import screen_feedback
from coopera.presentation.components.stat_card import StatCard
from coopera.presentation.components.status_banner import StatusBanner
from coopera.presentation.main_window import MainWindow
from coopera.presentation.views import (
    costs_view,
    finance_view,
    inventory_view,
    members_view,
    production_view,
    products_view,
    sales_view,
    users_view,
)
from tests.integration import test_refused_commands_leave_no_trace as scenario
from tests.open_tabs import open_every_tab

w = scenario.w
D = Decimal
TODAY = date.today()
SAVED = "Gravado. A tela não pôde ser atualizada."
NOTHING = "Nada foi gravado. Tente de novo."


class _Fault:
    """Erro de disco nos comandos escolhidos."""

    def __init__(self, engine):
        self.reads = self.writes = self.after_commit = self._wrote = False
        event.listen(engine, "before_cursor_execute", self._execute)
        event.listen(engine, "commit", self._commit)

    def _commit(self, _conn):
        self.reads = self.reads or (self.after_commit and self._wrote)

    def _execute(self, _conn, _cursor, statement, *_rest):
        verb = statement.split(None, 1)[0].upper()
        if (verb == "SELECT" and self.reads) or (verb in ("BEGIN", "INSERT", "UPDATE", "DELETE") and self.writes):
            raise sqlite3.OperationalError("disk I/O error")
        self._wrote = self._wrote or (self.after_commit and verb == "INSERT")

    def off(self):
        self.reads = self.writes = self.after_commit = self._wrote = False


@pytest.fixture
def ui(w, test_engine, monkeypatch):
    app = QApplication.instance() or QApplication([])
    messages: list[str] = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda _p, _t, text, *_a: messages.append(text))
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    window = MainWindow(services=w.s)
    fault = _Fault(test_engine)
    yield SimpleNamespace(window=window, messages=messages, fault=fault, w=w, app=app, patch=monkeypatch)
    fault.off()
    window.close()


def _count(model) -> int:
    with get_db_session() as session:
        return session.scalar(select(func.count()).select_from(model))


def _form(ui, module, name, **attributes):
    """Troca o formulário por um que a pessoa confirma até quatro vezes seguidas."""
    form = SimpleNamespace(confirmed=0, reason_input=QLineEdit("Digitei errado"), **attributes)

    def _exec():
        form.confirmed += 1
        return QDialog.DialogCode.Accepted if form.confirmed <= 4 else QDialog.DialogCode.Rejected

    form.exec = _exec
    factory = lambda *_a, **_k: form  # noqa: E731
    factory.DialogCode = QDialog.DialogCode
    ui.patch.setattr(module, name, factory)
    return form


def _sale(ui):
    dto = d.SaleCreateDTO(ui.w.buyer.id, TODAY, [d.SaleItemCreateDTO(ui.w.cocoa.id, D("3"), "kg", D("5"))])
    form = _form(ui, sales_view, "SaleDialog", get_create_dto=lambda: dto, saved=lambda: None, in_parts_check=QCheckBox())
    return "sales", form, ui.window.view_sales._open_new_sale_dialog, m.SaleModel


def _cash(ui):
    dto = d.TransactionCreateDTO(TODAY, "Doação", D("12"), TransactionType.ENTRADA, member_id=ui.w.member.id)
    form = _form(ui, finance_view, "TransactionDialog", get_dto=lambda: dto)
    return "finance", form, ui.window.view_finance.open_new_transaction_dialog, m.FinancialTransactionModel


def _harvest(ui):
    dto = d.ProductionRecordCreateDTO(TODAY, ui.w.member.id, ui.w.cocoa.id, D("7"), "kg", unit_price=D("2"))
    form = _form(ui, production_view, "ProductionDialog", get_dto=lambda: dto)
    return "production", form, ui.window.view_production.open_new_production_dialog, m.ProductionRecordModel


def _cost(ui):
    dto = d.ProductionCostCreateDTO(
        cost_date=TODAY, description="Frete", category=CostCategory.TRANSPORT, amount=D("70"),
        allocation_method=AllocationMethod.DIRECT, product_id=ui.w.cocoa.id,
    )
    form = _form(ui, costs_view, "CostDialog", result_create=dto)
    return "costs", form, ui.window.view_costs._open_new_cost_dialog, m.ProductionCostModel


def _stock(ui):
    dto = d.InventoryMovementCreateDTO(ui.w.cocoa.id, MovementType.ENTRY_INVENTORY_ADJUSTMENT, D("4"), "kg", notes="Ajuste", movement_date=TODAY)
    form = _form(ui, inventory_view, "InventoryDialog", get_create_dto=lambda: dto)
    return "inventory", form, ui.window.view_inventory._open_adjustment_dialog, m.InventoryMovementModel


def _member(ui):
    form = _form(ui, members_view, "MemberDialog", get_create_dto=lambda: d.MemberCreateDTO(name="Caio"))
    return "members", form, ui.window.view_members.open_new_member_dialog, m.MemberModel


def _buyer(ui):
    dto = d.BuyerCreateDTO("Feira Nova", BuyerType.INSTITUCIONAL)
    form = _form(ui, sales_view, "BuyerDialog", get_create_dto=lambda: dto)
    return "sales", form, ui.window.view_sales._open_new_buyer, m.BuyerModel


def _user(ui):
    dto = d.UserCreateDTO(username="novo", full_name="Nova Pessoa", password="senha-segura-12345", role=UserRole.CONSULTA)
    form = _form(
        ui, users_view, "UserFormDialog", result_create_dto=dto, findChildren=lambda _t: [], deleteLater=lambda: None
    )
    return "users", form, ui.window.view_users._create_user, m.UserModel


def _product(ui):
    view = products_view.ProductsView(ui.w.s.product_service, ui.window)
    dto = d.ProductCreateDTO(name="Cupuaçu")
    form = _form(ui, products_view, "ProductDialog", get_create_dto=lambda: dto)
    return "production", form, view.open_new_product_dialog, m.ProductModel


CREATE = [_sale, _cash, _harvest, _cost, _stock, _member, _buyer, _user, _product]


@pytest.mark.parametrize("action", CREATE)
def test_saved_but_not_reloaded_is_never_saved_twice(ui, action):
    key, form, run, model = action(ui)
    ui.window._on_navigate(key)
    before = _count(model)
    ui.messages.clear()
    ui.fault.after_commit = True
    run()
    ui.fault.off()
    assert form.confirmed == 1
    assert _count(model) == before + 1
    assert any(SAVED in text for text in ui.messages)
    assert not any("Nada foi gravado" in text or "disk I/O" in text for text in ui.messages)


@pytest.mark.parametrize("action", CREATE)
def test_not_saved_says_so_without_technical_text(ui, action):
    key, form, run, model = action(ui)
    ui.window._on_navigate(key)
    before = _count(model)
    ui.messages.clear()
    ui.fault.writes = True
    run()
    ui.fault.off()
    assert form.confirmed == 5  # o formulário volta preenchido até a pessoa desistir
    assert _count(model) == before
    assert ui.messages and all(NOTHING in text and "disk I/O" not in text for text in ui.messages)


def _payment_dialog(ui, amount):
    seen = []

    def _exec(dialog):
        seen.append(dialog)
        if len(seen) > 4:
            return QDialog.DialogCode.Rejected
        field = next(e for e in dialog.findChildren(QLineEdit) if e.accessibleName().startswith("Valor recebido"))
        field.setText(amount)
        return QDialog.DialogCode.Accepted

    ui.patch.setattr(QDialog, "exec", _exec)
    return seen


def test_receiving_a_sale_payment_is_never_saved_twice(ui):
    view = ui.window.view_sales
    ui.window.view_sales.period_combo.choose_silently(all_history=True)  # as vendas do teste têm data fixa ou antiga
    ui.window._on_navigate("sales")
    view.table.selectRow(next(i for i, s in enumerate(view.current_sales) if s.id == ui.w.sale.id))
    seen = _payment_dialog(ui, "15,00")
    ui.messages.clear()
    ui.fault.after_commit = True
    view._open_register_payment_dialog()
    ui.fault.off()
    assert len(seen) == 1
    assert ui.w.s.sale_service.get_sale_payment_progress(ui.w.sale.id)[0] == D("15.00")
    assert any(SAVED in text for text in ui.messages)


def _cash_row(ui):
    tx = ui.w.s.finance_service.record_transaction(
        d.TransactionCreateDTO(TODAY, "Conta de luz", D("900"), TransactionType.SAIDA, payment_method=PaymentMethod.PIX)
    )
    ui.window._on_navigate("finance")
    view = ui.window.view_finance
    view.table.setCurrentCell(next(i for i, t in enumerate(view.current_transactions) if t.id == tx.id), 0)
    dto = d.TransactionCreateDTO(TODAY, "Conta de luz", D("90"), TransactionType.SAIDA, payment_method=PaymentMethod.PIX)
    _form(ui, finance_view, "TransactionDialog", get_dto=lambda: dto)
    return view


def _harvest_row(ui):
    dto = d.ProductionRecordCreateDTO(TODAY, ui.w.member.id, ui.w.cocoa.id, D("900"), "kg", unit_price=D("2"))
    ui.w.s.production_service.record_production(dto)
    ui.window._on_navigate("production")
    view = ui.window.view_production
    view.table.selectRow(0)
    fixed = d.ProductionRecordCreateDTO(TODAY, ui.w.member.id, ui.w.cocoa.id, D("90"), "kg", unit_price=D("2"))
    _form(ui, production_view, "ProductionDialog", get_dto=lambda: fixed)
    return view


@pytest.mark.parametrize("row", [_cash_row, _harvest_row])
@pytest.mark.parametrize("action", ["correct_selected", "annul_selected"])
@pytest.mark.parametrize("saves", [True, False])
def test_correcting_and_annulling_tell_what_happened(ui, row, action, saves):
    view = row(ui)
    ui.patch.setattr(QInputDialog, "exec", lambda _s: QDialog.DialogCode.Accepted)
    ui.patch.setattr(QInputDialog, "textValue", lambda _s: "Digitei errado")
    ui.messages.clear()
    if saves:
        ui.fault.after_commit = True
    else:
        ui.fault.writes = True
    getattr(view, action)()
    ui.fault.off()
    expected = SAVED if saves else NOTHING
    assert ui.messages and all(expected in text and "disk I/O" not in text for text in ui.messages)


def _cards(view):
    return {c._title: c.raw_value for c in view.findChildren(StatCard)}


def _banner(view):
    return [b._text_label.text() for b in view.findChildren(StatusBanner) if b.property("loadFailure") and not b.isHidden()]


SCREENS = ["dashboard", "management", "members", "production", "receiving", "finance", "sales", "inventory", "costs",
           "economic", "reports", "audit", "users"]


@pytest.mark.parametrize("key", SCREENS)
def test_a_screen_that_cannot_read_shows_a_notice_and_no_number(ui, key, caplog):
    ui.w.s.product_service.product_repo.session.rollback()
    ui.window._on_navigate(key)
    view = ui.window.stack.currentWidget()
    has_tabs = getattr(view, "tabs", None) is not None
    if has_tabs:
        open_every_tab(view)
    right = _cards(view)
    assert _banner(view) == []
    ui.fault.reads = True
    caplog.clear()
    ui.window._on_navigate(key)
    ui.fault.off()
    assert _banner(view) and "Não foi possível" in _banner(view)[0]
    assert "disk I/O" not in " ".join(_banner(view) + ui.messages)
    assert set(_cards(view).values()) <= {"—"}
    assert any(r.exc_info for r in caplog.records)
    # Voltou a ler: o aviso sai e os números voltam, com os mesmos textos de antes.
    ui.window._on_navigate(key)
    if has_tabs:
        open_every_tab(view)
    assert _banner(view) == [] and _cards(view) == right


def test_changing_a_filter_that_cannot_read_does_not_keep_the_old_number(ui):
    ui.w.s.finance_service.record_transaction(d.TransactionCreateDTO(TODAY, "Doação", D("12"), TransactionType.ENTRADA))
    ui.window._on_navigate("finance")
    view = ui.window.view_finance
    assert view.card_income.raw_value == "R$ 12,00"
    ui.fault.reads = True
    view.month_combo.setCurrentIndex((view.month_combo.currentIndex() + 1) % 12)
    ui.fault.off()
    assert view.card_income.raw_value == "—" and view.table.rowCount() == 0 and _banner(view)


def test_titles_say_when_the_sales_to_receive_could_not_be_read(ui, caplog):
    ui.window._on_navigate("finance")
    panel = ui.window.view_finance.titles_panel
    ui.patch.setattr(panel.title_service, "list_sale_receivables", lambda: 1 / 0)
    panel.refresh()
    assert _banner(panel) and panel.card_receivable.raw_value == "—"
    assert any(r.exc_info for r in caplog.records)
    ui.patch.undo()


def test_dashboard_says_the_alerts_could_not_be_checked(ui, caplog):
    ui.patch.setattr(ui.window.dashboard_service, "get_actionable_alerts", lambda: 1 / 0)
    ui.window._on_navigate("dashboard")
    view = ui.window.view_dashboard
    assert "Não foi possível verificar os alertas" in view.alerts_label.text()
    assert not view.alerts_box.isHidden()
    assert any(r.exc_info for r in caplog.records)


def test_reversing_a_payment_that_was_not_saved_says_so(ui):
    from coopera.presentation.dialogs import sale_payments_dialog as module

    ui.w.s.sale_service.register_sale_payment(ui.w.sale.id, payment_date=TODAY, received_amount=D("10"))
    dialog = module.SalePaymentsDialog(ui.w.s.sale_service, ui.w.s.sale_service.get_sale(ui.w.sale.id))
    dialog.table.setCurrentCell(0, 0)
    reason = SimpleNamespace(exec=lambda: QDialog.DialogCode.Accepted, reason="Cheque voltou", receipt="")
    ui.patch.setattr(module, "ReasonDialog", lambda *_a, **_k: reason)
    ui.messages.clear()
    ui.fault.writes = True
    dialog.btn_reverse.click()
    ui.fault.off()
    assert len(ui.messages) == 1 and NOTHING in ui.messages[0]
    assert not dialog.changed


def test_registering_a_delivery_that_was_not_saved_says_so(ui):
    from coopera.presentation.views.receiving_view import _ProposalDialog

    dialog = _ProposalDialog(ui.window.view_receiving)
    dialog.member.setCurrentIndex(dialog.member.findData(ui.w.member.id))
    dialog.origin.setCurrentIndex(dialog.origin.findData(ui.w.origin.id))
    products = [dialog.product.itemData(i) for i in range(dialog.product.count())]
    dialog.product.setCurrentIndex(next(i for i, p in enumerate(products) if p and p[0] == ui.w.cocoa.id))
    dialog.gross.setText("33")
    ui.messages.clear()
    ui.fault.writes = True
    dialog.action_btn.click()
    ui.fault.off()
    assert len(ui.messages) == 1 and NOTHING in ui.messages[0]
    assert dialog.result() == 0  # continua aberto, com o que foi digitado


def test_contracts_refresh_after_registering_a_delivery(ui, monkeypatch):
    ui.window.view_sales.period_combo.choose_silently(all_history=True)  # as vendas do teste têm data fixa ou antiga
    ui.window._on_navigate("sales")
    view = ui.window.view_sales
    calls = []
    view.tabs.setCurrentWidget(view.contracts_panel)  # já lida antes da entrega
    view.tabs.setCurrentIndex(0)
    monkeypatch.setitem(view._lazy._loaders, view.contracts_panel, lambda: calls.append(True))
    monkeypatch.setattr(QDialog, "exec", lambda _d: QDialog.DialogCode.Accepted)
    view.table.selectRow(next(i for i, s in enumerate(view.current_sales) if s.id == ui.w.sale.id))
    view.open_deliveries_dialog()
    view.tabs.setCurrentWidget(view.contracts_panel)
    assert calls


def test_sale_asks_about_an_item_typed_but_not_added(ui, monkeypatch):
    from coopera.presentation.dialogs.sale_dialog import SaleDialog

    s = ui.w.s
    dialog = SaleDialog(s.buyer_service.list_buyers(), s.product_service.list_products(include_inactive=False))
    for combo, wanted in ((dialog.buyer_combo, ui.w.buyer.id), (dialog.prod_combo, ui.w.cocoa.id)):
        combo.setCurrentIndex(next(i for i in range(combo.count()) if getattr(combo.itemData(i), "id", None) == wanted))
    dialog.qty_input.setText("1")
    dialog.price_input.setText("5")
    dialog.add_item_btn.click()
    dialog.qty_input.setText("2")
    dialog.price_input.setText("100")
    asked, answers = [], [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(QMessageBox, "question", lambda _p, _t, text, *_a: asked.append(text) or answers.pop(0))
    dialog.save_btn.click()
    assert len(asked) == 1 and "não foi adicionado" in asked[0] and dialog.result() == 0
    answers[:] = [QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Yes]
    dialog.save_btn.click()
    assert dialog.result() == QDialog.DialogCode.Accepted and len(dialog.items_data) == 1


def test_management_forgets_the_period_of_the_previous_user(ui):
    ui.window._on_navigate("management")
    view = ui.window.view_management
    first = (view.start.date(), view.end.date())
    view.start.setDate(view.start.date().addMonths(-5))
    view.end.setDate(view.end.date().addDays(-3))
    ui.window._clear_session_state()
    assert (view.start.date(), view.end.date()) == first and view.status.text() == ""


def test_reports_say_when_the_members_could_not_be_read(ui):
    ui.patch.setattr(ui.window.member_service, "list_members", lambda **_k: 1 / 0)
    ui.window._on_navigate("reports")
    assert _banner(ui.window.view_reports)


def _shows_raw_error(handler):
    """O texto da exceção vai direto para uma caixa de mensagem (``str(exc)`` ou ``f"{exc}"``)?"""
    for call in ast.walk(handler):
        if not (isinstance(call, ast.Call) and ast.unparse(call.func).startswith("QMessageBox.")):
            continue
        for arg in call.args:
            parts = arg.values if isinstance(arg, ast.JoinedStr) else [arg]
            texts = {ast.unparse(p.value if isinstance(p, ast.FormattedValue) else p) for p in parts}
            if texts & {handler.name, f"str({handler.name})"}:
                return True
    return False


def test_no_window_shows_the_technical_text_of_an_unexpected_error():
    """Só recusa de regra mostra o próprio texto; falha inesperada passa por ``screen_feedback``."""
    found = []
    for path in sorted(Path(screen_feedback.__file__).parents[1].rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ExceptHandler) and node.name and ast.unparse(node.type) == "Exception":
                if _shows_raw_error(node):
                    found.append(f"{path.name}:{node.lineno}")
    assert found == []


def test_field_refusal_keeps_its_own_words(monkeypatch):
    shown = []
    monkeypatch.setattr(screen_feedback.QMessageBox, "warning", lambda *a: shown.append(a[2]))
    monkeypatch.setattr(screen_feedback.QMessageBox, "critical", lambda *a: shown.append(a[2]))
    for error in (ValueError("Quantidade inválida."), RuntimeError("database is locked [SQL: BEGIN]")):
        try:
            raise error
        except Exception:
            assert screen_feedback.report_failure(None, screen_feedback.SaveWatch()) is False
    assert shown == ["Quantidade inválida.", screen_feedback.NOT_SAVED]
