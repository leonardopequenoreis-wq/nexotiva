# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Classificador de escrita SQL sem ReDoS (alertas #7 e #8 do CodeQL, py/redos).

``_is_write_sql_statement`` pula comentários no início da instrução. O padrão antigo,
``/\\*.*?\\*/`` dentro de um grupo repetido, aceitava dividir ``/**//**//*...`` em comentários
de muitas formas, e a recusa levava tempo exponencial. O comentário agora termina no primeiro
``*/``, como no SQLite, que não aninha comentários.
"""

from __future__ import annotations

import time

import pytest

from coopera.infrastructure.database.connection import (
    _CTE_LEADING_PATTERN,
    _DML_LEADING_PATTERN,
    _SQL_COMMENT_OR_STRING_PATTERN,
    _is_write_sql_statement,
)

# Com o padrão antigo, 22 repetições já levavam cerca de 0,4 s e cada 2 a mais
# multiplicavam o tempo por 4; 5.000 repetições não terminariam.
ADVERSARIAL = [
    "/*" + "*//*" * 5000,
    "/*" + "*//*" * 5000 + "x",
    "--c\n" * 2000 + "/*" + "*//*" * 2000,
    "/*" + "/*" * 5000,
    "/*" + "**" * 5000,
]


@pytest.mark.parametrize("text", ADVERSARIAL, ids=["blocos", "blocos-x", "linhas-e-blocos", "aberturas", "asteriscos"])
def test_patterns_answer_in_linear_time_on_adversarial_comments(text):
    started = time.perf_counter()
    _DML_LEADING_PATTERN.match(text)
    _CTE_LEADING_PATTERN.match(text)
    _SQL_COMMENT_OR_STRING_PATTERN.sub(" ", text)
    _is_write_sql_statement(text)
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("INSERT INTO t VALUES (1)", True),
        ("  update t set a = 1", True),
        ("-- comentário\n/* bloco */ DELETE FROM t", True),
        ("/* várias\nlinhas */\nREPLACE INTO t VALUES (1)", True),
        ("/**/BEGIN IMMEDIATE", True),
        ("/* ** */ CREATE TABLE t (a)", True),
        ("SELECT * FROM t", False),
        ("/* DELETE */ SELECT 1", False),
        ("-- INSERT\nSELECT 1", False),
        # O comentário termina no primeiro "*/": o resto não é uma instrução de escrita.
        ("/* a */ x */ INSERT INTO t VALUES (1)", False),
        ("/* sem fim INSERT", False),
        ("WITH c AS (SELECT 1) SELECT * FROM c", False),
        ("/* c */ WITH c AS (SELECT 'a') UPDATE t SET a = 'x' WHERE id IN c", True),
        ("WITH c AS (SELECT 'DELETE') SELECT * FROM c", False),
        ("WITH c AS (SELECT 1 /* DELETE */) SELECT * FROM c", False),
        ("WITH c AS (SELECT 'it''s') DELETE FROM t WHERE id IN c", True),
    ],
)
def test_write_classification_is_unchanged_for_real_sql(statement, expected):
    assert _is_write_sql_statement(statement) is expected
