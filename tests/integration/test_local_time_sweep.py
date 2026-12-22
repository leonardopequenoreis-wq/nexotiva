# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Varredura de horários mostrados ao operador (continuação da hora local na Auditoria).

Achados da varredura (4/12/2026):
- Operadores, coluna "Último Acesso": o horário UTC gravado aparecia como se
  fosse local (3 horas à frente em Belém);
- extrator científico anonimizado, ``Data_Ingresso``: usava a data UTC do
  cadastro, e um cooperado cadastrado depois das 21h em Belém saía com o dia
  seguinte. Desde a B2 ("As duas, separadas", 6/12/2026) esse dia fica na coluna
  ``Data_Cadastro_Sistema``, e ``Data_Ingresso`` passou a ser a data de admissão.

O fuso é fixado em UTC-3 para não depender do relógio da máquina.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from openpyxl import load_workbook
from sqlalchemy import update

from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.entities import Member
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import MemberModel
from coopera.utils import formatting

BELEM = timezone(timedelta(hours=-3))
SRC = Path(__file__).resolve().parents[2] / "src" / "coopera"


@pytest.fixture(autouse=True)
def _belem(monkeypatch):
    monkeypatch.setattr(formatting, "local_timezone", lambda: BELEM)


def _user(last_login: datetime | None) -> UserDTO:
    return UserDTO(
        id="u1",
        username="op",
        full_name="Operador",
        role=UserRole.TECNICO,
        last_login_at=last_login,
    )


# --- Operadores: último acesso --------------------------------------------------


def test_last_login_is_shown_in_local_time():
    assert _user(datetime(2026, 12, 4, 19, 47, tzinfo=UTC)).formatted_last_login == "04/12/2026 16:47"


def test_last_login_after_utc_midnight_stays_on_the_local_day():
    assert _user(datetime(2026, 12, 5, 1, 30, tzinfo=UTC)).formatted_last_login == "04/12/2026 22:30"


def test_naive_last_login_is_read_as_utc():
    # A migração 005 criou a coluna sem fuso; a base grava UTC.
    assert _user(datetime(2026, 12, 4, 19, 47)).formatted_last_login == "04/12/2026 16:47"


def test_never_logged_in_keeps_its_text():
    assert _user(None).formatted_last_login == "Nunca acessou"


# --- Extrator científico: data de ingresso --------------------------------------


def test_research_export_uses_the_local_registration_day(report_service, member_repo, db_session, tmp_path):
    SessionContext.set_current_user(
        UserDTO(id="adm", username="adm", full_name="Adm", role=UserRole.ADMINISTRADOR)
    )
    try:
        member = member_repo.add(Member(name="Cooperada Noturna", community="Vila de Beja"))
        # 01:30 UTC de 1º/1/2027 = 22:30 de 31/12/2026 em Belém (o extrator mostra só o mês, Inc 161)
        db_session.execute(
            update(MemberModel)
            .where(MemberModel.id == member.id)
            .values(created_at=datetime(2027, 1, 1, 1, 30, tzinfo=UTC))
        )
        db_session.commit()

        path = report_service.export_anonymized_research_dataset(tmp_path / "base.xlsx", format_type="xlsx")
        wb = load_workbook(path)
        try:
            rows = list(wb["Cooperados_Anonimizados"].iter_rows(values_only=True))
            # A planilha começa com linhas de identificação; o cabeçalho vem depois.
            h = next(i for i, row in enumerate(rows) if "Data_Cadastro_Sistema" in row)
            col = rows[h].index("Data_Cadastro_Sistema")
            days = [row[col] for row in rows[h + 1:]]
        finally:
            wb.close()
        assert "2026-12" in days
        assert "2027-01" not in days
    finally:
        SessionContext.clear()


# --- Guarda contra regressão ------------------------------------------------------


def test_no_screen_formats_a_stored_utc_time_directly():
    """Nenhuma tela ou DTO formata ``last_login_at``/``created_at`` sem converter o fuso.

    Horários marcados como UTC na própria tela (ex.: "Detectado em (UTC)" na
    Sincronização) são permitidos e não entram nesta busca.
    """
    offenders = []
    for path in [*SRC.joinpath("presentation").rglob("*.py"), SRC / "application" / "dtos.py",
                 SRC / "application" / "report_service.py"]:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if any(f"{attr}.strftime(" in line for attr in ("last_login_at", "created_at", ".timestamp")):
                offenders.append(f"{path.name}:{n}: {line.strip()}")
    assert offenders == []
