# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Decisão D3 (21/12/2026, rodada 5, R5-02): compensar o estorno duplicado no caixa.

Quando a mesma baixa é estornada em duas estações antes da troca de pacotes, cada uma lança a sua
saída "Estorno de recebimento" e o caixa fica menor que o real. A conferência "Compensar estorno
duplicado" lança uma entrada de mesmo valor para cada estorno a mais com saída de caixa. Vale o
estorno de menor identificador; o identificador da compensação é derivado do estorno.

Aqui o estorno da outra estação é gravado direto no banco, como chegaria pela sincronização. O
caminho completo por duas estações está em test_inc209_payment_reversals.
"""

from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest
from sqlalchemy import select

from coopera.application.bootstrap import build_application_services
from coopera.application.receiving_contracts import receiving_uuid
from coopera.domain.entities import FinancialTransaction
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import PaymentMethod, TransactionType, UserRole
from coopera.infrastructure.database.models import (
    AuditLogModel,
    FinancialTransactionModel,
    SalePaymentModel,
)
from coopera.infrastructure.repositories.sale_repo import duplicate_reversal_compensation_id
from tests.integration.test_inc209_payment_reversals import _as
from tests.integration.test_sale_payment_settlement import _seed_pending_sale

REMOTE_REVERSAL_ID = "fffffff0-0000-4000-8000-000000000001"  # maior que qualquer uuid4 local
REMOTE_REVERSAL_ID_2 = "fffffff0-0000-4000-8000-000000000002"


def _paid_sale(sv, db_session, *, in_finance: bool):
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.finance_repo.ensure_default_categories()
    sv.sale_service.register_sale_payment(sale.id, received_amount="400,00", record_in_finance=in_finance)
    payment = db_session.scalars(select(SalePaymentModel).where(SalePaymentModel.sale_id == sale.id)).one()
    return sale, payment


def _remote_reversal(sv, db_session, sale, payment, reversal_id: str, *, in_finance: bool) -> None:
    """Estorno da mesma baixa feito em outra estação, como chegaria pela troca de pacotes."""
    tx_id = None
    if in_finance:
        expense = sv.sale_service.finance_repo.list_categories(category_type=TransactionType.SAIDA)[0]
        tx = FinancialTransaction(
            transaction_date=date.today(),
            description="Estorno de recebimento — Comprador",
            amount=payment.amount,
            transaction_type=TransactionType.SAIDA,
            category_id=expense.id,
            payment_method=PaymentMethod(payment.payment_method),
            responsible_user="gestor.posto",
        )
        tx_id = sv.sale_service.finance_repo.add_transaction(tx, commit=False, session=db_session).id
    sv.sale_service.sale_repo.add_reversal(
        id=reversal_id, sale_id=sale.id, payment_id=payment.id, amount=payment.amount,
        reversal_date=date.today(), reason="Cheque devolvido", receipt_reference=None,
        financial_transaction_id=tx_id, recorded_by="gestor.posto", session=db_session,
    )
    db_session.commit()


def _cash_balance(db_session) -> Decimal:
    total = Decimal("0.00")
    for tx in db_session.scalars(select(FinancialTransactionModel).where(FinancialTransactionModel.deleted_at.is_(None))):
        total += tx.amount if tx.transaction_type == TransactionType.ENTRADA.value else -tx.amount
    return total


def test_compensation_id_is_canonical_v4_and_deterministic():
    first = duplicate_reversal_compensation_id(REMOTE_REVERSAL_ID)
    assert first == duplicate_reversal_compensation_id(REMOTE_REVERSAL_ID)
    assert first != duplicate_reversal_compensation_id(REMOTE_REVERSAL_ID_2)
    assert UUID(first).version == 4
    assert receiving_uuid(first) == first  # a sincronização aceita


def test_duplicate_cash_reversal_is_flagged_and_compensated_once(db_session):
    sv = build_application_services()
    sale, payment = _paid_sale(sv, db_session, in_finance=True)
    with _as(UserRole.GESTOR):
        sv.sale_service.reverse_sale_payment(payment.id, reason="Cheque devolvido")
    assert sv.sale_service.get_payment_ledger(sale.id).review_flags == ()
    _remote_reversal(sv, db_session, sale, payment, REMOTE_REVERSAL_ID, in_finance=True)

    ledger = sv.sale_service.get_payment_ledger(sale.id)
    assert ledger.review_flags == ("DUPLICATE_REVERSAL",)
    assert ledger.entries[0].pending_duplicate_reversals == 1
    assert ledger.received_amount == Decimal("0.00")  # a baixa conta como estornada uma vez só
    assert _cash_balance(db_session) == Decimal("-400.00")  # entrada 400, duas saídas de 400

    with _as(UserRole.FINANCEIRO, "financeiro.sede"), pytest.raises(PermissionDeniedError):
        sv.sale_service.compensate_duplicate_reversal(payment.id, reason="Estornada nas duas estações")
    with _as(UserRole.GESTOR), pytest.raises(ValidationError, match="motivo"):
        sv.sale_service.compensate_duplicate_reversal(payment.id, reason="   ")

    with _as(UserRole.GESTOR):
        after = sv.sale_service.compensate_duplicate_reversal(payment.id, reason="Estornada nas duas estações")
    assert after.review_flags == ()
    assert after.entries[0].pending_duplicate_reversals == 0
    assert _cash_balance(db_session) == Decimal("0.00")  # como num estorno único

    comp_id = duplicate_reversal_compensation_id(REMOTE_REVERSAL_ID)
    comp = db_session.get(FinancialTransactionModel, comp_id)
    db_session.refresh(comp)
    assert comp.transaction_type == TransactionType.ENTRADA.value
    assert comp.amount == Decimal("400.00")
    assert comp.description.startswith("Compensação de estorno duplicado")
    assert payment.id[:8] in comp.notes and "Estornada nas duas estações" in comp.notes
    log = db_session.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_name == "FinancialTransaction", AuditLogModel.entity_id == comp_id)
    ).one()
    assert '"duplicate_reversal_compensation"' in log.details_json and REMOTE_REVERSAL_ID in log.details_json

    with _as(UserRole.GESTOR), pytest.raises(ValidationError, match="não tem estorno duplicado"):
        sv.sale_service.compensate_duplicate_reversal(payment.id, reason="De novo")


def test_third_reversal_after_compensation_is_flagged_again(db_session):
    sv = build_application_services()
    sale, payment = _paid_sale(sv, db_session, in_finance=True)
    with _as(UserRole.GESTOR):
        sv.sale_service.reverse_sale_payment(payment.id, reason="Cheque devolvido")
    _remote_reversal(sv, db_session, sale, payment, REMOTE_REVERSAL_ID, in_finance=True)
    with _as(UserRole.GESTOR):
        sv.sale_service.compensate_duplicate_reversal(payment.id, reason="Estornada nas duas estações")
    _remote_reversal(sv, db_session, sale, payment, REMOTE_REVERSAL_ID_2, in_finance=True)

    ledger = sv.sale_service.get_payment_ledger(sale.id)
    assert ledger.review_flags == ("DUPLICATE_REVERSAL",)
    assert ledger.entries[0].pending_duplicate_reversals == 1
    with _as(UserRole.GESTOR):
        sv.sale_service.compensate_duplicate_reversal(payment.id, reason="Terceira estação")
    assert db_session.get(FinancialTransactionModel, duplicate_reversal_compensation_id(REMOTE_REVERSAL_ID_2))
    assert _cash_balance(db_session) == Decimal("0.00")


def test_duplicate_reversal_without_cash_needs_no_compensation(db_session):
    """Sem saída de caixa, nada mudou no caixa e o recebido já conta um estorno só: sem alerta."""
    sv = build_application_services()
    sale, payment = _paid_sale(sv, db_session, in_finance=False)
    with _as(UserRole.GESTOR):
        sv.sale_service.reverse_sale_payment(payment.id, reason="Cheque devolvido")
    _remote_reversal(sv, db_session, sale, payment, REMOTE_REVERSAL_ID, in_finance=False)

    ledger = sv.sale_service.get_payment_ledger(sale.id)
    assert ledger.received_amount == Decimal("0.00")
    assert ledger.review_flags == ()
    with _as(UserRole.GESTOR), pytest.raises(ValidationError, match="não tem estorno duplicado"):
        sv.sale_service.compensate_duplicate_reversal(payment.id, reason="Nada a compensar")


def test_sales_list_shows_the_alert_until_compensated(db_session):
    sv = build_application_services()
    sale, payment = _paid_sale(sv, db_session, in_finance=True)
    with _as(UserRole.GESTOR):
        sv.sale_service.reverse_sale_payment(payment.id, reason="Cheque devolvido")
    _remote_reversal(sv, db_session, sale, payment, REMOTE_REVERSAL_ID, in_finance=True)
    listed = next(s for s in sv.sale_service.list_sales() if s.id == sale.id)
    assert "DUPLICATE_REVERSAL" in listed.review_flags
    assert 'compense em "Baixas"' in listed.payment_alert
    with _as(UserRole.GESTOR):
        sv.sale_service.compensate_duplicate_reversal(payment.id, reason="Estornada nas duas estações")
    listed = next(s for s in sv.sale_service.list_sales() if s.id == sale.id)
    assert "DUPLICATE_REVERSAL" not in listed.review_flags


def test_dialog_button_follows_pending_compensation_and_profile(db_session):
    import os

    from PySide6.QtWidgets import QApplication

    from coopera.presentation.dialogs.sale_payments_dialog import SalePaymentsDialog

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    sv = build_application_services()
    sale, payment = _paid_sale(sv, db_session, in_finance=True)
    with _as(UserRole.GESTOR):
        sv.sale_service.reverse_sale_payment(payment.id, reason="Cheque devolvido")
        dlg = SalePaymentsDialog(sv.sale_service, sv.sale_service.get_sale(sale.id))
        assert dlg.btn_compensate.isHidden()  # sem duplicidade, o botão nem aparece
        dlg.close()
    _remote_reversal(sv, db_session, sale, payment, REMOTE_REVERSAL_ID, in_finance=True)
    with _as(UserRole.FINANCEIRO, "financeiro.sede"):
        dlg = SalePaymentsDialog(sv.sale_service, sv.sale_service.get_sale(sale.id))
        dlg.table.selectRow(0)
        assert not dlg.btn_compensate.isHidden() and not dlg.btn_compensate.isEnabled()
        assert "Gestor ou Administrador" in dlg.btn_compensate.toolTip()
        dlg.close()
    with _as(UserRole.GESTOR):
        dlg = SalePaymentsDialog(sv.sale_service, sv.sale_service.get_sale(sale.id))
        dlg.table.selectRow(0)
        assert dlg.btn_compensate.isEnabled()
        dlg.close()
