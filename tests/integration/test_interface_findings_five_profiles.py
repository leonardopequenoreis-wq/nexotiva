# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Achados 12, 14, 15, 16 e 18 do teste com cinco perfis e duas estações (25/12/2026)."""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox, QTableWidget, QTabWidget

from coopera.application import dtos as d
from coopera.application.report_service import _format_quantity
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    BuyerType,
    MovementType,
    TitleOriginType,
    TransactionType,
    UserRole,
)
from coopera.presentation.dialogs.buyer_dialog import BuyerDialog
from coopera.presentation.main_window import MainWindow
from coopera.presentation.views.finance_view import FinanceView
from coopera.presentation.views.logistics_panel import CompleteScheduleDialog
from coopera.presentation.views.sync_view import SyncView
from coopera.utils.validators import parse_quantity
from tests.integration import test_refused_commands_leave_no_trace as scenario

DAY = scenario.DAY
w = scenario.w


@pytest.fixture(autouse=True)
def _app(monkeypatch):
    app = QApplication.instance() or QApplication([])

    def unexpected(_parent, title, text, *_a):
        pytest.fail(f"aviso inesperado: {title}: {text}")

    for kind in ("warning", "critical", "information"):  # um aviso aberto deixaria o teste parado
        monkeypatch.setattr(QMessageBox, kind, unexpected)
    return app


# --- 15: sair com uma linha selecionada -----------------------------------------------------------

def _enter(window: MainWindow) -> None:
    user = d.UserDTO(id="admin", username="ana.admin", full_name="Ana", role=UserRole.ADMINISTRADOR)
    window._warn_storage_exposure = lambda: None
    window.set_authenticated_operator(user)


def _select_first_rows(window: MainWindow) -> list[str]:
    """Abre cada tela e cada aba, e seleciona a primeira linha de cada tabela preenchida."""
    chosen = []
    for key, button in window.sidebar.buttons.items():
        if button.isHidden():
            continue
        window._on_navigate(key)
        screen = window.stack.currentWidget()
        for tabs in screen.findChildren(QTabWidget):
            for index in range(tabs.count()):
                tabs.setCurrentIndex(index)
        for table in screen.findChildren(QTableWidget):
            if table.rowCount():
                table.selectRow(0)
                chosen.append(f"{key}: {table.accessibleName()}")
    return chosen


def test_leaving_with_rows_selected_asks_the_base_for_nothing(w, monkeypatch):
    settlement = next(t for t in w.s.title_service.list_titles() if t.origin_type == TitleOriginType.MEMBER_SETTLEMENT)
    w.s.contribution_service.retain_in_settlement(
        command_id=scenario.cmd(), assessment_id=w.assessment.id, payable_title_id=settlement.id, retention_date=DAY)
    errors: list[str] = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, exc, _tb: errors.append(f"{kind.__name__}: {exc}"))
    window = MainWindow(services=w.s)
    try:
        _enter(window)
        chosen = _select_first_rows(window)
        assert len(chosen) >= 12, chosen
        assert errors == []

        window._on_navigate("finance")
        panel = window.view_finance.titles_panel
        row = next(i for i, title in enumerate(panel.current_titles) if title.id == settlement.id)
        panel.table.selectRow(row)
        assert panel.btn_reverse_retention.isEnabled()
        SessionContext.clear()
        window._clear_session_state()
        assert errors == []
        assert panel.table.rowCount() == 0 and not panel.btn_settle.isEnabled()

        # De volta: a lista enche de novo e a seleção volta a ligar as ações.
        _enter(window)
        window._on_navigate("finance")
        panel.refresh()
        assert panel.table.rowCount() == len(panel.current_titles) > 0
        panel.table.selectRow(next(i for i, title in enumerate(panel.current_titles) if title.id == settlement.id))
        assert panel.btn_reverse_retention.isEnabled()
        assert errors == []
    finally:
        window.close()


# --- 14: um formato só ----------------------------------------------------------------------------

