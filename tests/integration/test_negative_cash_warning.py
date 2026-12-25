# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Pagar mais do que há em caixa avisa antes e deixa seguir (achado 18, decidido em 25/12/2026)."""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from coopera.application import dtos as d
from coopera.application.bootstrap import build_application_services
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import TitleOriginType, TitleType, TransactionType, UserRole
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
from coopera.presentation.views.finance_view import FinanceView
from coopera.presentation.views.titles_panel import SettleTitleDialog

TODAY = date.today()
IN, OUT = TransactionType.ENTRADA, TransactionType.SAIDA


@pytest.fixture
def s(test_engine, monkeypatch):
    QApplication.instance() or QApplication([])
    for kind in ("warning", "critical", "information"):
        monkeypatch.setattr(QMessageBox, kind, lambda _p, title, text, *_a: pytest.fail(f"{title}: {text}"))
    monkeypatch.setattr(QMessageBox, "exec", lambda box: pytest.fail(f"pergunta inesperada: {box.text()}"))
    _become(UserRole.ADMINISTRADOR)
    return build_application_services()


def _become(role: UserRole) -> None:
    SessionContext.set_current_user(d.UserDTO(id=str(uuid4()), username="u", full_name="Pessoa", role=role))


def _move(s, kind, amount: str, days_ago: int = 0):
    return s.finance_service.record_transaction(
        d.TransactionCreateDTO(TODAY - timedelta(days=days_ago), "Lançamento", amount, kind))


def _title(s, amount: str, kind=TitleType.PAYABLE):
    (title,) = s.title_service.create_title(d.FinancialTitleCreateDTO(
        kind, TODAY, TODAY, Decimal(amount), TitleOriginType.MANUAL, "Frete"))
    return title


def _answer(monkeypatch, *buttons: str) -> list[str]:
    """Responde às perguntas na ordem e guarda o que cada uma disse."""
    said, waiting = [], list(buttons)

    def click(box: QMessageBox) -> int:
        said.append(f"{box.text()}\n{box.informativeText()}")
        assert box.defaultButton().text() == "Voltar" and box.escapeButton().text() == "Voltar"
        choice = waiting.pop(0)
        next(b for b in box.buttons() if b.text() == choice).click()
        return 0

    monkeypatch.setattr(QMessageBox, "exec", click)
    return said


def _cash(s) -> Decimal:
    return s.title_service.get_projected_cash_flow(as_of=TODAY).realized_balance


# --- A conta -------------------------------------------------------------------------------------

def test_the_limit_is_exactly_what_the_screen_calls_realized_cash(s):
    _move(s, IN, "500.00", 3)
    _move(s, OUT, "70.00", 1)
    annulled = _move(s, OUT, "100.00")
    s.finance_service.annul_transaction(annulled.id, reason="Não existiu")
    after = s.finance_service.negative_cash_after
    assert _cash(s) == Decimal("430.00")
    assert after(Decimal("430.00"), TODAY) is None  # zerar o caixa não é ficar negativo
    notice = after(Decimal("430.01"), TODAY)
    assert (notice.day, notice.before, notice.after) == (TODAY, Decimal("430.00"), Decimal("-0.01"))
    assert s.title_service.negative_cash_after(Decimal("430.01"), TODAY) == notice


def test_a_payment_with_a_past_date_is_checked_until_today(s):
    _move(s, IN, "500.00", 10)
    _move(s, OUT, "450.00", 4)
    _move(s, IN, "1000.00", 2)
    after = s.finance_service.negative_cash_after
    early = TODAY - timedelta(days=8)
    notice = after(Decimal("100.00"), early)  # cabia naquele dia, mas falta quatro dias depois
    assert (notice.paid_on, notice.day) == (early, TODAY - timedelta(days=4))
    assert (notice.before, notice.after) == (Decimal("50.00"), Decimal("-50.00"))
    assert after(Decimal("50.00"), early) is None
    before_any = after(Decimal("10.00"), TODAY - timedelta(days=11))  # a entrada ainda não tinha acontecido
    assert (before_any.day, before_any.before) == (TODAY - timedelta(days=11), Decimal("0.00"))
    assert after(Decimal("1050.00"), TODAY) is None


