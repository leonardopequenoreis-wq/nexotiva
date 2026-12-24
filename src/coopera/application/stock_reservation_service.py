# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de Reserva de Estoque Físico (I3 — F14).

Reserva parcelas do saldo próprio (`OWN`) disponível sem gerar saída física
definitiva até o consumo/entrega, impedindo venda duplicada do mesmo estoque.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.dtos import StockReservationCreateDTO, StockReservationDTO
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.entities import utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.reservations import current_status
from coopera.domain.value_objects import (
    AuditAction,
    Permission,
    StockReservationStatus,
    SyncStatus,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import ProductModel, StockReservationModel
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.utils.formatting import format_date, format_quantity
from coopera.utils.validators import parse_quantity

ZERO_QTY = Decimal("0.000")


class StockReservationService:
    """Criação, liberação e consumo de reservas sobre saldo próprio livre."""

    def __init__(
        self,
        inventory_repo: InventoryRepository | None = None,
        audit_repo: AuditRepository | None = None,
        session_factory: Callable[[], Session] | None = None,
    ):
        self.inventory_repo = inventory_repo or InventoryRepository()
        self.audit_repo = audit_repo or AuditRepository(session=self.inventory_repo.session)
        self._session_factory = session_factory

    def _create_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    @staticmethod
    def _to_dto(row: StockReservationModel) -> StockReservationDTO:
        return StockReservationDTO(
            id=row.id,
            command_id=row.command_id,
            product_id=row.product_id,
            quantity=Decimal(str(row.quantity)).quantize(Decimal("0.001")),
            unit=row.unit,
            status=current_status(row.status, row.expires_on, date.today()),
            reference_type=row.reference_type,
            reference_id=row.reference_id,
            buyer_id=row.buyer_id,
            expires_on=row.expires_on,
            notes=row.notes,
            responsible_user=row.responsible_user,
        )

    def create_reservation(self, dto: StockReservationCreateDTO) -> StockReservationDTO:
        """Cria reserva sobre o saldo próprio livre (`own_balance - active_reserved`)."""
        SessionContext.require_any_permission(Permission.INVENTORY_WRITE, Permission.SALES_WRITE)

        cmd_id = (dto.command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de reserva é obrigatório.")
        qty = parse_quantity(dto.quantity, exact=True)
        if qty <= ZERO_QTY:
            raise ValidationError("A quantidade reservada deve ser maior que zero.")
        if dto.expires_on is not None and dto.expires_on < date.today():
            raise ValidationError("O prazo da reserva não pode ser anterior a hoje.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                prior = s.execute(
                    select(StockReservationModel).where(
                        StockReservationModel.command_id == cmd_id,
                        StockReservationModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if prior is not None:
                    asked = (
                        dto.product_id, qty, (dto.unit or prior.unit).strip().lower(),
                        (dto.reference_type or "SALE_ORDER").strip(), dto.reference_id, dto.buyer_id,
                        dto.expires_on, (dto.notes or "").strip() or None,
                    )
                    saved = (
                        prior.product_id, Decimal(str(prior.quantity)).quantize(Decimal("0.001")), prior.unit.lower(),
                        prior.reference_type, prior.reference_id, prior.buyer_id, prior.expires_on, prior.notes,
                    )
                    if asked != saved:  # E8B-05: também o prazo, o comprador e a observação
                        raise ValidationError("O identificador da reserva já foi utilizado com outros dados.")
                    return self._to_dto(prior)

                product = s.get(ProductModel, dto.product_id)
                if product is None or product.deleted_at is not None:
                    raise EntityNotFoundError("Produto não encontrado para reserva de estoque.")
                if not product.is_active:
                    raise ValidationError("Produto inativo não pode receber novas reservas de estoque.")

                unit = (dto.unit or product.default_unit).strip()
                if unit.lower() != product.default_unit.strip().lower():
                    raise ValidationError("A unidade da reserva deve corresponder à unidade padrão do produto.")

                own_bal = self.inventory_repo.get_balance_by_product(
                    product.id, session=s, unit=unit, custody_regime="OWN"
                )
                already_reserved = self.inventory_repo.get_active_reserved_by_product(product.id, session=s)
                free_bal = (own_bal - already_reserved).quantize(Decimal("0.001"))
                if free_bal < qty:
                    raise ValidationError(
                        f"Saldo próprio livre insuficiente para reservar {format_quantity(qty, unit)} "
                        f"(disponível livre: {format_quantity(free_bal, unit)})."
                    )

                now = utc_now()
                res_id = str(uuid4())
                row = StockReservationModel(
                    id=res_id,
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    command_id=cmd_id,
                    product_id=product.id,
                    quantity=qty,
                    unit=unit,
                    status=StockReservationStatus.ACTIVE.value,
                    reference_type=(dto.reference_type or "SALE_ORDER").strip(),
                    reference_id=dto.reference_id,
                    buyer_id=dto.buyer_id,
                    expires_on=dto.expires_on,
                    notes=(dto.notes or "").strip() or None,
                    responsible_user=operator_name,
                )
                s.add(row)
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="StockReservation",
                    entity_id=res_id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "product_id": product.id,
                        "quantity": str(qty),
                        "reference_type": row.reference_type,
                        "reference_id": row.reference_id,
                    },
                    session=s,
                )
                result = self._to_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def release_reservation(self, reservation_id: str, *, reason: str = "") -> StockReservationDTO:
        """Libera uma reserva ativa, devolvendo a quantidade ao saldo livre."""
        SessionContext.require_any_permission(Permission.INVENTORY_WRITE, Permission.SALES_WRITE)
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                row = s.execute(
                    select(StockReservationModel).where(
                        StockReservationModel.id == reservation_id,
                        StockReservationModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if row is None:
                    raise EntityNotFoundError("Reserva de estoque não encontrada.")
                if current_status(row.status, row.expires_on, date.today()) == StockReservationStatus.EXPIRED:
                    raise ValidationError(
                        f"Esta reserva venceu em {format_date(row.expires_on)} e já liberou o estoque."
                    )
                if row.status != StockReservationStatus.ACTIVE.value:
                    raise ValidationError("Apenas reservas ativas podem ser liberadas.")

                row.status = StockReservationStatus.RELEASED.value
                if reason.strip():
                    row.notes = f"{row.notes} | Liberação: {reason.strip()}" if row.notes else f"Liberação: {reason.strip()}"
                row.updated_at = utc_now()
                row.version += 1

                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="StockReservation",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"status": row.status, "reason": reason.strip()},
                    session=s,
                )
                result = self._to_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def list_reservations(
        self,
        *,
        product_id: str | None = None,
        status: StockReservationStatus | None = None,
        reference_id: str | None = None,
    ) -> list[StockReservationDTO]:
        SessionContext.require_any_permission(Permission.INVENTORY_READ, Permission.SALES_READ)
        with self._create_session() as s:
            stmt = select(StockReservationModel).where(StockReservationModel.deleted_at.is_(None))
            if product_id is not None:
                stmt = stmt.where(StockReservationModel.product_id == product_id)
            if reference_id is not None:
                stmt = stmt.where(StockReservationModel.reference_id == reference_id)
            stmt = stmt.order_by(StockReservationModel.created_at.desc())
            found = [self._to_dto(r) for r in s.execute(stmt).scalars().all()]
            return [r for r in found if status is None or r.status == status]
