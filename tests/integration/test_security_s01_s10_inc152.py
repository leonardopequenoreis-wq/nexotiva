# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 152 — achados S01 e S10 da auditoria de segurança (11/12/2026).

S01: apurações de contribuição de venda particular (``PRIVATE_MEMBER``) não aparecem para quem
     não tem PRIVATE_MEMBER_READ (Consulta, Financeiro): na lista, na consulta por id, na
     prestação de contas, no extrato do cooperado e nos registros de alteração da trilha.
S10: a troca de senha não aceita a mesma senha atual (em especial a temporária definida pelo
     administrador, que ele conhece).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.audit_service import PRIVATE_DETAILS_MASK, AuditService
from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    AuditLogFilterDTO,
    CommercialOperationCreateDTO,
    ContributionPolicyCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    UserCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.value_objects import CommercialModality, UserRole

PERIOD = (date(2026, 12, 1), date(2026, 12, 31))


def _user(role: UserRole) -> UserDTO:
    return UserDTO(
        id=str(uuid4()), username=f"s01_{role.value.lower()}", full_name=f"Perfil {role.value}",
        role=role, is_active=True,
    )


def _seed():
    """Cria uma apuração mediada e uma particular para o mesmo cooperado, ambas reconhecidas."""
    svcs = build_application_services()
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR))
    member = svcs.member_service.create_member(MemberCreateDTO(name="Cooperada S01"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Polpa S01", default_unit="kg", category="Frutas")
    )
    svcs.contribution_service.create_policy(
        ContributionPolicyCreateDTO(
            name="Taxa S01", applicable_modality="ALL", rate_percent=Decimal("5.00"),
            effective_from=date(2026, 1, 1),
        )
    )
    assessments = {}
    for modality, amount in ((CommercialModality.MEDIATED_DIRECT, "200.00"), (CommercialModality.PRIVATE_MEMBER, "80.00")):
        op = svcs.commercial_operation_service.record_operation(
            CommercialOperationCreateDTO(
                command_id=str(uuid4()), modality=modality, operation_date=date(2026, 12, 5),
                member_id=member.id, buyer_name="Comprador S01", product_id=product.id,
                product_name=product.name, quantity=Decimal("4.000"), unit="kg",
                gross_amount=Decimal(amount),
            )
        )
        a = svcs.contribution_service.assess_contribution(
            command_id=str(uuid4()), modality=modality, operation_type="CommercialOperation",
            operation_id=op.id, member_id=member.id, operation_date=op.operation_date,
            base_amount=op.gross_amount,
        )
        svcs.contribution_service.recognize_assessment(a.id)
        assessments[modality] = a
    return svcs, member, assessments[CommercialModality.MEDIATED_DIRECT], assessments[CommercialModality.PRIVATE_MEMBER]


@pytest.mark.parametrize("role", [UserRole.CONSULTA, UserRole.FINANCEIRO])
def test_roles_without_permission_do_not_see_private_assessments(db_session, role):
    svcs, member, mediated, private = _seed()
    SessionContext.set_current_user(_user(role))
    contrib = svcs.contribution_service

    assert [a.id for a in contrib.list_assessments()] == [mediated.id]
    assert [a.id for a in contrib.list_assessments(member_id=member.id)] == [mediated.id]
    assert contrib.get_assessment(mediated.id).id == mediated.id
    with pytest.raises(EntityNotFoundError):
        contrib.get_assessment(private.id)

    report = contrib.build_accountability_report(*PERIOD)
    # Inc 160 (decisão de 12/12/2026): só a linha agregada, sem política, taxa nem documento.
    from coopera.application.contribution_service import PRIVATE_AGGREGATE_LABEL

    private_rows = [row for row in report.by_policy if row.modality == "PRIVATE_MEMBER"]
    assert [(r.policy_name, r.applied_rate_percent, r.reference_document) for r in private_rows] == [
        (PRIVATE_AGGREGATE_LABEL, None, None)]

    statement = svcs.member_account_service.get_member_account_statement(member.id)
    assert [c.id for c in statement.contributions] == [mediated.id]


@pytest.mark.parametrize("role", [UserRole.ADMINISTRADOR, UserRole.GESTOR])
def test_roles_with_permission_still_see_private_assessments(db_session, role):
    svcs, member, mediated, private = _seed()
    SessionContext.set_current_user(_user(role))
    contrib = svcs.contribution_service

    assert {a.id for a in contrib.list_assessments()} == {mediated.id, private.id}
    assert contrib.get_assessment(private.id).id == private.id
    report = contrib.build_accountability_report(*PERIOD)
    assert "PRIVATE_MEMBER" in {row.modality for row in report.by_policy}
    statement = svcs.member_account_service.get_member_account_statement(member.id, include_private=True)
    assert {c.id for c in statement.contributions} == {mediated.id, private.id}


def test_assessment_updates_in_the_audit_trail_are_masked_for_consulta(db_session):
    _svcs, _member, mediated, private = _seed()
    SessionContext.set_current_user(_user(UserRole.CONSULTA))
    logs = AuditService().query_logs(AuditLogFilterDTO(limit=1000))
    updates = {
        log.entity_id: log for log in logs
        if log.entity_name == "ContributionAssessment" and log.action.value == "UPDATE"
    }
    assert set(updates) == {mediated.id, private.id}
    assert updates[private.id].details_json == PRIVATE_DETAILS_MASK
    assert updates[mediated.id].details_json != PRIVATE_DETAILS_MASK


def test_every_assessment_audit_entry_records_the_modality():
    """Sem a modalidade nos detalhes, a trilha não consegue esconder a alteração particular."""
    import ast
    import inspect

    from coopera.application import contribution_service

    tree = ast.parse(inspect.getsource(contribution_service))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "log"
        and any(
            kw.arg == "entity_name" and isinstance(kw.value, ast.Constant) and kw.value.value == "ContributionAssessment"
            for kw in node.keywords
        )
    ]
    assert len(calls) >= 5
    for call in calls:
        details = next(kw.value for kw in call.keywords if kw.arg == "details")
        keys = {k.value for k in details.keys if isinstance(k, ast.Constant)}
        assert "modality" in keys, f"linha {call.lineno}: log de ContributionAssessment sem modality"


# --- S10 ---------------------------------------------------------------------------------------

def test_password_change_refuses_the_same_password(auth_service, user_service):
    auth_service.bootstrap_first_admin(
        full_name="Admin S10", username="admin.s10", password="senha-master-12345",
    )
    with SessionContext.system_scope():
        user_service.create_user(
            UserCreateDTO(
                username="operador.s10", full_name="Operador S10", password="senha-temp-12345",
                role=UserRole.TECNICO, must_change_password=True,
            )
        )
    assert auth_service.login(username="operador.s10", password="senha-temp-12345").must_change_password
    with pytest.raises(ValidationError, match="diferente da atual"):
        auth_service.change_own_password(current_password="senha-temp-12345", new_password="senha-temp-12345")
    # A troca continua pendente: a senha temporária, que o administrador conhece, não vale como definitiva.
    assert auth_service.login(username="operador.s10", password="senha-temp-12345").must_change_password
    updated = auth_service.change_own_password(
        current_password="senha-temp-12345", new_password="nova-senha-pessoal-12345",
    )
    assert updated.must_change_password is False
