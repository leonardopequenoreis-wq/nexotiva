# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Contratos de leitura do espaço de análise gerencial."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class LedgerRow:
    id: str
    day: date
    description: str
    category: str
    kind: str
    amount: Decimal
    is_refund: bool = False


@dataclass(frozen=True)
class MonthPoint:
    month: str
    income: Decimal
    expenses: Decimal
    refunds: Decimal = Decimal("0.00")  # estornos que entraram menos os que saíram

    @property
    def net(self) -> Decimal:
        return self.income - self.expenses + self.refunds


@dataclass(frozen=True)
class RankedValue:
    name: str
    amount: Decimal


@dataclass(frozen=True)
class ManagementReport:
    start: date
    end: date
    previous_start: date
    previous_end: date
    income: Decimal
    expenses: Decimal
    previous_income: Decimal
    previous_expenses: Decimal
    sales: Decimal | None
    months: tuple[MonthPoint, ...]
    expense_categories: tuple[RankedValue, ...]
    sold_products: tuple[RankedValue, ...]
    entries: tuple[LedgerRow, ...]
    refunds: Decimal = Decimal("0.00")
    previous_refunds: Decimal = Decimal("0.00")

    @property
    def net_cash(self) -> Decimal:
        return self.income - self.expenses + self.refunds

    @property
    def previous_net_cash(self) -> Decimal:
        return self.previous_income - self.previous_expenses + self.previous_refunds

    @property
    def sales_reconciliation_gap(self) -> Decimal | None:
        if self.sales is None:
            return None
        return self.sales - sum((row.amount for row in self.sold_products), Decimal("0.00"))
