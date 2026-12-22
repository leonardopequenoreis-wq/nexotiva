# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Quantidades de estoque na tela sempre no formato brasileiro.

Achado do ensaio de atualização pelas telas (4/12/2026): as colunas "Total
Entradas" e "Total Saídas" mostravam ``250.000 kg`` (formato americano com três
casas), que em pt-BR se lê como duzentos e cinquenta mil, enquanto "Saldo Atual"
mostrava ``215,0 kg``. As três colunas passam a usar a mesma regra.
"""

from decimal import Decimal

import pytest

from coopera.application.dtos import InventoryMovementCreateDTO, StockBalanceDTO
from coopera.application.inventory_service import InventoryService
from coopera.application.product_service import ProductService
from coopera.domain.value_objects import MovementType
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.utils.formatting import format_quantity
from tests.synthetic_products import seed_synthetic_products


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [
        (Decimal("250.000"), "kg", "250,0 kg"),
        (Decimal("1250.000"), "kg", "1.250,0 kg"),
        (Decimal("1250.5"), "kg", "1.250,5 kg"),
        (Decimal("1234567.125"), "kg", "1.234.567,125 kg"),
        (Decimal("0.000"), "lata", "0,0 lata"),
        (Decimal("0.005"), "kg", "0,005 kg"),
        (Decimal("-5.000"), "kg", "-5,0 kg"),
        (Decimal("-1250.250"), "kg", "-1.250,25 kg"),
        (Decimal(10), None, "10,0"),
        (7, "muda", "7,0 muda"),
    ],
)
def test_format_quantity_uses_brazilian_separators(value, unit, expected):
    assert format_quantity(value, unit) == expected


def test_format_quantity_never_shows_the_american_thousands_comma():
    text = format_quantity(Decimal("98765.432"), "kg")
    assert text == "98.765,432 kg"
    assert "," in text and text.count(",") == 1
    assert text.index(".") < text.index(",")


def test_format_quantity_rejects_float_and_text():
    with pytest.raises(TypeError):
        format_quantity(250.0, "kg")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        format_quantity("250", "kg")  # type: ignore[arg-type]


def test_stock_balance_dto_formats_entries_exits_and_balance_alike():
    dto = StockBalanceDTO(
        product_id="p",
        product_name="Produto",
        product_unit="kg",
        balance=Decimal("1215.000"),
        total_entries=Decimal("1250.000"),
        total_exits=Decimal("35.000"),
    )
    assert dto.formatted_total_entries == "1.250,0 kg"
    assert dto.formatted_total_exits == "35,0 kg"
    assert dto.formatted_balance == "1.215,0 kg"


@pytest.fixture
def services(db_session):
    product_repo = ProductRepository(session=db_session)
    seed_synthetic_products(product_repo)
    inventory_repo = InventoryRepository(session=db_session)
    audit_repo = AuditRepository(session=db_session)
    product_service = ProductService(product_repo=product_repo, audit_repo=audit_repo)
    inventory_service = InventoryService(
        inventory_repo=inventory_repo, product_repo=product_repo, audit_repo=audit_repo
    )
    return product_service, inventory_service


def test_stock_screen_shows_every_quantity_column_in_brazilian_format(services):
    """A tela de estoque mostra entradas, saídas e saldo com vírgula decimal e ponto de milhar."""
    from PySide6.QtWidgets import QApplication

    from coopera.presentation.views.inventory_view import InventoryView

    app = QApplication.instance() or QApplication([])
    assert app is not None
    product_service, inventory_service = services
    prod = product_service.list_products()[0]
    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("1250.000"),
            unit=prod.default_unit,
        )
    )
    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.EXIT_LOSS,
            quantity=Decimal("35.000"),
            unit=prod.default_unit,
        )
    )

    view = InventoryView(inventory_service=inventory_service, product_service=product_service)
    try:
        view.refresh()
        table = view.table_balances
        table.setSortingEnabled(False)
        rows = [r for r in range(table.rowCount()) if table.item(r, 1).text() == prod.name]
        assert len(rows) == 1
        row = rows[0]
        unit = prod.default_unit
        assert table.item(row, 2).text() == f"1.250,0 {unit}"
        assert table.item(row, 3).text() == f"35,0 {unit}"
        assert table.item(row, 4).text() == f"1.215,0 {unit}"
        for r in range(table.rowCount()):
            for col in (2, 3, 4):
                number = table.item(r, col).text().replace("Revisar unidade · ", "").split(" ")[0]
                assert "," in number, f"linha {r}, coluna {col}: {number!r} sem vírgula decimal"
                assert number.count(",") == 1
    finally:
        view.close()
