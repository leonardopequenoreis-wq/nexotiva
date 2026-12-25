# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Aviso de caixa negativo antes de uma saída (achado 18, decidido em 25/12/2026: avisar e deixar seguir)."""

from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from coopera.application.dtos import NegativeCashDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import Permission, TransactionType
from coopera.infrastructure.repositories.finance_repo import FinanceRepository

ZERO = Decimal("0.00")


def negative_cash_after(
    session: Session, amount: Decimal, paid_on: date, *, today: date | None = None
) -> NegativeCashDTO | None:
    """Primeiro dia em que esta saída deixa o caixa negativo, da data dela até hoje; ``None`` se não deixa.

    Caixa do dia = entradas − saídas lançadas até o fim do dia. Depois da saída = caixa do dia − valor.
    A data do pagamento vem primeiro. Os dias seguintes contam porque uma saída com data passada pode caber
    naquele dia e faltar depois. Só avisa: o saldo inicial ou uma entrada podem ainda não ter sido lançados.
    """
    SessionContext.require_permission(Permission.FINANCE_READ)
    nets: dict[date, Decimal] = {}
    for day, kind, value in FinanceRepository(session=session).cash_moves_until(max(paid_on, today or date.today())):
        nets[day] = nets.get(day, ZERO) + (value if kind == TransactionType.ENTRADA.value else -value)
    balance = sum((net for day, net in nets.items() if day <= paid_on), ZERO)
    for day in (paid_on, *sorted(day for day in nets if day > paid_on)):
        if day > paid_on:
            balance += nets[day]
        if balance - amount < ZERO:
            return NegativeCashDTO(paid_on=paid_on, day=day, before=balance, amount=amount)
    return None
