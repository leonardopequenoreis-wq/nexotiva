# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Quantos quilos de um cooperado ainda podem ser informados como origem de venda (R1 a R5, 23/12/2026).

O produto do cooperado só chega ao estoque de venda por uma liberação de custódia. Fixar o preço muda a
dívida, não o dono nem o lugar do produto. Por isso o limite é sempre o que está liberado:

- cada liberação vale até a quantidade dela, somadas todas as vendas não canceladas;
- o preço fixado sobre uma liberação gasta a mesma quantidade dela;
- o preço fixado direto na entrega gasta o que sobra das liberações do cooperado.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.domain.value_objects import CustodyAuthorizationStatus, SaleStatus
from coopera.infrastructure.database.models import (
    BuyerModel,
    CustodyAuthorizationModel,
    PriceFixationModel,
    SaleItemMemberOriginModel,
    SaleItemModel,
    SaleModel,
)

ZERO = Decimal("0.000")


def _q3(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.001"))


@dataclass(frozen=True)
class OriginBalance:
    """Liberado e já informado como origem, de um cooperado e um produto."""

    released: dict[str, Decimal]
    used: dict[str, Decimal]
    used_by_fixation: dict[str, Decimal]
    used_without_release: Decimal
    # (origem, liberação ou None, quantidade), na ordem de registro.
    claims: tuple[tuple[str, str | None, Decimal], ...] = ()

    def left_in_release(self, authorization_id: str) -> Decimal:
        """Fórmula: max(0, liberado - informado em vendas), só de liberação ativa."""
        return max(ZERO, self.released.get(authorization_id, ZERO) - self.used.get(authorization_id, ZERO))

    def left_without(self, authorization_id: str | None = None) -> Decimal:
        """Quanto sobra das liberações (menos a citada) depois das origens que não citam liberação.

        Fórmula: soma(sobra de cada liberação ativa) - informado sem liberação. Negativo indica falta.
        """
        spare = (self.left_in_release(key) for key in self.released if key != authorization_id)
        return sum(spare, ZERO) - self.used_without_release

    @property
    def free(self) -> Decimal:
        return max(ZERO, self.left_without())

    def covered(self, origin_id: str) -> Decimal:
        """Parte da origem que o produto liberado cobre; a registrada primeiro tem preferência.

        Só fica menor que a origem em base antiga, de quando dava para informar mais do que o liberado ou
        revogar a liberação usada. Fórmula: min(origem, liberado - origens anteriores da mesma liberação).
        """
        before: dict[str | None, Decimal] = defaultdict(lambda: ZERO)
        for key, release_id, quantity in self.claims:
            if key == origin_id:
                pool = (
                    self.released.get(release_id, ZERO)
                    if release_id
                    else sum((self.left_in_release(item) for item in self.released), ZERO)
                )
                return max(ZERO, min(quantity, pool - before[release_id]))
            before[release_id] += quantity
        return ZERO


def origin_balance(session: Session, member_id: str, product_id: str) -> OriginBalance:
    """Soma as liberações ativas e as origens das vendas que não foram canceladas."""
    released = {
        row.id: _q3(row.quantity)
        for row in session.execute(
            select(CustodyAuthorizationModel.id, CustodyAuthorizationModel.quantity).where(
                CustodyAuthorizationModel.member_id == member_id,
                CustodyAuthorizationModel.product_id == product_id,
                CustodyAuthorizationModel.status == CustodyAuthorizationStatus.ACTIVE.value,
                CustodyAuthorizationModel.deleted_at.is_(None),
            )
        )
    }
    used: dict[str, Decimal] = defaultdict(lambda: ZERO)
    by_fixation: dict[str, Decimal] = defaultdict(lambda: ZERO)
    loose = ZERO
    claims: list[tuple[str, str | None, Decimal]] = []
    origin = SaleItemMemberOriginModel
    for row in session.execute(
        select(
            origin.id,
            origin.quantity,
            origin.custody_authorization_id,
            origin.price_fixation_id,
            PriceFixationModel.custody_authorization_id.label("fixed_release_id"),
        )
        .join(SaleItemModel, SaleItemModel.id == origin.sale_item_id)
        .join(SaleModel, SaleModel.id == SaleItemModel.sale_id)
        .outerjoin(PriceFixationModel, PriceFixationModel.id == origin.price_fixation_id)
        .where(
            origin.member_id == member_id,
            origin.deleted_at.is_(None),
            SaleItemModel.product_id == product_id,
            SaleModel.status != SaleStatus.CANCELLED.value,
            SaleModel.deleted_at.is_(None),
        )
        .order_by(origin.created_at, origin.id)
    ):
        quantity = _q3(row.quantity)
        release_id = row.custody_authorization_id or row.fixed_release_id
        claims.append((row.id, release_id, quantity))
        if release_id:
            used[release_id] += quantity
        else:
            loose += quantity
        if row.price_fixation_id:
            by_fixation[row.price_fixation_id] += quantity
    return OriginBalance(released, dict(used), dict(by_fixation), loose, tuple(claims))


def sales_using_release(session: Session, authorization_id: str) -> list[tuple[date, str]]:
    """Data e comprador das vendas não canceladas que têm esta liberação como origem."""
    origin = SaleItemMemberOriginModel
    rows = session.execute(
        select(SaleModel.id, SaleModel.sale_date, BuyerModel.name)
        .join(SaleItemModel, SaleItemModel.sale_id == SaleModel.id)
        .join(origin, origin.sale_item_id == SaleItemModel.id)
        .outerjoin(PriceFixationModel, PriceFixationModel.id == origin.price_fixation_id)
        .outerjoin(BuyerModel, BuyerModel.id == SaleModel.buyer_id)
        .where(
            origin.deleted_at.is_(None),
            SaleModel.deleted_at.is_(None),
            SaleModel.status != SaleStatus.CANCELLED.value,
            (origin.custody_authorization_id == authorization_id)
            | (
                origin.custody_authorization_id.is_(None)
                & (PriceFixationModel.custody_authorization_id == authorization_id)
            ),
        )
        .order_by(SaleModel.sale_date, SaleModel.id)
        .distinct()
    )
    return [(row.sale_date, row.name or "comprador não encontrado") for row in rows]
