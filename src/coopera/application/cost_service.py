# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de gestão de custos de produção da cooperativa."""

from datetime import date
from decimal import Decimal

from coopera.application.corrections import changed_fields, required_reason, snapshot
from coopera.application.dtos import (
    ProductionCostCreateDTO,
    ProductionCostDTO,
    ProductionCostUpdateDTO,
)
from coopera.application.session_context import SessionContext
from coopera.application.writing_turn import refuse_if_changed, writing_turn
from coopera.domain.entities import ProductionCost
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_money_date
from coopera.domain.value_objects import (
    AllocationMethod,
    AuditAction,
    CostCategory,
    Permission,
    TransactionType,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.cost_repo import ProductionCostRepository
from coopera.infrastructure.repositories.finance_repo import reversal_transaction_ids
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.utils.formatting import format_currency
from coopera.utils.validators import parse_decimal

_AUDITED = {
    "cost_date": "cost_date",
    "category": "category",
    "description": "description",
    "amount": "amount",
    "allocation_method": "allocation_method",
    "notes": "notes",
}


class CostService:
    """Serviço de aplicação para lançamentos de custo de produção."""

    def __init__(
        self,
        cost_repo: ProductionCostRepository | None = None,
        product_repo: ProductRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ):
        self.cost_repo = cost_repo or ProductionCostRepository()
        self.product_repo = product_repo or ProductRepository(session=self.cost_repo.session)
        self.audit_repo = audit_repo or AuditRepository(session=self.cost_repo.session)

    def _to_dto(
        self,
        cost: ProductionCost,
        product_name: str | None = None,
        *,
        resolve_product: bool = True,
    ) -> ProductionCostDTO:
        name = product_name
        if resolve_product and name is None and cost.product_id:
            product = self.product_repo.get_by_id(cost.product_id)
            name = product.name if product else None
        return ProductionCostDTO(
            id=cost.id,
            category=cost.category,
            allocation_method=cost.allocation_method,
            description=cost.description,
            amount=cost.amount,
            cost_date=cost.cost_date,
            product_id=cost.product_id,
            product_name=name,
            financial_transaction_id=cost.financial_transaction_id,
            notes=cost.notes,
            version=cost.version,
        )

    def _refuse_overused_payment(self, cost: ProductionCost) -> None:
        """R37: um pagamento pode cobrir vários custos, mas nunca mais do que saiu do caixa."""
        if not cost.financial_transaction_id:
            return
        if cost.financial_transaction_id in reversal_transaction_ids(self.cost_repo.session):
            # S-16 (24/12/2026): a devolução ao comprador já desfaz a entrada; como custo, contaria duas vezes.
            raise ValidationError("Este lançamento é um estorno: devolve um valor, não paga um custo.")
        found = self.cost_repo.payment_use(cost.financial_transaction_id, exclude_cost_id=cost.id)
        if found is None:
            raise EntityNotFoundError("Lançamento de caixa não encontrado para este custo.")
        kind, paid, used = found
        if kind != TransactionType.SAIDA.value:
            raise ValidationError("Só um lançamento de saída pode pagar um custo.")
        if used + cost.amount > paid:
            raise ValidationError(
                f"O pagamento é de {format_currency(paid)}, e os outros custos já usam {format_currency(used)}. "
                f"Este custo, de {format_currency(cost.amount)}, não cabe nele."
            )

    def _require_active_product(self, product_id: str | None) -> None:
        if not product_id:
            return
        product = self.product_repo.get_by_id(product_id)
        if not product:
            raise EntityNotFoundError(f"Produto com ID '{product_id}' não encontrado.")
        if not product.is_active:
            raise ValidationError(
                f"O produto '{product.name}' está inativo e não pode receber novos lançamentos de custo."
            )

    def create_cost(
        self,
        dto: ProductionCostCreateDTO,
    ) -> ProductionCostDTO:
        """Registra novo lançamento de custo de produção."""
        SessionContext.require_permission(Permission.COSTS_WRITE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        self._require_active_product(dto.product_id)
        check_money_date(dto.cost_date, date.today(), what="do custo")
        cost = ProductionCost(
            product_id=dto.product_id,
            cost_date=dto.cost_date,
            category=dto.category,
            description=dto.description.strip(),
            amount=parse_decimal(dto.amount, exact=True),
            allocation_method=dto.allocation_method,
            financial_transaction_id=dto.financial_transaction_id,
            notes=dto.notes,
        )
        cost.validate()
        with writing_turn(self.cost_repo) as session:
            self._refuse_overused_payment(cost)
            saved = self.cost_repo.add(cost, commit=False)
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="ProductionCost",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "description": saved.description,
                    "amount": str(saved.amount),
                    "category": saved.category.value,
                },
                session=session,
            )
        return self._to_dto(saved)

    def _audit_snapshot(self, cost: ProductionCost) -> dict[str, object]:
        product = self.product_repo.get_by_id(cost.product_id) if cost.product_id else None
        return {"product": product.name if product else None, **snapshot(cost, _AUDITED)}

    def update_cost(
        self,
        dto: ProductionCostUpdateDTO,
        *,
        reason: str,
        expected_version: int | None = None,
    ) -> ProductionCostDTO:
        """Corrige um custo lançado errado. O motivo e o valor anterior ficam na auditoria."""
        SessionContext.require_permission(Permission.COSTS_WRITE)
        why = required_reason(reason, what="da correção")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        with writing_turn(self.cost_repo) as session:
            existing = self.cost_repo.get_by_id(dto.id)
            refuse_if_changed(expected_version, existing.version if existing else None)
            if not existing:
                raise EntityNotFoundError(f"Custo {dto.id} não encontrado.")
            before = self._audit_snapshot(existing)
            paid_before, link_before = existing.amount, existing.financial_transaction_id
            if dto.product_id != existing.product_id:  # S-16: o custo que já era do produto inativo pode ser corrigido
                self._require_active_product(dto.product_id)
            existing.product_id = dto.product_id
            existing.cost_date = check_money_date(dto.cost_date, date.today(), what="do custo")
            existing.category = dto.category
            existing.description = dto.description.strip()
            existing.amount = parse_decimal(dto.amount, exact=True)
            existing.allocation_method = dto.allocation_method
            # O formulário não mostra o vínculo com o caixa: sem valor novo, o vínculo atual fica.
            existing.financial_transaction_id = dto.financial_transaction_id or existing.financial_transaction_id
            existing.notes = dto.notes
            existing.validate()
            # Custo antigo já acima do pagamento: dá para corrigir o texto e diminuir o valor.
            if existing.amount > paid_before or existing.financial_transaction_id != link_before:
                self._refuse_overused_payment(existing)
            changes = changed_fields(before, self._audit_snapshot(existing))
            if not changes:
                raise ValidationError("Nada foi alterado. Mude algum campo ou cancele.")
            existing.mark_updated()
            saved = self.cost_repo.update(existing, commit=False)
            self.audit_repo.log(
                action=AuditAction.UPDATE,
                entity_name="ProductionCost",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "description": saved.description,
                    "amount": str(saved.amount),
                    "reason": why,
                    "changes": changes,
                },
                session=session,
            )
        return self._to_dto(saved)

    def delete_cost(self, cost_id: str, *, reason: str, expected_version: int | None = None) -> None:
        """Anula um custo que não existiu: sai das contas, mas o registro e o motivo continuam guardados."""
        SessionContext.require_permission(Permission.COSTS_WRITE)
        why = required_reason(reason, what="da anulação")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        with writing_turn(self.cost_repo) as session:
            existing = self.cost_repo.get_by_id(cost_id)
            refuse_if_changed(expected_version, existing.version if existing else None)
            if not existing:
                raise EntityNotFoundError(f"Custo {cost_id} não encontrado.")
            existing.soft_delete()
            self.cost_repo.update(existing, commit=False)
            self.audit_repo.log(
                action=AuditAction.DELETE,
                entity_name="ProductionCost",
                entity_id=cost_id,
                user=operator_name,
                user_id=operator_id,
                details={"operation": "Anulação", "reason": why, **self._audit_snapshot(existing)},
                session=session,
            )

    def link_to_transaction(
        self,
        cost_id: str,
        financial_transaction_id: str,
    ) -> ProductionCostDTO:
        """Vincula um custo a uma despesa do módulo Financeiro."""
        SessionContext.require_permission(Permission.COSTS_WRITE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        with writing_turn(self.cost_repo) as session:
            existing = self.cost_repo.get_by_id(cost_id)
            if not existing:
                raise EntityNotFoundError(f"Custo {cost_id} não encontrado.")
            existing.financial_transaction_id = financial_transaction_id
            self._refuse_overused_payment(existing)
            existing.mark_updated()
            saved = self.cost_repo.update(existing, commit=False)
            self.audit_repo.log(
                action=AuditAction.UPDATE,
                entity_name="ProductionCost",
                entity_id=cost_id,
                user=operator_name,
                user_id=operator_id,
                details={"linked_to": financial_transaction_id},
                session=session,
            )
        return self._to_dto(saved)

    def list_costs(
        self,
        product_id: str | None = None,
        category: CostCategory | None = None,
        allocation_method: AllocationMethod | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[ProductionCostDTO]:
        """Lista custos com filtros opcionais."""
        SessionContext.require_permission(Permission.COSTS_READ)
        costs = self.cost_repo.list_all(
            product_id=product_id,
            category=category,
            allocation_method=allocation_method,
            start_date=start_date,
            end_date=end_date,
        )
        if not costs:
            return []
        products_by_id = {p.id: p.name for p in self.product_repo.list_all(include_inactive=True)}
        return [
            self._to_dto(
                c,
                product_name=products_by_id.get(c.product_id) if c.product_id else None,
                resolve_product=False,
            )
            for c in costs
        ]

    def get_period_totals(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> dict[str, Decimal]:
        """Retorna totais de custos diretos e indiretos no período."""
        SessionContext.require_permission(Permission.COSTS_READ)
        costs = self.cost_repo.list_all(start_date=start_date, end_date=end_date)
        direct = Decimal("0.00")
        indirect = Decimal("0.00")
        for c in costs:
            alloc = c.allocation_method.value if hasattr(c.allocation_method, "value") else str(c.allocation_method)
            if alloc == "DIRECT":
                direct += c.amount
            else:
                indirect += c.amount
        return {"direct": direct, "indirect": indirect, "total": direct + indirect}
