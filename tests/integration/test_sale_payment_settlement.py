# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes do Incremento 98: Baixa de Pagamento de Vendas a Prazo (PAA/PNAE) integrada ao Financeiro.

Cobre:
- RBAC (SALES_WRITE obrigatório; FINANCE_WRITE obrigatório quando record_in_finance=True);
- Validações: venda inexistente, venda cancelada, venda já paga, valor <= 0 ou maior que o total;
- Quitação integral integrada ao Financeiro (cria ENTRADA exata em Decimal + trilha de auditoria + atualiza status para PAID);
- Recebimento parcial (PARTIALLY_PAID) seguido de quitação (PAID);
- Baixa sem lançamento duplicado no Financeiro (record_in_finance=False);
- Integração na SalesView: filtro acessível de pagamento ('receivable') e estado do botão 'Registrar Pagamento'.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from PySide6.QtWidgets import QApplication

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    AuditLogFilterDTO,
    BuyerCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    ProductionRecordCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import EntityNotFoundError, PermissionDeniedError, ValidationError
from coopera.domain.value_objects import (
    AuditAction,
    BuyerType,
    PaymentMethod,
    PaymentStatus,
    TransactionType,
    UserRole,
)
from coopera.presentation.views.sales_view import SalesView


def _seed_pending_sale(svcs, *, payment_status: PaymentStatus = PaymentStatus.PENDING, suffix: str = "1"):
    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name=f"Prefeitura Municipal (PNAE) {suffix}", buyer_type=BuyerType.INSTITUCIONAL)
    )
    member = svcs.member_service.create_member(
        MemberCreateDTO(name=f"Produtor Fornecedor {suffix}", community="Comunidade A")
    )
    prod = svcs.product_service.create_product(
        ProductCreateDTO(name=f"Polpa de Cupuaçu {suffix}", default_unit="kg")
    )
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=date(2026, 11, 1),
            member_id=member.id,
            product_id=prod.id,
            quantity=Decimal("100.000"),
            unit="kg",
            unit_price=Decimal("12.00"),
        )
    )
    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 11, 10),
            payment_status=payment_status,
            items=[
                SaleItemCreateDTO(
                    product_id=prod.id,
                    quantity=Decimal("50.000"),
                    unit="kg",
                    unit_price=Decimal("24.50"),
                )
            ],
            notes="Chamada pública PNAE 01/2026",
        ),
        allow_negative_stock=True,
    )
    return buyer, sale


def test_register_sale_payment_requires_permissions(test_engine):
    svcs = build_application_services()
    _buyer, sale = _seed_pending_sale(svcs)

    consulta = UserDTO(
        id="u-consulta-venda",
        username="consulta",
        full_name="Usuário Consulta",
        role=UserRole.CONSULTA,
        is_active=True,
    )
    with SessionContext.scope_user(consulta):
        with pytest.raises(PermissionDeniedError):
            svcs.sale_service.register_sale_payment(sale.id, record_in_finance=False)
        with pytest.raises(PermissionDeniedError):
            svcs.sale_service.register_sale_payment(sale.id, record_in_finance=True)


def test_register_sale_payment_rejects_invalid_states_and_amounts(test_engine):
    svcs = build_application_services()
    _buyer, sale = _seed_pending_sale(svcs)

    with pytest.raises(EntityNotFoundError):
        svcs.sale_service.register_sale_payment("venda-inexistente")

    with pytest.raises(ValidationError):
        svcs.sale_service.register_sale_payment(sale.id, received_amount=Decimal("0.00"))

    with pytest.raises(ValidationError):
        svcs.sale_service.register_sale_payment(sale.id, received_amount=Decimal("9999.99"))

    # Venda cancelada não pode receber baixa
    svcs.sale_service.cancel_sale(sale.id)
    with pytest.raises(ValidationError):
        svcs.sale_service.register_sale_payment(sale.id)


def test_register_sale_payment_full_and_partial_integrate_with_finance_and_audit(test_engine):
    svcs = build_application_services()
    _buyer, sale = _seed_pending_sale(svcs)
    assert sale.total_amount == Decimal("1225.00")
    assert sale.payment_status == PaymentStatus.PENDING

    # 1. Parcela parcial de R$ 500,00 via transferência
    partial = svcs.sale_service.register_sale_payment(
        sale.id,
        payment_date=date(2026, 11, 20),
        payment_method=PaymentMethod.TRANSFERENCIA,
        received_amount=Decimal("500.00"),
        mark_as_paid=False,
        record_in_finance=True,
        notes="1ª parcela PNAE",
    )
    assert partial.payment_status == PaymentStatus.PARTIALLY_PAID

    # 2. Quitação restante de R$ 725,00 via PIX
    settled = svcs.sale_service.register_sale_payment(
        sale.id,
        payment_date=date(2026, 11, 28),
        payment_method=PaymentMethod.PIX,
        received_amount=Decimal("725.00"),
        mark_as_paid=True,
        record_in_finance=True,
        notes="Saldo final PNAE",
    )
    assert settled.payment_status == PaymentStatus.PAID

    # Já paga -> recusa nova baixa
    with pytest.raises(ValidationError):
        svcs.sale_service.register_sale_payment(sale.id)

    # Verifica entradas lançadas automaticamente no Financeiro
    txs = svcs.finance_service.list_transactions(
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 30),
        tx_type=TransactionType.ENTRADA,
    )
    assert len(txs) == 2
    assert sum((t.amount for t in txs), Decimal("0.00")) == Decimal("1225.00")
    assert all("Prefeitura Municipal (PNAE)" in t.description for t in txs)

    # Verifica trilha de auditoria: desde o Inc 208 cada recebimento é uma baixa criada no livro.
    payment_logs = svcs.audit_service.query_logs(AuditLogFilterDTO(entity_name="SalePayment"))
    assert sum(
        log.action == AuditAction.CREATE and sale.id in (log.details_json or "")
        for log in payment_logs
    ) == 2


