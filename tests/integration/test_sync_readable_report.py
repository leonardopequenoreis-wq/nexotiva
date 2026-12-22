# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Planilhas legíveis do recomeço e da readesão (decisão "Sim, faça a planilha", 5/12/2026).

A conferência no executável (incremento 43) mostrou planilhas com códigos técnicos
(``PRINCIPAL_TEM_OUTRA_VERSAO``), conteúdo em JSON e identidades no lugar de nomes, e o backup da
readesão com o horário UTC no nome do arquivo.
"""

from __future__ import annotations

import csv
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from coopera.application.sync import readable_report
from coopera.application.sync.readable_report import (
    REJOIN_COLUMNS,
    ROTATION_COLUMNS,
    describe_payload,
    local_datetime_text,
)
from coopera.infrastructure.database.models import SyncPeerModel
from coopera.utils import formatting
from tests.integration import test_spoke_rejoin as rejoin_tests
from tests.integration.test_spoke_rejoin import (  # noqa: F401 - fixtures
    PEER,
    quarantine_dir,
    stations,
)

BELEM = timezone(timedelta(hours=-3))


@pytest.fixture
def belem(monkeypatch):
    monkeypatch.setattr(formatting, "local_timezone", lambda: BELEM)


def _read(path):
    with open(path, encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle, delimiter=";")
        header = next(reader)
        return header, [dict(zip(header, row, strict=True)) for row in reader]


def test_payload_becomes_readable_fields_without_json(belem):
    payload = {
        "id": "f1", "version": 3, "description": "Venda de açaí", "amount": "1250.5", "transaction_type": "INCOME",
        "transaction_date": "2026-12-04", "is_active": True, "notes": None, "updated_at": "2026-12-04T19:47:00",
        "campo_novo": "x",
    }
    summary, details = describe_payload(payload)
    assert summary == "Venda de açaí"
    assert "Valor: R$ 1.250,50" in details and "Data do lançamento: 04/12/2026" in details
    assert "Ativo: Sim" in details and "campo_novo: x" in details
    assert "{" not in details and "f1" not in details and "Observações" not in details
    assert local_datetime_text("2026-12-04T19:47:28+00:00") == "04/12/2026 16:47"
    assert local_datetime_text(datetime(2026, 12, 4, 19, 47, tzinfo=UTC)) == "04/12/2026 16:47"


def test_references_use_names_and_formulas_are_neutralized():
    summary, details = describe_payload(
        {"name": "=HYPERLINK(\"x\")", "member_id": "m1", "product_id": "p9"},
        lambda field, value: "Maria" if value == "m1" else None,
    )
    assert "Cooperado: Maria" in details and "Produto: p9" in details
    row = readable_report._text(summary)
    assert row.startswith("'=")


def test_rejoin_report_is_readable_and_keeps_support_columns(db_session, stations, quarantine_dir,  # noqa: F811
                                                             tmp_path, monkeypatch, belem):
    st = stations
    rejoin_tests._rotated(db_session, st, monkeypatch, tmp_path)
    result = rejoin_tests._rejoin(st, monkeypatch, rejoin_tests._issue(st, tmp_path), tmp_path)

    header, rows = _read(result.report_path)
    assert tuple(header) == REJOIN_COLUMNS
    by_summary = {row["Resumo"]: row for row in rows}
    assert set(by_summary) == {"Só em P", "Outra versão de R1"}
    missing, other = by_summary["Só em P"], by_summary["Outra versão de R1"]
    assert missing["Situação"] == "Não chegou à estação principal"
    assert other["Situação"] == "A estação principal tem outra versão deste registro"
    assert missing["O que é"] == "Cooperado" and missing["Operação"] in {"Criação", "Alteração"}
    assert missing["Estação de origem"] == "Esta estação" and other["Estação de origem"] == "Sede"
    assert missing["Identidade da estação de origem (suporte)"] == PEER
    assert other["Identidade da estação de origem (suporte)"] == st["r_id"]
    assert missing["Sequência (suporte)"] == "1" and missing["Identificador do registro (suporte)"]
    assert "Nome: Só em P" in missing["Detalhes"]
    for row in rows:
        assert "{" not in "".join(row.values()) and "PRINCIPAL_TEM" not in "".join(row.values())
        assert len(row["Data do lançamento (hora local)"]) == 16  # dd/mm/aaaa hh:mm


def test_rotation_report_is_readable_with_the_returning_station_name(  # noqa: F811
        db_session, stations, quarantine_dir, tmp_path, monkeypatch, belem):  # noqa: F811
    st = stations
    rotated = rejoin_tests._rotated(db_session, st, monkeypatch, tmp_path)
    header, rows = _read(rotated.report_path)
    assert tuple(header) == ROTATION_COLUMNS
    assert len(rows) == 1
    row = rows[0]
    peer_name = db_session.scalars(select(SyncPeerModel.device_name).where(SyncPeerModel.peer_id == PEER)).one()
    assert row["Devolvido por"] == peer_name != PEER
    assert row["Identidade de quem devolveu (suporte)"] == PEER
    assert row["Resumo"] == "Outra versão de R1" and row["Estação de origem"] == "Esta estação"
    assert row["Sequência (suporte)"] == "1" and "{" not in row["Detalhes"]


def test_rejoin_backup_name_uses_local_time(db_session, stations, quarantine_dir,  # noqa: F811
                                            tmp_path, monkeypatch, belem):
    st = stations
    rejoin_tests._rotated(db_session, st, monkeypatch, tmp_path)
    result = rejoin_tests._rejoin(st, monkeypatch, rejoin_tests._issue(st, tmp_path), tmp_path)
    name = result.backup_path.replace("\\", "/").rsplit("/", 1)[-1]
    stamp = datetime.strptime(name.removeprefix("antes_da_readesao_").removesuffix(".coopera-backup"),
                              "%Y%m%d_%H%M%S_%f")
    now_local = datetime.now(BELEM).replace(tzinfo=None)
    assert abs((now_local - stamp).total_seconds()) < 600, (name, now_local)
