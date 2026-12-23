# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Movimentação de estoque que nasce da conferência ou do estorno de uma entrega.

Ela é consequência da entrega, e não um lançamento com vida própria. Fórmulas, em toda estação:

* entrada em custódia = quantidade aceita, se a entrega foi aceita (mesmo que depois estornada);
* saída por estorno = a mesma quantidade, se a entrega está estornada;
* sem movimentação, se a entrega está pendente ou recusada.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.exceptions import SyncCausalError
from coopera.domain.receiving import ReceivingStatus
from coopera.domain.value_objects import AuditAction, MovementType, SyncOperation
from coopera.infrastructure.database.models import InventoryMovementModel, ReceivingModel
from coopera.infrastructure.repositories.audit_repo import AuditRepository

logger = logging.getLogger(__name__)

_ZERO = Decimal("0.000")
RECEIVING_MOVEMENTS = frozenset({
    MovementType.ENTRY_RECEIVING_CUSTODY.value, MovementType.EXIT_RECEIVING_REVERSAL.value,
})
_IN_STOCK = (ReceivingStatus.ACCEPTED, ReceivingStatus.PARTIALLY_ACCEPTED, ReceivingStatus.REVERSED)


def receiving_movement_id(receiving_id: str, movement_type: MovementType) -> str:
    """Identificador da movimentação da entrega, o mesmo em todas as estações.

    Duas estações que conferem a mesma entrega geram o mesmo lançamento, em vez de dois que disputam o
    lugar um do outro. Formato UUID v4 canônico, como o da compensação de estorno duplicado.
    """
    digest = hashlib.sha256(f"nexotiva:entrega:{receiving_id}:{movement_type.value}".encode()).digest()
    return str(uuid.UUID(bytes=digest[:16], version=4))


def movement_of_receiving(
    session: Session, receiving_id: str, movement_type: str,
) -> InventoryMovementModel | None:
    """A movimentação da entrega nesta estação; a válida tem a vez, e a excluída vale na falta dela."""
    return session.scalar(
        select(InventoryMovementModel).where(
            InventoryMovementModel.receiving_id == receiving_id,
            InventoryMovementModel.movement_type == str(getattr(movement_type, "value", movement_type)),
        ).order_by(InventoryMovementModel.deleted_at.is_not(None), InventoryMovementModel.id).limit(1)
    )


def _out_of_step(session: Session) -> list[str]:
    """Entregas cuja movimentação não bate com elas, inclusive as que uma versão anterior deixou assim."""
    accepted = func.coalesce(ReceivingModel.accepted_quantity, _ZERO)
    is_exit = InventoryMovementModel.movement_type == MovementType.EXIT_RECEIVING_REVERSAL.value
    counts = or_(
        ReceivingModel.status == ReceivingStatus.REVERSED.value,
        and_(~is_exit, ReceivingModel.status.in_([status.value for status in _IN_STOCK])),
    ) & (accepted != _ZERO)
    alive = InventoryMovementModel.deleted_at.is_(None)
    return list(session.scalars(
        select(ReceivingModel.id).join(InventoryMovementModel, InventoryMovementModel.receiving_id == ReceivingModel.id)
        .where(or_(alive != counts, and_(alive, or_(
            InventoryMovementModel.quantity != accepted,
            InventoryMovementModel.product_id != ReceivingModel.product_id,
            InventoryMovementModel.unit.is_distinct_from(ReceivingModel.unit),
            InventoryMovementModel.custody_regime.is_distinct_from("CUSTODY"),
        )))).distinct()
    ))


def align_receiving_stock(session: Session, receiving_ids: Iterable[str] | None = None) -> None:
    """Deixa a movimentação de cada entrega igual ao que a entrega diz, com trilha e sincronização.

    Sem ``receiving_ids``, procura todas as que não batem. Não cria a que falta: ela vem logo depois da
    entrega, na fila da estação que conferiu.
    """
    signed_in = SessionContext.is_authenticated()
    user = SessionContext.get_current_username() if signed_in else "SYSTEM"
    user_id = SessionContext.get_current_user_id() if signed_in else None
    for receiving_id in sorted(set(_out_of_step(session) if receiving_ids is None else receiving_ids)):
        row = session.get(ReceivingModel, receiving_id)
        if row is None:
            continue
        status = ReceivingStatus(row.status)
        accepted = (row.accepted_quantity or _ZERO) if status in _IN_STOCK else _ZERO
        reversed_quantity = accepted if status is ReceivingStatus.REVERSED else _ZERO
        for movement_type, quantity, responsible in (
            (MovementType.ENTRY_RECEIVING_CUSTODY, accepted, row.decision_by),
            (MovementType.EXIT_RECEIVING_REVERSAL, reversed_quantity, row.reversed_by),
        ):
            movement = movement_of_receiving(session, receiving_id, movement_type)
            if movement is None:
                continue
            before = _ZERO if movement.deleted_at is not None else movement.quantity
            same_goods = (movement.product_id, movement.unit, movement.custody_regime) == (
                row.product_id, row.unit, "CUSTODY")
            if before == quantity and (same_goods or not quantity):
                continue
            product_before = movement.product_id
            coordinator = LocalSyncMutationCoordinator(session)
            try:
                context = coordinator.prepare_mutation(
                    "InventoryMovement", movement.id,
                    SyncOperation.UPDATE if quantity else SyncOperation.DELETE, current_data=movement,
                )
            except SyncCausalError as exc:
                # A importação não para por isso; Estoque → Custódia mostra a diferença.
                logger.warning("Movimentação da entrega %s não pôde ser acertada: %s", receiving_id, exc)
                continue
            if quantity:
                movement.quantity, movement.deleted_at = quantity, None
                movement.responsible_user = responsible
                movement.product_id, movement.unit, movement.custody_regime = row.product_id, row.unit, "CUSTODY"
            else:
                movement.deleted_at = datetime.now(UTC)
            movement.version += 1
            coordinator.complete_mutation(context, movement)
            AuditRepository(session).log(
                action=AuditAction.UPDATE if quantity else AuditAction.DELETE,
                entity_name="InventoryMovement", entity_id=movement.id, user=user, user_id=user_id,
                details={
                    "source": "receiving_decision", "receiving_id": receiving_id,
                    "quantity_before": f"{before:.3f}", "quantity": f"{quantity:.3f}",
                    **({"product_before": product_before} if product_before != movement.product_id else {}),
                },
                session=session,
            )
            session.flush()