def test_who_cannot_read_the_cash_gets_no_figure(s):
    _become(UserRole.TECNICO)
    for service in (s.finance_service, s.title_service):
        with pytest.raises(CooperaDomainError):
            service.negative_cash_after(Decimal("1.00"), TODAY)


# --- Baixa de título -----------------------------------------------------------------------------

def _pay(s, title, amount: str) -> SettleTitleDialog:
    dialog = SettleTitleDialog(s.title_service, title)
    dialog.amount_input.setText(amount)
    dialog.date_edit.setDate(QDate(TODAY.year, TODAY.month, TODAY.day))
    return dialog


def test_going_back_pays_nothing_and_going_on_pays_once(s, monkeypatch):
    _move(s, IN, "430.00")
    title = _title(s, "616.00")
    said = _answer(monkeypatch, "Voltar", "Pagar Assim Mesmo")
    dialog = _pay(s, title, "616,00")
    dialog._on_confirm()
    assert dialog.result() == 0 and dialog.amount_input.text() == "616,00"
    assert s.title_service.list_settlements(title.id) == [] and _cash(s) == Decimal("430.00")
    dialog._on_confirm()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert len(s.title_service.list_settlements(title.id)) == 1 and _cash(s) == Decimal("-186.00")
    assert said[0] == said[1]
    for part in ("deixa o caixa negativo", "R$ 430,00", "R$ 616,00", "R$ -186,00", "saldo inicial"):
        assert part in said[0]


def test_no_question_when_the_cash_is_enough_or_is_not_touched(s, monkeypatch):
    """A fixture reprova qualquer pergunta."""
    _move(s, IN, "100.00")
    _pay(s, _title(s, "100.00"), "100,00")._on_confirm()
    assert _cash(s) == Decimal("0.00")
    outside = _pay(s, _title(s, "50.00"), "50,00")
    outside.record_finance_check.setChecked(False)
    outside._on_confirm()
    _pay(s, _title(s, "30.00", TitleType.RECEIVABLE), "30,00")._on_confirm()
    assert _cash(s) == Decimal("30.00")


def test_an_amount_above_the_title_is_refused_without_the_question(s, monkeypatch):
    refused = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _title, text, *_a: refused.append(text))
    title = _title(s, "50.00")
    _pay(s, title, "50,01")._on_confirm()
    assert len(refused) == 1 and s.title_service.list_settlements(title.id) == []


# --- Saída avulsa --------------------------------------------------------------------------------

def _fill(monkeypatch, *, income: bool, amount: str) -> list[tuple]:
    """Preenche na primeira abertura e só confirma nas seguintes; guarda o que estava escrito em cada uma."""
    opened = []

    def confirm(dialog: TransactionDialog) -> int:
        if not opened:
            (dialog.radio_entrada if income else dialog.radio_saida).setChecked(True)
            dialog.desc_input.setText("Combustível")
            dialog.amount_input.setText(amount)
        opened.append((dialog.desc_input.text(), dialog.amount_input.text()))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(TransactionDialog, "exec", confirm)
    return opened


def test_a_loose_outflow_asks_and_keeps_what_was_typed(s, monkeypatch):
    _move(s, OUT, "10.00")  # já estava negativo: sem saldo inicial lançado
    monkeypatch.setattr(QMessageBox, "information", lambda *_a: None)
    said = _answer(monkeypatch, "Voltar", "Registrar Assim Mesmo")
    opened = _fill(monkeypatch, income=False, amount="25,50")
    view = FinanceView(s.finance_service, s.member_service)
    view.open_new_transaction_dialog()
    assert opened == [("Combustível", "25,50")] * 2 and len(said) == 2
    assert "já está negativo" in said[0] and "R$ -35,50" in said[0]
    assert _cash(s) == Decimal("-35.50") and len(s.finance_service.list_transactions()) == 2
    view.close()


def test_a_loose_income_never_asks(s, monkeypatch):
    monkeypatch.setattr(QMessageBox, "information", lambda *_a: None)
    _fill(monkeypatch, income=True, amount="1,00")
    view = FinanceView(s.finance_service, s.member_service)
    view.open_new_transaction_dialog()
    assert _cash(s) == Decimal("1.00")
    view.close()
