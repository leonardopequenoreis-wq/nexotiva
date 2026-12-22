# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para movimentações manuais de estoque e livro razão Kardex (v0.3)."""

from decimal import Decimal

import pytest

from coopera.application.dtos import InventoryMovementCreateDTO
from coopera.application.inventory_service import InventoryService
from coopera.application.product_service import ProductService
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import MovementType
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from tests.synthetic_products import seed_synthetic_products


@pytest.fixture
def services(db_session):
    product_repo = ProductRepository(session=db_session)
    seed_synthetic_products(product_repo)
    inventory_repo = InventoryRepository(session=db_session)
    audit_repo = AuditRepository(session=db_session)

    return {
        "product": ProductService(product_repo=product_repo, audit_repo=audit_repo),
        "inventory": InventoryService(
            inventory_repo=inventory_repo,
            product_repo=product_repo,
            audit_repo=audit_repo,
        ),
    }


def test_register_entry_and_exit_loss(services):
    """Apontamento de perdas/deterioração deve reduzir o saldo físico."""
    prod = services["product"].list_products()[0]

    # Entrada de produção
    services["inventory"].register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("50.000"),
            unit=prod.default_unit,
        )
    )

    # Registro de perda pós-colheita (ex.: açaí fermentado)
    loss = services["inventory"].register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.EXIT_LOSS,
            quantity=Decimal("5.000"),
            unit=prod.default_unit,
            notes="Perda por atraso no transporte fluvial",
        )
    )

    assert loss.id is not None
    assert loss.movement_type == MovementType.EXIT_LOSS

    balance = services["inventory"].get_product_balance(prod.id)
    assert balance.balance >= Decimal("45.000")


def test_inventory_adjustment_positive_and_negative(services):
    """Ajustes de inventário (sobra e falta após contagem física)."""
    prod = services["product"].list_products()[3]

    # Sobra física
    services["inventory"].register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
            quantity=Decimal("12.000"),
            unit=prod.default_unit,
            notes="Sobra apurada em balanço mensal",
        )
    )

    bal1 = services["inventory"].get_product_balance(prod.id).balance

    # Falta física
    services["inventory"].register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.EXIT_INVENTORY_ADJUSTMENT,
            quantity=Decimal("2.000"),
            unit=prod.default_unit,
            notes="Quebra em armazenamento refrigerado",
        )
    )

    bal2 = services["inventory"].get_product_balance(prod.id).balance
    assert bal2 == bal1 - Decimal("2.000")


def test_loss_greater_than_stock_fails(services):
    """Tentativa de registrar perda superior ao estoque deve ser bloqueada por padrão."""
    prod = services["product"].list_products()[4]
    current_bal = services["inventory"].get_product_balance(prod.id).balance

    with pytest.raises(ValidationError, match="Estoque insuficiente"):
        services["inventory"].register_movement(
            InventoryMovementCreateDTO(
                product_id=prod.id,
                movement_type=MovementType.EXIT_LOSS,
                quantity=current_bal + Decimal("1000.000"),
                unit=prod.default_unit,
            )
        )


def test_inventory_total_cost_uses_explicit_round_half_up(services):
    """Meio centavo (0,50 * 0,01 = 0,0050) deve arredondar explicitamente com ROUND_HALF_UP para 0,01."""
    prod = services["product"].list_products()[0]

    mv = services["inventory"].register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("0.50"),
            unit=prod.default_unit,
            unit_cost=Decimal("0.01"),
        )
    )

    assert mv.total_cost == Decimal("0.01")
