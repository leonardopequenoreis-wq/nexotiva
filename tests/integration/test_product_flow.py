# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para o fluxo de Catálogo de Produtos."""

import pytest

from coopera.application.dtos import ProductCreateDTO, ProductUpdateDTO
from coopera.application.product_service import ProductService
from coopera.domain.exceptions import DuplicateEntityError, ValidationError


def test_default_products_automatically_populated(product_service: ProductService):
    """Testa se o catálogo inicial traz produtos nativos da sociobiodiversidade amazônica."""
    products = product_service.list_products(include_inactive=False)
    assert len(products) >= 6

    names = {p.name for p in products}
    assert any("Açaí" in name for name in names)
    assert any("Castanha" in name for name in names)
    assert any("Cacau" in name for name in names)


def test_create_and_retrieve_product(product_service: ProductService):
    """Testa criação e consulta de um novo produto personalizado."""
    dto = ProductCreateDTO(
        name="Buriti (Polpa pasteurizada)",
        code="PRD-BURITI",
        category="Fruticultura / Extrativismo",
        default_unit="kg",
        notes="Extração artesanal por cooperadas.",
    )
    created = product_service.create_product(dto, user="tecnico_agricola")
    assert created.id is not None
    assert created.name == "Buriti (Polpa pasteurizada)"
    assert created.default_unit == "kg"
    assert created.status_label == "Ativo"

    fetched = product_service.get_product(created.id)
    assert fetched is not None
    assert fetched.code == "PRD-BURITI"


def test_create_duplicate_product_name_rejected(product_service: ProductService):
    """Testa rejeição de produto com nome duplicado."""
    dto = ProductCreateDTO(name="Óleo de Pracaxi", default_unit="litro")
    product_service.create_product(dto)

    dup = ProductCreateDTO(name="óleo de pracaxi", default_unit="litro")
    with pytest.raises(DuplicateEntityError):
        product_service.create_product(dup)


def test_create_product_empty_name_rejected(product_service: ProductService):
    """Testa validação de nome obrigatório."""
    with pytest.raises(ValidationError):
        product_service.create_product(ProductCreateDTO(name="   "))


def test_update_product(product_service: ProductService):
    """Testa atualização dos dados cadastrais de um produto."""
    created = product_service.create_product(
        ProductCreateDTO(name="Seringueira (Látex)", default_unit="litro")
    )
    update_dto = ProductUpdateDTO(
        id=created.id,
        name="Borracha Natural / CVR",
        code="BOR-01",
        category="Produtos Não Madeireiros",
        default_unit="kg",
        is_active=True,
    )
    updated = product_service.update_product(update_dto)
    assert updated.name == "Borracha Natural / CVR"
    assert updated.default_unit == "kg"


def test_search_and_deactivate_product(product_service: ProductService):
    """Testa busca textual e inativação de produto."""
    p = product_service.create_product(ProductCreateDTO(name="Uxi Amarelo", category="Fruticultura"))
    
    # Busca
    found = product_service.search_products("uxi")
    assert len(found) >= 1
    assert found[0].id == p.id

    # Inativa
    deactivated = product_service.deactivate_product(p.id)
    assert deactivated.is_active is False

    # Na busca por ativos não deve mais constar
    actives = product_service.search_products("uxi", active_only=True)
    assert len(actives) == 0
