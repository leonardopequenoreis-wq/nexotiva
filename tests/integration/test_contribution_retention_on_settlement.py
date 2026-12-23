# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 Inc 131 — retenção da contribuição no acerto com o cooperado (venda da cooperativa).

Regra: na venda conduzida pela cooperativa, o valor do cooperado (R$ 2.000,00) passa pelo caixa da
cooperativa; a contribuição apurada (R$ 150,00) pode ser retida no acerto, e o repasse cai para
R$ 1.850,00. A retenção é um registro próprio: abate o título a pagar do cooperado por compensação,
sem movimentar caixa, e marca a contribuição como "Retida". Repetir o comando não retém duas vezes.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    ContributionPolicyCreateDTO,
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    MemberCreateDTO,
    PriceFixationCreateDTO,
    ProductCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import (
    CommercialModality,
    ContributionAssessmentStatus,
    TitleOriginType,
    TitleStatus,
    TitleType,
    UserRole,
)
from tests.integration.goods import delivered

Q = Decimal
DAY = date(2026, 12, 10)


def _login(role: UserRole = UserRole.ADMINISTRADOR) -> None:
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username=f"u.{role.value.lower()}", full_name="Operador", role=role)
    )


def _setup(rate: str | None = "7.50"):
    _login()
    svcs = build_application_services()
    if rate is not None:
        for modality in ("COOP_LED", "MEDIATED_DIRECT"):
            svcs.contribution_service.create_policy(
                ContributionPolicyCreateDTO(name=f"Política {modality}", applicable_modality=modality,
                                            rate_percent=Q(rate), effective_from=date(2026, 1, 1))
            )
    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Raimunda"))
    product = svcs.product_service.create_product(ProductCreateDTO(name=f"Cacau {uuid4().hex[:6]}"))
    return svcs, member, product


def _payable(svcs, member, product, qty="200.000", price="10.00"):
    fx = svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(
        command_id=str(uuid4()), member_id=member.id, product_id=product.id, fixation_date=DAY,
        fixed_quantity=Q(qty), unit_price=Q(price), unit="kg", reference_document="Acerto A05",
        receiving_id=delivered(svcs, member.id, product.id, qty, DAY),
    ))
    return svcs.title_service.get_title(fx.payable_title_id)


def _assess(svcs, member, *, modality=CommercialModality.COOP_LED, base="2000.00"):
    return svcs.contribution_service.assess_contribution(
        command_id=str(uuid4()), modality=modality, operation_type="SaleDelivery",
        operation_id=str(uuid4()), member_id=member.id, operation_date=DAY, base_amount=Q(base),
    )


def _retain(svcs, assessment, payable, cmd=None):
    return svcs.contribution_service.retain_in_settlement(
        command_id=cmd or str(uuid4()), assessment_id=assessment.id,
        payable_title_id=payable.id, retention_date=DAY,
    )


def _cash(svcs) -> Decimal:
    return svcs.title_service.get_projected_cash_flow(as_of=DAY).realized_balance


