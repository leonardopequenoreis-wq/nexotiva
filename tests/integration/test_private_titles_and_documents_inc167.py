# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 167 — títulos e documentos de venda particular (2ª auditoria independente de seg.164.1).

O Inc 152 escondeu as apurações de venda particular (``PRIVATE_MEMBER``) de quem não tem
PRIVATE_MEMBER_READ, mas o que nasce delas continuava à vista:

- o título a receber da apuração reconhecida aparecia na lista de títulos, na consulta por id e no
  extrato do cooperado, com a política e a taxa na descrição;
- quem tem FINANCE_WRITE reconhecia a apuração particular pelo id, mesmo sem poder vê-la;
- os registros de título e de documento na trilha de auditoria não eram mascarados;
- documentos ligados a uma operação particular apareciam na lista e podiam ser alterados.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.audit_service import PRIVATE_DETAILS_MASK
from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    AuditLogFilterDTO,
    CommercialOperationCreateDTO,
    ContributionPolicyCreateDTO,
    MemberCreateDTO,
    OperationalDocumentCreateDTO,
    ProductCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import EntityNotFoundError
from coopera.domain.value_objects import CommercialModality, ContributionAssessmentStatus, UserRole

WITHOUT = [UserRole.CONSULTA, UserRole.FINANCEIRO]
WITH = [UserRole.ADMINISTRADOR, UserRole.GESTOR]


def _as(role: UserRole) -> None:
    SessionContext.set_current_user(
        UserDTO(
            id=str(uuid4()), username=f"i167_{role.value.lower()}", full_name=f"Perfil {role.value}",
            role=role, is_active=True,
        )
    )


