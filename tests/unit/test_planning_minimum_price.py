# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Preço mínimo do simulador (E8B-03) e os arredondamentos que faltavam ter teste (rodada 8)."""

import random
from dataclasses import replace
from decimal import Decimal as D

import pytest

from coopera.domain.calculations import calculate_line_amount
from coopera.domain.planning import PlanningInput, simulate


def _reaches(values: PlanningInput, price: D) -> bool:
    """A própria simulação, naquele preço, alcança a margem desejada."""
    result = simulate(replace(values, unit_price=price))
    return result.revenue > 0 and result.result * 100 >= result.revenue * values.target_margin_percent


def test_minimum_price_is_the_first_one_that_reaches_the_margin():
    """Confere com a procura centavo a centavo, a partir de zero."""
    rnd = random.Random(8)  # noqa: S311 - sorteio de casos de teste
    for _ in range(250):
        values = PlanningInput(
            quantity=D(rnd.randint(1, 3_000)) / 1000, variable_unit_cost=D(rnd.randint(0, 60)) / 100,
            fixed_cost=D(rnd.randint(0, 40)) / 100, selling_percent=D(rnd.randint(0, 4_500)) / 100,
            target_margin_percent=D(rnd.randint(0, 4_500)) / 100,
        )
        found = simulate(values).minimum_target_price
        assert _reaches(values, found), values
        cents = int(found * 100)
        below = range(cents) if cents <= 400 else range(cents - 400, cents)
        assert not any(_reaches(values, D(p) / 100) for p in below), (values, found)


@pytest.mark.parametrize(("selling", "margin"), [("99.99", "0"), ("0", "99.99"), ("50", "49.99"), ("0", "0")])
def test_minimum_price_at_the_edges(selling, margin):
    for quantity in ("0.001", "1", "999999999.999"):
        values = PlanningInput(
            quantity=D(quantity), variable_unit_cost=D("1.00"), fixed_cost=D("10.00"),
            selling_percent=D(selling), target_margin_percent=D(margin),
        )
        assert _reaches(values, simulate(values).minimum_target_price)


def test_half_a_cent_goes_up_and_break_even_never_falls_short():
    assert calculate_line_amount(D("0.500"), D("0.01")) == D("0.01")  # 0,005 sobe
    assert calculate_line_amount(D("0.499"), D("0.01")) == D("0.00")
    result = simulate(PlanningInput(quantity=D(1), unit_price=D("3.00"), fixed_cost=D("10.00")))
    assert result.break_even_quantity == D("3.334")  # 3,333 ainda daria prejuízo
