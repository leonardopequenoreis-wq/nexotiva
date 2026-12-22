# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""R5-06 (rodada 5 de auditoria, 21/12/2026): limite de data em baixas, estornos e lançamentos.

Um clique errado no calendário mandava a baixa e o caixa para 2025 ou 2030, e o relatório de um
mês já entregue mudava sem aviso. Agora a data não pode passar de hoje (com um dia de folga, como
a data da entrega) nem ser anterior à data de origem (a venda, a baixa estornada), e a tela avisa
quando a data cai num mês anterior. A trava de mês fechado é uma DECISÃO PENDENTE.
"""

import os
from datetime import date, timedelta

import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QDateEdit

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import TransactionCreateDTO
from coopera.domain.exceptions import ValidationError
from coopera.domain.money_dates import check_money_date, is_previous_month
from coopera.domain.value_objects import PaymentMethod, TransactionType, UserRole
from coopera.presentation.components.money_date import guard_money_date, previous_month_warning
from tests.integration.test_inc210_legacy_attestation import _as
from tests.integration.test_sale_payment_settlement import _seed_pending_sale

TODAY = date.today()


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("days", [0, 1])
def test_today_and_one_day_of_clock_tolerance_are_accepted(days):
    when = TODAY + timedelta(days=days)
    assert check_money_date(when, TODAY, what="do recebimento") == when


@pytest.mark.parametrize("when", [TODAY + timedelta(days=2), date(TODAY.year + 4, 1, 1)])
def test_future_dates_are_refused(when):
    with pytest.raises(ValidationError, match="não pode estar no futuro"):
        check_money_date(when, TODAY, what="do recebimento")


def test_date_before_origin_is_refused():
    with pytest.raises(ValidationError, match="anterior à data da venda"):
        check_money_date(date(2025, 12, 1), TODAY, what="do recebimento",
                         not_before=date(2026, 11, 1), not_before_label="da venda")


def test_non_date_is_refused():
    with pytest.raises(ValidationError, match="data válida"):
        check_money_date("2026-12-01", TODAY, what="do lançamento")


def test_previous_month_detection():
    assert is_previous_month(date(2026, 11, 30), date(2026, 12, 1))
    assert is_previous_month(date(2025, 12, 31), date(2026, 1, 2))
    assert not is_previous_month(date(2026, 12, 1), date(2026, 12, 21))
    assert "novembro de 2026" in previous_month_warning(date(2026, 11, 30), date(2026, 12, 1))
    assert previous_month_warning(date(2026, 12, 1), date(2026, 12, 21)) == ""


def test_sale_payment_refuses_future_and_before_sale_dates(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    with _as(UserRole.FINANCEIRO, "caixa.sede"):
        with pytest.raises(ValidationError, match="futuro"):
            sv.sale_service.register_sale_payment(
                sale.id, received_amount="10,00", record_in_finance=False,
                payment_date=TODAY + timedelta(days=30),
            )
        with pytest.raises(ValidationError, match="anterior à data da venda"):
            sv.sale_service.register_sale_payment(
                sale.id, received_amount="10,00", record_in_finance=False,
                payment_date=sale.sale_date - timedelta(days=1),
            )
        sv.sale_service.register_sale_payment(
            sale.id, received_amount="10,00", record_in_finance=False, payment_date=sale.sale_date,
        )
        assert str(sv.sale_service.get_sale_payment_progress(sale.id)[0]) == "10.00"


def test_sale_payment_reversal_cannot_predate_the_payment(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    with _as(UserRole.FINANCEIRO, "caixa.sede"):
        sv.sale_service.register_sale_payment(
            sale.id, received_amount="10,00", record_in_finance=False, payment_date=TODAY,
        )
    (payment,) = sv.sale_service.get_payment_ledger(sale.id).entries
    with _as(UserRole.GESTOR):
        with pytest.raises(ValidationError, match="anterior à data da baixa estornada"):
            sv.sale_service.reverse_sale_payment(
                payment.id, reason="Teste de data", reversal_date=TODAY - timedelta(days=1),
            )
        with pytest.raises(ValidationError, match="futuro"):
            sv.sale_service.reverse_sale_payment(
                payment.id, reason="Teste de data", reversal_date=TODAY + timedelta(days=10),
            )


def test_finance_entry_refuses_future_date(db_session):
    sv = build_application_services()
    with _as(UserRole.FINANCEIRO, "caixa.sede"):
        sv.finance_service.ensure_default_categories()
        cat = sv.finance_service.list_categories(TransactionType.SAIDA)[0]
        with pytest.raises(ValidationError, match="do lançamento não pode estar no futuro"):
            sv.finance_service.record_transaction(TransactionCreateDTO(
                transaction_date=date(TODAY.year + 4, 1, 1), description="Frete", amount="50,00",
                transaction_type=TransactionType.SAIDA, category_id=cat.id,
                payment_method=PaymentMethod.DINHEIRO,
            ))


def test_date_editor_limits_and_previous_month_warning(qapp):
    edit = QDateEdit()
    edit.setDate(QDate.currentDate())
    sale_day = TODAY - timedelta(days=60)
    warning = guard_money_date(edit, not_before=sale_day)
    assert edit.maximumDate() == QDate.currentDate()
    assert edit.minimumDate().toPython() == sale_day
    assert warning.isHidden()
    edit.setDate(QDate.currentDate().addDays(10))  # o calendário limita
    assert edit.date() == QDate.currentDate()
    edit.setDate(QDate.currentDate().addMonths(-1))
    assert not warning.isHidden()
    assert "mês anterior" in warning.text()