def _seed():
    """Administrador registra uma venda mediada e duas particulares do mesmo cooperado.

    A mediada e a primeira particular são reconhecidas com título a receber; a segunda particular
    fica só apurada. Cada operação ganha um documento ligado a ela.
    """
    svcs = build_application_services()
    _as(UserRole.ADMINISTRADOR)
    member = svcs.member_service.create_member(MemberCreateDTO(name="Cooperada I167"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Polpa I167", default_unit="kg", category="Frutas")
    )
    svcs.contribution_service.create_policy(
        ContributionPolicyCreateDTO(
            name="Taxa I167", applicable_modality="ALL", rate_percent=Decimal("5.00"),
            effective_from=date(2026, 1, 1),
        )
    )

    def operation(modality: CommercialModality, amount: str):
        op = svcs.commercial_operation_service.record_operation(
            CommercialOperationCreateDTO(
                command_id=str(uuid4()), modality=modality, operation_date=date(2026, 12, 5),
                member_id=member.id, buyer_name=f"Comprador {modality.value}", product_id=product.id,
                product_name=product.name, quantity=Decimal("4.000"), unit="kg",
                gross_amount=Decimal(amount),
            )
        )
        a = svcs.contribution_service.assess_contribution(
            command_id=str(uuid4()), modality=modality, operation_type="CommercialOperation",
            operation_id=op.id, member_id=member.id, operation_date=op.operation_date,
            base_amount=op.gross_amount,
        )
        return op, a

    def recognize(assessment) -> str:
        return svcs.contribution_service.recognize_assessment(
            assessment.id, create_receivable_title=True, due_date=date(2026, 12, 20)
        ).title_id

    def document(op, title: str) -> str:
        return svcs.document_service.create_document(
            OperationalDocumentCreateDTO(
                entity_type="COMMERCIAL_OPERATION", entity_id=op.id, doc_type="Recibo", title=title,
            )
        ).id

    mediated_op, mediated_a = operation(CommercialModality.MEDIATED_DIRECT, "200.00")
    private_op, private_a = operation(CommercialModality.PRIVATE_MEMBER, "80.00")
    _pending_op, pending_a = operation(CommercialModality.PRIVATE_MEMBER, "60.00")
    seed = {
        "svcs": svcs,
        "member": member,
        "mediated_op": mediated_op,
        "private_op": private_op,
        "mediated_title": recognize(mediated_a),
        "private_title": recognize(private_a),
        "pending_private": pending_a,
        "mediated_doc": document(mediated_op, "Recibo da venda mediada"),
        "private_doc": document(private_op, "Recibo da venda particular"),
    }
    assert seed["mediated_title"] and seed["private_title"]
    return seed


# --- Títulos ----------------------------------------------------------------------------------


@pytest.mark.parametrize("role", WITHOUT)
def test_roles_without_permission_do_not_see_titles_of_private_sales(db_session, role):
    d = _seed()
    _as(role)
    titles = d["svcs"].title_service

    assert {t.id for t in titles.list_titles()} == {d["mediated_title"]}
    assert {t.id for t in titles.list_titles(member_id=d["member"].id)} == {d["mediated_title"]}
    assert titles.get_title(d["mediated_title"]).id == d["mediated_title"]
    with pytest.raises(EntityNotFoundError):
        titles.get_title(d["private_title"])

    statement = d["svcs"].member_account_service.get_member_account_statement(d["member"].id)
    assert [t.id for t in statement.receivable_titles] == [d["mediated_title"]]


@pytest.mark.parametrize("role", WITH)
def test_roles_with_permission_still_see_titles_of_private_sales(db_session, role):
    d = _seed()
    _as(role)
    titles = d["svcs"].title_service

    assert {t.id for t in titles.list_titles()} == {d["mediated_title"], d["private_title"]}
    assert titles.get_title(d["private_title"]).id == d["private_title"]
    # C-01 (Inc 179): com a permissão, o título particular entra quando o extrato pede particulares.
    statement = d["svcs"].member_account_service.get_member_account_statement(
        d["member"].id, include_private=True
    )
    assert {t.id for t in statement.receivable_titles} == {d["mediated_title"], d["private_title"]}


def test_without_permission_a_private_assessment_cannot_be_recognized(db_session):
    d = _seed()
    pending = d["pending_private"]
    _as(UserRole.FINANCEIRO)
    with pytest.raises(EntityNotFoundError):
        d["svcs"].contribution_service.recognize_assessment(pending.id, create_receivable_title=True)

    _as(UserRole.ADMINISTRADOR)
    after = d["svcs"].contribution_service.get_assessment(pending.id)
    assert after.status != ContributionAssessmentStatus.RECOGNIZED
    assert after.title_id is None


def _details_by_entity(entity_name: str) -> dict[str, list[str | None]]:
    logs = build_application_services().audit_service.query_logs(
        AuditLogFilterDTO(entity_name=entity_name, limit=1000)
    )
    found: dict[str, list[str | None]] = {}
    for log in logs:
        found.setdefault(log.entity_id, []).append(log.details_json)
    return found


def test_title_audit_of_a_private_sale_is_masked_without_permission(db_session):
    d = _seed()
    d["svcs"].title_service.cancel_title(d["private_title"], reason="Lançado em duplicidade")

    _as(UserRole.CONSULTA)
    seen = _details_by_entity("FinancialTitle")
    assert len(seen[d["private_title"]]) == 2  # emissão e cancelamento
    assert set(seen[d["private_title"]]) == {PRIVATE_DETAILS_MASK}
    assert PRIVATE_DETAILS_MASK not in seen[d["mediated_title"]]

    _as(UserRole.GESTOR)
    seen = _details_by_entity("FinancialTitle")
    assert all(
        json.loads(details)["modality"] == "PRIVATE_MEMBER" for details in seen[d["private_title"]]
    )
    assert "modality" not in json.loads(seen[d["mediated_title"]][0])


# --- Documentos -------------------------------------------------------------------------------


@pytest.mark.parametrize("role", WITHOUT)
def test_roles_without_permission_do_not_see_documents_of_private_sales(db_session, role):
    d = _seed()
    _as(role)
    docs = d["svcs"].document_service

    assert {x.id for x in docs.list_documents()} == {d["mediated_doc"]}
    assert {x.id for x in docs.list_documents(entity_type="COMMERCIAL_OPERATION")} == {d["mediated_doc"]}
    assert {x.id for x in docs.list_documents(entity_id=d["private_op"].id)} == set()


@pytest.mark.parametrize("role", WITH)
def test_roles_with_permission_still_see_documents_of_private_sales(db_session, role):
    d = _seed()
    _as(role)
    ids = {x.id for x in d["svcs"].document_service.list_documents()}
    assert ids == {d["mediated_doc"], d["private_doc"]}


def test_without_permission_a_document_of_a_private_sale_cannot_be_changed(db_session):
    d = _seed()
    _as(UserRole.FINANCEIRO)
    docs = d["svcs"].document_service
    with pytest.raises(EntityNotFoundError):
        docs.update_status(d["private_doc"], "VALIDATED")
    with pytest.raises(EntityNotFoundError):
        docs.delete_document(d["private_doc"], reason="teste")
    assert docs.update_status(d["mediated_doc"], "VALIDATED").status == "VALIDATED"

    _as(UserRole.ADMINISTRADOR)
    still = {x.id: x.status for x in docs.list_documents()}
    assert still[d["private_doc"]] == "PENDING"


def test_without_permission_a_document_cannot_be_linked_to_a_private_sale(db_session):
    d = _seed()
    _as(UserRole.FINANCEIRO)
    docs = d["svcs"].document_service

    def link(op) -> str:
        return docs.create_document(
            OperationalDocumentCreateDTO(
                entity_type="COMMERCIAL_OPERATION", entity_id=op.id, doc_type="Nota", title="Nota I167",
            )
        ).id

    with pytest.raises(EntityNotFoundError):
        link(d["private_op"])
    assert link(d["mediated_op"])


def test_document_audit_of_a_private_sale_is_masked_without_permission(db_session):
    d = _seed()
    _as(UserRole.CONSULTA)
    seen = _details_by_entity("OperationalDocument")
    assert seen[d["private_doc"]] == [PRIVATE_DETAILS_MASK]
    assert PRIVATE_DETAILS_MASK not in seen[d["mediated_doc"]]

    _as(UserRole.ADMINISTRADOR)
    assert json.loads(_details_by_entity("OperationalDocument")[d["private_doc"]][0])["modality"] == (
        "PRIVATE_MEMBER"
    )
