# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regras das entidades do domínio e conversões dos DTOs, sem banco nem telas."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum

import pytest

from coopera.application.dtos import (
    BuyerCreateDTO,
    BuyerUpdateDTO,
    InventoryMovementCreateDTO,
    InventoryMovementDTO,
    format_backup_datetime,
)
from coopera.domain import entities as e
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import AllocationMethod, BuyerType, MovementType, SaleStatus
from coopera.utils.serialization import CooperaJsonSerializer

D = Decimal
TRANSACTION = {"description": "Venda", "amount": D("10")}
PRODUCTION = {"member_id": "m", "product_id": "p", "quantity": D("10"), "unit_price": D("2.50")}
ITEM = {"product_id": "p", "quantity": D("3"), "unit_price": D("2")}
MOVEMENT = {"product_id": "p", "quantity": D("4"), "unit_cost": D("1.25")}
COST = {"product_id": "p", "description": "Adubo", "amount": D("5")}
USER = {"username": "maria", "full_name": "Maria Silva"}


@pytest.mark.parametrize(
    ("kind", "valid", "changes", "message"),
    [
        (e.FinancialCategory, {"name": "Vendas"}, {"name": " "}, "nome da categoria"),
        (e.FinancialTransaction, TRANSACTION, {"description": ""}, "descrição do lançamento"),
        (e.FinancialTransaction, TRANSACTION, {"amount": None}, "não pode ser nulo"),
        (e.FinancialTransaction, TRANSACTION, {"amount": D("0")}, "maior que zero"),
        (e.ProductionRecord, PRODUCTION, {"member_id": ""}, "cooperado responsável"),
        (e.ProductionRecord, PRODUCTION, {"product_id": ""}, "produto entregue"),
        (e.ProductionRecord, PRODUCTION, {"quantity": None}, "quantidade de produção é obrigatória"),
        (e.ProductionRecord, PRODUCTION, {"quantity": D("0")}, "maior que zero"),
        (e.ProductionRecord, PRODUCTION, {"unit": " "}, "unidade de medida"),
        (e.ProductionRecord, PRODUCTION, {"unit_price": D("-1")}, "preço unitário"),
        (e.ProductionRecord, PRODUCTION, {"total_value": D("-1")}, "valor total"),
        (e.Buyer, {"name": "Prefeitura"}, {"name": ""}, "razão social"),
        (e.Buyer, {"name": "Prefeitura"}, {"document": "111"}, "CPF ou CNPJ"),
        (e.SaleItem, ITEM, {"product_id": ""}, "produto do item"),
        (e.SaleItem, ITEM, {"quantity": D("0")}, "quantidade do item"),
        (e.SaleItem, ITEM, {"unit_price": D("-1")}, "preço unitário do item"),
        (e.Sale, {"buyer_id": "b"}, {"buyer_id": ""}, "comprador é obrigatório"),
        (e.Sale, {"buyer_id": "b"}, {"status": SaleStatus.CONFIRMED}, "pelo menos um item"),
        (e.InventoryMovement, MOVEMENT, {"product_id": ""}, "produto da movimentação"),
        (e.InventoryMovement, MOVEMENT, {"custody_regime": "OUTRO"}, "regime de custódia"),
        (e.InventoryMovement, MOVEMENT, {"quantity": D("0")}, "quantidade movimentada"),
        (e.InventoryMovement, MOVEMENT, {"unit": ""}, "unidade de medida"),
        (e.InventoryMovement, MOVEMENT, {"unit_cost": D("-1")}, "custo unitário"),
        (e.ProductionCost, COST, {"description": ""}, "descrição do custo"),
        (e.ProductionCost, COST, {"amount": D("0")}, "valor do custo"),
        (e.ProductionCost, COST, {"allocation_method": AllocationMethod.PROPORTIONAL}, "não devem ser vinculados"),
        (e.ProductionCost, COST, {"product_id": None}, "devem ser vinculados"),
        (e.User, USER, {"username": ""}, "login"),
        (e.User, USER, {"username": "ab"}, "pelo menos 3"),
        (e.User, USER, {"username": "ma ria"}, "espaços"),
        (e.User, USER, {"full_name": " "}, "nome completo"),
    ],
)
def test_each_required_rule_is_enforced(kind, valid, changes, message):
    kind(**valid).validate()
    with pytest.raises(CooperaDomainError, match=message):
        kind(**{**valid, **changes}).validate()


