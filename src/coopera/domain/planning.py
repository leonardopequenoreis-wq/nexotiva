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


def _minimum_price(quantity: Decimal, cost: Decimal, selling_percent: Decimal, margin_percent: Decimal) -> Decimal:
    """Menor preço que alcança a margem, com receita e encargos já arredondados ao centavo.

    Condição: receita - custo - encargos >= receita × margem, com receita > 0.
    O arredondamento dos encargos faz a condição oscilar perto do limite: um preço pode servir e o
    seguinte não. Por isso uma busca por metades podia passar do menor (E8B-03). Aqui se testa cada
    receita possível, da menor para a maior, a partir de um piso que nenhuma receita que serve fica
    abaixo: receita × (1 - encargos - margem) > custo - meio centavo.
    """
    thousandths = int(quantity * 1000)
    cost_cents = int(cost * 100)
    fee, margin = int(selling_percent * 100), int(margin_percent * 100)  # em centésimos de por cento
    revenue = max(1, (10_000 * cost_cents - 5_000) // (10_000 - fee - margin))
    while True:
        price = max(0, -((500 - 1_000 * revenue) // thousandths))  # menor preço cuja receita chega a ``revenue``
        revenue = (thousandths * price + 500) // 1_000
        fees = (revenue * fee + 5_000) // 10_000
        if (revenue - cost_cents - fees) * 10_000 >= revenue * margin:
            return Decimal(price) / 100
        revenue += 1


def simulate(values: PlanningInput) -> PlanningResult:
    """Resultado = receita - custos variáveis - fixos - encargos proporcionais.

    Preço-meta = menor preço, em centavos, que cobre custos, encargos e margem depois dos
    arredondamentos (``_minimum_price``).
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
    price = _minimum_price(
        values.quantity, variable_cost + values.fixed_cost, values.selling_percent, values.target_margin_percent
    )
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
