# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório de custos de produção da cooperativa."""

from datetime import date
from decimal import Decimal

from sqlalchemy import and_, select

from coopera.domain.entities import ProductionCost, ensure_utc
from coopera.domain.exceptions import SyncHeadMismatchError
from coopera.domain.value_objects import AllocationMethod, CostCategory, SyncOperation
from coopera.infrastructure.database.models import FinancialTransactionModel, ProductionCostModel
from coopera.infrastructure.repositories.base_repo import BaseRepository


class ProductionCostRepository(BaseRepository):
    """Repositório para lançamentos de custo de produção.

    Suporta filtragem por produto, categoria, método de alocação e período.
    Aplica soft delete (deleted_at IS NULL) em todas as leituras.
    """

    # ------------------------------------------------------------------
    # Conversões domínio ↔ ORM
    # ------------------------------------------------------------------

    def _to_domain(self, m: ProductionCostModel) -> ProductionCost:
        return ProductionCost(
            id=m.id,
            created_at=ensure_utc(m.created_at),
            updated_at=ensure_utc(m.updated_at),
            deleted_at=ensure_utc(m.deleted_at),
            version=m.version,
            device_id=m.device_id,
            sync_status=m.sync_status,  # type: ignore[arg-type]
            product_id=m.product_id,
            cost_date=m.cost_date,
            category=CostCategory(m.category),
            description=m.description,
            amount=m.amount,
            allocation_method=AllocationMethod(m.allocation_method),
            financial_transaction_id=m.financial_transaction_id,
            notes=m.notes,
        )

    def _to_model(self, c: ProductionCost) -> ProductionCostModel:
        return ProductionCostModel(
            id=c.id,
            created_at=c.created_at,
            updated_at=c.updated_at,
            deleted_at=c.deleted_at,
            version=c.version,
            device_id=c.device_id,
            sync_status=c.sync_status.value if hasattr(c.sync_status, "value") else str(c.sync_status),
            product_id=c.product_id,
            cost_date=c.cost_date,
            category=c.category.value if hasattr(c.category, "value") else str(c.category),
            description=c.description,
            amount=c.amount,
            allocation_method=(
                c.allocation_method.value
                if hasattr(c.allocation_method, "value")
                else str(c.allocation_method)
            ),
            financial_transaction_id=c.financial_transaction_id,
            notes=c.notes,
        )

    # ------------------------------------------------------------------
    # Escritas
    # ------------------------------------------------------------------

    def add(self, cost: ProductionCost, commit: bool = True) -> ProductionCost:
        """Persiste um novo lançamento de custo."""
        ctx = self.prepare_sync_mutation(
            entity_type="ProductionCost",
            entity_id=cost.id,
            operation=SyncOperation.CREATE,
        )
        model = self._to_model(cost)
        self.session.add(model)
        self.complete_sync_mutation(ctx, new_data=model)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)

    def update(self, cost: ProductionCost, commit: bool = True) -> ProductionCost:
        """Atualiza um lançamento de custo existente."""
        model = self.session.get(ProductionCostModel, cost.id)
        if model is None:
            raise ValueError(f"Custo {cost.id} não encontrado.")

        if cost.version < model.version:
            raise SyncHeadMismatchError(
                f"Versão da entidade ({cost.version}) é inferior à versão atual no banco ({model.version})."
            )

        base_ver = model.version
        new_ver = base_ver + 1

        op = SyncOperation.DELETE if cost.deleted_at is not None else SyncOperation.UPDATE
        ctx = self.prepare_sync_mutation(
            entity_type="ProductionCost",
            entity_id=cost.id,
            operation=op,
            current_data=model,
            base_version=base_ver,
        )
        model.product_id = cost.product_id
        model.cost_date = cost.cost_date
        model.category = cost.category.value if hasattr(cost.category, "value") else str(cost.category)
        model.description = cost.description
        model.amount = cost.amount
        model.allocation_method = (
            cost.allocation_method.value
            if hasattr(cost.allocation_method, "value")
            else str(cost.allocation_method)
        )
        model.financial_transaction_id = cost.financial_transaction_id
        model.notes = cost.notes
        model.updated_at = cost.updated_at
        model.version = new_ver
        cost.version = new_ver
        model.deleted_at = cost.deleted_at

        self.complete_sync_mutation(ctx, new_data=model, new_version=new_ver)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)

    # ------------------------------------------------------------------
    # Leituras
    # ------------------------------------------------------------------

    def payment_use(self, tx_id: str, *, exclude_cost_id: str) -> tuple[str, Decimal, Decimal] | None:
        """Tipo e valor do lançamento de caixa, e quanto dele os outros custos já usam."""
        tx = self.session.get(FinancialTransactionModel, tx_id)
        if tx is None or tx.deleted_at is not None:
            return None
        used = self.session.scalars(
            select(ProductionCostModel.amount).where(
                ProductionCostModel.financial_transaction_id == tx_id,
                ProductionCostModel.id != exclude_cost_id,
                ProductionCostModel.deleted_at.is_(None),
            )
        )
        return tx.transaction_type, tx.amount, sum(used, Decimal("0.00"))

    def get_by_id(self, cost_id: str) -> ProductionCost | None:
        """Retorna um custo pelo ID (ignora soft-deleted)."""
        stmt = select(ProductionCostModel).where(
            ProductionCostModel.id == cost_id,
            ProductionCostModel.deleted_at.is_(None),
        )
        model = self.session.scalars(stmt).first()
        return self._to_domain(model) if model else None

    def list_all(
        self,
        product_id: str | None = None,
        category: CostCategory | None = None,
        allocation_method: AllocationMethod | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[ProductionCost]:
        """Lista custos com filtros opcionais por produto, categoria e período."""
        conditions = [ProductionCostModel.deleted_at.is_(None)]
        if product_id is not None:
            conditions.append(ProductionCostModel.product_id == product_id)
        if category is not None:
            cat_val = category.value if hasattr(category, "value") else str(category)
            conditions.append(ProductionCostModel.category == cat_val)
        if allocation_method is not None:
            alloc_val = allocation_method.value if hasattr(allocation_method, "value") else str(allocation_method)
            conditions.append(ProductionCostModel.allocation_method == alloc_val)
        if start_date is not None:
            conditions.append(ProductionCostModel.cost_date >= start_date)
        if end_date is not None:
            conditions.append(ProductionCostModel.cost_date <= end_date)

        stmt = select(ProductionCostModel).where(and_(*conditions)).order_by(
            ProductionCostModel.cost_date.desc()
        )
        rows = self.session.scalars(stmt).all()
        return [self._to_domain(r) for r in rows]

    def get_indirect_costs(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[ProductionCost]:
        """Retorna todos os custos indiretos (alocação proporcional) no período."""
        return self.list_all(
            allocation_method=AllocationMethod.PROPORTIONAL,
            start_date=start_date,
            end_date=end_date,
        )

    def get_total_indirect(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> Decimal:
        """Soma total dos custos indiretos do período."""
        costs = self.get_indirect_costs(start_date=start_date, end_date=end_date)
        return sum((c.amount for c in costs), Decimal("0.00"))