def test_refusals_and_papers_use_the_same_quantity_format(w):
    with pytest.raises(ValidationError) as sale:
        w.s.sale_service.create_sale(d.SaleCreateDTO(w.buyer.id, DAY, [d.SaleItemCreateDTO(w.cocoa.id, "9000.125", "kg", "10")]))
    assert "9.000,125 kg" in str(sale.value) and ",000 kg" not in str(sale.value)
    with pytest.raises(ValidationError) as loss:
        w.s.inventory_service.register_movement(
            d.InventoryMovementCreateDTO(w.cocoa.id, MovementType.EXIT_LOSS, "9000", "kg", notes="Perda"))
    assert "solicitado: 9.000,0 kg" in str(loss.value) and ",000 kg" not in str(loss.value)
    assert [_format_quantity(Decimal(v)) for v in ("20", "20.5", "20.125", "-1250")] == ["20,0", "20,5", "20,125", "-1.250,0"]
    assert _format_quantity((20125, 3)) == "20,125" and _format_quantity(None) == "0,0"


def test_suggested_quantity_is_readable_and_accepted_back(w):
    schedule = replace(w.schedule, planned_quantity=Decimal("1250.500"))
    dialog = CompleteScheduleDialog(w.s.logistics_service, schedule)
    assert dialog.ed_qty.text() == "1.250,5"
    assert parse_quantity(dialog.ed_qty.text()) == Decimal("1250.500")
    dialog.close()


# --- 16: tipo de comprador ------------------------------------------------------------------------

def test_new_buyer_asks_for_the_type(monkeypatch):
    told = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, title, text, *a: told.append(text))
    dialog = BuyerDialog()
    assert dialog.type_combo.currentText() == "Selecione o tipo" and dialog.type_combo.currentData() is None
    dialog.name_input.setText("Feira do Produtor")
    dialog._on_save()
    assert told == ["Escolha o tipo de comprador."] and dialog.result() == 0
    dialog.type_combo.setCurrentIndex(dialog.type_combo.findData(BuyerType.FEIRANTE))
    dialog._on_save()
    assert dialog.result() == 1 and dialog.get_create_dto().buyer_type is BuyerType.FEIRANTE


@pytest.mark.parametrize("kind", list(BuyerType))
def test_editing_a_buyer_loads_the_saved_type(w, kind):
    saved = w.s.buyer_service.create_buyer(d.BuyerCreateDTO(f"Comprador {kind.value}", kind))
    dialog = BuyerDialog(saved)
    dialog._on_save()
    assert dialog.get_update_dto().buyer_type is kind


# --- 12: o aviso da adesão ------------------------------------------------------------------------

def test_join_notice_says_only_the_main_station_sets_prices(monkeypatch):
    asked = []
    monkeypatch.setattr(
        QMessageBox, "question", lambda _p, _t, text, *a: asked.append(text) or QMessageBox.StandardButton.No)
    assert SyncView._confirm_station_only(None, "Preparar adesão", (("Fixação de Preço", 2),)) is False
    (text,) = asked
    assert "• Fixação de Preço: 2" in text and "fixado de novo" not in text
    assert "O preço só é fixado aqui, na estação principal" in text


# --- 18: resultado do período não é o dinheiro em caixa ---------------------------------------------

def test_the_period_card_does_not_call_the_result_a_cash_balance(w):
    today = date.today()
    last_month = today.replace(day=1) - timedelta(days=1)
    before = w.s.finance_service.get_period_summary(today.replace(day=1), today).net_balance
    w.s.finance_service.record_transaction(d.TransactionCreateDTO(last_month, "Venda antiga", "90000", TransactionType.ENTRADA))
    w.s.finance_service.record_transaction(d.TransactionCreateDTO(today, "Compra", "40000", TransactionType.SAIDA))
    view = FinanceView(w.s.finance_service, w.s.member_service)
    view.refresh()
    # Há dinheiro em caixa (90.000 do mês anterior); o mês é que saiu mais do que entrou.
    assert before - 40000 < 0
    assert view.card_balance.title_label.text() == "RESULTADO DO PERÍODO"
    assert view.card_balance.sub_label.text() == "Saiu mais do que entrou em todo o período"
