# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A escolha na tabela acompanha o registro quando a lista muda, e a ação diz de quem ele é (25/12/2026)."""

from __future__ import annotations

import os
from datetime import timedelta
from decimal import Decimal

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import (
    QApplication,
    QInputDialog,
    QLabel,
    QMessageBox,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
)

from coopera.application import dtos as d
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import TitleOriginType, TitleStatus, TitleType, TransactionType
from coopera.presentation.components.table_utils import same_record_selected
from coopera.presentation.main_window import MainWindow
from coopera.presentation.views import titles_panel
from coopera.presentation.views.custody_authorizations_panel import CustodyAuthorizationsPanel
from coopera.presentation.views.dashboard_view import DashboardView
from coopera.presentation.views.finance_view import FinanceView
from tests.integration.test_member_identity import DAY, NAME, twins  # noqa: F401


@pytest.fixture(autouse=True)
def _no_dialogs(monkeypatch):
    for kind in ("warning", "critical", "information"):
        monkeypatch.setattr(QMessageBox, kind, lambda *a, _k=kind: pytest.fail(f"{_k}: {a[1:]}"))


def _fill(table: QTableWidget, ids) -> None:
    table.setRowCount(len(ids))
    for row, record in enumerate(ids):
        item = QTableWidgetItem(str(record))
        item.setData(Qt.ItemDataRole.UserRole, record)
        table.setItem(row, 0, item)


@pytest.mark.parametrize(
    ("after", "row"), [(["x", "a", "b", "c"], 2), (["b"], 0), (["a", "c"], -1), ([], -1), (["a", "b", "c"], 1)])
def test_the_choice_moves_with_the_record_or_ends(twins, after, row):  # noqa: F811
    table = QTableWidget(0, 1)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    _fill(table, ["a", "b", "c"])
    table.selectRow(1)
    with same_record_selected(table):
        _fill(table, after)
    assert table.currentRow() == row
    assert [index.row() for index in table.selectionModel().selectedRows()] == ([row] if row >= 0 else [])


def _release(twins, member, day, quantity="10"):  # noqa: F811
    return twins.svcs.custody_authorization_service.authorize_release(d.CustodyAuthorizationCreateDTO(
        f"cmd-{member.id}-{day}", member.id, twins.product.id, Decimal(quantity), day, "Termo"))


def test_a_newer_release_does_not_take_the_place_of_the_chosen_one(twins, monkeypatch):  # noqa: F811
    svcs = twins.svcs
    twins.deliver(twins.first)
    twins.deliver(twins.second)
    chosen = _release(twins, twins.first, DAY)
    panel = CustodyAuthorizationsPanel(
        svcs.custody_authorization_service, svcs.member_service, svcs.product_service,
        price_fixation_service=svcs.price_fixation_service)
    panel.refresh()
    panel.table.selectRow(0)
    _release(twins, twins.second, DAY + timedelta(days=1))
    panel.refresh()
    assert panel.table.currentRow() == 1 and panel._selected_auth().id == chosen.id
    asked = []
    monkeypatch.setattr(QInputDialog, "getText", lambda _p, _t, text, *a: (asked.append(text), ("engano", True))[1])
    panel.revoke_selected()
    labels = svcs.member_service.member_labels()
    shown = " ".join(asked[0].split())
    assert labels[twins.first.id] in shown and labels[twins.second.id] not in shown
    assert "10,0 kg de Mel" in shown and DAY.strftime("%d/%m/%Y") in shown
    status = {row.id: row.status for row in svcs.custody_authorization_service.list_authorizations()}
    assert status[chosen.id] == "REVOKED" and list(status.values()).count("ACTIVE") == 1
    panel.close()


def test_a_paid_title_leaves_the_list_without_choosing_the_next_person(twins, monkeypatch):  # noqa: F811
    svcs = twins.svcs
    made = {}
    for member, amount in ((twins.first, "300"), (twins.second, "200")):
        (made[member.id],) = svcs.title_service.create_title(d.FinancialTitleCreateDTO(
            TitleType.PAYABLE, DAY, DAY, Decimal(amount), TitleOriginType.MANUAL, "Mel", member_id=member.id))
    panel = titles_panel.TitlesPanel(svcs.title_service, svcs.member_service)
    panel.status_combo.setCurrentIndex(panel.status_combo.findData(TitleStatus.OPEN))
    panel.refresh()
    panel.table.selectRow(0)
    first = panel._get_selected_title()
    svcs.title_service.settle_title(d.FinancialTitleSettlementCreateDTO(first.id, "cmd-1", DAY, first.original_amount))
    panel.refresh()
    assert panel.table.rowCount() == 1 and panel._get_selected_title() is None
    assert not panel.btn_cancel_title.isEnabled() and not panel.btn_settle.isEnabled()
    # O cancelamento diz o valor e de quem é.
    asked = []
    monkeypatch.setattr(QInputDialog, "getText", lambda _p, _t, text, *a: (asked.append(text), ("", False))[1])
    panel.table.selectRow(0)
    other = panel._get_selected_title()
    panel.cancel_selected_title()
    shown = " ".join(asked[0].split())
    assert svcs.member_service.member_labels()[other.member_id] in shown and "R$" in shown
    panel.close()