def test_retention_reduces_payout_to_1850_without_moving_cash_and_is_idempotent(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    a = _assess(svcs, member)
    assert a.computed_amount == Q("150.00")

    cmd = str(uuid4())
    r = _retain(svcs, a, payable, cmd)
    assert r.status == ContributionAssessmentStatus.RETAINED
    t = svcs.title_service.get_title(payable.id)
    assert (t.original_amount, t.settled_amount, t.remaining_amount) == (Q("2000.00"), Q("150.00"), Q("1850.00"))
    (st,) = svcs.title_service.list_settlements(payable.id)
    assert st.financial_transaction_id is None and st.amount == Q("150.00")
    assert "Retenção de contribuição" in (st.reason or "")
    assert _cash(svcs) == Q("0.00")

    # Repetir o mesmo comando não retém de novo.
    assert _retain(svcs, a, payable, cmd).status == ContributionAssessmentStatus.RETAINED
    assert svcs.title_service.get_title(payable.id).settled_amount == Q("150.00")
    assert len(svcs.title_service.list_settlements(payable.id)) == 1
    # Outro comando para a mesma contribuição é recusado.
    with pytest.raises(ValidationError, match="já foi retida"):
        _retain(svcs, a, payable)

    # O repasse ao cooperado é o saldo: R$ 1.850,00 saem do caixa.
    svcs.title_service.settle_title(FinancialTitleSettlementCreateDTO(
        title_id=payable.id, command_id=str(uuid4()), settlement_date=DAY, amount=Q("1850.00"),
    ))
    assert svcs.title_service.get_title(payable.id).status == TitleStatus.SETTLED
    assert _cash(svcs) == Q("-1850.00")


def test_recognized_contribution_title_is_settled_by_compensation(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    a = _assess(svcs, member)
    svcs.contribution_service.recognize_assessment(a.id, create_receivable_title=True, due_date=DAY)
    (rec,) = svcs.title_service.list_titles(title_type=TitleType.RECEIVABLE,
                                            origin_type=TitleOriginType.CONTRIBUTION)

    _retain(svcs, a, payable)
    rec = svcs.title_service.get_title(rec.id)
    assert (rec.status, rec.settled_amount) == (TitleStatus.SETTLED, Q("150.00"))
    (st,) = svcs.title_service.list_settlements(rec.id)
    assert st.financial_transaction_id is None
    assert svcs.title_service.get_title(payable.id).remaining_amount == Q("1850.00")
    assert _cash(svcs) == Q("0.00")


def test_retention_refusals(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)

    mediated = _assess(svcs, member, modality=CommercialModality.MEDIATED_DIRECT)
    with pytest.raises(ValidationError, match="venda da cooperativa"):
        _retain(svcs, mediated, payable)

    other = svcs.member_service.create_member(MemberCreateDTO(name="Outro Cooperado"))
    with pytest.raises(ValidationError, match="mesmo cooperado"):
        _retain(svcs, _assess(svcs, other), payable)

    receivable = svcs.title_service.create_title(FinancialTitleCreateDTO(
        title_type=TitleType.RECEIVABLE, issue_date=DAY, first_due_date=DAY, total_amount=Q("2000.00"),
        origin_type=TitleOriginType.MANUAL, member_id=member.id, description="Avulso",
    ))[0]
    with pytest.raises(ValidationError, match="acerto a pagar"):
        _retain(svcs, _assess(svcs, member), receivable)
    for title_type, origin in ((TitleType.RECEIVABLE, TitleOriginType.MEMBER_SETTLEMENT),
                               (TitleType.PAYABLE, TitleOriginType.MANUAL)):
        wrong = svcs.title_service.create_title(FinancialTitleCreateDTO(
            title_type=title_type, issue_date=DAY, first_due_date=DAY, total_amount=Q("2000.00"),
            origin_type=origin, member_id=member.id, description="Outro título",
        ))[0]
        with pytest.raises(ValidationError, match="acerto a pagar"):
            _retain(svcs, _assess(svcs, member), wrong)

    small = _payable(svcs, member, product, qty="10.000")  # R$ 100,00 < R$ 150,00
    with pytest.raises(ValidationError, match="menor que a contribuição"):
        _retain(svcs, _assess(svcs, member), small)

    cancelled = _assess(svcs, member)
    from coopera.infrastructure.database.connection import get_session_factory
    from coopera.infrastructure.database.models import ContributionAssessmentModel
    with get_session_factory()() as s:
        s.get(ContributionAssessmentModel, cancelled.id).status = ContributionAssessmentStatus.CANCELLED.value
        s.commit()
    with pytest.raises(ValidationError, match="cancelada"):
        _retain(svcs, cancelled, payable)

    # Nada foi abatido em nenhuma tentativa recusada.
    assert svcs.title_service.get_title(payable.id).settled_amount == Q("0.00")


def test_zero_rate_has_nothing_to_retain(db_session):
    svcs, member, product = _setup(rate="0.00")
    payable = _payable(svcs, member, product)
    with pytest.raises(ValidationError, match="não há valor a reter"):
        _retain(svcs, _assess(svcs, member), payable)


def test_unconfigured_policy_has_nothing_to_retain(db_session):
    svcs2, member2, product2 = _setup(rate=None)
    payable2 = _payable(svcs2, member2, product2)
    with pytest.raises(ValidationError, match="não está configurada"):
        _retain(svcs2, _assess(svcs2, member2), payable2)


def test_pending_price_cannot_be_retained(db_session):
    from coopera.application.contribution_service import assess_in_session
    from coopera.infrastructure.database.connection import get_session_factory
    from coopera.infrastructure.repositories.audit_repo import AuditRepository

    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    with get_session_factory()() as s:
        row = assess_in_session(
            s, device_id="test", audit_repo=AuditRepository(), operator_name="t", operator_id=None,
            command_id=str(uuid4()), modality=CommercialModality.COOP_LED, operation_type="SaleDelivery",
            operation_id=str(uuid4()), member_id=member.id, operation_date=DAY, base_amount=None, notes=None,
        )
        s.commit()
        pending_id = row.id
    pending = svcs.contribution_service.get_assessment(pending_id)
    assert pending.status == ContributionAssessmentStatus.PENDING_PRICE
    with pytest.raises(ValidationError, match="pendente de preço"):
        _retain(svcs, pending, payable)


def test_retention_settlement_cannot_be_reversed_alone(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    _retain(svcs, _assess(svcs, member), payable)
    (st,) = svcs.title_service.list_settlements(payable.id)
    with pytest.raises(ValidationError, match="retenção de contribuição"):
        svcs.title_service.reverse_settlement(st.id, command_id=str(uuid4()), reason="Engano")
    assert svcs.title_service.get_title(payable.id).settled_amount == Q("150.00")


def test_retention_permissions(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    a = _assess(svcs, member)
    for role in (UserRole.CONSULTA, UserRole.TECNICO):
        _login(role)
        with pytest.raises(PermissionDeniedError):
            _retain(svcs, a, payable)
    _login(UserRole.FINANCEIRO)
    assert _retain(svcs, a, payable).status == ContributionAssessmentStatus.RETAINED
