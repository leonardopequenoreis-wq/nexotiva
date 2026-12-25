# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Qual laudo vale para cada entrega de um cooperado (A06, Inc 122; 25/12/2026).

A liberação da custódia, o preço e os avisos da tela perguntam a mesma coisa. A resposta fica num lugar só.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from coopera.domain.receiving import ReceivingStatus
from coopera.domain.value_objects import QualityVerdict
from coopera.infrastructure.database.models import QualityInspectionModel, ReceivingModel

ENDED_DELIVERY = (ReceivingStatus.REJECTED.value, ReceivingStatus.REVERSED.value)


@dataclass(frozen=True)
class LotReports:
    """``current``: laudo que vale por entrega. ``None`` é o laudo do cooperado, sem entrega."""

    deliveries: dict[str, Any]
    lot_of: dict[str, str]
    current: dict[str | None, QualityInspectionModel]

    def of(self, receiving_id: str | None) -> QualityInspectionModel | None:
        """O laudo que vale para a entrega, ou para a que a corrigiu."""
        return self.current.get(self.lot_of.get(receiving_id or ""))

    def rejected(self, receiving_id: str | None = None) -> list[str | None]:
        """Lotes reprovados. Sem entrega informada, só contam os que já estão em custódia."""
        lots = [lot for lot, report in self.current.items() if report.verdict == QualityVerdict.REJECTED.value]
        if receiving_id is not None:
            return [lot for lot in lots if lot == receiving_id]
        return [
            lot for lot in lots
            if lot is None or self.deliveries[lot].status != ReceivingStatus.PENDING.value
        ]


def reports_by_lot(session: Session, member_id: str, product_id: str) -> LotReports:
    """Vale o laudo mais novo de cada entrega: data da inspeção e, no empate, o registro mais novo.

    A entrega recusada ou estornada não conta, porque o produto não está mais aqui. Se ela foi corrigida, o laudo
    dela vale para a que ficou no lugar, mesmo que a correção tenha trocado o produto: a mercadoria é a mesma.
    """
    deliveries = {
        row.id: row for row in session.execute(
            select(
                ReceivingModel.id, ReceivingModel.product_id, ReceivingModel.status, ReceivingModel.previous_receipt_id,
                ReceivingModel.occurred_on, ReceivingModel.net_quantity, ReceivingModel.accepted_quantity,
                ReceivingModel.unit,
            ).where(ReceivingModel.member_id == member_id, ReceivingModel.deleted_at.is_(None))
        )
    }
    lot_of = {
        row.id: row.id for row in deliveries.values()
        if row.product_id == product_id and row.status not in ENDED_DELIVERY
    }
    for lot in list(lot_of):
        before = deliveries[lot].previous_receipt_id
        while before in deliveries and before not in lot_of:
            lot_of[before] = lot
            before = deliveries[before].previous_receipt_id
    report = QualityInspectionModel
    current: dict[str | None, QualityInspectionModel] = {}
    for row in session.scalars(
        select(report).where(
            report.deleted_at.is_(None),
            or_(
                report.receiving_id.in_(select(ReceivingModel.id).where(ReceivingModel.member_id == member_id)),
                report.receiving_id.is_(None) & (report.member_id == member_id) & (report.product_id == product_id),
            ),
        )
    ):
        if row.receiving_id is not None and row.receiving_id not in lot_of:
            continue
        lot = lot_of.get(row.receiving_id)
        best = current.get(lot)
        if best is None or (row.inspection_date, row.created_at) > (best.inspection_date, best.created_at):
            current[lot] = row
    return LotReports(deliveries, lot_of, current)
