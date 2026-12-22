# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Medição e estados de uma entrega física recebida em custódia."""

from datetime import date
from decimal import Decimal
from enum import StrEnum

from coopera.domain.exceptions import ValidationError
from coopera.utils.validators import parse_quantity

# D-07, decisão do responsável pelo produto em 6/12/2026 ("Exigir observação"): entrega com data de
# mais de LATE_ENTRY_DAYS dias antes do lançamento só é aceita com o motivo do atraso na Observação.
# O prazo é ajustável aqui.
LATE_ENTRY_DAYS = 30


def requires_late_reason(occurred_on: date, today: date) -> bool:
    """Verdadeiro quando ``today - occurred_on`` passa de ``LATE_ENTRY_DAYS`` dias.

    O próprio limite (exatamente 30 dias antes) ainda não exige motivo; datas futuras nunca exigem.
    """
    return (today - occurred_on).days > LATE_ENTRY_DAYS


class ReceivingStatus(StrEnum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    PARTIALLY_ACCEPTED = "PARTIALLY_ACCEPTED"
    REJECTED = "REJECTED"
    REVERSED = "REVERSED"


def receiving_quantity(value: Decimal) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValidationError("Informe uma quantidade decimal válida.")
    quantity = parse_quantity(value)
    if quantity < 0 or quantity != value:
        raise ValidationError("Informe uma quantidade não negativa com até três casas decimais.")
    return quantity


def net_quantity(
    mode: str,
    gross: Decimal | None,
    tare: Decimal | None,
    measured: Decimal | None,
) -> Decimal:
    if mode == "WEIGHED" and gross is not None and tare is not None and measured is None:
        net = receiving_quantity(gross) - receiving_quantity(tare)
    elif mode == "DIRECT" and measured is not None and gross is None and tare is None:
        net = receiving_quantity(measured)
    else:
        raise ValidationError("Informe peso bruto e tara ou uma quantidade medida diretamente.")
    if net <= 0:
        raise ValidationError("A quantidade líquida deve ser maior que zero. Confira a tara.")
    return net


def decision_status(net: Decimal, accepted: Decimal, reason: str) -> ReceivingStatus:
    if receiving_quantity(accepted) > net:
        raise ValidationError("A quantidade aceita excede a quantidade líquida.")
    if accepted < net and not reason:
        raise ValidationError("Informe o motivo da recusa.")
    if not accepted:
        return ReceivingStatus.REJECTED
    return ReceivingStatus.ACCEPTED if accepted == net else ReceivingStatus.PARTIALLY_ACCEPTED
