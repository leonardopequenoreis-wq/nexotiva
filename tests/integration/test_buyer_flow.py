# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para o fluxo de compradores (v0.3)."""

import pytest

from coopera.application.dtos import BuyerCreateDTO, BuyerUpdateDTO
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import BuyerType


def test_create_and_retrieve_buyer(buyer_service):
    dto = BuyerCreateDTO(
        name="Cooperativa Central de Polpas",
        buyer_type=BuyerType.AGROINDUSTRIA,
        document="00.000.000/0001-91",
        phone="(91) 98765-4321",
        email="compras@polpascentral.com.br",
        address="Distrito Industrial, Ananindeua - PA",
        notes="Comprador preferencial de açaí e cupuaçu",
    )
    created = buyer_service.create_buyer(dto)

    assert created.id is not None
    assert created.name == "Cooperativa Central de Polpas"
    assert created.buyer_type == BuyerType.AGROINDUSTRIA
    assert created.is_active is True

    retrieved = buyer_service.get_buyer(created.id)
    assert retrieved is not None
    assert retrieved.name == created.name
    assert retrieved.email == "compras@polpascentral.com.br"


def test_create_buyer_without_name_fails(buyer_service):
    dto = BuyerCreateDTO(
        name="",
        buyer_type=BuyerType.MERCADO,
    )
    with pytest.raises(ValidationError, match="obrigatório"):
        buyer_service.create_buyer(dto)


def test_update_buyer(buyer_service):
    dto = BuyerCreateDTO(
        name="Empresa X",
        buyer_type=BuyerType.DISTRIBUIDOR,
    )
    created = buyer_service.create_buyer(dto)

    update_dto = BuyerUpdateDTO(
        id=created.id,
        name="Empresa X Atualizada",
        buyer_type=BuyerType.ATACADISTA,
        email="contato@empresax.com",
    )
    updated = buyer_service.update_buyer(update_dto)

    assert updated.name == "Empresa X Atualizada"
    assert updated.buyer_type == BuyerType.ATACADISTA
    assert updated.email == "contato@empresax.com"


def test_deactivate_and_activate_buyer(buyer_service):
    dto = BuyerCreateDTO(name="Comprador Temporário", buyer_type=BuyerType.FEIRANTE)
    created = buyer_service.create_buyer(dto)

    deactivated = buyer_service.deactivate_buyer(created.id)
    assert deactivated.is_active is False

    activated = buyer_service.activate_buyer(created.id)
    assert activated.is_active is True


def test_search_buyers(buyer_service):
    buyer_service.create_buyer(BuyerCreateDTO(name="Natura Cosméticos", buyer_type=BuyerType.INDUSTRIA_COSMETICOS))
    buyer_service.create_buyer(BuyerCreateDTO(name="Prefeitura de Santarém PNAE", buyer_type=BuyerType.INSTITUCIONAL))

    results = buyer_service.search_buyers("Natura")
    assert len(results) >= 1
    assert any(b.name == "Natura Cosméticos" for b in results)
