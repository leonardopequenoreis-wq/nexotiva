# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Extrato científico: data de admissão e data do cadastro em colunas separadas (B2, 6/12/2026).

Decisão do responsável pelo produto, "As duas, separadas":
- ``Data_Ingresso`` é a data de admissão na cooperativa informada no cadastro; fica vazia quando não
  foi informada (nada é inventado);
- ``Data_Cadastro_Sistema`` é o dia local em que a pessoa foi cadastrada no Nexotiva.
Bases sintéticas; fuso fixado em UTC-3.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from openpyxl import load_workbook
from sqlalchemy import update

from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.entities import Member
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import MemberModel
from coopera.utils import formatting

HEADERS = ["ID_Anonimo", "Comunidade_Anonima", "Situacao_Cadastral", "Data_Ingresso", "Data_Cadastro_Sistema"]


@pytest.fixture(autouse=True)
def _belem_admin(monkeypatch):
    monkeypatch.setattr(formatting, "local_timezone", lambda: timezone(timedelta(hours=-3)))
    SessionContext.set_current_user(
        UserDTO(id="adm", username="adm", full_name="Adm", role=UserRole.ADMINISTRADOR)
    )
    yield
    SessionContext.clear()


def _only_member_row(report_service, tmp_path) -> dict[str, object]:
    """A única linha da base sintética (o pseudônimo muda a cada exportação, de propósito)."""
    path = report_service.export_anonymized_research_dataset(tmp_path / "base.xlsx", format_type="xlsx")
    wb = load_workbook(path)
    try:
        rows = list(wb["Cooperados_Anonimizados"].iter_rows(values_only=True))
    finally:
        wb.close()
    h = next(i for i, row in enumerate(rows) if "ID_Anonimo" in row)
    header = [cell for cell in rows[h] if cell is not None]
    assert header == HEADERS
    data = [dict(zip(header, row, strict=False)) for row in rows[h + 1:] if row[0]]
    assert len(data) == 1, data
    return data[0]


def _registered_at(db_session, member_id: str, when: datetime) -> None:
    db_session.execute(update(MemberModel).where(MemberModel.id == member_id).values(created_at=when))
    db_session.commit()


def test_admission_and_registration_are_separate_columns(report_service, member_repo, db_session, tmp_path):
    member = member_repo.add(
        Member(name="Cooperada Antiga", community="Vila de Beja", admission_date=date(2019, 3, 15))
    )
    _registered_at(db_session, member.id, datetime(2027, 1, 1, 1, 30, tzinfo=UTC))  # 22h30 de 31/12 em Belém
    row = _only_member_row(report_service, tmp_path)
    # Inc 161 (decisão de 12/12/2026): só ano-mês.
    assert row["Data_Ingresso"] == "2019-03"
    assert row["Data_Cadastro_Sistema"] == "2026-12"


def test_missing_admission_stays_blank_and_is_not_filled_with_registration(
    report_service, member_repo, db_session, tmp_path
):
    member = member_repo.add(Member(name="Cooperado Sem Admissão", community="Ramal do Igarapé"))
    _registered_at(db_session, member.id, datetime(2026, 11, 20, 15, 0, tzinfo=UTC))
    row = _only_member_row(report_service, tmp_path)
    assert row["Data_Ingresso"] in (None, "")
    assert row["Data_Cadastro_Sistema"] == "2026-11"
