# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para o filtro de sanitização de dados sensíveis dos logs técnicos."""

import logging

from coopera.utils.logging import SensitiveDataFilter


def test_sensitive_data_filter_redacts_credentials():
    logger = logging.getLogger("test_redaction")
    logger.setLevel(logging.DEBUG)

    filter_instance = SensitiveDataFilter()

    # Teste 1: Mensagem contendo chave 'password'
    record1 = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="test.py",
        lineno=10,
        msg="Tentativa de login com senha: password='MinhaSenhaSecreta123'",
        args=(),
        exc_info=None,
    )
    filter_instance.filter(record1)
    assert "MinhaSenhaSecreta123" not in record1.msg
    assert "[PROTEGIDO]" in record1.msg

    # Teste 2: Record com argumentos contendo token
    record2 = logging.LogRecord(
        name="test",
        level=logging.DEBUG,
        pathname="test.py",
        lineno=20,
        msg="Request payload: %s",
        args=({"auth_token": "bearer-secret-token-xyz", "action": "sync"},),
        exc_info=None,
    )
    filter_instance.filter(record2)
    formatted = record2.msg % record2.args
    assert "bearer-secret-token-xyz" not in formatted
    assert "[PROTEGIDO]" in formatted
