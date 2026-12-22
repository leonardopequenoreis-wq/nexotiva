# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 175 — a varredura numérica, agora sem SQL montado à mão, continua lendo o valor cru.

Base SQLite em memória, só com dados sintéticos; só a tabela ``production_records`` existe, e
a varredura pula as que não existem.
"""

from __future__ import annotations

from sqlalchemy import create_engine, text

from coopera.application.numeric_integrity import (
    REASON_INEXACT,
    exact_numeric_columns,
    scan_inexact_numeric_values,
)

EXACT = [column for table, column, *_ in exact_numeric_columns() if table == "production_records"]


def _engine_with_production_rows(*rows):
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        columns = ", ".join(f"{name} NUMERIC" for name in EXACT)
        connection.execute(
            text(f"CREATE TABLE production_records (id VARCHAR PRIMARY KEY, {columns})")
        )
        for row in rows:
            values = {name: row.get(name) for name in EXACT}  # coluna não informada fica vazia
            names = ", ".join(["id", *values])
            marks = ", ".join(f":{name}" for name in ["id", *values])
            connection.execute(
                text(f"INSERT INTO production_records ({names}) VALUES ({marks})"),
                {"id": row["id"], **values},
            )
    return engine


def test_empty_values_are_not_checked():
    assert {"unit_price", "total_value"} <= set(EXACT)
    engine = _engine_with_production_rows({"id": "p1"}, {"id": "p2", "unit_price": 1.5})
    with engine.connect() as connection:
        result = scan_inexact_numeric_values(connection)
    assert result.clean
    assert result.columns_checked == len(EXACT)
    assert result.values_checked == 1  # só o 1.5; os vazios ficam de fora


def test_raw_stored_value_is_reported_without_rounding():
    engine = _engine_with_production_rows({"id": "p1", "unit_price": 0.105, "total_value": 2.25})
    with engine.connect() as connection:
        result = scan_inexact_numeric_values(connection)
    assert [(p.column, p.record_id, p.stored_value, p.reason) for p in result.problems] == [
        ("unit_price", "p1", "0.105", REASON_INEXACT),
    ]
