# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Quais fixações de preço ainda valem (E3, 22/12/2026).

A fixação que gerou título vale enquanto o título valer. Revogar a liberação deixava a fixação de pé, e
liberar de novo o mesmo lote gerava um segundo pagamento pela mesma mercadoria.
"""

from collections.abc import Iterable
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from coopera.application.origin_rules import refuse_if_price_was_sold
from coopera.domain.entities import utc_now
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import AuditAction, PriceFixationStatus, TitleStatus
from coopera.infrastructure.database.models import (
    CustodyAuthorizationModel,
    FinancialTitleModel,
    PriceFixationModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.utils.formatting import format_currency, format_quantity


def _valid_fixations():
    return (
        select(PriceFixationModel)
        .outerjoin(FinancialTitleModel, FinancialTitleModel.id == PriceFixationModel.payable_title_id)
        .where(
            PriceFixationModel.deleted_at.is_(None),
            PriceFixationModel.status == PriceFixationStatus.CONFIRMED.value,
            or_(
                PriceFixationModel.payable_title_id.is_(None),
                FinancialTitleModel.status != TitleStatus.CANCELLED.value,
            ),
        )
    )


def fixations_of_authorization(session: Session, authorization_id: str) -> list[PriceFixationModel]:
    """Fixações em vigor de uma liberação de custódia."""
    stmt = _valid_fixations().where(PriceFixationModel.custody_authorization_id == authorization_id)
    return list(session.execute(stmt).scalars().all())


def fixed_quantity_of_receiving(session: Session, receiving_id: str) -> Decimal:
    """Quantidade com preço fixado de um recebimento, direta ou por meio da liberação dele."""
    stmt = _valid_fixations().outerjoin(
        CustodyAuthorizationModel, CustodyAuthorizationModel.id == PriceFixationModel.custody_authorization_id
    ).where(
        or_(
            PriceFixationModel.receiving_id == receiving_id,
            CustodyAuthorizationModel.receiving_id == receiving_id,
        )
    )
    return sum((Decimal(str(r.fixed_quantity)) for r in session.execute(stmt).scalars().all()), Decimal("0.000"))


def fixations_of_receiving(session: Session, receiving_id: str) -> list[PriceFixationModel]:
    """Fixações em vigor que citam a entrega diretamente."""
    stmt = _valid_fixations().where(PriceFixationModel.receiving_id == receiving_id)
    return list(session.execute(stmt).scalars().all())


def fixed_quantity_of_member(session: Session, member_id: str, product_id: str) -> Decimal:
    """Quantidade do cooperado e produto com preço fixado, por entrega ou por liberação."""
    stmt = _valid_fixations().where(
        PriceFixationModel.member_id == member_id, PriceFixationModel.product_id == product_id
    )
    return sum((Decimal(str(r.fixed_quantity)) for r in session.execute(stmt).scalars().all()), Decimal("0.000"))


def end_fixations(
    session: Session,
    fixations: Iterable[PriceFixationModel],
    *,
    subject: str,
    then: str,
    note: str,
    audit_repo: AuditRepository,
    user: str | None,
    user_id: str | None,
) -> None:
    """Fim da liberação ou da entrega que tem preço fixado: com dívida, recusa; sem dívida, o preço cai junto."""
    fixations = list(fixations)
    owed = [f for f in fixations if f.payable_title_id is not None]
    if owed:
        quantity = sum((Decimal(str(f.fixed_quantity)) for f in owed), Decimal("0.000"))
        amount = sum((Decimal(str(f.gross_amount)) for f in owed), Decimal("0.00"))
        raise ValidationError(
            f"{subject} já tem preço fixado em {format_quantity(quantity, owed[0].unit)}, que gerou "
            f"{format_currency(amount)} a pagar ao cooperado. Cancele antes o título em Financeiro, na aba "
            f"Títulos, e depois {then}."
        )
    refuse_if_price_was_sold(session, fixations, subject=f"{subject} tem preço fixado em uso")
    for fixation in fixations:
        fixation.status = PriceFixationStatus.CANCELLED.value
        fixation.notes = note
        fixation.updated_at = utc_now()
        fixation.version += 1
        audit_repo.log(
            action=AuditAction.UPDATE,
            entity_name="PriceFixation",
            entity_id=fixation.id,
            user=user,
            user_id=user_id,
            details={"status": fixation.status, "reason": note},
            session=session,
        )