def test_the_payment_window_never_denies_a_link_that_exists(twins, monkeypatch):  # noqa: F811
    svcs = twins.svcs
    svcs.title_service.create_title(d.FinancialTitleCreateDTO(
        TitleType.PAYABLE, DAY, DAY, Decimal(10), TitleOriginType.MANUAL, "Mel", member_id=twins.first.id))
    panel = titles_panel.TitlesPanel(svcs.title_service, svcs.member_service)

    def broken():
        raise RuntimeError("leitura")

    monkeypatch.setattr(svcs.member_service, "member_labels", broken)
    panel.refresh()
    panel.table.selectRow(0)
    seen = []
    monkeypatch.setattr(
        titles_panel.SettleTitleDialog, "exec",
        lambda dialog: seen.append(" ".join(label.text() for label in dialog.findChildren(QLabel))))
    panel.open_settle_dialog()
    assert "não foi possível identificar o cooperado" in seen[0] and twins.first.id[:8] in seen[0]
    assert "nenhum cooperado vinculado" not in seen[0]
    panel.close()


def test_the_choice_of_a_cash_entry_moves_too(twins):  # noqa: F811
    svcs = twins.svcs
    svcs.finance_service.record_transaction(d.TransactionCreateDTO(DAY, "Frete", "10", TransactionType.SAIDA))
    view = FinanceView(svcs.finance_service, svcs.member_service)
    view.refresh()
    view.table.selectRow(0)
    svcs.finance_service.record_transaction(
        d.TransactionCreateDTO(DAY + timedelta(days=1), "Diesel", "20", TransactionType.SAIDA))
    view.refresh()
    assert view.table.rowCount() == 2 and view.current_transactions[view.table.currentRow()].description == "Frete"
    view.close()


def test_the_dashboard_knows_the_namesake_outside_the_recent_list(twins):  # noqa: F811
    svcs = twins.svcs
    for number in range(4):
        svcs.member_service.create_member(d.MemberCreateDTO(f"Cooperada {number}", community="Moju"))
    view = DashboardView(svcs.dashboard_service)
    view.refresh()
    shown = [view.mem_table.item(row, 0).text() for row in range(view.mem_table.rowCount())]
    (repeated,) = [text for text in shown if text.startswith(NAME)]  # o outro ficou fora dos cinco
    assert repeated in svcs.member_service.member_labels().values() and repeated != NAME
    view.close()


def _drawn(table: QTableWidget, row: int, column: int) -> str:
    """O que a célula desenha na largura atual da coluna, e não o texto guardado nela."""
    index = table.model().index(row, column)
    option = QStyleOptionViewItem()
    option.rect, option.fontMetrics = table.visualRect(index), table.fontMetrics()
    return table.itemDelegateForIndex(index).shown_text(option, index.data())


def test_two_namesakes_are_drawn_differently_in_a_narrow_window(twins):  # noqa: F811
    """Os textos já eram diferentes, mas a coluna cortava o fim, e as linhas apareciam iguais na tela."""
    svcs = twins.svcs
    for member in (twins.first, twins.second):
        twins.deliver(member)
        _release(twins, member, DAY)
        svcs.title_service.create_title(d.FinancialTitleCreateDTO(
            TitleType.PAYABLE, DAY, DAY, Decimal(100), TitleOriginType.MANUAL, "Mel", member_id=member.id))
    window = MainWindow(services=svcs)
    window._warn_storage_exposure = lambda: None
    window.set_authenticated_operator(SessionContext.get_current_user())
    window.resize(980, 620)
    window.show()
    try:
        window._on_navigate("finance")
        window.view_finance.tabs.setCurrentWidget(window.view_finance.titles_panel)
        titles = window.view_finance.titles_panel.table
        window._on_navigate("inventory")
        custody = window.view_inventory.custody_panel.table
        window.view_inventory.tabs.setCurrentIndex(2)
        QApplication.processEvents()
        for table, column in ((titles, 3), (custody, 1)):
            shown = [_drawn(table, row, column) for row in range(table.rowCount())]
            assert len(shown) == 2 and shown[0] != shown[1], shown
            assert all(text.startswith(NAME[:4]) and "[CPF •••" in text for text in shown), shown
            table.viewport().grab()  # desenha de verdade
    finally:
        window.close()


def test_what_the_screen_reader_says_includes_the_person(twins):  # noqa: F811
    (title,) = twins.svcs.title_service.create_title(d.FinancialTitleCreateDTO(
        TitleType.PAYABLE, DAY, DAY, Decimal(10), TitleOriginType.MANUAL, "Mel", member_id=twins.first.id))
    dialog = titles_panel.SettleTitleDialog(twins.svcs.title_service, title, party="João (Vila Nova)")
    spoken = QAccessible.queryAccessibleInterface(dialog.party_label).text(QAccessible.Text.Name)
    assert "Quem recebe: João (Vila Nova)" in spoken
    dialog.close()
