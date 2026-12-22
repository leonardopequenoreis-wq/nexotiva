# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""R5-05 (rodada 5 de auditoria, 21/12/2026): categorias padrão só numa escrita, com trilha.

As 12 categorias financeiras padrão eram criadas pela própria consulta (``list_categories``),
inclusive pelo perfil Consulta, e sem linha em ``audit_logs`` (regra 4 do AGENTS.md). Agora:

- a consulta não grava nada;
- a criação acontece numa escrita explícita (lançamento, baixa com caixa, estorno, adesão) e
  grava uma linha ``CREATE FinancialCategory`` com ``event = "default_categories"``.
"""

import json

import pytest
from sqlalchemy import func, select

from coopera.application.bootstrap import build_application_services
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import (
    AuditLogModel,
    FinancialCategoryModel,
    SyncEventModel,
)
from tests.integration.test_inc210_legacy_attestation import _as
from tests.integration.test_sale_payment_settlement import _seed_pending_sale


def _count(session, model) -> int:
    return session.execute(select(func.count()).select_from(model)).scalar_one()


def _category_trail(session) -> list[AuditLogModel]:
    rows = session.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_name == "FinancialCategory")
    ).all()
    return [r for r in rows if json.loads(r.details_json or "{}").get("event") == "default_categories"]


def test_consulta_reading_finance_writes_nothing(db_session):
    sv = build_application_services()
    assert _count(db_session, FinancialCategoryModel) == 0
    events_before = _count(db_session, SyncEventModel)
    with _as(UserRole.CONSULTA, "consulta.sede"):
        assert sv.finance_service.list_categories() == []
        with pytest.raises(CooperaDomainError):
            sv.finance_service.ensure_default_categories()
    assert _count(db_session, FinancialCategoryModel) == 0
    assert _count(db_session, SyncEventModel) == events_before
    assert _category_trail(db_session) == []


def test_explicit_creation_writes_one_audit_line_once(db_session):
    sv = build_application_services()
    with _as(UserRole.FINANCEIRO, "caixa.sede"):
        assert sv.finance_service.ensure_default_categories() == 12
        assert len(sv.finance_service.list_categories()) == 12
        assert sv.finance_service.ensure_default_categories() == 0  # já existem: nada muda
    (line,) = _category_trail(db_session)
    assert line.action == "CREATE"
    assert line.user == "caixa.sede"
    details = json.loads(line.details_json)
    assert details["count"] == 12
    stored = {row.id for row in db_session.scalars(select(FinancialCategoryModel)).all()}
    assert {c["id"] for c in details["categories"]} == stored


def test_payment_with_cash_entry_creates_categories_with_trail(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    assert _count(db_session, FinancialCategoryModel) == 0
    with _as(UserRole.FINANCEIRO, "caixa.sede"):
        sv.sale_service.register_sale_payment(sale.id, received_amount="100,00", record_in_finance=True)
    assert _count(db_session, FinancialCategoryModel) == 12
    (line,) = _category_trail(db_session)
    assert line.user == "caixa.sede"


def test_payment_without_cash_entry_does_not_create_categories(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    with _as(UserRole.FINANCEIRO, "caixa.sede"):
        sv.sale_service.register_sale_payment(sale.id, received_amount="100,00", record_in_finance=False)
    assert _count(db_session, FinancialCategoryModel) == 0
