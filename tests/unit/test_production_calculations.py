# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários dos cálculos de produção agroflorestal."""

from dataclasses import dataclass
from decimal import Decimal

from coopera.domain.calculations import (
    calculate_production_value,
    sum_production_by_unit,
    sum_production_total_value,
)


@dataclass
class DummyProduction:
    quantity: Decimal
    unit: str
    total_value: Decimal | None = None


def test_calculate_production_value():
    """Valida o cálculo exato de valor econômico da produção."""
    # Ex: 120 latas a R$ 45,50 por lata
    qty = Decimal("120.000")
    price = Decimal("45.50")
    val = calculate_production_value(qty, price)
    assert val == Decimal("5460.00")


def test_calculate_production_value_fractional():
    """Valida cálculo com pesagens fracionárias (ex: 45.750 kg de cacau a R$ 28.30/kg)."""
    qty = Decimal("45.750")
    price = Decimal("28.30")
    val = calculate_production_value(qty, price)
    assert val == Decimal("1294.73")  # 45.75 * 28.30 = 1294.725 -> arredondado para 1294.73


def test_sum_production_by_unit():
    """Valida agrupamento e totalização de volumes por unidade de medida."""
    items = [
        DummyProduction(quantity=Decimal("120.000"), unit="lata"),
        DummyProduction(quantity=Decimal("80.500"), unit="lata"),
        DummyProduction(quantity=Decimal("350.000"), unit="kg"),
        DummyProduction(quantity=Decimal("150.250"), unit="KG"),  # Deve normalizar maiúsculas
    ]
    totals = sum_production_by_unit(items)
    assert totals["lata"] == Decimal("200.500")
    assert totals["kg"] == Decimal("500.250")


def test_sum_production_total_value():
    """Valida soma de valor financeiro total de lotes entregues."""
    items = [
        DummyProduction(quantity=Decimal(10), unit="lata", total_value=Decimal("450.00")),
        DummyProduction(quantity=Decimal(5), unit="lata", total_value=Decimal("225.50")),
        DummyProduction(quantity=Decimal(20), unit="kg", total_value=None),  # Ignora None
    ]
    total = sum_production_total_value(items)
    assert total == Decimal("675.50")
