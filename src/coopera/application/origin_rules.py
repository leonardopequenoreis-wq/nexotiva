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
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coopera.application.contract_fulfillment_service import left_with_buyer
from coopera.domain.entities import sale_calendar_date
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    CustodyAuthorizationStatus,
    MovementType,
    SaleDeliveryType,
    SaleStatus,
)
from coopera.infrastructure.database.models import (
    AuditLogModel,
    BuyerModel,
    CustodyAuthorizationModel,
    InventoryMovementModel,
    PriceFixationModel,
    SaleDeliveryModel,
    SaleItemMemberOriginModel,
    SaleItemModel,
    SaleModel,
)
from coopera.utils.formatting import format_count, plural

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


def refuse_if_price_was_sold(session: Session, fixations: Iterable[PriceFixationModel], *, subject: str) -> None:
    """S-11 (24/12/2026): cancelar o preço deixava a venda apoiada num preço que não vale mais."""
    ids = [fixation.id for fixation in fixations]
    if not ids:
        return
    origin = SaleItemMemberOriginModel
    delivered = (
        select(SaleDeliveryModel.id)
        .where(SaleDeliveryModel.sale_item_id == SaleItemModel.id, SaleDeliveryModel.deleted_at.is_(None))
        .exists()
    )
    sales = session.execute(
        select(SaleModel.id, SaleModel.sale_date, BuyerModel.name, func.max(delivered).label("delivered"))
        .join(SaleItemModel, SaleItemModel.sale_id == SaleModel.id)
        .join(origin, origin.sale_item_id == SaleItemModel.id)
        .outerjoin(BuyerModel, BuyerModel.id == SaleModel.buyer_id)
        .where(
            origin.price_fixation_id.in_(ids),
            origin.deleted_at.is_(None),
            SaleModel.deleted_at.is_(None),
            SaleModel.status != SaleStatus.CANCELLED.value,
        )
        .group_by(SaleModel.id, SaleModel.sale_date, BuyerModel.name)
        .order_by(SaleModel.sale_date, SaleModel.id)
    ).all()
    if not sales:
        return
    shown = "; ".join(f"{sale_calendar_date(row.sale_date):%d/%m/%Y}, {row.name}" for row in sales[:3])
    more = f" e mais {format_count(len(sales) - 3)}" if len(sales) > 3 else ""
    # Depois da primeira entrega a origem não pode ser informada de novo: retirá-la perderia a contribuição.
    way_out = (
        "Como já houve entrega, cancele a venda em Vendas, corrija o preço e registre a venda de novo, com as mesmas "
        "datas."
        if any(row.delivered for row in sales)
        else "Abra a venda em Vendas → Entregas → Origem do Produto, use \"Retirar Origem\", corrija o preço e informe "
        "a origem de novo."
    )
    raise ValidationError(
        f"{subject}: o preço fixado já foi usado como origem em {format_count(len(sales))} "
        f"{plural(len(sales), 'venda', 'vendas')} ({shown}{more}). {way_out}"
    )


def left_at_once(session: Session, sale_id: str, product_id: str) -> bool:
    """A venda saiu inteira do estoque ao ser gravada, sem entrega nem aceite registrados."""
    move = InventoryMovementModel
    return session.scalar(
        select(move.id).where(
            move.reference_type == "SALE", move.reference_id == sale_id, move.product_id == product_id,
            move.movement_type == MovementType.EXIT_SALE.value, move.deleted_at.is_(None),
        ).limit(1)
    ) is not None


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


@dataclass(frozen=True)
class AcceptedShares:
    """O que o comprador aceitou e não devolveu num item de venda, repartido pelas origens.

    Frações exatas: devoluções seguidas não acumulam arredondamento. Só o valor final é arredondado.
    """

    left: dict[str, Fraction]  # por entrega com aceite
    charged: dict[tuple[str, str], Fraction]  # por (entrega com aceite, origem)
    peak: dict[str, Fraction]  # por origem, o máximo que ela já ocupou


