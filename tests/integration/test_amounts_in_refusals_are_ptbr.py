# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Recusas mostram valores como a pessoa os escreve, e a retenção antiga continua estornável."""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D
from uuid import uuid4

import pytest

import coopera.application.dtos as d
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.value_objects import (
    CommercialModality,
    ContributionAssessmentStatus,
    DocumentEntityType,
    Permission,
    UserRole,
)
from coopera.infrastructure.database.models import FinancialTitleSettlementModel, MemberModel
from tests.integration import test_contribution_retention_on_settlement as retention
from tests.integration import test_refused_commands_leave_no_trace as scenario
from tests.integration.test_refused_commands_leave_no_trace import DAY, NONE, _change, cmd

w = scenario.w


def test_refusals_write_amounts_the_brazilian_way(w):
    s = w.s
    cases = (
        (lambda: s.title_service.settle_title(_change(w.settle_dto, command_id=cmd(), amount=D("1234.5"))),
         "O valor informado (R$ 1.234,50) excede o saldo em aberto do título (R$ 70,00)."),
        (lambda: s.sale_delivery_service.record_event(_change(w.delivery_dto, command_id=cmd(), quantity=D(5000))),
         "Quantidade de entrega (5.000,0 kg) excede o saldo pendente do item (80,0 kg)."),
        (lambda: s.sale_delivery_service.record_event(
            _change(w.delivery_dto, command_id=cmd(), quantity=D(5), accepted_quantity=D("7.25"))),
         "A quantidade aceita (7,25) não pode ser maior que a entregue (5,0)."),
        (lambda: s.custody_authorization_service.authorize_release(
            _change(w.auth, command_id=cmd(), quantity=D(90000), receiving_id=None)),
         "liberar 90.000,0 kg"),
    )
    for command, expected in cases:
        with pytest.raises(ValidationError) as refused:
            command()
        assert expected in str(refused.value)


def test_document_of_a_deleted_member_is_refused(w, db_session):
    row = db_session.get(MemberModel, w.member.id)
    row.deleted_at = row.updated_at
    db_session.commit()
    dto = _change(w.document_dto, entity_type=DocumentEntityType.MEMBER, entity_id=w.member.id)
    with pytest.raises(EntityNotFoundError, match="Cooperado não encontrado"):
        w.s.document_service.create_document(dto)


def test_document_of_an_existing_record_is_still_accepted(w):
    for kind, record in (
        (DocumentEntityType.MEMBER, w.member), (DocumentEntityType.SALE, w.sale),
        (DocumentEntityType.COMMERCIAL_OPERATION, w.operation),
    ):
        saved = w.s.document_service.create_document(_change(w.document_dto, entity_type=kind, entity_id=record.id))
        assert saved.entity_id == record.id and record.id[:8] not in saved.entity_label


def test_hidden_private_operation_and_missing_one_get_the_same_answer(w):
    private = w.s.commercial_operation_service.record_operation(d.CommercialOperationCreateDTO(
        cmd(), CommercialModality.PRIVATE_MEMBER, DAY, w.member.id, "Vizinho", "Cacau", D(5), "kg", D(40)))
    SessionContext.set_current_user(
        d.UserDTO(id=cmd(), username="consulta", full_name="Financeiro", role=UserRole.FINANCEIRO))
    assert not SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ)
    answers = set()
    for operation_id in (private.id, NONE):
        with pytest.raises(EntityNotFoundError) as refused:
            w.s.document_service.create_document(_change(
                w.document_dto, entity_type=DocumentEntityType.COMMERCIAL_OPERATION, entity_id=operation_id))
        answers.add(str(refused.value))
    assert answers == {"Operação comercial não encontrada."}


@pytest.mark.parametrize("old_format", [False, True])
def test_retention_is_reversible_in_both_texts(db_session, old_format):
    """O motivo gravado é a chave que reencontra a baixa; o texto com ponto é o de antes de 22/12/2026."""
    svcs, member, product = retention._setup()
    payable = retention._payable(svcs, member, product)
    assessment = retention._assess(svcs, member)
    retention._retain(svcs, assessment, payable)
    (settled,) = svcs.title_service.list_settlements(payable.id)
    assert settled.reason.endswith("— R$ 150,00")
    if old_format:
        row = db_session.get(FinancialTitleSettlementModel, settled.id)
        row.reason = settled.reason.replace("150,00", "150.00")
        db_session.commit()

    assert [a.id for a in svcs.contribution_service.list_retentions_on_title(payable.id)] == [assessment.id]
    undone = svcs.contribution_service.reverse_retention(
        command_id=str(uuid4()), assessment_id=assessment.id, reason="Retida por engano", reversal_date=date.today())
    assert undone.status != ContributionAssessmentStatus.RETAINED
    assert svcs.title_service.get_title(payable.id).remaining_amount == D("2000.00")
