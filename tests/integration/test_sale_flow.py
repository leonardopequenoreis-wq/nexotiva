# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para vendas e integração com estoque Kardex (v0.3)."""

from datetime import date
from decimal import Decimal

import pytest

from coopera.application.buyer_service import BuyerService
from coopera.application.dtos import (
    BuyerCreateDTO,
    InventoryMovementCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
)
from coopera.application.inventory_service import InventoryService
from coopera.application.product_service import ProductService
from coopera.application.sale_service import SaleService
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import BuyerType, MovementType, PaymentStatus, SaleStatus
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository
from tests.synthetic_products import seed_synthetic_products


@pytest.fixture
def services(db_session):
    product_repo = ProductRepository(session=db_session)
    seed_synthetic_products(product_repo)

    buyer_repo = BuyerRepository(session=db_session)
    inventory_repo = InventoryRepository(session=db_session)
    sale_repo = SaleRepository(session=db_session)
    audit_repo = AuditRepository(session=db_session)

    return {
        "product": ProductService(product_repo=product_repo, audit_repo=audit_repo),
        "buyer": BuyerService(buyer_repo=buyer_repo, audit_repo=audit_repo),
        "inventory": InventoryService(
            inventory_repo=inventory_repo,
            product_repo=product_repo,
            audit_repo=audit_repo,
        ),
        "sale": SaleService(
            sale_repo=sale_repo,
            buyer_repo=buyer_repo,
            product_repo=product_repo,
            inventory_repo=inventory_repo,
            audit_repo=audit_repo,
        ),
    }


def test_create_sale_decreases_stock(services):
    """Venda confirmada deve deduzir o estoque via movimentação EXIT_SALE."""
    buyer = services["buyer"].create_buyer(
        BuyerCreateDTO(name="Restaurante Popular Belém", buyer_type=BuyerType.MERCADO)
    )
    products = services["product"].list_products()
    prod = products[0]

    # Dar entrada inicial de estoque
    services["inventory"].register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("100.000"),
            unit=prod.default_unit,
        )
    )

    initial_stock = services["inventory"].get_product_balance(prod.id).balance

    # Efetuar venda de 30 unidades a R$ 45,00
    sale_dto = SaleCreateDTO(
        buyer_id=buyer.id,
        sale_date=date.today(),
        payment_status=PaymentStatus.PAID,
        items=[
            SaleItemCreateDTO(
                product_id=prod.id,
                quantity=Decimal("30.000"),
                unit=prod.default_unit,
                unit_price=Decimal("45.00"),
            )
        ],
    )
    sale = services["sale"].create_sale(sale_dto)

    assert sale.id is not None
    assert sale.status == SaleStatus.CONFIRMED
    assert sale.total_amount == Decimal("1350.00")

    # Verificar saldo de estoque
    new_stock = services["inventory"].get_product_balance(prod.id).balance
    assert new_stock == initial_stock - Decimal("30.000")


def test_create_sale_without_stock_raises_error(services):
    """Tentativa de vender mais do que o estoque disponível deve falhar."""
    buyer = services["buyer"].create_buyer(
        BuyerCreateDTO(name="Mercado Ver-o-Peso", buyer_type=BuyerType.FEIRANTE)
    )
    prod = services["product"].list_products()[1]

    # Saldo atual
    bal = services["inventory"].get_product_balance(prod.id).balance

    sale_dto = SaleCreateDTO(
        buyer_id=buyer.id,
        sale_date=date.today(),
        items=[
            SaleItemCreateDTO(
                product_id=prod.id,
                quantity=bal + Decimal("500.000"),
                unit=prod.default_unit,
                unit_price=Decimal("20.00"),
            )
        ],
    )

    with pytest.raises(ValidationError, match="Estoque insuficiente"):
        services["sale"].create_sale(sale_dto)


def test_cancel_sale_reverses_stock(services):
    """Cancelamento de venda gera movimentação compensatória de estorno no estoque."""
    buyer = services["buyer"].create_buyer(
        BuyerCreateDTO(name="Agroindústria Marajó", buyer_type=BuyerType.AGROINDUSTRIA)
    )
    prod = services["product"].list_products()[2]

    # Entrada de estoque
    services["inventory"].register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("50.000"),
            unit=prod.default_unit,
        )
    )
    stock_before = services["inventory"].get_product_balance(prod.id).balance

    # Venda
    sale = services["sale"].create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[
                SaleItemCreateDTO(
                    product_id=prod.id,
                    quantity=Decimal("20.000"),
                    unit=prod.default_unit,
                    unit_price=Decimal("15.00"),
                )
            ],
        )
    )

    # Cancelar venda
    cancelled = services["sale"].cancel_sale(sale.id)
    assert cancelled.status == SaleStatus.CANCELLED

    # Estoque deve retornar ao valor original
    stock_after = services["inventory"].get_product_balance(prod.id).balance
    assert stock_after == stock_before
