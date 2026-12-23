# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para o fluxo de CRUD de custos de produção (v0.4)."""

from datetime import date
from decimal import Decimal

import pytest

from coopera.application.cost_service import CostService
from coopera.application.dtos import ProductionCostCreateDTO, ProductionCostUpdateDTO
from coopera.domain.exceptions import EntityNotFoundError
from coopera.domain.value_objects import AllocationMethod, CostCategory


def _make_direct_cost_dto(product_id: str) -> ProductionCostCreateDTO:
    return ProductionCostCreateDTO(
        category=CostCategory.INPUTS,
        allocation_method=AllocationMethod.DIRECT,
        description="Insumos para teste",
        amount=Decimal("250.00"),
        cost_date=date(2025, 6, 15),
        product_id=product_id,
    )


def _make_indirect_cost_dto() -> ProductionCostCreateDTO:
    return ProductionCostCreateDTO(
        category=CostCategory.INDIRECT,
        allocation_method=AllocationMethod.PROPORTIONAL,
        description="Custo administrativo indireto",
        amount=Decimal("500.00"),
        cost_date=date(2025, 6, 15),
        product_id=None,
    )


class TestCostCRUD:
    def test_criar_custo_direto(self, cost_service: CostService, product_repo):
        """Custo direto deve ser criado e recuperado corretamente."""
        products = product_repo.list_all(include_inactive=False)
        assert products, "Sem produtos de teste cadastrados"
        product_id = products[0].id

        dto = _make_direct_cost_dto(product_id)
        result = cost_service.create_cost(dto)

        assert result.id is not None
        assert result.amount == Decimal("250.00")
        assert result.product_id == product_id
        assert result.allocation_method == AllocationMethod.DIRECT

    def test_criar_custo_indireto(self, cost_service: CostService):
        """Custo indireto (proporcional) não deve ter product_id."""
        dto = _make_indirect_cost_dto()
        result = cost_service.create_cost(dto)

        assert result.id is not None
        assert result.product_id is None
        assert result.allocation_method == AllocationMethod.PROPORTIONAL
        assert result.amount == Decimal("500.00")

    def test_listar_custos(self, cost_service: CostService, product_repo):
        """Lista deve incluir todos os custos criados."""
        products = product_repo.list_all(include_inactive=False)
        product_id = products[0].id

        cost_service.create_cost(_make_direct_cost_dto(product_id))
        cost_service.create_cost(_make_indirect_cost_dto())

        all_costs = cost_service.list_costs()
        assert len(all_costs) >= 2

    def test_filtrar_por_categoria(self, cost_service: CostService, product_repo):
        """Filtro por categoria deve retornar apenas custos da categoria."""
        products = product_repo.list_all(include_inactive=False)
        product_id = products[0].id

        cost_service.create_cost(_make_direct_cost_dto(product_id))
        cost_service.create_cost(_make_indirect_cost_dto())

        indirect_only = cost_service.list_costs(category=CostCategory.INDIRECT)
        assert all(c.category == CostCategory.INDIRECT for c in indirect_only)

    def test_atualizar_custo(self, cost_service: CostService, product_repo):
        """Atualizar custo deve refletir novos valores."""
        products = product_repo.list_all(include_inactive=False)
        product_id = products[0].id

        created = cost_service.create_cost(_make_direct_cost_dto(product_id))

        update_dto = ProductionCostUpdateDTO(
            id=created.id,
            category=CostCategory.PACKAGING,
            allocation_method=AllocationMethod.DIRECT,
            description="Embalagens atualizadas",
            amount=Decimal("380.00"),
            cost_date=date(2025, 7, 1),
            product_id=product_id,
        )
        updated = cost_service.update_cost(update_dto, reason="Nota trocada")

        assert updated.amount == Decimal("380.00")
        assert updated.category == CostCategory.PACKAGING
        assert updated.description == "Embalagens atualizadas"

    def test_soft_delete_custo(self, cost_service: CostService, product_repo):
        """Custo deletado não deve aparecer nas listagens."""
        products = product_repo.list_all(include_inactive=False)
        product_id = products[0].id

        created = cost_service.create_cost(_make_direct_cost_dto(product_id))
        cost_service.delete_cost(created.id, reason="Lançado duas vezes")

        all_costs = cost_service.list_costs()
        ids = [c.id for c in all_costs]
        assert created.id not in ids

    def test_delete_custo_inexistente_levanta_excecao(self, cost_service: CostService):
        """Tentar deletar custo inexistente deve levantar EntityNotFoundError."""
        with pytest.raises(EntityNotFoundError):
            cost_service.delete_cost("uuid-inexistente-1234", reason="Não existe")

    def test_totais_por_periodo(self, cost_service: CostService, product_repo):
        """Totais por período devem somar corretamente diretos e indiretos."""
        products = product_repo.list_all(include_inactive=False)
        product_id = products[0].id

        cost_service.create_cost(_make_direct_cost_dto(product_id))  # 250
        cost_service.create_cost(_make_indirect_cost_dto())           # 500

        totals = cost_service.get_period_totals()
        assert totals["direct"] >= Decimal("250.00")
        assert totals["indirect"] >= Decimal("500.00")
        assert totals["total"] >= Decimal("750.00")

    def test_custo_direto_sem_produto_invalido(self, cost_service: CostService):
        """Custo direto sem product_id deve lançar exceção de validação."""
        from coopera.domain.exceptions import ValidationError

        dto = ProductionCostCreateDTO(
            category=CostCategory.INPUTS,
            allocation_method=AllocationMethod.DIRECT,
            description="Insumo sem produto",
            amount=Decimal("100.00"),
            cost_date=date.today(),
            product_id=None,  # inválido para DIRECT
        )
        with pytest.raises((ValidationError, Exception)):
            cost_service.create_cost(dto)
