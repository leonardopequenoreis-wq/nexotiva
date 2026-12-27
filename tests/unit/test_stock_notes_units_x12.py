# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""X-12 (27/12/2026): a perda escrita na observação do estoque é lida em qualquer unidade do cadastro."""

from __future__ import annotations

from decimal import Decimal

import pytest

from coopera.domain.stock_notes import lost_in, lost_note

NOTE = "Entrega parcial da venda 1234abcd (NF 7)"


@pytest.mark.parametrize("unit", ["kg", "saca 50 kg", "cx 20 kg", "saca (60 kg)", "un.", "L+", ""])
@pytest.mark.parametrize(("here", "elsewhere"), [("2", "0"), ("0", "7.5"), ("1", "1234.5")])
def test_the_loss_is_read_back_in_any_unit(unit, here, elsewhere):
    here, elsewhere = Decimal(here), Decimal(elsewhere)
    note = NOTE + lost_note(here, elsewhere, unit)
    assert lost_in(note, unit) == (here, elsewhere)
    assert lost_in(note.strip(), f" {unit.upper()} ") == (here, elsewhere)


@pytest.mark.parametrize("typed", [
    "x) · perdido na venda até aqui: 9,000 saca 50 kg", "x) · perdido na venda até aqui: 9,000 saca 50 kg (",
    "x) · perdido na venda até aqui: 9,000 kg e mais",
])
def test_a_typed_document_never_counts_as_loss(typed):
    note = f"Entrega parcial da venda 1234abcd ({typed})"
    assert lost_in(note, "saca 50 kg") == (0, 0)
    assert lost_in(note + lost_note(Decimal(1), Decimal(0), "saca 50 kg"), "saca 50 kg") == (1, 0)


def test_the_loss_of_another_unit_is_not_mixed():
    assert lost_in(NOTE + lost_note(Decimal(2), Decimal(0), "saca 50 kg"), "kg") == (0, 0)
