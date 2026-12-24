# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para operações comerciais mediadas e vendas particulares (I2.3 — CND03 / §5.1).

Garante que negociações mediadas (entrega direta) e vendas particulares do cooperado:
- NÃO geram entrada/saída fictícia no estoque (InventoryMovement);
- NÃO lançam o valor bruto como receita ou recebível no caixa da cooperativa (FinancialTransaction);
- Respeitam privacidade das vendas particulares (ocultas por padrão quando include_private=False).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.dtos import CommercialOperationCreateDTO, CommercialOperationDTO
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.entities import utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_money_date
from coopera.domain.value_objects import AuditAction, CommercialModality, Permission, SyncStatus
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import CommercialOperationModel, MemberModel
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.utils.validators import parse_decimal, parse_quantity

ZERO_MONEY = Decimal("0.00")
ZERO_QTY = Decimal("0.000")


class CommercialOperationService:
    """Registro idempotente de operações mediadas e vendas particulares declaradas."""

    def __init__(
        self,
        audit_repo: AuditRepository | None = None,
        session_factory: Callable[[], Session] | None = None,
    ):
        self.audit_repo = audit_repo or AuditRepository()
        self._session_factory = session_factory

    def _create_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    @staticmethod
    def _to_dto(row: CommercialOperationModel) -> CommercialOperationDTO:
        return CommercialOperationDTO(
            id=row.id,
            command_id=row.command_id,
            modality=CommercialModality(row.modality),
            operation_date=row.operation_date,
            member_id=row.member_id,
            buyer_id=row.buyer_id,
            buyer_name=row.buyer_name,
            product_id=row.product_id,
            product_name=row.product_name,
            quantity=Decimal(str(row.quantity)).quantize(Decimal("0.001")),
            unit=row.unit,
            gross_amount=Decimal(str(row.gross_amount)).quantize(Decimal("0.01")),
            document_reference=row.document_reference,
            notes=row.notes,
            recorded_by=row.recorded_by,
        )

    def record_operation(self, dto: CommercialOperationCreateDTO) -> CommercialOperationDTO:
        """Registra operação mediada ou particular sem movimentar estoque nem caixa da cooperativa."""
        SessionContext.require_permission(Permission.SALES_WRITE)
        if dto.modality == CommercialModality.PRIVATE_MEMBER:
            # Decisão do responsável pelo produto em 12/12/2026 ("Só Admin e Gestor"): registra venda
            # particular só quem pode vê-la (PRIVATE_MEMBER_READ); o Financeiro registra a mediada.
            SessionContext.require_permission(Permission.PRIVATE_MEMBER_READ)

        if dto.modality not in (CommercialModality.MEDIATED_DIRECT, CommercialModality.PRIVATE_MEMBER):
            raise ValidationError(
                "Use SaleService para comercialização conduzida pela cooperativa (COOP_LED)."
            )
        cmd_id = (dto.command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando da operação comercial é obrigatório.")
        check_money_date(dto.operation_date, date.today(), what="da operação comercial")
        buyer_name = (dto.buyer_name or "").strip()
        product_name = (dto.product_name or "").strip()
        unit = (dto.unit or "").strip()
        if not buyer_name or not product_name or not unit:
            raise ValidationError("Informe comprador, produto e unidade da operação comercial.")

        qty = parse_quantity(dto.quantity, exact=True)
        if qty <= ZERO_QTY:
            raise ValidationError("A quantidade da operação deve ser maior que zero.")
        gross = parse_decimal(dto.gross_amount, exact=True)
        if gross <= ZERO_MONEY:
            raise ValidationError("O valor bruto da operação deve ser maior que zero.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                prior = s.execute(
                    select(CommercialOperationModel).where(
                        CommercialOperationModel.command_id == cmd_id,
                        CommercialOperationModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if prior is not None:
                    if (
                        prior.member_id != dto.member_id
                        or prior.modality != dto.modality.value
                        or prior.operation_date != dto.operation_date
                        or prior.buyer_name != buyer_name
                        or prior.product_name != product_name
                        or prior.quantity != qty
                        or prior.unit != unit
                        or Decimal(str(prior.gross_amount)).quantize(Decimal("0.01")) != gross
                    ):
                        raise ValidationError("O identificador da operação comercial já foi utilizado com outros dados.")
                    return self._to_dto(prior)

                member = s.get(MemberModel, dto.member_id)
                if member is None or member.deleted_at is not None:
                    raise EntityNotFoundError("Cooperado não encontrado para a operação comercial.")

                now = utc_now()
                row = CommercialOperationModel(
                    id=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    command_id=cmd_id,
                    modality=dto.modality.value,
                    operation_date=dto.operation_date,
                    member_id=dto.member_id,
                    buyer_id=dto.buyer_id,
                    buyer_name=buyer_name,
                    product_id=dto.product_id,
                    product_name=product_name,
                    quantity=qty,
                    unit=unit,
                    gross_amount=gross,
                    document_reference=dto.document_reference.strip() if dto.document_reference else None,
                    notes=dto.notes.strip() if dto.notes else None,
                    recorded_by=operator_name,
                )
                s.add(row)
                s.flush()
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="CommercialOperation",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "modality": row.modality,
                        "member_id": row.member_id,
                        "gross_amount": str(gross),
                        "quantity": str(qty),
                        "unit": unit,
                    },
                    session=s,
                )
                result = self._to_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def list_operations(
        self,
        *,
        member_id: str | None = None,
        modality: CommercialModality | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        include_private: bool = False,
    ) -> list[CommercialOperationDTO]:
        """Lista operações comerciais; vendas particulares exigem include_private=True."""
        SessionContext.require_any_permission(Permission.SALES_READ, Permission.FINANCE_READ)
        if include_private or modality == CommercialModality.PRIVATE_MEMBER:
            SessionContext.require_permission(Permission.PRIVATE_MEMBER_READ)
        with self._create_session() as s:
            stmt = select(CommercialOperationModel).where(CommercialOperationModel.deleted_at.is_(None))
            if member_id is not None:
                stmt = stmt.where(CommercialOperationModel.member_id == member_id)
            if modality is not None:
                stmt = stmt.where(CommercialOperationModel.modality == modality.value)
            elif not include_private:
                stmt = stmt.where(CommercialOperationModel.modality != CommercialModality.PRIVATE_MEMBER.value)
            if start_date is not None:
                stmt = stmt.where(CommercialOperationModel.operation_date >= start_date)
            if end_date is not None:
                stmt = stmt.where(CommercialOperationModel.operation_date <= end_date)
            stmt = stmt.order_by(CommercialOperationModel.operation_date.desc(), CommercialOperationModel.created_at.desc())
            return [self._to_dto(r) for r in s.execute(stmt).scalars().all()]
