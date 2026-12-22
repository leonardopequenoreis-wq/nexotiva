# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários dos cálculos financeiros puros do domínio COOPERA."""

from dataclasses import dataclass
from decimal import Decimal

from coopera.domain.calculations import (
    calculate_balance,
    calculate_margin,
    sum_expenses,
    sum_income,
)
from coopera.domain.value_objects import TransactionType


@dataclass
class DummyItem:
    amount: Decimal
    transaction_type: TransactionType


def test_sum_income():
    """Testa soma exata de receitas/entradas."""
    items = [
        DummyItem(amount=Decimal("1500.50"), transaction_type=TransactionType.ENTRADA),
        DummyItem(amount=Decimal("250.25"), transaction_type=TransactionType.ENTRADA),
        DummyItem(amount=Decimal("500.00"), transaction_type=TransactionType.SAIDA),  # Deve ignorar
    ]
    total = sum_income(items)
    assert total == Decimal("1750.75")


def test_sum_expenses():
    """Testa soma exata de despesas/saídas."""
    items = [
        DummyItem(amount=Decimal("120.00"), transaction_type=TransactionType.SAIDA),
        DummyItem(amount=Decimal("380.99"), transaction_type=TransactionType.SAIDA),
        DummyItem(amount=Decimal("1000.00"), transaction_type=TransactionType.ENTRADA),  # Deve ignorar
    ]
    total = sum_expenses(items)
    assert total == Decimal("500.99")


def test_calculate_balance_positive():
    """Testa cálculo de superávit financeiro."""
    income = Decimal("10000.00")
    expenses = Decimal("6500.50")
    balance = calculate_balance(income, expenses)
    assert balance == Decimal("3499.50")


def test_calculate_balance_negative():
    """Testa cálculo de déficit financeiro."""
    income = Decimal("4200.00")
    expenses = Decimal("5000.25")
    balance = calculate_balance(income, expenses)
    assert balance == Decimal("-800.25")


def test_calculate_margin():
    """Testa margem de contribuição bruta."""
    revenue = Decimal("5000.00")
    costs = Decimal("3200.00")
    margin = calculate_margin(revenue, costs)
    assert margin == Decimal("1800.00")


def test_decimal_precision_prevents_float_inaccuracy():
    """Valida que somas repetidas com Decimal não sofrem desvio de ponto flutuante IEEE-754.
    
    Exemplo clássico: 0.1 + 0.2 em ponto flutuante resulta em 0.30000000000000004.
    Com Decimal, a igualdade com 0.30 é exata.
    """
    val1 = Decimal("0.10")
    val2 = Decimal("0.20")
    expected = Decimal("0.30")

    assert val1 + val2 == expected
    assert str(val1 + val2) == "0.30"

    # Soma acumulada de centavos
    centavo = Decimal("0.01")
    soma_100_vezes = sum([centavo for _ in range(100)], Decimal("0.00"))
    assert soma_100_vezes == Decimal("1.00")