def last_logged_at(session: Session, delivery: SaleDeliveryModel) -> datetime:
    """Momento do aceite que vale: o último registro da entrega na trilha.

    ``updated_at`` não serve: o destino da recusa também o muda.
    """
    logged = session.execute(
        select(func.max(AuditLogModel.timestamp)).where(
            AuditLogModel.entity_name == "SaleDelivery", AuditLogModel.entity_id == delivery.id
        )
    ).scalar_one_or_none()
    return logged or delivery.updated_at


def accepted_shares(
    session: Session, item: SaleItemModel, origins: list[SaleItemMemberOriginModel], *, accepting: str | None = None
) -> AcceptedShares:
    """Refaz a história do item, evento por evento, na ordem dos aceites.

    - Aceite: completa as origens na ordem de registro; o que passar delas fica sem origem.
    - Devolução (D1, 23/12/2026): reduz tudo na mesma proporção. Fator = (com o comprador - devolvido) /
      com o comprador. O próximo aceite repõe primeiro o que a devolução tirou.

    ``accepting``: entrega cujo aceite está sendo gravado agora, ainda sem registro na trilha.
    """
    lanes = []  # a parte da origem sem produto liberado ocupa o lugar dela, mas não gera contribuição
    for origin in origins:
        covered = origin_balance(session, origin.member_id, item.product_id).covered(origin.id)
        lanes += [(origin.id, True, Fraction(covered)), (origin.id, False, Fraction(_q3(origin.quantity) - covered))]
    rows = list(
        session.execute(
            select(SaleDeliveryModel).where(
                SaleDeliveryModel.sale_item_id == item.id, SaleDeliveryModel.deleted_at.is_(None)
            )
        ).scalars()
    )
    returns = sorted(
        (row for row in rows if row.delivery_type == SaleDeliveryType.RETURN.value), key=lambda r: (r.created_at, r.id)
    )
    deliveries = [row for row in rows if row.delivery_type == SaleDeliveryType.DELIVERY.value]
    stage = {row.id: sum(1 for back in returns if back.created_at < row.created_at) for row in deliveries}
    when = {row.id: (row.id == accepting, last_logged_at(session, row)) for row in deliveries}
    # Só se devolve o que já foi aceito. Por isso, a entrega anterior a uma devolução conta mesmo quando o
    # aceite dela está desfeito: ele só pode ser refeito com a mesma quantidade.
    counted = [row for row in deliveries if row.accepted_quantity is not None or stage[row.id] < len(returns)]
    counted.sort(key=lambda row: (stage[row.id], row.accepted_quantity is None, when[row.id], row.id))

    left: dict[str, Fraction] = {}
    parts: dict[tuple[str, int], Fraction] = {}
    peak: dict[str, Fraction] = defaultdict(Fraction)
    for number in range(len(returns) + 1):
        for row in (row for row in counted if stage[row.id] == number):
            remaining = left[row.id] = Fraction(left_with_buyer(session, row))
            for index, (_, _, size) in enumerate(lanes):
                held = sum((share for (_, lane), share in parts.items() if lane == index), Fraction(0))
                taken = min(remaining, size - held)
                if taken > 0:
                    parts[row.id, index] = taken
                    remaining -= taken
            for origin in origins:
                held = sum((share for (_, lane), share in parts.items() if lanes[lane][0] == origin.id), Fraction(0))
                peak[origin.id] = max(peak[origin.id], held)
        with_buyer = sum(left.values(), Fraction(0))
        if number < len(returns) and with_buyer > 0:
            factor = max(Fraction(0), 1 - Fraction(_q3(returns[number].quantity)) / with_buyer)
            left = {key: value * factor for key, value in left.items()}
            parts = {key: value * factor for key, value in parts.items()}
    accepted = {row.id for row in deliveries if row.accepted_quantity is not None}
    return AcceptedShares(
        left={key: value for key, value in left.items() if key in accepted},
        charged={
            (delivery_id, lanes[lane][0]): share
            for (delivery_id, lane), share in parts.items()
            if delivery_id in accepted and lanes[lane][1]
        },
        peak=dict(peak),
    )
