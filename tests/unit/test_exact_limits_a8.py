# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A8 (26/12/2026): casos que a auditoria mostrou sem teste.

Erros postos de propósito nestes pontos passavam despercebidos. As contas estavam certas; faltava quem reclamasse
se alguém as mudasse.
"""

from __future__ import annotations

import itertools
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from coopera.domain.bank_statement import parse_csv_content
from coopera.domain.calculations import MonthlyCostFlow, charge_cost_of_sold
from coopera.domain.exceptions import ValidationError
from coopera.domain.planning import PlanningInput, _minimum_price, simulate
from coopera.domain.value_objects import BankEntryDirection
from coopera.utils import formatting
from coopera.utils.validators import (
    extract_cpf_query_digits,
    normalize_cpf_digits,
    parse_decimal,
    validate_cnpj,
)

D = Decimal


# --- Custo do vendido -----------------------------------------------------------------------------


def test_reshipment_above_the_return_leaves_before_sharing_the_cost():
    """Mês 2: sobraram 5 kg (R$ 50,00), colheu 5 kg (R$ 60,00) e 2 kg já tinham dono. 110 × 4 / 8 = 55."""
    months = [
        MonthlyCostFlow(cost=D(100), available=D(10), sold=D(5)),
        MonthlyCostFlow(cost=D(60), available=D(5), returned=D(-2), sold=D(4)),
    ]
    assert charge_cost_of_sold(months) == (D("55.00"), D(4))
    assert [month.charged for month in months] == [D("50.00"), D("55.00")]


# --- Planejamento ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("quantity", "cost", "fee", "margin", "price"),
    [
        ("1", "80.00", "0", "20", "100.00"),  # 100 - 80 = 20, exatamente 20%
        ("10", "300.00", "5", "35", "50.00"),  # 500 - 300 - 25 = 175, exatamente 35%
    ],
)
def test_minimum_price_accepts_the_exact_margin(quantity, cost, fee, margin, price):
    assert _minimum_price(D(quantity), D(cost), D(fee), D(margin)) == D(price)


def _plan(**changes) -> PlanningInput:
    values = {
        "quantity": D("10.000"), "unit_price": D("5.00"), "variable_unit_cost": D("2.00"), "fixed_cost": D("1.00"),
        "selling_percent": D("0"), "target_margin_percent": D("10"), "initial_cash": D("0"),
        "receipt_delay_days": 0, "payment_delay_days": 0,
    }
    return PlanningInput(**{**values, **changes})


@pytest.mark.parametrize("days", [0, 3650])
def test_planning_accepts_the_first_and_the_last_delay(days):
    simulate(_plan(receipt_delay_days=days, payment_delay_days=days))


@pytest.mark.parametrize("days", [-1, 3651, True, 1.0])
def test_planning_refuses_other_delays(days):
    with pytest.raises(ValidationError, match="prazos inteiros"):
        simulate(_plan(receipt_delay_days=days))


def test_planning_accepts_the_highest_quantity():
    simulate(_plan(quantity=D("999999999.999")))


@pytest.mark.parametrize(
    "change",
    [{"quantity": D("1000000000.000")}, {"quantity": D("1.0001")}, {"unit_price": D("1.001")}, {"fixed_cost": D("1000000000.00")}],
)
def test_planning_refuses_above_the_limit_or_with_extra_places(change):
    with pytest.raises(ValidationError, match="limite e a precisão"):
        simulate(_plan(**change))


# --- CPF, CNPJ e mensagens ------------------------------------------------------------------------


@pytest.mark.parametrize("text", [None, "", "   "])
def test_empty_cpf_is_not_a_cpf(text):
    assert normalize_cpf_digits(text) is None
    assert extract_cpf_query_digits(text) == ""


def test_eleven_digits_mixed_with_letters_are_not_a_cpf():
    assert normalize_cpf_digits("529a982.247-25") is None


@pytest.mark.parametrize(
    "cnpj",
    [  # sintéticos, um para cada resto 0, 1 e 2 dos dois dígitos verificadores: a regra muda entre 1 e 2
        "00000007000103", "00000009000100", "00000018000193",
        "00000002000180", "00000004000170", "00000006000169",
    ],
)
def test_cnpj_digits_around_the_rule_change(cnpj):
    assert validate_cnpj(cnpj)
    for position in (12, 13):
        wrong = str((int(cnpj[position]) + 1) % 10)
        assert not validate_cnpj(cnpj[:position] + wrong + cnpj[position + 1:])


def test_long_text_is_shortened_only_after_thirty_letters():
    with pytest.raises(ValueError, match="“" + "x" * 30 + "”"):
        parse_decimal("x" * 30)
    with pytest.raises(ValueError, match="“" + "x" * 30 + "…”"):
        parse_decimal("x" * 31)


# --- Textos de tela -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "text"), [("-5", "R$ -5,00"), ("-0.001", "R$ 0,00"), ("0", "R$ 0,00"), ("5", "R$ 5,00")]
)
def test_currency_keeps_the_sign_and_has_no_negative_zero(value, text):
    assert formatting.format_currency(D(value)) == text


@pytest.mark.parametrize(
    ("raw", "text"),
    [("52998224725", "529.982.247-25"), ("11222333000181", "11.222.333/0001-81"), ("123", "123"), ("", "")],
)
def test_document_chooses_cpf_or_cnpj_by_size(raw, text):
    assert formatting.format_document(raw) == text


def test_cpf_mark_needs_four_digits():
    assert formatting._cpf_mark("1234") == " [CPF •••1234]"
    assert formatting._cpf_mark("123") == ""


def test_time_without_zone_is_utc_and_with_zone_is_kept(monkeypatch):
    local = timezone(timedelta(hours=-5))  # Acre: diferente do fuso dos computadores que rodam os testes
    monkeypatch.setattr(formatting, "local_timezone", lambda: local)
    assert formatting.format_local_datetime(datetime(2026, 12, 4, 15, 0)) == "04/12/2026 10:00:00"  # noqa: DTZ001
    assert formatting.format_local_datetime(datetime(2026, 12, 4, 15, 0, tzinfo=local)) == "04/12/2026 15:00:00"
    first, last = formatting.local_day_bounds_utc(date(2026, 12, 4))
    assert first == datetime(2026, 12, 4, 5, tzinfo=UTC)
    assert last == datetime(2026, 12, 5, 4, 59, 59, 999999, tzinfo=UTC)


# --- Extrato bancário em CSV ----------------------------------------------------------------------

_AMOUNT_NAMES = ("Valor", "Valor (R$)", "Vlr", "Quantia", "Valor do Lançamento", "Valor da Transação", "Amount", "Valor BRL")
_OTHER_MONEY = (None, "Saldo", "Valor Bloqueado", "Valor Tarifa", "Limite")
_SIDE_NAMES = (None, "D/C", "D C", "Débito/Crédito", "Tipo")


@pytest.mark.parametrize("amount_name", _AMOUNT_NAMES)
def test_statement_layouts_are_read_right(amount_name):
    """Outra coluna de dinheiro antes ou depois, com e sem coluna de lado, nos dois separadores."""
    for other, side, sep, other_first in itertools.product(_OTHER_MONEY, _SIDE_NAMES, ";,", (False, True)):
        names = [amount_name] if other is None else [other, amount_name] if other_first else [amount_name, other]
        names = ["Data", "Histórico", *names, *([side] if side else [])]
        entries = [("PIX recebido", D("1234.56")), ("Pagamento", D("-0.07")), ("TED", D("-1500.00"))]
        lines = [sep.join(names)]
        for text, value in entries:
            shown = f"{abs(value):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
            cells = {
                "Data": "10/11/2026", "Histórico": text, other: "987,65",
                amount_name: ("-" if value < 0 and side is None else "") + shown, side: "D" if value < 0 else "C",
            }
            lines.append(sep.join(f'"{cells[name]}"' for name in names))
        rows = parse_csv_content("\n".join(lines))
        read = [row.amount if row.direction is BankEntryDirection.CREDIT else -row.amount for row in rows]
        assert read == [value for _text, value in entries], (amount_name, other, side, sep, other_first)


@pytest.mark.parametrize("right", ["Valor (R$)", "Valor BRL", "Valor do Lançamento", "Valor Movimentado"])
def test_the_entry_amount_wins_over_another_amount_column(right):
    rows = parse_csv_content(f"Data;Histórico;Valor Original;{right}\n10/11/2026;PIX;900,00;12,34\n")
    assert [row.amount for row in rows] == [D("12.34")]


def test_semicolon_wins_when_the_header_has_as_many_commas():
    rows = parse_csv_content("Data;Histórico, detalhe;Valor, em reais\n10/11/2026;PIX;12,34\n")
    assert [row.amount for row in rows] == [D("12.34")]


def test_zero_line_with_two_sides_is_skipped_and_not_refused():
    text = "Data;Histórico;Valor;D/C;Tipo\n10/11/2026;Aviso;0,00;D;Crédito\n10/11/2026;PIX;5,00;C;Crédito\n"
    assert [row.amount for row in parse_csv_content(text)] == [D("5.00")]
    with pytest.raises(ValidationError, match="uma coluna diz crédito e outra diz débito"):
        parse_csv_content(text.replace("0,00", "1,00"))


@pytest.mark.parametrize("text", ["S A L D O", "SALDO ANTERIOR", "Saldo"])
def test_balance_line_is_not_an_entry(text):
    rows = parse_csv_content(f"Data;Histórico;Valor\n10/11/2026;{text};900,00\n10/11/2026;S;5,00\n")
    assert [row.amount for row in rows] == [D("5.00")]


def test_open_quote_message_names_the_line_where_it_opened():
    text = 'Data;Histórico;Valor\n10/11/2026;PIX;5,00\n11/11/2026;"TED;6,00\n12/11/2026;Boleto;7,00\n'
    with pytest.raises(ValidationError, match="linha 3: há aspas"):
        parse_csv_content(text)
