# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Quais fixações de preço ainda valem (E3, 22/12/2026).

A fixação que gerou título vale enquanto o título valer. Revogar a liberação deixava a fixação de pé, e
liberar de novo o mesmo lote gerava um segundo pagamento pela mesma mercadoria.
"""

from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from coopera.domain.value_objects import PriceFixationStatus, TitleStatus
from coopera.infrastructure.database.models import (
    CustodyAuthorizationModel,
    FinancialTitleModel,
    PriceFixationModel,
)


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
