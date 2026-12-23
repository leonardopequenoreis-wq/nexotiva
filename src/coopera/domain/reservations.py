# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Prazo da reserva de estoque."""

from __future__ import annotations

from datetime import date

from coopera.domain.value_objects import StockReservationStatus


def current_status(status: str, expires_on: date | None, today: date) -> StockReservationStatus:
    """Situação da reserva em ``today``.

    DECISÃO D2 (23/12/2026): a reserva vale até o fim do dia do prazo. Depois ela aparece como
    "Expirada" e libera o estoque sozinha, sem depender de alguém abrir o programa naquele dia.
    """
    if status == StockReservationStatus.ACTIVE.value and expires_on is not None and expires_on < today:
        return StockReservationStatus.EXPIRED
    return StockReservationStatus(status)
