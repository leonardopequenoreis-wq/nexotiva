# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários dos validadores e formatadores."""

from decimal import Decimal

import pytest

from coopera.utils.formatting import format_cpf, format_currency, format_phone
from coopera.utils.validators import parse_decimal, validate_cpf


def test_validate_cpf_valid():
    """Testa CPFs estruturalmente válidos (gerados por algoritmo padrão)."""
    # CPFs com dígitos verificadores matematicamente válidos
    valid_cpfs = [
        "52998224725",
        "11144477735",
        "111444777-35",
        "529.982.247-25",
    ]
    for cpf in valid_cpfs:
        assert validate_cpf(cpf) is True


def test_validate_cpf_invalid():
    """Testa CPFs inválidos ou sequências repetidas."""
    invalid_cpfs = [
        "11111111111",
        "00000000000",
        "12345678901",
        "12345",
        "52998224729",  # Dígito final incorreto
    ]
    for cpf in invalid_cpfs:
        assert validate_cpf(cpf) is False


def test_validate_cpf_optional_empty():
    """Testa se CPF vazio ou None é considerado válido (campo opcional)."""
    assert validate_cpf(None) is True
    assert validate_cpf("") is True


def test_parse_decimal():
    """Testa conversão flexível e segura para Decimal."""
    assert parse_decimal("150.00") == Decimal("150.00")
    assert parse_decimal("150,50") == Decimal("150.50")
    assert parse_decimal("1.250,50") == Decimal("1250.50")
    assert parse_decimal("R$ 3.450,20") == Decimal("3450.20")
    assert parse_decimal(100) == Decimal("100.00")
    assert parse_decimal(45.67) == Decimal("45.67")
    assert parse_decimal(Decimal("89.90")) == Decimal("89.90")


def test_parse_decimal_invalid_raises():
    """Testa se entradas alfanuméricas inválidas levantam ValueError."""
    with pytest.raises(ValueError):
        parse_decimal("abc")

    with pytest.raises(ValueError):
        parse_decimal("12,34,56")


def test_formatting_helpers():
    """Testa formatadores de exibição para a interface."""
    assert format_currency(Decimal("1250.50")) == "R$ 1.250,50"
    assert format_currency(0) == "R$ 0,00"
    assert format_currency(None) == "R$ 0,00"
    assert format_cpf("11144477735") == "111.444.777-35"
    assert format_phone("91987654321") == "(91) 98765-4321"
