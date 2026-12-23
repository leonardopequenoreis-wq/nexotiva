# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Consultas em lote para análise financeira e comercial somente leitura."""

from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select

from coopera.application.management_types import LedgerRow
from coopera.infrastructure.database.models import (
    FinancialCategoryModel,
    FinancialTransactionModel,
    ProductModel,
    SaleItemModel,
    SaleModel,
)
from coopera.infrastructure.repositories.base_repo import BaseRepository
from coopera.utils.formatting import NO_CATEGORY_LABEL


class ManagementRepository(BaseRepository):
    def begin_snapshot(self) -> None:
        """Abre fotografia real de leitura também no modo legado do sqlite3."""
        self.session.connection().exec_driver_sql("BEGIN")

    def ledger(self, start: date, end: date) -> list[LedgerRow]:
        tx = FinancialTransactionModel
        category = FinancialCategoryModel
        stmt = (
            select(
                tx.id,
                tx.transaction_date,
                tx.description,
                category.name,
                tx.transaction_type,
                tx.amount,
            )
            .outerjoin(category, tx.category_id == category.id)
            .where(
                tx.deleted_at.is_(None), tx.transaction_date >= start, tx.transaction_date <= end
            )
            .order_by(tx.transaction_date, tx.id)
        )
        return [
            LedgerRow(row[0], row[1], row[2], row[3] or NO_CATEGORY_LABEL, row[4], row[5])
            for row in self.session.execute(stmt)
        ]

    def sales(self, start: date, end: date):
        begin = datetime.combine(start, time.min, tzinfo=UTC)
        finish = datetime.combine(end + timedelta(days=1), time.min, tzinfo=UTC)
        predicates = (
            SaleModel.deleted_at.is_(None),
            SaleModel.status == "CONFIRMED",
            SaleModel.sale_date >= begin,
            SaleModel.sale_date < finish,
        )
        totals = list(self.session.scalars(select(SaleModel.total_amount).where(*predicates)))
        items = self.session.execute(
            select(ProductModel.name, SaleItemModel.product_id, SaleItemModel.subtotal)
            .select_from(SaleItemModel)
            .join(SaleModel, SaleItemModel.sale_id == SaleModel.id)
            .outerjoin(ProductModel, SaleItemModel.product_id == ProductModel.id)
            .where(*predicates, SaleItemModel.deleted_at.is_(None))
        ).all()
        return totals, items
