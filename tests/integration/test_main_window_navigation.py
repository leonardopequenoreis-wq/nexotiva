# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Janela principal: atalhos, alertas do painel, sessão que cai e gráfico pelo teclado."""

from __future__ import annotations

import os
from decimal import Decimal
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
)

from coopera.application.dtos import UserDTO  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.domain.value_objects import UserRole  # noqa: E402
from coopera.presentation.components import cash_chart as chart_module  # noqa: E402
from coopera.presentation.components.table_utils import elided_text_tooltip  # noqa: E402
from coopera.presentation.main_window import MainWindow  # noqa: E402
from tests.integration import test_refused_commands_leave_no_trace as scenario  # noqa: E402

w = scenario.w


@pytest.fixture
def window(w, monkeypatch):
    QApplication.instance() or QApplication([])
    opened: list[str] = []
    monkeypatch.setattr(QDialog, "exec", lambda dialog: opened.append(type(dialog).__name__) or QDialog.DialogCode.Rejected)
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda _p, title, *_a: opened.append(title))
    main = MainWindow(services=w.s)
    main.opened = opened
    yield main
    main.close()


def _as(role: UserRole) -> None:
    SessionContext.set_current_user(UserDTO(id="u", username="u.teste", full_name="U", role=role, is_active=True))


def test_new_record_shortcut_opens_the_form_of_each_screen(window):
    expected = {
        "members": "MemberDialog", "production": "ProductionDialog", "finance": "TransactionDialog", "sales": "SaleDialog",
        "receiving": "_ProposalDialog", "costs": "CostDialog", "inventory": "InventoryDialog", "audit": None,
    }
    for view, dialog in expected.items():
        window._on_navigate(view)
        window.opened.clear()
        window._trigger_new_in_active_view()
        window._refresh_active_view()
        assert window.opened == ([dialog] if dialog else []), view


def test_shortcuts_do_nothing_without_a_session_or_permission(window):
    window._on_navigate("members")
    _as(UserRole.CONSULTA)
    before = scenario._counts()
    for shortcut in (window._quick_new_member, window._quick_new_transaction, window._quick_backup):
        shortcut()
    window._open_delivery_from_production(SimpleNamespace())
    SessionContext.clear()
    window._trigger_new_in_active_view()
    window._refresh_active_view()
    assert window.opened == [] and scenario._counts() == before


def test_dashboard_shortcuts_go_to_the_right_screen(window):
    window._quick_new_member()
    assert window.stack.currentWidget() is window.view_members and window.opened == ["MemberDialog"]
    window._quick_new_transaction()
    assert window.stack.currentWidget() is window.view_finance and window.opened[-1] == "TransactionDialog"
    window._navigate_to_target("inventory", 1)
    assert window.stack.currentWidget() is window.view_inventory and window.view_inventory.tabs.currentIndex() == 1
    window._navigate_to_target("sales", -1)
    window._navigate_to_target("sales", 99)
    assert window.stack.currentWidget() is window.view_sales
    window._navigate_to_target("não existe")
    assert window.stack.currentWidget() is window.view_sales


def test_quick_copy_tells_when_nothing_is_needed(window, monkeypatch):
    monkeypatch.setattr(window.backup_service, "create_auto_backup_if_stale", lambda: None)
    window._quick_backup()
    assert window.opened == ["Backup em Dia"]


def test_leaving_asks_first_and_comes_back_to_the_login(window, monkeypatch):
    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: answers.pop(0))
    logins = []
    monkeypatch.setattr(window, "authenticate_and_initialize", lambda: logins.append(True) or len(logins) == 1)
    window.show()
    window._handle_logout()
    assert SessionContext.is_authenticated() and logins == []
    window._handle_logout()
    assert logins == [True] and window.isVisible()  # entrou de novo
    window._handle_logout()
    assert not window.isVisible()  # desistiu do login


def test_lost_session_sends_back_to_the_login_only_once(window, monkeypatch):
    logins = []
    monkeypatch.setattr(window, "authenticate_and_initialize", lambda: logins.append(True) or True)
    window.show()
    SessionContext.clear()
    window._on_navigate("members")
    assert window.opened == ["Sessão indisponível"] and logins == [True] and window.isVisible()
    window._reauthenticating = True
    window._handle_session_locked()
    window._handle_restore_completed()
    assert logins == [True]
    window._reauthenticating = False
    monkeypatch.setattr(window, "authenticate_and_initialize", lambda: False)
    window._on_navigate("members")
    assert not window.isVisible()


@pytest.mark.parametrize("status", ["UNINITIALIZED", "INCONSISTENT", "READY"])
def test_window_does_not_open_without_someone_who_can_manage_it(window, monkeypatch, status):
    monkeypatch.setattr(window.auth_service, "check_system_initialization_status", lambda: status)
    SessionContext.clear()
    assert window.authenticate_and_initialize() is False
    assert not SessionContext.is_authenticated() and window.opened


def test_cash_chart_works_with_the_keyboard_and_the_mouse(window):
    chart = window.view_management.findChild(type(next(
        c for c in vars(chart_module).values() if isinstance(c, type) and hasattr(c, "month_selected")
    )())) or next(c for c in vars(chart_module).values() if isinstance(c, type) and hasattr(c, "month_selected"))()
    chosen = []
    chart.month_selected.connect(chosen.append)
    chart.set_points(())
    QTest.keyClick(chart, Qt.Key.Key_Right)
    assert chosen == []
    points = tuple(
        SimpleNamespace(month=f"2026-{m:02d}", income=Decimal(m), expenses=Decimal(1), net=Decimal(m - 1)) for m in (10, 11, 12)
    )
    chart.set_points(points)
    chart.resize(400, 220)
    for key in (Qt.Key.Key_End, Qt.Key.Key_Right, Qt.Key.Key_Left, Qt.Key.Key_Home, Qt.Key.Key_Left):
        QTest.keyClick(chart, key)
    assert chosen == ["2026-12", "2026-12", "2026-11", "2026-10", "2026-10"]
    QTest.keyClick(chart, Qt.Key.Key_A)
    QTest.mouseClick(chart, Qt.MouseButton.LeftButton, pos=QPoint(385, 100))
    QTest.mouseClick(chart, Qt.MouseButton.LeftButton, pos=QPoint(2, 100))
    assert chosen[5:] == ["2026-12"]
    assert not chart.grab().isNull()


def test_only_text_that_is_cut_gets_a_tooltip(window):
    table = QTableWidget(1, 3)
    long = "Cooperativa Agroextrativista dos Produtores Familiares do Alto Rio"
    for column, text in enumerate((long, "Ana", "")):
        table.setItem(0, column, QTableWidgetItem(text))
        table.setColumnWidth(column, 90)
    tips = [elided_text_tooltip(table, table.model().index(0, column)) for column in range(3)]
    assert tips == [long, None, None]
    table.item(0, 0).setToolTip("dica própria")
    assert elided_text_tooltip(table, table.model().index(0, 0)) is None
