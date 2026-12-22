# Copyright 2026 Nexotiva contributors
# SPDX-License-Identifier: Apache-2.0

"""Testes de borda de format_phone e format_cnpj (dados fictícios)."""

import pytest

from coopera.utils.formatting import format_cnpj, format_phone


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("91987654321", "(91) 98765-4321"),
        ("9132123456", "(91) 3212-3456"),
        ("(91) 98765-4321", "(91) 98765-4321"),
        ("(91) 3212-3456", "(91) 3212-3456"),
        ("91 98765 4321", "(91) 98765-4321"),
        ("98765-4321", "98765-4321"),
        ("123", "123"),
        ("919876543210", "919876543210"),
        ("+55 91 98765-4321", "+55 91 98765-4321"),
        (None, ""),
        ("", ""),
    ],
)
def test_format_phone_edge_cases(value, expected):
    """Celular, fixo, máscara pronta e tamanhos fora do padrão."""
    assert format_phone(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("11222333000181", "11.222.333/0001-81"),
        ("11.222.333/0001-81", "11.222.333/0001-81"),
        (" 11222333000181 ", "11.222.333/0001-81"),
        ("1122233300018", "1122233300018"),
        ("11.222.333/0001-8", "11.222.333/0001-8"),
        ("112223330001811", "112223330001811"),
        (None, ""),
        ("", ""),
    ],
)
def test_format_cnpj_edge_cases(value, expected):
    """CNPJ com/sem máscara e tamanhos fora do padrão."""
    assert format_cnpj(value) == expected
