# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 Inc 141 — estorno da retenção da contribuição no acerto (decisão do responsável, 11/12/2026).

Decisão: "Criar 'Estornar retenção'". O estorno desfaz as duas pontas da retenção de uma vez:
o repasse ao cooperado volta a crescer pelo valor retido (o título a pagar do acerto reabre) e a
contribuição volta a ficar a cobrar, no estado que tinha antes ("Calculada" ou "Reconhecida", com o
título a receber reaberto). Não mexe no caixa, como a retenção também não mexeu. Exige motivo, fica
na auditoria e é idempotente pelo identificador do comando. Depois do estorno é possível reter de novo.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    ContributionPolicyCreateDTO,
    FinancialTitleSettlementCreateDTO,
    MemberCreateDTO,
    PriceFixationCreateDTO,
    ProductCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import EntityNotFoundError, PermissionDeniedError, ValidationError
from coopera.domain.value_objects import (
    CommercialModality,
    ContributionAssessmentStatus,
    TitleOriginType,
    TitleStatus,
    TitleType,
    UserRole,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from tests.integration.goods import delivered

Q = Decimal
DAY = date(2026, 12, 10)
LATER = date(2026, 12, 11)


def _login(role: UserRole = UserRole.ADMINISTRADOR) -> None:
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username=f"u.{role.value.lower()}", full_name="Operador", role=role)
    )


def _setup():
    _login()
    svcs = build_application_services()
    svcs.contribution_service.create_policy(ContributionPolicyCreateDTO(
        name="Política COOP_LED", applicable_modality="COOP_LED", rate_percent=Q("7.50"),
        effective_from=date(2026, 1, 1),
    ))
    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Raimunda"))
    product = svcs.product_service.create_product(ProductCreateDTO(name=f"Cacau {uuid4().hex[:6]}"))
    return svcs, member, product


def _payable(svcs, member, product):
    fx = svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(
        command_id=str(uuid4()), member_id=member.id, product_id=product.id, fixation_date=DAY,
        fixed_quantity=Q("200.000"), unit_price=Q("10.00"), unit="kg", reference_document="Acerto A05",
        receiving_id=delivered(svcs, member.id, product.id, 200, DAY),
    ))
    return svcs.title_service.get_title(fx.payable_title_id)


def _assess(svcs, member, base="2000.00"):
    return svcs.contribution_service.assess_contribution(
        command_id=str(uuid4()), modality=CommercialModality.COOP_LED, operation_type="SaleDelivery",
        operation_id=str(uuid4()), member_id=member.id, operation_date=DAY, base_amount=Q(base),
    )


def _retain(svcs, a, payable):
    return svcs.contribution_service.retain_in_settlement(
        command_id=str(uuid4()), assessment_id=a.id, payable_title_id=payable.id, retention_date=DAY,
    )


def _reverse(svcs, a, cmd=None, reason="Retido no acerto errado"):
    return svcs.contribution_service.reverse_retention(
        command_id=cmd or str(uuid4()), assessment_id=a.id, reason=reason, reversal_date=LATER,
    )


def _cash(svcs) -> Decimal:
    return svcs.title_service.get_projected_cash_flow(as_of=LATER).realized_balance


