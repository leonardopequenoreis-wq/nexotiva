# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 179 — títulos de venda particular: portas que o Inc 167 deixou abertas (rodada 4, C-01 e C-04).

* C-01: o extrato pedido sem particulares (``include_private=False``, como no PDF do cooperado) ainda
  trazia o título particular para o Administrador e o Gestor, porque o filtro só olhava a permissão.
* C-04: sem PRIVATE_MEMBER_READ, o título particular continuava alcançável pelo id (baixas, baixa,
  estorno, cancelamento e emissão a partir da apuração), a retenção respondia com uma mensagem que
  revelava a modalidade, e o alerta de documentos do painel contava documentos que a lista esconde.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.dtos import FinancialTitleCreateDTO, FinancialTitleSettlementCreateDTO
from coopera.domain.exceptions import EntityNotFoundError, PermissionDeniedError
from coopera.domain.value_objects import TitleOriginType, TitleType, UserRole
from tests.integration.test_private_titles_and_documents_inc167 import WITH, WITHOUT, _as, _seed

NOT_FOUND = "não encontrad"


def _settle(d, title_id: str, amount: str = "1.00"):
    _as(UserRole.ADMINISTRADOR)
    return d["svcs"].title_service.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=title_id,
            command_id=str(uuid4()),
            settlement_date=date(2026, 12, 10),
            amount=Decimal(amount),
        )
    )


# --- C-01: extrato sem particulares ----------------------------------------------------------------


@pytest.mark.parametrize("role", WITH)
def test_statement_without_private_leaves_out_private_titles_even_with_permission(db_session, role):
    d = _seed()
    _as(role)
    account = d["svcs"].member_account_service
    without = account.get_member_account_statement(d["member"].id, include_private=False)
    with_private = account.get_member_account_statement(d["member"].id, include_private=True)
    ids_without = {t.id for t in without.receivable_titles}
    ids_with = {t.id for t in with_private.receivable_titles}
    assert d["mediated_title"] in ids_without and d["private_title"] not in ids_without
    assert {d["mediated_title"], d["private_title"]} <= ids_with
    private_open = next(
        t for t in with_private.receivable_titles if t.id == d["private_title"]
    ).remaining_amount
    assert without.total_receivable_open == with_private.total_receivable_open - private_open


@pytest.mark.parametrize("role", WITHOUT)
def test_statement_without_permission_never_shows_private_titles(db_session, role):
    d = _seed()
    _as(role)
    account = d["svcs"].member_account_service
    statement = account.get_member_account_statement(d["member"].id, include_private=False)
    assert d["private_title"] not in {t.id for t in statement.receivable_titles}
    with pytest.raises(PermissionDeniedError):
        account.get_member_account_statement(d["member"].id, include_private=True)


# --- C-04: o título particular não é alcançável pelo id --------------------------------------------


@pytest.mark.parametrize("role", WITHOUT)
def test_settlements_of_a_private_title_are_not_listed(db_session, role):
    d = _seed()
    _settle(d, d["private_title"])
    _settle(d, d["mediated_title"])
    _as(role)
    titles = d["svcs"].title_service
    with pytest.raises(EntityNotFoundError, match=NOT_FOUND):
        titles.list_settlements(d["private_title"])
    assert len(titles.list_settlements(d["mediated_title"])) == 1


def test_financeiro_cannot_settle_reverse_or_cancel_a_private_title(db_session):
    d = _seed()
    settled = _settle(d, d["private_title"])
    _as(UserRole.FINANCEIRO)
    titles = d["svcs"].title_service
    with pytest.raises(EntityNotFoundError, match=NOT_FOUND):
        titles.settle_title(
            FinancialTitleSettlementCreateDTO(
                title_id=d["private_title"],
                command_id=str(uuid4()),
                settlement_date=date(2026, 12, 11),
                amount=Decimal("1.00"),
            )
        )
    with pytest.raises(EntityNotFoundError, match=NOT_FOUND):
        titles.reverse_settlement(settled.id, command_id=str(uuid4()), reason="Teste")
    # Com baixa registrada, o cancelamento diria "já possui baixa": a resposta tem de ser a mesma
    # de um título que não existe.
    with pytest.raises(EntityNotFoundError, match=NOT_FOUND):
        titles.cancel_title(d["private_title"], reason="Teste")
    # O título mediado segue a regra de sempre.
    titles.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=d["mediated_title"],
            command_id=str(uuid4()),
            settlement_date=date(2026, 12, 11),
            amount=Decimal("1.00"),
        )
    )


@pytest.mark.parametrize("role", WITH)
def test_roles_with_permission_still_settle_and_reverse_private_titles(db_session, role):
    d = _seed()
    _as(role)
    titles = d["svcs"].title_service
    settled = titles.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=d["private_title"],
            command_id=str(uuid4()),
            settlement_date=date(2026, 12, 11),
            amount=Decimal("1.00"),
        )
    )
    assert len(titles.list_settlements(d["private_title"])) == 1
    titles.reverse_settlement(settled.id, command_id=str(uuid4()), reason="Teste")
    assert len(titles.list_settlements(d["private_title"])) == 2


def test_financeiro_cannot_issue_a_title_from_a_private_assessment(db_session):
    d = _seed()
    _as(UserRole.FINANCEIRO)
    with pytest.raises(EntityNotFoundError, match=NOT_FOUND):
        d["svcs"].title_service.create_title(
            FinancialTitleCreateDTO(
                title_type=TitleType.RECEIVABLE,
                issue_date=date(2026, 12, 10),
                first_due_date=date(2026, 12, 30),
                total_amount=Decimal("3.00"),
                origin_type=TitleOriginType.CONTRIBUTION,
                origin_id=d["pending_private"].id,
                description="Cobrança",
                member_id=d["member"].id,
            )
        )


def test_retention_answers_not_found_for_a_private_assessment(db_session):
    d = _seed()
    _as(UserRole.FINANCEIRO)
    contributions = d["svcs"].contribution_service
    with pytest.raises(EntityNotFoundError, match=NOT_FOUND):
        contributions.retain_in_settlement(
            command_id=str(uuid4()),
            assessment_id=d["pending_private"].id,
            payable_title_id=str(uuid4()),
            retention_date=date(2026, 12, 10),
        )
    with pytest.raises(EntityNotFoundError, match=NOT_FOUND):
        contributions.reverse_retention(
            command_id=str(uuid4()),
            assessment_id=d["pending_private"].id,
            reason="Teste",
            reversal_date=date(2026, 12, 10),
        )


# --- C-04: alerta de documentos --------------------------------------------------------------------


def _document_alert_count(d) -> int:
    alerts = d["svcs"].dashboard_service.get_actionable_alerts(reference_date=date(2026, 12, 10))
    return next((a.count for a in alerts if a.code == "DOCUMENT_ALERTS"), 0)


def test_document_alert_counts_only_documents_the_list_shows(db_session):
    d = _seed()
    _as(UserRole.ADMINISTRADOR)
    with_permission = _document_alert_count(d)
    assert with_permission >= 2
    for role in WITHOUT:
        _as(role)
        assert _document_alert_count(d) == with_permission - 1, role
