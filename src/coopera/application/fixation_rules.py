# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Quais fixações de preço ainda valem (E3, 22/12/2026).

A fixação que gerou título vale enquanto o título valer. Revogar a liberação deixava a fixação de pé, e
liberar de novo o mesmo lote gerava um segundo pagamento pela mesma mercadoria.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from coopera.application.origin_rules import refuse_if_price_was_sold
from coopera.domain.entities import utc_now
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    AuditAction,
    CustodyAuthorizationStatus,
    PriceFixationStatus,
    TitleStatus,
)
from coopera.infrastructure.database.models import (
    CustodyAuthorizationModel,
    FinancialTitleModel,
    PriceFixationModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.receiving_repo import ReceivingRepository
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


def released_and_priced(
    session: Session, member_id: str, product_id: str, release_id: str = "", *, in_doubt: bool = False
) -> tuple[Decimal, Decimal]:
    """Liberado em vigor, daqui e das outras estações, e o que já tem preço por liberação.

    25/12/2026: a liberação revogada num posto e feita de novo tem outro identificador. Comparar liberação por
    liberação deixava fixar, e pagar, duas vezes; por cooperado e produto, não. ``release_id`` é a liberação que a
    pessoa acabou de dizer de quem é. ``in_doubt`` conta também as que podem ser dele, porque o nome se repete:
    serve para não acusar o que talvez esteja certo, nunca para deixar pagar.
    """
    priced = sum(
        (
            Decimal(str(row.fixed_quantity)) for row in session.scalars(_valid_fixations().where(
                PriceFixationModel.member_id == member_id, PriceFixationModel.product_id == product_id,
                PriceFixationModel.custody_authorization_id.is_not(None),
            ))
        ),
        Decimal("0.000"),
    )
    own = session.scalars(select(CustodyAuthorizationModel.quantity).where(
        CustodyAuthorizationModel.member_id == member_id, CustodyAuthorizationModel.product_id == product_id,
        CustodyAuthorizationModel.status == CustodyAuthorizationStatus.ACTIVE.value,
        CustodyAuthorizationModel.deleted_at.is_(None),
    ))
    elsewhere = (
        row.quantity for row in ReceivingRepository(session=session).releases_elsewhere(product_id=product_id)
        if row.owners == {member_id} or row.id == release_id
        or (in_doubt and (not row.owners or member_id in row.owners))
    )
    return sum((Decimal(str(quantity)) for quantity in (*own, *elsewhere)), Decimal("0.000")), priced


@dataclass(frozen=True)
class PriceBalance:
    """Situação do preço de uma liberação: quanto foi liberado, quanto já tem preço por ela e quanto ainda cabe."""

    released: Decimal
    fixed: Decimal
    remaining: Decimal


class PriceBook:
    """Retrato dos preços, das liberações e das entregas, lido uma vez para a lista inteira (25/12/2026).

    ``remaining`` é o menor dos mesmos limites que a gravação confere um a um: o que falta na liberação, no total
    liberado do cooperado, no que ele entregou e na entrega citada. Por isso a tela nunca sugere uma quantidade que a
    gravação recusaria por falta de saldo.
    """

    def __init__(self, session: Session):
        zero = Decimal("0.000")
        self._authorizations = {
            row.id: row for row in session.scalars(
                select(CustodyAuthorizationModel).where(CustodyAuthorizationModel.deleted_at.is_(None)))
        }
        receiving = ReceivingRepository(session=session)
        self._elsewhere = {row.id: row for row in receiving.releases_elsewhere()}
        self._by_release: dict[str, Decimal] = {}
        self._by_receipt: dict[str, Decimal] = {}
        self._by_member: dict[tuple[str, str], Decimal] = {}
        self._released_priced: dict[tuple[str, str], Decimal] = {}
        for fix in session.scalars(_valid_fixations()):
            quantity, pair = Decimal(str(fix.fixed_quantity)), (fix.member_id, fix.product_id)
            self._by_member[pair] = self._by_member.get(pair, zero) + quantity
            release = fix.custody_authorization_id
            if release is not None:
                self._by_release[release] = self._by_release.get(release, zero) + quantity
                self._released_priced[pair] = self._released_priced.get(pair, zero) + quantity
            own = self._authorizations.get(release) if release is not None else None
            for receipt in {fix.receiving_id, own.receiving_id if own is not None else None} - {None}:
                self._by_receipt[receipt] = self._by_receipt.get(receipt, zero) + quantity
        self._delivered: dict[tuple[str, str], Decimal] = {}
        self._accepted: dict[str, Decimal] = {}
        for lot in receiving.accepted_lots():
            pair, accepted = lot.key[:2], Decimal(str(lot.accepted))
            self._delivered[pair] = self._delivered.get(pair, zero) + accepted
            self._accepted[lot.id] = accepted

    def balance(self, release_id: str, member_id: str | None = None) -> PriceBalance | None:
        """Situação de uma liberação. ``member_id`` diz de quem é a que veio de outra estação sem dono certo."""
        zero = Decimal("0.000")
        own = self._authorizations.get(release_id)
        row = own if own is not None else self._elsewhere.get(release_id)
        if row is None:
            return None
        quantity, fixed = Decimal(str(row.quantity)), self._by_release.get(release_id, zero)
        if own is not None:
            member_id = own.member_id
            if own.status != CustodyAuthorizationStatus.ACTIVE.value:
                return PriceBalance(quantity, fixed, zero)
        elif member_id is None and len(row.owners) == 1:
            (member_id,) = row.owners
        left = quantity - fixed
        if member_id is not None:
            pair = (member_id, row.product_id)
            released = sum((
                Decimal(str(a.quantity)) for a in self._authorizations.values()
                if (a.member_id, a.product_id) == pair and a.status == CustodyAuthorizationStatus.ACTIVE.value
            ), zero) + sum((
                Decimal(str(r.quantity)) for r in self._elsewhere.values()
                if r.product_id == row.product_id and (r.owners == {member_id} or r.id == release_id)
            ), zero)
            left = min(
                left, released - self._released_priced.get(pair, zero),
                self._delivered.get(pair, zero) - self._by_member.get(pair, zero),
            )
            if own is not None and own.receiving_id is not None:
                left = min(
                    left, self._accepted.get(own.receiving_id, zero) - self._by_receipt.get(own.receiving_id, zero))
        return PriceBalance(quantity, fixed, max(zero, left).quantize(Decimal("0.001")))

    def balances(self) -> dict[str, PriceBalance]:
        found = {release: self.balance(release) for release in (*self._authorizations, *self._elsewhere)}
        return {release: balance for release, balance in found.items() if balance is not None}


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
