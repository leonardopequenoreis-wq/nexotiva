# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Entrega registrada muito depois da data física (D-07, decisão "Exigir observação", 6/12/2026).

Uma entrega com data de mais de 30 dias antes do dia do lançamento só é aceita com o motivo do
atraso escrito na Observação. Nada é perdido: o registro continua possível e fica explicado. A
auditoria anota quantos dias de atraso havia. O reenvio idêntico de um pedido já gravado continua
devolvendo o registro anterior, mesmo que o prazo tenha vencido depois. Bases sintéticas.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from coopera.application import receiving_service as receiving_module
from coopera.domain.exceptions import ValidationError
from coopera.domain.receiving import LATE_ENTRY_DAYS, requires_late_reason
from coopera.infrastructure.database.models import AuditLogModel, ReceivingModel
from tests.integration.test_receiving_readiness import ids, proposal, setting  # noqa: F401

TODAY = date(2026, 12, 6)


@pytest.fixture
def fixed_today(monkeypatch):
    monkeypatch.setattr(receiving_module, "_today", lambda: TODAY)
    return TODAY


def test_limit_is_thirty_days_and_the_boundary_is_inclusive():
    assert LATE_ENTRY_DAYS == 30
    assert not requires_late_reason(TODAY, TODAY)
    assert not requires_late_reason(TODAY - timedelta(days=30), TODAY)
    assert requires_late_reason(TODAY - timedelta(days=31), TODAY)
    assert not requires_late_reason(TODAY + timedelta(days=1), TODAY)


@pytest.mark.parametrize("notes", ["", "   "])
def test_late_delivery_without_reason_is_refused_and_nothing_is_stored(setting, db_session, fixed_today, notes):  # noqa: F811
    late = fixed_today - timedelta(days=31)
    with pytest.raises(ValidationError) as caught:
        setting["service"].submit_proposal(proposal(setting, occurred_on=late, notes=notes))
    message = str(caught.value)
    assert "05/11/2026" in message and "mais de 30 dias" in message and "Observação" in message
    assert db_session.scalars(select(ReceivingModel)).all() == []


def test_delivery_on_the_limit_needs_no_reason(setting, fixed_today):  # noqa: F811
    on_limit = fixed_today - timedelta(days=30)
    row = setting["service"].submit_proposal(proposal(setting, occurred_on=on_limit, notes=""))
    assert row.status == "PENDING" and row.notes == ""


def test_late_delivery_with_reason_is_accepted_and_audited(setting, db_session, fixed_today):  # noqa: F811
    late = fixed_today - timedelta(days=45)
    row = setting["service"].submit_proposal(
        proposal(setting, occurred_on=late, notes="Caderno de campo achado só agora")
    )
    assert row.status == "PENDING" and row.occurred_on == late
    audit = db_session.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_id == row.id, AuditLogModel.entity_name == "Receiving")
    ).one()
    assert json.loads(audit.details_json)["registro_atrasado_dias"] == "45"


def test_on_time_delivery_audit_has_no_delay_mark(setting, db_session, fixed_today):  # noqa: F811
    row = setting["service"].submit_proposal(proposal(setting, occurred_on=fixed_today, notes=""))
    audit = db_session.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_id == row.id, AuditLogModel.entity_name == "Receiving")
    ).one()
    assert "registro_atrasado_dias" not in json.loads(audit.details_json)


def test_identical_resend_after_the_limit_returns_the_stored_record(setting, monkeypatch):  # noqa: F811
    monkeypatch.setattr(receiving_module, "_today", lambda: TODAY)
    command = proposal(setting, occurred_on=TODAY, notes="")
    stored = setting["service"].submit_proposal(command)
    monkeypatch.setattr(receiving_module, "_today", lambda: TODAY + timedelta(days=40))
    assert setting["service"].submit_proposal(command) == stored
    with pytest.raises(ValidationError, match="mais de 30 dias"):
        setting["service"].submit_proposal(proposal(setting, occurred_on=TODAY, notes=""))


def test_future_check_uses_the_same_clock(setting, fixed_today):  # noqa: F811
    with pytest.raises(ValidationError, match="futuro"):
        setting["service"].submit_proposal(proposal(setting, occurred_on=fixed_today + timedelta(days=2), notes=""))
    assert setting["service"].submit_proposal(proposal(setting, occurred_on=fixed_today + timedelta(days=1), notes=""))
