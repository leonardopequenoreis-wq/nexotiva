# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositórios de persistência de dados do COOPERA."""

from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.base_repo import BaseRepository
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.cooperative_repo import CooperativeRepository
from coopera.infrastructure.repositories.cost_repo import ProductionCostRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository

__all__ = [
    "AuditRepository",
    "BaseRepository",
    "BuyerRepository",
    "CooperativeRepository",
    "FinanceRepository",
    "InventoryRepository",
    "MemberRepository",
    "ProductRepository",
    "ProductionCostRepository",
    "ProductionRepository",
    "SaleRepository",
]

