# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 219 — decisões A1 a A4 de 20/12/2026 (Nexotiva_Decisoes_Pendentes_2026-12-20).

A1 "Criar a baixa junto": venda nova "Pago Integralmente" grava uma baixa do total no livro, sem
   lançamento de caixa (como antes); estornar essa baixa volta a venda para aguardando.
A2 "Alertar Conferir": venda cancelada com baixa ativa aparece para conferência, em qualquer ordem
   de chegada; estornada a baixa, o alerta some.
A3 "Manter Outras despesas" e A4 "Manter oculto": sem mudança de comportamento (o inventário de
   decisões confere que as marcações foram reescritas).
"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
)
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import BuyerType, PaymentStatus, SaleStatus, UserRole
from coopera.infrastructure.database.models import (
    AuditLogModel,
    FinancialTransactionModel,
    SaleModel,
    SalePaymentModel,
)
from tests.integration.test_inc210_legacy_attestation import _as
from tests.integration.test_sale_payment_settlement import _seed_pending_sale


def _payments(session, sale_id):
    return session.scalars(select(SalePaymentModel).where(SalePaymentModel.sale_id == sale_id)).all()


def test_new_paid_sale_records_one_ledger_payment_without_cash(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv, payment_status=PaymentStatus.PAID)
    assert sale.payment_status == PaymentStatus.PAID and sale.review_flags == ()

    (payment,) = _payments(db_session, sale.id)
    assert (payment.amount, payment.kind, payment.financial_transaction_id) == (Decimal("1225.00"), "PAYMENT", None)
    assert payment.payment_method == "OUTRO" and payment.payment_date == date(2026, 11, 10)
    assert db_session.get(SaleModel, sale.id).payment_status == PaymentStatus.PENDING.value  # base: zero
    assert db_session.scalars(select(FinancialTransactionModel)).all() == []  # caixa como antes
    assert sv.sale_service.get_sale_payment_progress(sale.id) == (Decimal("1225.00"), Decimal("0.00"), 1)
    log = db_session.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_name == "SalePayment", AuditLogModel.entity_id == payment.id)
    ).one()
    assert json.loads(log.details_json)["paid_on_creation"] is True

    # A baixa da criação se estorna como qualquer outra: a venda volta a aguardar o total.
    with _as(UserRole.GESTOR):
        ledger = sv.sale_service.reverse_sale_payment(payment.id, reason="Pix não compensou")
    assert (ledger.received_amount, ledger.remaining_amount) == (Decimal("0.00"), Decimal("1225.00"))
    assert sv.sale_service.get_sale(sale.id).payment_status == PaymentStatus.PENDING


def test_zero_value_paid_sale_stays_paid_without_ledger(db_session):
    sv = build_application_services()
    buyer = sv.buyer_service.create_buyer(BuyerCreateDTO(name="Doação escola", buyer_type=BuyerType.INSTITUCIONAL))
    prod = sv.product_service.create_product(ProductCreateDTO(name="Amostra de polpa", default_unit="kg"))
    sale = sv.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id, sale_date=date(2026, 12, 1), payment_status=PaymentStatus.PAID,
            items=[SaleItemCreateDTO(product_id=prod.id, quantity=Decimal("1.000"), unit="kg", unit_price=Decimal(0))],
        ),
        allow_negative_stock=True,
    )
    assert sale.payment_status == PaymentStatus.PAID
    assert _payments(db_session, sale.id) == []
    assert db_session.get(SaleModel, sale.id).payment_status == PaymentStatus.PAID.value


def test_local_cancellation_with_active_payment_is_refused_until_reversed(db_session):
    """Decisão D1 (21/12/2026, rodada 5): nesta estação, cancelar pede o estorno antes."""
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00", record_in_finance=False)
    with pytest.raises(ValidationError, match=r"R\$ 300,00 recebidos em 1 baixa"):
        sv.sale_service.cancel_sale(sale.id)
    assert sv.sale_service.get_sale(sale.id).status != SaleStatus.CANCELLED

    (payment,) = _payments(db_session, sale.id)
    with _as(UserRole.GESTOR):
        sv.sale_service.reverse_sale_payment(payment.id, reason="Venda desfeita, valor devolvido")
    cancelled = sv.sale_service.cancel_sale(sale.id)
    assert cancelled.payment_status == PaymentStatus.CANCELLED
    assert cancelled.review_flags == ()


def test_sale_paid_at_creation_needs_the_reversal_too(db_session):
    """A1 grava a baixa do total na venda "Pago Integralmente"; D1 vale para ela também."""
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, mark_as_paid=True, record_in_finance=False)
    with pytest.raises(ValidationError, match="estornar as baixas"):
        sv.sale_service.cancel_sale(sale.id)


def test_payment_arriving_after_cancellation_is_flagged_too(db_session):
    """A outra ordem: o cancelamento já está aqui e a baixa de outra estação chega depois."""
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.cancel_sale(sale.id)
    assert sv.sale_service.get_sale(sale.id).review_flags == ()
    sv.sale_service.sale_repo.add_payment(
        payment_id="5d7c2f4e-1b8a-4c3e-9f6d-2a1b0c9d8e7f", sale_id=sale.id, amount=Decimal("200.00"),
        payment_date=date(2026, 12, 2), payment_method="PIX", financial_transaction_id=None,
        recorded_by="caixa.posto", notes=None, session=db_session,
    )
    db_session.commit()
    assert sv.sale_service.get_sale(sale.id).review_flags == ("CANCELLED_WITH_PAYMENT",)


def test_update_guide_explains_a1_and_a2():
    guide = (Path(__file__).resolve().parents[2] / "docs" / "atualizacao.md").read_text(encoding="utf-8")
    assert "**Pago Integralmente** já grava uma baixa do total, sem lançamento no caixa" in guide
    assert '("Venda cancelada com recebimento registrado")' in guide


def test_sale_dialog_explains_paid_option():
    # Conferência pelo texto da tela: criar este diálogo solto, sem a janela principal, derrubava o
    # processo num teste de tela posterior (test_management_workspace) na suíte completa.
    src = (Path(__file__).resolve().parents[2] / "src" / "coopera" / "presentation" / "dialogs" / "sale_dialog.py")
    text = src.read_text(encoding="utf-8")
    assert '"Pago Integralmente grava uma baixa do total em \\"Baixas\\" (sem lançamento no caixa). "' in text