def test_totals_are_calculated_only_when_missing():
    production = e.ProductionRecord(**PRODUCTION)
    production.validate()
    assert production.total_value == D("25.00")
    informed = e.ProductionRecord(**PRODUCTION, total_value=D("20"))
    informed.validate()
    assert informed.total_value == D("20.00")
    movement, priced = e.InventoryMovement(**MOVEMENT), e.InventoryMovement(**MOVEMENT, total_cost=D("9"))
    movement.validate()
    priced.validate()
    assert (movement.total_cost, priced.total_cost) == (D("5.00"), D("9"))
    sale = e.Sale(buyer_id="b", items=[e.SaleItem(**ITEM), e.SaleItem(**ITEM)])
    sale.validate()
    assert sale.total_amount == D("12.00")


def test_dtos_accept_the_stored_text_of_each_type():
    institutional = BuyerType.INSTITUCIONAL
    for given in (institutional, institutional.value):
        assert BuyerCreateDTO(name="x", buyer_type=given).buyer_type is institutional
        assert BuyerUpdateDTO(id="1", name="x", buyer_type=given).buyer_type is institutional
    entry = MovementType.ENTRY_PRODUCTION
    for given in (entry, entry.value):
        assert InventoryMovementCreateDTO("p", given, D("1"), "kg").movement_type is entry
    with pytest.raises(ValueError, match="OUTRO_TIPO"):
        BuyerCreateDTO(name="x", buyer_type="OUTRO_TIPO")


def test_old_movements_without_a_date_show_when_they_were_recorded():
    base = {"id": "1", "product_id": "p", "product_name": "Cupuaçu", "movement_type": MovementType.ENTRY_PRODUCTION,
            "quantity": D("1234.500"), "unit": None}
    aware = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    expected = aware.astimezone().strftime("%d/%m/%Y %H:%M (registro)")
    assert InventoryMovementDTO(**base).formatted_date == "—"
    assert InventoryMovementDTO(**base, created_at=aware).formatted_date == expected
    assert InventoryMovementDTO(**base, created_at=aware.replace(tzinfo=None)).formatted_date == expected
    assert InventoryMovementDTO(**base, created_at=aware, movement_date=date(2026, 1, 2)).formatted_date == "02/01/2026"
    assert InventoryMovementDTO(**base).formatted_quantity == "1.234,5 unidade não informada"


def test_backup_date_is_shown_in_the_local_format():
    for raw in ("22/12/2026 10:11:12", "2026-12-22 10:11:12", "2026-12-22T10:11:12", "2026-12-22T10:11:12.5"):
        assert format_backup_datetime(raw) == "22/12/2026 10:11:12"
    aware = datetime(2026, 12, 22, 10, 11, 12, tzinfo=UTC)
    assert format_backup_datetime(aware.isoformat()) == aware.astimezone().strftime("%d/%m/%Y %H:%M:%S")
    assert format_backup_datetime(None) == format_backup_datetime(" ") == "Desconhecida"
    assert format_backup_datetime("ontem") == "ontem"


def test_serialization_covers_the_domain_types():
    class Situation(Enum):
        OPEN = "aberta"

    @dataclass
    class Sample:
        when: date
        kind: Situation
        parts: tuple

    identifier = uuid.uuid4()
    sample = Sample(date(2026, 12, 22), Situation.OPEN, (D("1.50"), identifier))
    assert CooperaJsonSerializer.to_dict(sample) == {
        "when": "2026-12-22", "kind": "aberta", "parts": ["1.50", str(identifier)],
    }
    assert CooperaJsonSerializer.dumps({"b": 1, "a": 2}) == '{"a":2,"b":1}'
    with pytest.raises(TypeError):
        CooperaJsonSerializer.dumps(Sample)