def test_reversal_gives_back_payout_and_contribution_and_allows_retaining_again(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    a = _assess(svcs, member)
    _retain(svcs, a, payable)

    r = _reverse(svcs, a)
    assert r.status == ContributionAssessmentStatus.CALCULATED
    t = svcs.title_service.get_title(payable.id)
    assert (t.status, t.settled_amount, t.remaining_amount) == (TitleStatus.OPEN, Q("0.00"), Q("2000.00"))
    orig, rev = svcs.title_service.list_settlements(payable.id)
    assert rev.is_reversal and rev.reversed_settlement_id == orig.id
    assert rev.financial_transaction_id is None and rev.amount == Q("150.00")
    assert rev.reason == "Retido no acerto errado" and rev.settlement_date == LATER
    assert _cash(svcs) == Q("0.00")  # nem a retenção nem o estorno passam pelo caixa

    assert _retain(svcs, a, payable).status == ContributionAssessmentStatus.RETAINED
    assert svcs.title_service.get_title(payable.id).remaining_amount == Q("1850.00")


def test_recognized_contribution_goes_back_to_recognized_with_receivable_reopened(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    a = _assess(svcs, member)
    svcs.contribution_service.recognize_assessment(a.id, create_receivable_title=True, due_date=DAY)
    (rec,) = svcs.title_service.list_titles(title_type=TitleType.RECEIVABLE,
                                            origin_type=TitleOriginType.CONTRIBUTION)
    _retain(svcs, a, payable)
    assert svcs.title_service.get_title(rec.id).status == TitleStatus.SETTLED

    assert _reverse(svcs, a).status == ContributionAssessmentStatus.RECOGNIZED
    rec = svcs.title_service.get_title(rec.id)
    assert (rec.status, rec.settled_amount, rec.remaining_amount) == (TitleStatus.OPEN, Q("0.00"), Q("150.00"))
    assert svcs.title_service.get_title(payable.id).remaining_amount == Q("2000.00")
    assert _cash(svcs) == Q("0.00")


def test_recognized_without_receivable_title_goes_back_to_recognized(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    a = _assess(svcs, member)
    svcs.contribution_service.recognize_assessment(a.id, create_receivable_title=False)
    _retain(svcs, a, payable)
    assert _reverse(svcs, a).status == ContributionAssessmentStatus.RECOGNIZED


def test_reversal_after_payout_paid_leaves_the_retained_part_owed_to_the_member(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    a = _assess(svcs, member)
    _retain(svcs, a, payable)
    svcs.title_service.settle_title(FinancialTitleSettlementCreateDTO(
        title_id=payable.id, command_id=str(uuid4()), settlement_date=DAY, amount=Q("1850.00"),
    ))
    assert _cash(svcs) == Q("-1850.00")

    _reverse(svcs, a)
    t = svcs.title_service.get_title(payable.id)
    assert (t.status, t.remaining_amount) == (TitleStatus.PARTIALLY_SETTLED, Q("150.00"))
    assert _cash(svcs) == Q("-1850.00")


def test_reversal_reverses_only_its_own_retention(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    a = _assess(svcs, member)
    b = _assess(svcs, member, base="1000.00")  # contribuição de R$ 75,00
    _retain(svcs, a, payable)
    _retain(svcs, b, payable)
    assert svcs.title_service.get_title(payable.id).remaining_amount == Q("1775.00")

    _reverse(svcs, b)
    assert svcs.contribution_service.get_assessment(a.id).status == ContributionAssessmentStatus.RETAINED
    assert svcs.title_service.get_title(payable.id).remaining_amount == Q("1850.00")
    (rev,) = [st for st in svcs.title_service.list_settlements(payable.id) if st.is_reversal]
    assert rev.amount == Q("75.00")


def test_two_equal_retentions_on_same_settlement_are_reversed_one_by_one(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    a = _assess(svcs, member)
    b = _assess(svcs, member)  # mesma política e mesmo valor: R$ 150,00
    _retain(svcs, a, payable)
    _retain(svcs, b, payable)
    assert svcs.title_service.get_title(payable.id).remaining_amount == Q("1700.00")
    _reverse(svcs, b)
    _reverse(svcs, a)
    t = svcs.title_service.get_title(payable.id)
    assert (t.status, t.remaining_amount) == (TitleStatus.OPEN, Q("2000.00"))
    assert sum(1 for st in svcs.title_service.list_settlements(payable.id) if st.is_reversal) == 2


def test_reversal_is_idempotent_and_refuses_what_is_not_retained(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    a = _assess(svcs, member)
    with pytest.raises(ValidationError, match="não está retida"):
        _reverse(svcs, a)
    _retain(svcs, a, payable)

    cmd = str(uuid4())
    _reverse(svcs, a, cmd)
    assert _reverse(svcs, a, cmd).status == ContributionAssessmentStatus.CALCULATED
    assert len(svcs.title_service.list_settlements(payable.id)) == 2
    with pytest.raises(ValidationError, match="não está retida"):
        _reverse(svcs, a)
    with pytest.raises(ValidationError, match="outros dados"):
        _reverse(svcs, a, cmd, reason="Outro motivo")


def test_reversal_requires_reason_command_and_existing_assessment(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    a = _assess(svcs, member)
    _retain(svcs, a, payable)
    with pytest.raises(ValidationError, match="motivo do estorno da retenção"):
        _reverse(svcs, a, reason="   ")
    with pytest.raises(ValidationError, match="comando"):
        svcs.contribution_service.reverse_retention(
            command_id=" ", assessment_id=a.id, reason="Engano", reversal_date=LATER)
    with pytest.raises(EntityNotFoundError):
        svcs.contribution_service.reverse_retention(
            command_id=str(uuid4()), assessment_id=str(uuid4()), reason="Engano", reversal_date=LATER)
    assert svcs.contribution_service.get_assessment(a.id).status == ContributionAssessmentStatus.RETAINED


def test_reversal_permissions_and_audit(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    a = _assess(svcs, member)
    _retain(svcs, a, payable)
    for role in (UserRole.CONSULTA, UserRole.TECNICO):
        _login(role)
        with pytest.raises(PermissionDeniedError):
            _reverse(svcs, a)
        with pytest.raises(PermissionDeniedError):  # a permissão vem antes de qualquer validação
            _reverse(svcs, a, reason=" ")
    _login(UserRole.FINANCEIRO)
    _reverse(svcs, a)

    logs = AuditRepository().list_for_entity("ContributionAssessment", a.id)
    details = [json.loads(x.details_json or "{}") for x in logs]
    rev = [d for d in details if d.get("retention_reversed")]
    assert len(rev) == 1
    assert rev[0]["status"] == "CALCULATED" and rev[0]["reversed_amount"] == "150.00"
    assert rev[0]["payable_title_id"] == payable.id and rev[0]["reason"] == "Retido no acerto errado"


def test_retentions_listed_per_settlement_title(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    other = _payable(svcs, member, product)
    a = _assess(svcs, member)
    b = _assess(svcs, member, base="1000.00")
    _retain(svcs, a, payable)
    _retain(svcs, b, other)
    assert [x.id for x in svcs.contribution_service.list_retentions_on_title(payable.id)] == [a.id]
    assert [x.id for x in svcs.contribution_service.list_retentions_on_title(other.id)] == [b.id]
    _reverse(svcs, a)
    assert svcs.contribution_service.list_retentions_on_title(payable.id) == []


def test_reversing_retention_settlement_alone_points_to_the_new_action(db_session):
    svcs, member, product = _setup()
    payable = _payable(svcs, member, product)
    _retain(svcs, _assess(svcs, member), payable)
    (st,) = svcs.title_service.list_settlements(payable.id)
    with pytest.raises(ValidationError, match="Estornar Retenção"):
        svcs.title_service.reverse_settlement(st.id, command_id=str(uuid4()), reason="Engano")
