# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

from decimal import Decimal

import pytest


def test_price_cash_and_margin_are_distinct():
    from coopera.domain.planning import PlanningInput, simulate

    result = simulate(
        PlanningInput(
            quantity=Decimal("100.000"),
            unit_price=Decimal("10.00"),
            variable_unit_cost=Decimal("4.00"),
            fixed_cost=Decimal("200.00"),
            selling_percent=Decimal("10.00"),
            target_margin_percent=Decimal("20.00"),
            receipt_delay_days=60,
            payment_delay_days=0,
        )
    )
    assert result.revenue == Decimal("1000.00")
    assert result.result == Decimal("300.00")
    assert result.break_even_quantity == Decimal("40.000")
    assert result.required_working_capital == Decimal("700.00")
    assert result.minimum_target_price == Decimal("8.58")


def test_planning_rejects_impossible_target_and_nonfinite_values():
    from coopera.domain.exceptions import ValidationError
    from coopera.domain.planning import PlanningInput, simulate

    with pytest.raises(ValidationError):
        simulate(PlanningInput(quantity=Decimal(0)))
    with pytest.raises(ValidationError):
        simulate(PlanningInput(quantity=Decimal("NaN")))
    with pytest.raises(ValidationError):
        simulate(
            PlanningInput(
                quantity=Decimal(1),
                selling_percent=Decimal(60),
                target_margin_percent=Decimal(40),
            )
        )


@pytest.mark.parametrize(("receipt", "payment"), [(0, 0), (0, 60), (60, 0), (60, 60)])
def test_cash_agenda_conserves_result(receipt, payment):
    from coopera.domain.planning import PlanningInput, simulate

    values = PlanningInput(
        quantity=Decimal(100),
        unit_price=Decimal(10),
        variable_unit_cost=Decimal(4),
        fixed_cost=Decimal(200),
        initial_cash=Decimal(50),
        receipt_delay_days=receipt,
        payment_delay_days=payment,
    )
    result = simulate(values)
    assert result.cash[-1].balance == values.initial_cash + result.result
    assert result.required_working_capital == (Decimal("550.00") if receipt > payment else 0)


@pytest.mark.parametrize(("selling", "target"), [("0", "0"), ("10", "20"), ("25", "35")])
def test_target_price_attains_requested_margin(selling, target):
    from dataclasses import replace

    from coopera.domain.planning import PlanningInput, simulate

    base = PlanningInput(
        quantity=Decimal("27.500"),
        variable_unit_cost=Decimal("3.17"),
        fixed_cost=Decimal("321.18"),
        selling_percent=Decimal(selling),
        target_margin_percent=Decimal(target),
    )
    price = simulate(base).minimum_target_price
    result = simulate(replace(base, unit_price=price))
    assert result.margin_percent >= Decimal(target)


def test_target_price_accounts_for_charges_rounded_to_cents():
    from dataclasses import replace

    from coopera.domain.planning import PlanningInput, simulate

    base = PlanningInput(
        quantity=Decimal("1.000"),
        variable_unit_cost=Decimal("0.04"),
        selling_percent=Decimal("10.00"),
        target_margin_percent=Decimal("10.00"),
    )
    price = simulate(base).minimum_target_price
    assert price == Decimal("0.06")
    assert simulate(replace(base, unit_price=price)).margin_percent >= Decimal("10.00")
