# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Títulos: parcelas, datas, categoria e caixa até a data de referência (D11, D14, D15 e D21, 22/12/2026)."""

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.dtos import (
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    TransactionCreateDTO,
)
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import TitleOriginType, TitleType, TransactionType
from tests.integration.test_numbers_on_paper_r6 import _Coop

D = Decimal
TODAY = date.today()
DAY = timedelta(days=1)


class _Titles(_Coop):
    def __init__(self):
        super().__init__()
        self.titles = self.svcs.title_service

    def title(self, amount="100", *, kind=TitleType.PAYABLE, issued=TODAY, due=None, parts=1):
        return self.titles.create_title(
            FinancialTitleCreateDTO(
                title_type=kind, issue_date=issued, first_due_date=due or issued, total_amount=D(amount),
                origin_type=TitleOriginType.MANUAL, description="Conta", installments=parts,
            )
        )

    def settle(self, title, amount="10", day=TODAY, **extra):
        return self.titles.settle_title(
            FinancialTitleSettlementCreateDTO(
                title_id=title.id, command_id=str(uuid4()), settlement_date=day, amount=D(amount), **extra
            )
        )

    def cash(self, amount, day, kind=TransactionType.ENTRADA):
        self.svcs.finance_service.record_transaction(TransactionCreateDTO(day, "Avulso", D(amount), kind))


@pytest.fixture
def coop(db_session):
    app = QApplication.instance() or QApplication([])
    yield _Titles()
    app.processEvents()


# --- D11 ---
def test_no_installment_is_worth_zero(coop):
    for amount, parts, most in (("0.01", 2, "1 parcela,"), ("0.05", 12, "5 parcelas,")):
        with pytest.raises(ValidationError, match=f"no máximo {most}"):
            coop.title(amount, parts=parts)
    assert coop.titles.list_titles() == []
    assert [t.original_amount for t in coop.title("0.03", parts=3)] == [D("0.01")] * 3


# --- D14 ---
def test_dates_before_the_issue_are_refused(coop):
    with pytest.raises(ValidationError, match=r"do vencimento .* anterior à data da emissão"):
        coop.title(due=TODAY - DAY)
    [title] = coop.title()
    with pytest.raises(ValidationError, match=r"da baixa .* anterior à data da emissão do título"):
        coop.settle(title, day=date(2020, 1, 1))
    assert coop.svcs.finance_service.list_transactions() == []
    [old] = coop.title(issued=TODAY - 30 * DAY)
    assert coop.settle(old, day=TODAY - 30 * DAY).amount == D(10)


def test_screen_explains_a_due_date_before_the_issue(coop, monkeypatch):
    from coopera.presentation.views.titles_panel import TitleDialog

    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text, *a: shown.append(text))
    dialog = TitleDialog(coop.titles, [])
    dialog.desc_input.setText("Energia")
    dialog.amount_input.setText("50,00")
    dialog.due_date.setDate(QDate.currentDate().addDays(-1))
    dialog._on_save()
    assert len(shown) == 1 and "vencimento" in shown[0]
    assert dialog.created_titles == [] and dialog.amount_input.text() == "50,00"


# --- D15 ---
def test_realized_cash_stops_at_the_reference_date(coop):
    coop.cash("100", TODAY - DAY)
    coop.cash("1000", TODAY + DAY)
    coop.cash("30", TODAY + DAY, TransactionType.SAIDA)

    def flow(as_of=None):
        p = coop.titles.get_projected_cash_flow(as_of=as_of, horizon_days=30)
        return p.realized_balance, p.upcoming_receivables, p.upcoming_payables, p.projected_balance

    assert flow() == (D(100), D(1000), D(30), D(1070))  # o de amanhã é previsto, não realizado
    assert flow(TODAY + DAY) == (D(1070), D(0), D(0), D(1070))
    assert flow(date(2020, 1, 1)) == (D(0), D(0), D(0), D(0))


# --- D21 ---
def test_category_must_match_the_kind_of_title(coop):
    finance = coop.svcs.finance_service
    finance.ensure_default_categories()
    income, expense = (finance.list_categories(k)[0].id for k in (TransactionType.ENTRADA, TransactionType.SAIDA))
    [pay], [receive] = coop.title(), coop.title(kind=TitleType.RECEIVABLE)
    for title, wrong, right, message in (
        (pay, income, expense, "categoria de saída"),
        (receive, expense, income, "categoria de entrada"),
    ):
        with pytest.raises(ValidationError, match=message):
            coop.settle(title, category_id=wrong)
        with pytest.raises(ValidationError, match=message):
            coop.settle(title, category_id=str(uuid4()))
        coop.settle(title, category_id=right)
    assert sorted(t.category_id for t in finance.list_transactions()) == sorted([income, expense])
