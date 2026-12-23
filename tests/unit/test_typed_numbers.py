# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Número digitado: grava o que a pessoa escreveu ou recusa explicando (22/12/2026)."""

from decimal import Decimal

import pytest

from coopera.utils.validators import parse_decimal, parse_percent, parse_quantity


@pytest.mark.parametrize("text", [
    "1,234.56", "1.23,45", "12.34,5", "1.2.3,4", "1234.567,89",  # ponto e vírgula fora do padrão
    "10 20", "1e3", "1E+3", "1_000", "١٢", "١.٢٣٤", "１２", "10,00 R$", "1.234,",
])
@pytest.mark.parametrize("parse", [parse_decimal, parse_quantity, parse_percent])
def test_text_out_of_the_brazilian_format_is_refused(parse, text):
    with pytest.raises(ValueError, match=r"inválid[oa]: .* não é um número"):
        parse(text)


@pytest.mark.parametrize(("text", "value"), [
    ("1.234,56", "1234.56"), ("1.234.567,8", "1234567.80"), ("1234,56", "1234.56"), ("1234.56", "1234.56"),
    ("1.234", "1234.00"), ("0.12", "0.12"), (",5", "0.50"), ("5,", "5.00"), ("  R$ 10,00 ", "10.00"),
    ("R$\u00a010,00", "10.00"), ("-1.234,56", "-1234.56"), ("-R$ 5,00", "-5.00"), ("+7", "7.00"),
])
def test_usual_ways_of_writing_money_are_kept(text, value):
    assert parse_decimal(text) == Decimal(value)


@pytest.mark.parametrize("text", ["0,125", "0,004", "10,005", "1.234,565", "0.125", "10,000"])
def test_money_typed_with_more_than_two_places_is_refused(text):
    with pytest.raises(ValueError, match="no máximo 2 casas depois da vírgula"):
        parse_decimal(text)
    with pytest.raises(ValueError, match="no máximo 2 casas depois da vírgula"):
        parse_percent(text)


def test_quantity_typed_with_more_than_three_places_is_refused():
    assert parse_quantity("0,125") == Decimal("0.125")
    with pytest.raises(ValueError, match="no máximo 3 casas depois da vírgula"):
        parse_quantity("0,1255")


def test_internal_values_still_round_half_up():
    """O que vem de conta interna (Decimal, int, float) continua arredondando meio para cima."""
    assert parse_decimal(Decimal("0.125")) == Decimal("0.13")
    assert parse_quantity(Decimal("1.2345")) == Decimal("1.235")
    assert parse_decimal(Decimal("1E+3")) == Decimal("1000.00")
    assert parse_decimal(7) == Decimal("7.00")


@pytest.mark.parametrize(("parse", "text"), [(parse_decimal, "99999999999"), (parse_quantity, "1" + "0" * 40)])
def test_value_above_the_limit_says_the_limit(parse, text):
    with pytest.raises(ValueError, match="limite máximo suportado"):
        parse(text)


def test_empty_field_says_it_is_empty():
    with pytest.raises(ValueError, match="campo está vazio"):
        parse_quantity("  ")
