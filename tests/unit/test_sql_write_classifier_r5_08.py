# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""R5-08 (rodada 5 de auditoria, 21/12/2026): a trava de escrita reconhece mais comandos.

A trava interprocessos (``before_cursor_execute``) só entra quando ``_is_write_sql_statement``
diz que a instrução escreve. Ela não reconhecia ``PRAGMA nome = valor``, ``VACUUM`` nem
``ATTACH``, e um ``--`` dentro de um nome entre aspas duplas escondia o resto de uma CTE.
"""

import time

import pytest

from coopera.infrastructure.database.connection import _is_write_sql_statement


@pytest.mark.parametrize(
    "statement",
    [
        "PRAGMA user_version = 7",
        "pragma main.user_version=7",
        "PRAGMA journal_mode = DELETE",
        "VACUUM",
        "/* manutenção */ VACUUM",
        "ATTACH DATABASE 'outra.db' AS outra",
        'WITH x AS (SELECT 1 AS "--") INSERT INTO t VALUES (1)',
        'WITH c AS (SELECT "a""--") UPDATE t SET a = 1',
    ],
)
def test_write_statements_are_recognized(statement):
    assert _is_write_sql_statement(statement) is True


@pytest.mark.parametrize(
    "statement",
    [
        "PRAGMA integrity_check",
        "PRAGMA foreign_key_check",
        "PRAGMA wal_checkpoint(TRUNCATE)",
        "SELECT * FROM vacuum_log",
        "WITH c AS (SELECT '--') SELECT 1",
        'WITH c AS (SELECT "-- UPDATE") SELECT 1',
        "WITH c AS (SELECT 'it''s') SELECT 1",
    ],
)
def test_read_statements_stay_reads(statement):
    assert _is_write_sql_statement(statement) is False


def test_quoted_identifiers_do_not_reintroduce_redos():
    start = time.perf_counter()
    _is_write_sql_statement("WITH c AS (SELECT 1) SELECT " + '"' * 20000)
    _is_write_sql_statement("/**/" * 20000 + "/*")
    assert time.perf_counter() - start < 2.0
