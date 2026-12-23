# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Simulações de preço e caixa com premissas explícitas e valores Decimal."""

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from coopera.domain.calculations import calculate_line_amount
from coopera.domain.exceptions import ValidationError

CENT = Decimal("0.01")
THOUSANDTH = Decimal("0.001")


@dataclass(frozen=True)
class PlanningInput:
    quantity: Decimal = Decimal("100.000")
    unit_price: Decimal = Decimal("0.00")
    variable_unit_cost: Decimal = Decimal("0.00")
    fixed_cost: Decimal = Decimal("0.00")
    selling_percent: Decimal = Decimal("0.00")
    target_margin_percent: Decimal = Decimal("0.00")
    initial_cash: Decimal = Decimal("0.00")
    receipt_delay_days: int = 0
    payment_delay_days: int = 0


@dataclass(frozen=True)
class CashPoint:
    day: int
    receipts: Decimal
    payments: Decimal
    balance: Decimal


@dataclass(frozen=True)
class PlanningResult:
    revenue: Decimal
    total_cost: Decimal
    result: Decimal
    margin_percent: Decimal | None
    contribution_per_unit: Decimal
    break_even_quantity: Decimal | None
    minimum_target_price: Decimal
    required_working_capital: Decimal
    cash: tuple[CashPoint, ...]


def simulate(values: PlanningInput) -> PlanningResult:
    """Resultado = receita - custos variáveis - fixos - encargos proporcionais.

    Preço-meta = (custo variável unitário + fixos/quantidade) /
    (1 - encargos/100 - margem-meta/100), arredondado para cima.
    Capital adicional = maior déficit na agenda de recebimento/pagamento
    de uma operação, considerando o caixa inicial informado.
    """
    for name in (
        "quantity",
        "unit_price",
        "variable_unit_cost",
        "fixed_cost",
        "selling_percent",
        "target_margin_percent",
        "initial_cash",
    ):
        value = getattr(values, name)
        if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
            raise ValidationError("Informe premissas decimais finitas e não negativas.")
        scale = THOUSANDTH if name == "quantity" else CENT
        if value > Decimal("999999999.999") or value != value.quantize(scale):
            raise ValidationError("Revise o limite e a precisão das premissas.")
    if values.quantity <= 0:
        raise ValidationError("A quantidade planejada deve ser maior que zero.")
    for days in (values.receipt_delay_days, values.payment_delay_days):
        if type(days) is not int or not 0 <= days <= 3650:
            raise ValidationError("Informe prazos inteiros de 0 a 3.650 dias.")
    percentage = values.selling_percent / 100
    target = values.target_margin_percent / 100
    if percentage + target >= 1:
        raise ValidationError("Encargos e margem desejada devem somar menos de 100%.")
    revenue = calculate_line_amount(values.quantity, values.unit_price)
    variable_cost = (values.quantity * values.variable_unit_cost).quantize(
        CENT, rounding=ROUND_HALF_UP
    )
    fees = (revenue * percentage).quantize(CENT, rounding=ROUND_HALF_UP)
    total_cost = variable_cost + values.fixed_cost + fees
    result = revenue - total_cost
    contribution = values.unit_price * (1 - percentage) - values.variable_unit_cost
    break_even = (
        (values.fixed_cost / contribution).quantize(THOUSANDTH, rounding=ROUND_CEILING)
        if contribution > 0
        else None
    )

    def target_met(price_cents: int) -> bool:
        projected_revenue = (values.quantity * Decimal(price_cents) / 100).quantize(
            CENT,
            rounding=ROUND_HALF_UP,
        )
        charges = (projected_revenue * percentage).quantize(CENT, rounding=ROUND_HALF_UP)
        return (
            projected_revenue > 0
            and projected_revenue - variable_cost - values.fixed_cost - charges
            >= projected_revenue * target
        )

    estimate = (
        (values.variable_unit_cost + values.fixed_cost / values.quantity)
        / (1 - percentage - target)
    ).quantize(CENT, rounding=ROUND_CEILING)
    low, high = 0, max(1, int(estimate * 100))
    while not target_met(high):
        high *= 2
    while high - low > 1:
        middle = (high + low) // 2
        if target_met(middle):
            high = middle
        else:
            low = middle
    price = Decimal(high) / 100
    balance = values.initial_cash
    minimum = balance
    points = []
    for day in sorted({0, values.payment_delay_days, values.receipt_delay_days}):
        received = revenue if day == values.receipt_delay_days else Decimal("0.00")
        paid = total_cost if day == values.payment_delay_days else Decimal("0.00")
        balance += received - paid
        minimum = min(minimum, balance)
        points.append(CashPoint(day, received, paid, balance))
    return PlanningResult(
        revenue,
        total_cost,
        result,
        (result / revenue * 100).quantize(CENT, rounding=ROUND_HALF_UP) if revenue else None,
        contribution,
        break_even,
        price,
        max(Decimal("0.00"), -minimum),
        tuple(points),
    )
