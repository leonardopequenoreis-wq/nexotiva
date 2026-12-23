# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório de persistência para títulos financeiros e suas baixas/estornos (I2.1)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from coopera.domain.value_objects import TitleOriginType, TitleStatus, TitleType
from coopera.infrastructure.database.models import (
    FinancialTitleModel,
    FinancialTitleSettlementModel,
)
from coopera.infrastructure.repositories.base_repo import BaseRepository


class TitleRepository(BaseRepository):
    """Acesso transacional aos registros de títulos financeiros e liquidações."""

    def add_title(
        self,
        model: FinancialTitleModel,
        *,
        commit: bool = False,
        session: Session | None = None,
    ) -> FinancialTitleModel:
        sess = self._get_session(session)
        sess.add(model)
        if commit and session is None:
            sess.commit()
            sess.refresh(model)
        else:
            sess.flush()
        return model

    def get_title_by_id(
        self,
        title_id: str,
        *,
        session: Session | None = None,
    ) -> FinancialTitleModel | None:
        sess = self._get_session(session)
        stmt = select(FinancialTitleModel).where(
            FinancialTitleModel.id == title_id,
            FinancialTitleModel.deleted_at.is_(None),
        )
        return sess.execute(stmt).scalar_one_or_none()

    def list_titles(
        self,
        *,
        title_type: TitleType | None = None,
        status: TitleStatus | None = None,
        member_id: str | None = None,
        buyer_id: str | None = None,
        origin_type: TitleOriginType | None = None,
        origin_id: str | None = None,
        overdue_as_of: date | None = None,
        closed_since: date | None = None,
        session: Session | None = None,
    ) -> list[FinancialTitleModel]:
        """``closed_since`` deixa de fora só o que já está encerrado e parado desde antes desse dia."""
        sess = self._get_session(session)
        stmt = select(FinancialTitleModel).where(FinancialTitleModel.deleted_at.is_(None))
        if title_type is not None:
            stmt = stmt.where(FinancialTitleModel.title_type == title_type.value)
        if status is not None:
            stmt = stmt.where(FinancialTitleModel.status == status.value)
        if member_id is not None:
            stmt = stmt.where(FinancialTitleModel.member_id == member_id)
        if buyer_id is not None:
            stmt = stmt.where(FinancialTitleModel.buyer_id == buyer_id)
        if origin_type is not None:
            stmt = stmt.where(FinancialTitleModel.origin_type == origin_type.value)
        if origin_id is not None:
            stmt = stmt.where(FinancialTitleModel.origin_id == origin_id)
        if overdue_as_of is not None:
            stmt = stmt.where(
                FinancialTitleModel.due_date < overdue_as_of,
                FinancialTitleModel.status.in_(
                    [TitleStatus.OPEN.value, TitleStatus.PARTIALLY_SETTLED.value]
                ),
            )
        if closed_since is not None:
            start = datetime.combine(closed_since, time.min).astimezone(UTC)
            stmt = stmt.where(
                or_(
                    FinancialTitleModel.status.not_in([TitleStatus.SETTLED.value, TitleStatus.CANCELLED.value]),
                    FinancialTitleModel.due_date >= closed_since,
                    FinancialTitleModel.updated_at >= start,
                )
            )
        stmt = stmt.order_by(FinancialTitleModel.due_date.asc(), FinancialTitleModel.installment_number.asc())
        return list(sess.execute(stmt).scalars().all())

    def add_settlement(
        self,
        model: FinancialTitleSettlementModel,
        *,
        commit: bool = False,
        session: Session | None = None,
    ) -> FinancialTitleSettlementModel:
        sess = self._get_session(session)
        sess.add(model)
        if commit and session is None:
            sess.commit()
            sess.refresh(model)
        else:
            sess.flush()
        return model

    def get_settlement_by_id(
        self,
        settlement_id: str,
        *,
        session: Session | None = None,
    ) -> FinancialTitleSettlementModel | None:
        sess = self._get_session(session)
        stmt = select(FinancialTitleSettlementModel).where(
            FinancialTitleSettlementModel.id == settlement_id,
            FinancialTitleSettlementModel.deleted_at.is_(None),
        )
        return sess.execute(stmt).scalar_one_or_none()

    def get_settlement_by_command_id(
        self,
        command_id: str,
        *,
        session: Session | None = None,
    ) -> FinancialTitleSettlementModel | None:
        sess = self._get_session(session)
        stmt = select(FinancialTitleSettlementModel).where(
            FinancialTitleSettlementModel.command_id == command_id,
            FinancialTitleSettlementModel.deleted_at.is_(None),
        )
        return sess.execute(stmt).scalar_one_or_none()

    def has_reversal_for(
        self,
        settlement_id: str,
        *,
        session: Session | None = None,
    ) -> bool:
        sess = self._get_session(session)
        stmt = (
            select(FinancialTitleSettlementModel.id)
            .where(
                FinancialTitleSettlementModel.reversed_settlement_id == settlement_id,
                FinancialTitleSettlementModel.deleted_at.is_(None),
            )
            .limit(1)
        )
        return sess.execute(stmt).scalar_one_or_none() is not None

    def list_settlements(
        self,
        title_id: str,
        *,
        session: Session | None = None,
    ) -> list[FinancialTitleSettlementModel]:
        sess = self._get_session(session)
        stmt = (
            select(FinancialTitleSettlementModel)
            .where(
                FinancialTitleSettlementModel.title_id == title_id,
                FinancialTitleSettlementModel.deleted_at.is_(None),
            )
            .order_by(
                FinancialTitleSettlementModel.settlement_date.asc(),
                FinancialTitleSettlementModel.created_at.asc(),
            )
        )
        return list(sess.execute(stmt).scalars().all())

    def list_open_titles(
        self,
        *,
        session: Session | None = None,
    ) -> list[FinancialTitleModel]:
        sess = self._get_session(session)
        stmt = select(FinancialTitleModel).where(
            FinancialTitleModel.deleted_at.is_(None),
            FinancialTitleModel.status.in_(
                [TitleStatus.OPEN.value, TitleStatus.PARTIALLY_SETTLED.value]
            ),
        )
        return list(sess.execute(stmt).scalars().all())

    @staticmethod
    def quantize_money(value: Decimal) -> Decimal:
        return value.quantize(Decimal("0.01"))
