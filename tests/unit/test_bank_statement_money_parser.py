# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A08 (Inc 120): valores de extrato bancário lidos sem erro de escala nem arredondamento escondido.

Antes: "1.500" num CSV virava R$ 1,50 (mil vezes menos) e "12,345" virava 12,34 em silêncio.
Regra pt-BR para CSV: ponto só como milhar quando agrupa de três em três; vírgula é decimal.
No OFX o ponto é o separador decimal do padrão. Mais de 2 casas que mudem o valor: recusa.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from coopera.application.bank_reconciliation_service import parse_csv_content, parse_ofx_content
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import BankEntryDirection


def _csv(value: str):
    rows = parse_csv_content(f"Data;Descrição;Valor\n08/12/2026;Lançamento;{value}\n")
    assert len(rows) == 1
    return rows[0]


def _ofx(value: str):
    rows = parse_ofx_content(
        f"<OFX><STMTTRN><TRNTYPE>OTHER<DTPOSTED>20261208<TRNAMT>{value}<FITID>A08<MEMO>X</STMTTRN></OFX>"
    )
    assert len(rows) == 1
    return rows[0]


@pytest.mark.parametrize(
    ("raw", "amount", "direction"),
    [
        ("1.500", "1500.00", BankEntryDirection.CREDIT),
        ("2.000", "2000.00", BankEntryDirection.CREDIT),
        ("-1.500", "1500.00", BankEntryDirection.DEBIT),
        ("1.234.567", "1234567.00", BankEntryDirection.CREDIT),
        ("1.234,56", "1234.56", BankEntryDirection.CREDIT),
        ("-1.234,56", "1234.56", BankEntryDirection.DEBIT),
        ("450,00", "450.00", BankEntryDirection.CREDIT),
        ("12,5", "12.50", BankEntryDirection.CREDIT),
        ("1234.56", "1234.56", BankEntryDirection.CREDIT),
        ("1,234.56", "1234.56", BankEntryDirection.CREDIT),
        ("R$ 10,00", "10.00", BankEntryDirection.CREDIT),
        ("1.5", "1.50", BankEntryDirection.CREDIT),
    ],
)
def test_csv_reads_brazilian_values_at_the_right_scale(raw, amount, direction):
    row = _csv(raw)
    assert row.amount == Decimal(amount)
    assert row.direction == direction


@pytest.mark.parametrize("raw", ["1,500", "12,345", "0,005", "1.234,567", "1,234.567", "-2,000"])
def test_csv_refuses_ambiguous_or_over_precise_values(raw):
    with pytest.raises(ValidationError) as exc:
        _csv(raw)
    message = str(exc.value)
    assert raw in message
    assert "linha 2" in message


@pytest.mark.parametrize(
    ("raw", "amount"),
    [("1250.50", "1250.50"), ("-300.00", "300.00"), ("1234.5600", "1234.56"), ("1.500", "1.50"), ("10,25", "10.25")],
)
def test_ofx_uses_the_decimal_point_of_the_standard(raw, amount):
    assert _ofx(raw).amount == Decimal(amount)


@pytest.mark.parametrize("raw", ["100.005", "-0.001", "1.234,567"])
def test_ofx_refuses_values_with_more_than_two_meaningful_decimals(raw):
    with pytest.raises(ValidationError) as exc:
        _ofx(raw)
    assert raw in str(exc.value)
