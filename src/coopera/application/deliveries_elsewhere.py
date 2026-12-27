# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O que saiu numa venda por entregas de outras estações (S-01, 24/12/2026; perdas, 25/12/2026).

A entrega em partes não é sincronizada, mas a saída de estoque chega, com o início do código da venda na
observação. O que se perdeu numa recusa não gera movimento: vem escrito na observação do movimento seguinte.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.domain.stock_notes import DELIVERY_NOTE, REJECTION_NOTE, RETURN_NOTE, lost_in
from coopera.domain.value_objects import RejectionDestination
from coopera.infrastructure.database.models import (
    DeliveryRejectionDestinationModel,
    InventoryMovementModel,
    SaleDeliveryModel,
)

ZERO_QTY = Decimal("0.000")


@dataclass
class MovedElsewhere:
    """De uma venda e um produto, o que saiu por outras estações, até onde se sabe daqui.

    ``moved``: entregas - devoluções - recusas que voltaram ao estoque lá. ``lost_here``: perdido em recusas
    desta estação. ``stations``: o que cada uma escreveu ter perdido. ``informed``: o que um Gestor informou, em
    cada estação, como perdido nas outras; ``informed_here``, o que informou nesta.
    """

    moved: Decimal = ZERO_QTY
    lost_here: Decimal = ZERO_QTY
    stations: dict[str, Decimal] = field(default_factory=dict)
    informed: dict[str, Decimal] = field(default_factory=dict)
    informed_here: Decimal = ZERO_QTY

    @property
    def lost(self) -> Decimal:
        """Perdido em outras estações. As perdas só crescem, então vale a maior das contas que se conhece.

        O que uma estação informou das outras inclui a daqui; por isso ``lost_here`` sai dessa conta.
        """
        known = [self.stations[station] + quantity - self.lost_here for station, quantity in self.informed.items()]
        return max(sum(self.stations.values(), ZERO_QTY), self.informed_here, *known)

    @property
    def with_buyer(self) -> Decimal:
        """O que ficou com o comprador por outras estações. Negativo quando lá só houve devolução."""
        return self.moved - self.lost


def moved_elsewhere(session: Session) -> dict[tuple[str, str], MovedElsewhere]:
    """Por início do código da venda (8 letras) e produto; só do que passou por outra estação."""
    rows = session.execute(
        select(
            InventoryMovementModel.reference_type, InventoryMovementModel.reference_id,
            InventoryMovementModel.product_id, InventoryMovementModel.quantity, InventoryMovementModel.notes,
            InventoryMovementModel.device_id, InventoryMovementModel.unit,
        ).where(
            InventoryMovementModel.deleted_at.is_(None),
            InventoryMovementModel.reference_type.in_(("SALE_DELIVERY", "SALE_RETURN", "SALE_REJECTION")),
            InventoryMovementModel.reference_id.is_not(None),
            InventoryMovementModel.reference_id.not_in(select(SaleDeliveryModel.id)),
            InventoryMovementModel.reference_id.not_in(select(DeliveryRejectionDestinationModel.id)),
        )
    ).all()
    out: dict[tuple[str, str], MovedElsewhere] = {}
    deliveries: dict[tuple[str, str], MovedElsewhere] = {}  # início do código da entrega e produto

    def add(found: MovedElsewhere, row, quantity: Decimal) -> None:
        found.moved += quantity
        lost, informed = lost_in(row.notes or "", row.unit)
        found.stations[row.device_id] = max(found.stations.get(row.device_id, ZERO_QTY), lost)
        if informed:
            found.informed[row.device_id] = max(found.informed.get(row.device_id, ZERO_QTY), informed)

    for row in rows:
        note = {"SALE_DELIVERY": DELIVERY_NOTE, "SALE_RETURN": RETURN_NOTE}.get(row.reference_type)
        if note is None or not (row.notes or "").startswith(f"{note} "):
            continue
        sale = row.notes.removeprefix(f"{note} ").split(" ", 1)[0]
        found = out.setdefault((sale, row.product_id), MovedElsewhere())
        add(found, row, row.quantity if row.reference_type == "SALE_DELIVERY" else -row.quantity)
        if row.reference_type == "SALE_DELIVERY":
            deliveries[row.reference_id[:8], row.product_id] = found
    for row in rows:
        if row.reference_type == "SALE_REJECTION":
            found = deliveries.get(((row.notes or "").removeprefix(f"{REJECTION_NOTE} ")[:8], row.product_id))
            if found is not None:
                add(found, row, -row.quantity)
    if out:
        _add_what_was_written_here(session, out)
    return out


def _add_what_was_written_here(session: Session, out: dict[tuple[str, str], MovedElsewhere]) -> None:
    """A perda daqui e o que um Gestor já informou aqui sobre as outras estações."""
    lost: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO_QTY)
    for sale, product, quantity in session.execute(
        select(SaleDeliveryModel.sale_id, SaleDeliveryModel.product_id, DeliveryRejectionDestinationModel.quantity)
        .join(SaleDeliveryModel, SaleDeliveryModel.id == DeliveryRejectionDestinationModel.source_id)
        .where(
            DeliveryRejectionDestinationModel.destination == RejectionDestination.LOSS_OR_DISCARD.value,
            DeliveryRejectionDestinationModel.deleted_at.is_(None), SaleDeliveryModel.deleted_at.is_(None),
        )
    ):
        lost[sale[:8], product] += quantity
    for key, found in out.items():
        found.lost_here = lost[key]
    for sale, product, notes, unit in session.execute(
        select(
            SaleDeliveryModel.sale_id, SaleDeliveryModel.product_id, InventoryMovementModel.notes,
            InventoryMovementModel.unit,
        )
        .join(SaleDeliveryModel, SaleDeliveryModel.id == InventoryMovementModel.reference_id)
        .where(
            InventoryMovementModel.reference_type == "SALE_DELIVERY", InventoryMovementModel.deleted_at.is_(None),
            InventoryMovementModel.notes.contains("em outra estação"),
        )
    ):
        found = out.get((sale[:8], product))
        if found is not None:
            found.informed_here = max(found.informed_here, lost_in(notes, unit)[1])


def moved_by_other_stations(session: Session, sale_id: str) -> dict[str, MovedElsewhere]:
    """O mesmo, de uma venda só, por produto."""
    return {product: found for (sale, product), found in moved_elsewhere(session).items() if sale == sale_id[:8]}
