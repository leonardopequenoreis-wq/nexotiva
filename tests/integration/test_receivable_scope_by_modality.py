# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 etapa 6 (Inc 130) — R3: o recebível depende de quem recebe o pagamento do comprador.

- Operação mediada / particular (comprador paga direto ao cooperado): nenhum título com o valor
  integral e nenhuma entrada no caixa da cooperativa; a contribuição fica à parte e não nasce recebida.
- Venda da cooperativa (COOP_LED): o recebível existe e é a própria venda; aparece como valor a
  receber só de leitura, sem título duplicado.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CommercialOperationCreateDTO,
    CommercialOperationDeliveryCreateDTO,
    ContributionPolicyCreateDTO,
    FinancialTitleCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import (
    BuyerType,
    CommercialModality,
    ContributionAssessmentStatus,
    PaymentStatus,
    TitleOriginType,
    TitleStatus,
    TitleType,
    UserRole,
)

Q = Decimal


def _login(role: UserRole = UserRole.ADMINISTRADOR) -> None:
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username=f"u.{role.value.lower()}", full_name="Operador", role=role)
    )


def _svcs():
    _login()
    return build_application_services()


def _op(svcs, member, modality=CommercialModality.MEDIATED_DIRECT):
    return svcs.commercial_operation_service.record_operation(
        CommercialOperationCreateDTO(
            command_id=str(uuid4()), modality=modality, operation_date=date(2026, 12, 2),
            member_id=member.id, buyer_name="Comprador Direto", product_name="Cacau",
            quantity=Q("200.000"), unit="kg", gross_amount=Q("2000.00"),
        )
    )


def _manual_receivable(svcs, origin_id: str, origin_type=TitleOriginType.MANUAL):
    return svcs.title_service.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.RECEIVABLE, issue_date=date(2026, 12, 4), first_due_date=date(2026, 12, 20),
            total_amount=Q("2000.00"), origin_type=origin_type, origin_id=origin_id,
            description="Valor integral da venda",
        )
    )


def test_direct_payment_creates_no_full_title_no_cash_and_contribution_is_not_received(db_session):
    svcs = _svcs()
    svcs.contribution_service.create_policy(
        ContributionPolicyCreateDTO(name="Política", applicable_modality="MEDIATED_DIRECT",
                                    rate_percent=Q("7.50"), effective_from=date(2026, 1, 1))
    )
    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Fátima"))
    op = _op(svcs, member)
    svcs.automatic_contribution_service.register_operation_delivery(
        CommercialOperationDeliveryCreateDTO(
            command_id=str(uuid4()), operation_id=op.id, delivery_date=date(2026, 12, 4),
            delivered_quantity=Q("200.000"), accepted_quantity=Q("200.000"), unit_price=Q("10.00"),
        )
    )
    # Pagamento direto ao cooperado: R$ 0,00 no caixa da cooperativa e nenhum título a receber.
    assert svcs.title_service.list_titles(title_type=TitleType.RECEIVABLE) == []
    flow = svcs.title_service.get_projected_cash_flow(as_of=date(2026, 12, 4))
    assert flow.realized_balance == Q("0.00")
    assert flow.upcoming_receivables == Q("0.00") and flow.overdue_receivables == Q("0.00")
    assert svcs.title_service.list_sale_receivables() == []

    (a,) = svcs.contribution_service.list_assessments(member_id=member.id)
    assert a.computed_amount == Q("150.00") and a.status == ContributionAssessmentStatus.CALCULATED

    # Exigibilidade da contribuição é registro próprio: título só dos R$ 150,00, aberto, nada recebido.
    svcs.contribution_service.recognize_assessment(a.id, create_receivable_title=True, due_date=date(2026, 12, 31))
    (t,) = svcs.title_service.list_titles(title_type=TitleType.RECEIVABLE)
    assert t.origin_type == TitleOriginType.CONTRIBUTION
    assert (t.original_amount, t.settled_amount, t.status) == (Q("150.00"), Q("0.00"), TitleStatus.OPEN)
    assert svcs.title_service.get_projected_cash_flow(as_of=date(2026, 12, 4)).realized_balance == Q("0.00")


@pytest.mark.parametrize("modality", [CommercialModality.MEDIATED_DIRECT, CommercialModality.PRIVATE_MEMBER])
def test_full_value_title_for_direct_payment_operation_is_refused(db_session, modality):
    svcs = _svcs()
    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtor Gil"))
    op = _op(svcs, member, modality)
    with pytest.raises(ValidationError, match="paga direto ao cooperado"):
        _manual_receivable(svcs, op.id)
    assert svcs.title_service.list_titles(title_type=TitleType.RECEIVABLE) == []


def _coop_sale(svcs, *, deferred=True, qty="200.000"):
    product = svcs.product_service.create_product(
        ProductCreateDTO(name=f"Cacau {uuid4().hex[:6]}", default_unit="kg", category="Agrofloresta")
    )
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Comprador da Cooperativa",
                                                           buyer_type=BuyerType.MERCADO))
    return svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id, sale_date=date(2026, 12, 3),
            items=[SaleItemCreateDTO(product_id=product.id, quantity=Q(qty), unit="kg", unit_price=Q("10.00"))],
        ),
        defer_stock_exit=deferred,
        allow_negative_stock=not deferred,
    )


def test_coop_sale_is_a_read_only_receivable_without_duplicate_title(db_session):
    svcs = _svcs()
    sale = _coop_sale(svcs)
    (r,) = svcs.title_service.list_sale_receivables()
    assert (r.sale_id, r.total_amount, r.received_amount, r.remaining_amount) == (
        sale.id, Q("2000.00"), Q("0.00"), Q("2000.00"),
    )
    assert r.buyer_name == "Comprador da Cooperativa"
    assert svcs.title_service.list_titles() == []  # nenhum título criado para a venda

    with pytest.raises(ValidationError, match="própria venda"):
        _manual_receivable(svcs, sale.id, TitleOriginType.SALE)
    with pytest.raises(ValidationError, match="própria venda"):
        _manual_receivable(svcs, sale.id)

    svcs.sale_service.register_sale_payment(sale.id, payment_date=date(2026, 12, 5), received_amount=Q("500.00"))
    (r,) = svcs.title_service.list_sale_receivables()
    assert (r.received_amount, r.remaining_amount, r.payment_status) == (
        Q("500.00"), Q("1500.00"), PaymentStatus.PARTIALLY_PAID,
    )
    svcs.sale_service.register_sale_payment(sale.id, payment_date=date(2026, 12, 6))
    assert svcs.title_service.list_sale_receivables() == []
    # O pagamento do comprador entrou no caixa da cooperativa por registro próprio.
    assert svcs.title_service.get_projected_cash_flow(as_of=date(2026, 12, 6)).realized_balance == Q("2000.00")


def test_cancelled_sale_is_not_a_receivable(db_session):
    svcs = _svcs()
    sale = _coop_sale(svcs, deferred=False, qty="5.000")
    svcs.sale_service.cancel_sale(sale.id)
    assert svcs.title_service.list_sale_receivables() == []


def test_unrelated_manual_receivable_is_still_allowed(db_session):
    svcs = _svcs()
    (t,) = _manual_receivable(svcs, str(uuid4()))
    assert t.original_amount == Q("2000.00")


def test_sale_receivables_require_finance_read(db_session):
    svcs = _svcs()
    _coop_sale(svcs)
    _login(UserRole.TECNICO)
    with pytest.raises(PermissionDeniedError):
        svcs.title_service.list_sale_receivables()
