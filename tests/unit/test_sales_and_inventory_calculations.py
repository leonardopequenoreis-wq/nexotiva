# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para cálculos do módulo de Vendas e Estoque (v0.3).

Valida isoladamente as fórmulas de:
- Subtotal de item de venda
- Total de venda
- Saldo de estoque (Kardex)
- Resumo por produto
"""

from decimal import Decimal

from coopera.domain.calculations import (
    calculate_sale_item_total,
    calculate_sale_total,
    calculate_stock_balance,
    calculate_stock_summary_by_product,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

class _FakeItem:
    def __init__(self, subtotal: str):
        self.subtotal = Decimal(subtotal)


class _FakeMovement:
    def __init__(self, product_id: str, movement_type: str, quantity: str, unit: str = "kg"):
        self.product_id = product_id
        self.movement_type = movement_type
        self.quantity = Decimal(quantity)
        self.unit = unit


# ---------------------------------------------------------------------------
# Testes: calculate_sale_item_total
# ---------------------------------------------------------------------------

def test_sale_item_total_basic():
    """Fórmula: Subtotal = Quantidade × Preço Unitário."""
    result = calculate_sale_item_total(Decimal("10.500"), Decimal("3.80"))
    assert result == Decimal("39.90")


def test_sale_item_total_arredondamento_half_up():
    """Garante ROUND_HALF_UP: 0.5 → 0.01 acima."""
    # 3.333 × 1.50 = 4.9995 → arredonda para 5.00
    result = calculate_sale_item_total(Decimal("3.333"), Decimal("1.50"))
    assert result == Decimal("5.00")


def test_sale_item_total_zero_price():
    result = calculate_sale_item_total(Decimal("100.000"), Decimal("0.00"))
    assert result == Decimal("0.00")


def test_sale_item_total_sem_float():
    """Decimal nunca deve usar float."""
    result = calculate_sale_item_total(Decimal("3.333"), Decimal("3.00"))
    assert isinstance(result, Decimal)


# ---------------------------------------------------------------------------
# Testes: calculate_sale_total
# ---------------------------------------------------------------------------

def test_sale_total_soma_itens():
    """Total = somatório dos subtotais dos itens."""
    items = [_FakeItem("100.00"), _FakeItem("250.50"), _FakeItem("49.50")]
    result = calculate_sale_total(items)
    assert result == Decimal("400.00")


def test_sale_total_lista_vazia():
    result = calculate_sale_total([])
    assert result == Decimal("0.00")


def test_sale_total_precisao():
    items = [_FakeItem("0.01"), _FakeItem("0.01"), _FakeItem("0.01")]
    result = calculate_sale_total(items)
    assert result == Decimal("0.03")


# ---------------------------------------------------------------------------
# Testes: calculate_stock_balance (Kardex)
# ---------------------------------------------------------------------------

def test_stock_balance_somente_entradas():
    """Saldo = entradas quando não há saídas."""
    movements = [
        _FakeMovement("p1", "ENTRY_PRODUCTION", "100.000"),
        _FakeMovement("p1", "ENTRY_PRODUCTION", "50.000"),
    ]
    result = calculate_stock_balance(movements)
    assert result == Decimal("150.000")


def test_stock_balance_entradas_e_saidas():
    """Saldo = Entradas − Saídas."""
    movements = [
        _FakeMovement("p1", "ENTRY_PRODUCTION", "200.000"),
        _FakeMovement("p1", "EXIT_SALE", "80.000"),
        _FakeMovement("p1", "EXIT_LOSS", "20.000"),
    ]
    result = calculate_stock_balance(movements)
    assert result == Decimal("100.000")


def test_stock_balance_ajuste_positivo():
    movements = [
        _FakeMovement("p1", "ENTRY_INVENTORY_ADJUSTMENT", "30.000"),
    ]
    assert calculate_stock_balance(movements) == Decimal("30.000")


def test_stock_balance_estorno_venda():
    movements = [
        _FakeMovement("p1", "EXIT_SALE", "50.000"),
        _FakeMovement("p1", "ENTRY_SALE_REVERSAL", "50.000"),
    ]
    assert calculate_stock_balance(movements) == Decimal("0.000")


def test_stock_balance_negativo():
    """Sistema não impede saldo negativo — apenas calcula."""
    movements = [
        _FakeMovement("p1", "EXIT_SALE", "200.000"),
    ]
    result = calculate_stock_balance(movements)
    assert result == Decimal("-200.000")


def test_stock_balance_lista_vazia():
    assert calculate_stock_balance([]) == Decimal("0.000")


# ---------------------------------------------------------------------------
# Testes: calculate_stock_summary_by_product
# ---------------------------------------------------------------------------

def test_stock_summary_dois_produtos():
    """Resumo deve agrupar movimentações por product_id."""
    movements = [
        _FakeMovement("prod-A", "ENTRY_PRODUCTION", "100.000"),
        _FakeMovement("prod-A", "EXIT_SALE", "30.000"),
        _FakeMovement("prod-B", "ENTRY_PRODUCTION", "50.000"),
        _FakeMovement("prod-B", "EXIT_LOSS", "10.000"),
    ]
    summary = calculate_stock_summary_by_product(movements)

    assert summary["prod-A"]["balance"] == Decimal("70.000")
    assert summary["prod-A"]["entries"] == Decimal("100.000")
    assert summary["prod-A"]["exits"] == Decimal("30.000")

    assert summary["prod-B"]["balance"] == Decimal("40.000")
    assert summary["prod-B"]["entries"] == Decimal("50.000")
    assert summary["prod-B"]["exits"] == Decimal("10.000")


def test_stock_summary_apenas_entradas():
    movements = [
        _FakeMovement("prod-C", "ENTRY_PRODUCTION", "75.500"),
    ]
    summary = calculate_stock_summary_by_product(movements)
    assert summary["prod-C"]["balance"] == Decimal("75.500")
    assert summary["prod-C"]["exits"] == Decimal("0.000")


def test_stock_summary_produto_ausente():
    """produto não presente = não aparece no dicionário."""
    summary = calculate_stock_summary_by_product([])
    assert summary == {}


def test_stock_summary_retorna_decimal():
    movements = [_FakeMovement("p", "ENTRY_PRODUCTION", "10.000")]
    summary = calculate_stock_summary_by_product(movements)
    for v in summary["p"].values():
        assert isinstance(v, Decimal)
