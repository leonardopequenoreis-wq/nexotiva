# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Varredura somente leitura de valores numéricos gravados de forma inexata (4/12/2026).

O SQLite grava ``Numeric`` como ponto flutuante. Desde a proteção na coluna (``ExactNumeric``),
nada novo entra com casas a mais ou dígitos demais; esta varredura procura o que possa ter sido
gravado antes, lendo o valor físico de cada coluna exata sem o processador do SQLAlchemy (que
mascararia subcentavos ao formatar na escala da coluna). Inclui registros inativados.

Nada é alterado: o resultado lista tabela, coluna, registro, valor físico e motivo, para decisão
humana. Valores físicos inteiros e reais são lidos pela representação decimal mais curta que
reproduz o número gravado (``repr`` do ``float``), que é exata para até 15 dígitos.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import column as sql_column
from sqlalchemy import func, select, text
from sqlalchemy import table as sql_table

from coopera.infrastructure.database.connection import Base
from coopera.infrastructure.database.models import ExactNumeric
from coopera.utils.validators import exact_decimal_for_column

REASON_NOT_NUMBER = "NAO_E_NUMERO"
REASON_INEXACT = "INEXATO"


@dataclass(frozen=True)
class InexactNumericValueDTO:
    table: str
    column: str
    record_id: str
    stored_value: str
    stored_type: str
    reason: str
    detail: str


@dataclass(frozen=True)
class NumericScanResultDTO:
    columns_checked: int
    values_checked: int
    problems: tuple[InexactNumericValueDTO, ...]

    @property
    def clean(self) -> bool:
        return not self.problems


def exact_numeric_columns() -> list[tuple[str, str, int, int]]:
    """(tabela, coluna, precisão, escala) de toda coluna ``ExactNumeric`` do esquema."""
    found = []
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            if isinstance(column.type, ExactNumeric):
                found.append((table.name, column.name, column.type.impl.precision, column.type.impl.scale))
    return sorted(found)


def scan_inexact_numeric_values(connection: Any) -> NumericScanResultDTO:
    """Lê cada valor físico das colunas exatas e lista o que não cabe exatamente na coluna.

    ``connection`` é uma sessão ou conexão SQLAlchemy; só são executados ``SELECT``.
    """
    existing = {row[0] for row in connection.execute(
        text("SELECT name FROM sqlite_master WHERE type = 'table'")
    )}
    problems: list[InexactNumericValueDTO] = []
    checked_columns = checked_values = 0
    for table, column, precision, scale in exact_numeric_columns():
        if table not in existing:
            continue
        checked_columns += 1
        # Tabela "leve", sem tipos (Inc 175): o SQLAlchemy cita os nomes e devolve o valor
        # físico cru, sem o processador do ExactNumeric, que mascararia o que se procura.
        physical = sql_table(table, sql_column("id"), sql_column(column))
        stored_value = physical.c[column]
        rows = connection.execute(
            select(physical.c.id, stored_value, func.typeof(stored_value))
            .where(stored_value.is_not(None))
            .order_by(physical.c.id)
        )
        for record_id, raw, kind in rows:
            checked_values += 1
            stored = repr(raw) if isinstance(raw, float) else str(raw)
            if kind not in ("real", "integer"):
                problems.append(InexactNumericValueDTO(
                    table, column, str(record_id), stored, kind, REASON_NOT_NUMBER,
                    "Gravado como texto ou outro tipo, não como número.",
                ))
                continue
            try:
                exact_decimal_for_column(Decimal(stored), precision, scale, column)
            except (ValueError, InvalidOperation) as exc:
                problems.append(InexactNumericValueDTO(
                    table, column, str(record_id), stored, kind, REASON_INEXACT, str(exc),
                ))
    return NumericScanResultDTO(checked_columns, checked_values, tuple(problems))