def test_register_sale_payment_without_finance_entry_does_not_duplicate_cash(test_engine):
    svcs = build_application_services()
    _buyer, sale = _seed_pending_sale(svcs)

    settled = svcs.sale_service.register_sale_payment(
        sale.id,
        record_in_finance=False,
        mark_as_paid=True,
    )
    assert settled.payment_status == PaymentStatus.PAID
    txs = svcs.finance_service.list_transactions(tx_type=TransactionType.ENTRADA)
    assert len(txs) == 0


def test_sales_view_payment_filter_and_register_payment_button_state(test_engine):
    QApplication.instance() or QApplication([])
    svcs = build_application_services()
    _b1, pending_sale = _seed_pending_sale(svcs, payment_status=PaymentStatus.PENDING, suffix="A")
    _b2, paid_sale = _seed_pending_sale(svcs, payment_status=PaymentStatus.PAID, suffix="B")

    view = SalesView(svcs.sale_service, svcs.buyer_service, svcs.product_service)
    view.resize(736, 548)
    view.show()
    view.period_combo.choose_silently(all_history=True)  # as vendas do teste têm data fixa ou antiga
    view.refresh()
    QApplication.processEvents()

    assert hasattr(view, "payment_filter_combo")
    assert view.payment_filter_combo.accessibleName()
    assert hasattr(view, "btn_register_payment")
    assert view.table.rowCount() == 2
    assert not view.btn_register_payment.isEnabled()

    # Filtra "A Receber" -> mostra apenas a venda pendente
    idx_recv = view.payment_filter_combo.findData("receivable")
    assert idx_recv >= 0
    view.payment_filter_combo.setCurrentIndex(idx_recv)
    QApplication.processEvents()
    assert view.table.rowCount() == 1
    view.table.selectRow(0)
    QApplication.processEvents()
    assert view.btn_register_payment.isEnabled()

    # Filtra "Pago" -> botão de registrar pagamento desabilitado mesmo com linha selecionada
    idx_paid = view.payment_filter_combo.findData(PaymentStatus.PAID)
    assert idx_paid >= 0
    view.payment_filter_combo.setCurrentIndex(idx_paid)
    QApplication.processEvents()
    assert view.table.rowCount() == 1
    view.table.selectRow(0)
    QApplication.processEvents()
    assert not view.btn_register_payment.isEnabled()
    assert paid_sale.id != pending_sale.id
    view.close()


def test_automatic_installment_balance_prevents_overpayment_and_auto_settles(test_engine):
    svcs = build_application_services()
    _buyer, sale = _seed_pending_sale(svcs)
    assert sale.total_amount == Decimal("1225.00")

    paid, remaining, count = svcs.sale_service.get_sale_payment_progress(sale.id)
    assert (paid, remaining, count) == (Decimal("0.00"), Decimal("1225.00"), 0)

    # 1ª parcela sem informar mark_as_paid -> automaticamente PARTIALLY_PAID
    p1 = svcs.sale_service.register_sale_payment(
        sale.id,
        payment_date=date(2026, 11, 20),
        received_amount=Decimal("500.00"),
    )
    assert p1.payment_status == PaymentStatus.PARTIALLY_PAID
    paid, remaining, count = svcs.sale_service.get_sale_payment_progress(sale.id)
    assert (paid, remaining, count) == (Decimal("500.00"), Decimal("725.00"), 1)

    # Tentativa de receber acima do saldo restante (800 > 725) -> bloqueada
    with pytest.raises(ValidationError):
        svcs.sale_service.register_sale_payment(
            sale.id,
            payment_date=date(2026, 11, 25),
            received_amount=Decimal("800.00"),
        )

    # Quitação automática sem informar valor nem mark_as_paid -> usa saldo restante (725,00) e marca PAID
    p2 = svcs.sale_service.register_sale_payment(
        sale.id,
        payment_date=date(2026, 11, 28),
    )
    assert p2.payment_status == PaymentStatus.PAID
    paid, remaining, count = svcs.sale_service.get_sale_payment_progress(sale.id)
    assert (paid, remaining, count) == (Decimal("1225.00"), Decimal("0.00"), 2)

    txs = svcs.finance_service.list_transactions(
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 30),
        tx_type=TransactionType.ENTRADA,
    )
    assert len(txs) == 2
    assert sum((t.amount for t in txs), Decimal("0.00")) == Decimal("1225.00")
