# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Data da venda na planilha de relançamento igual à da tela (incremento 53, 5/12/2026).

A conferência no executável (exe9) mostrou "Data da venda: 04/12/2026 21:00" para uma venda
lançada em 05/12/2026. A data da venda é a única data de calendário gravada como data e hora
(meia-noite, sem fuso); o lançamento sincronizado a leva marcada como UTC, e a planilha a
convertia para a hora local, voltando um dia e inventando um horário. A tela mostra só a data
gravada (``format_date``); a planilha passa a mostrar o mesmo.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from coopera.application.sync.contracts import normalize_canonical_v1
from coopera.application.sync.readable_report import describe_payload, local_datetime_text
from coopera.utils import formatting

BELEM = timezone(timedelta(hours=-3))
TOQUIO = timezone(timedelta(hours=9))
# Como a venda de 05/12/2026 viaja no lançamento sincronizado (meia-noite marcada como UTC).
WIRE_SALE_DATE = normalize_canonical_v1(datetime(2026, 12, 5, tzinfo=UTC))


def _details(payload, entity_type="Sale"):
    return describe_payload(payload, entity_type=entity_type)[1]


def test_wire_format_is_midnight_utc():
    assert WIRE_SALE_DATE == "2026-12-05T00:00:00.000000Z"


@pytest.mark.parametrize("zone", [BELEM, TOQUIO, UTC], ids=["belem", "toquio", "utc"])
# "…T00:00:00Z" é o valor lido no lançamento da venda na base sintética do Barracão (exe9).
@pytest.mark.parametrize("value", [WIRE_SALE_DATE, "2026-12-05T00:00:00Z", "2026-12-05T00:00:00",
                                   "2026-12-05T00:00:00+00:00"])
def test_sale_date_is_the_screen_date_in_any_zone(monkeypatch, zone, value):
    monkeypatch.setattr(formatting, "local_timezone", lambda: zone)
    details = _details({"sale_date": value, "total_amount": "90.00"})
    assert "Data da venda: 05/12/2026" in details, details
    assert "21:00" not in details and "04/12/2026" not in details and "09:00" not in details
    assert formatting.format_date(datetime(2026, 12, 5)) == "05/12/2026"  # o que a tela de vendas mostra


def test_moments_still_use_local_time(monkeypatch):
    monkeypatch.setattr(formatting, "local_timezone", lambda: BELEM)
    details = _details({"decision_at": "2026-12-05T13:30:00.000000Z"}, entity_type="Receiving")
    assert local_datetime_text("2026-12-05T13:30:00.000000Z") == "05/12/2026 10:30"
    assert "05/12/2026 10:30" in details


def test_unreadable_sale_date_is_shown_as_it_is():
    assert "Data da venda: ontem" in _details({"sale_date": "ontem"})
