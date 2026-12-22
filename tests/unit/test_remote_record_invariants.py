# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regras aplicadas ao registro que chega de outra estação, antes de gravar no banco.

A autenticação do pacote prova quem enviou, não que o conteúdo faz sentido. Estas regras barram um
valor negativo, uma decisão sem responsável ou um estorno que voltaria atrás.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import Boolean, Column, Date, DateTime, Integer, Numeric, String
from sqlalchemy.exc import OperationalError

from coopera.application.sync import reconciliation_service as rules
from coopera.domain.exceptions import ValidationError
from coopera.domain.receiving import ReceivingStatus
from coopera.domain.value_objects import PaymentStatus

ID = str(uuid4())


def _check(entity, **fields):
    rules._validate_projected_domain_invariants(entity, fields)


PRODUCTION = {"quantity": "10.000", "unit_price": "5.00", "total_value": "50.00"}
ITEM = {"quantity": "2.000", "unit_price": "3.00", "subtotal": "6.00"}
MOVEMENT = {"quantity": "1.000", "unit_cost": "2.00"}


@pytest.mark.parametrize(
    ("entity", "fields"),
    [
        ("FinancialTransaction", {"amount": "10.00", "description": "Venda"}),
        ("FinancialTransaction", {"amount": "10.00", "description": None, "deleted_at": "2026-12-22T00:00:00Z"}),
        ("ProductionCost", {"amount": "0.01"}),
        ("ProductionRecord", PRODUCTION),
        ("ProductionRecord", {"quantity": "1"}),
        ("SaleItem", ITEM),
        ("SaleItem", {**ITEM, "subtotal": None}),
        ("InventoryMovement", MOVEMENT),
        ("InventoryMovement", {"quantity": "1"}),
        ("Sale", {"total_amount": "0.00"}),
        ("Sale", {}),
        ("Member", {"name": "Ana"}),
        ("Buyer", {"name": "", "deleted_at": "2026-12-22T00:00:00Z"}),
        ("OutroTipo", {}),
    ],
)
def test_valid_remote_records_are_accepted(entity, fields):
    _check(entity, **fields)


@pytest.mark.parametrize(
    ("entity", "fields", "message"),
    [
        ("FinancialTransaction", {"amount": "0", "description": "x"}, "amount deve ser > 0"),
        ("FinancialTransaction", {"amount": "1", "description": "  "}, "description é obrigatório"),
        ("FinancialTransaction", {"amount": "Infinity", "description": "x"}, "não finito"),
        ("FinancialTransaction", {"amount": "abc", "description": "x"}, "decimal inválido"),
        ("FinancialTransaction", {"amount": "1e12", "description": "x"}, "fora da faixa"),
        ("ProductionCost", {"amount": "-1"}, "ProductionCost.amount"),
        ("ProductionRecord", {**PRODUCTION, "quantity": "0"}, "quantity deve ser > 0"),
        ("ProductionRecord", {**PRODUCTION, "unit_price": "-1"}, "unit_price não pode"),
        ("ProductionRecord", {**PRODUCTION, "total_value": "-1"}, "total_value não pode"),
        ("SaleItem", {**ITEM, "quantity": "0"}, "SaleItem.quantity"),
        ("SaleItem", {**ITEM, "unit_price": "-3"}, "SaleItem.unit_price"),
        ("SaleItem", {**ITEM, "subtotal": "6.01"}, "diverge de quantity"),
        ("InventoryMovement", {**MOVEMENT, "quantity": "-1"}, "InventoryMovement.quantity"),
        ("InventoryMovement", {**MOVEMENT, "unit_cost": "-1"}, "unit_cost não pode"),
        ("Sale", {"total_amount": "-0.01"}, "Sale.total_amount"),
        ("Member", {"name": " "}, "Member.name é obrigatório"),
        ("Product", {"name": None}, "Product.name é obrigatório"),
    ],
)
def test_remote_records_that_break_a_rule_are_refused(entity, fields, message):
    with pytest.raises(ValidationError, match=message):
        _check(entity, **fields)


# --- Recebimento em custódia ----------------------------------------------------------------------

PENDING = {
    "id": ID, "member_id": str(uuid4()), "origin_id": str(uuid4()), "product_id": str(uuid4()),
    "proposal_command_id": str(uuid4()), "member_name": "Ana", "origin_description": "Lote A", "product_name": "Cupuaçu",
    "unit": "kg", "net_quantity": "10.000", "measurement_mode": "DIRECT", "status": ReceivingStatus.PENDING.value,
}
ACCEPTED = {
    **PENDING, "status": ReceivingStatus.ACCEPTED.value, "accepted_quantity": "10.000",
    "decision_command_id": str(uuid4()), "decision_by": "gestor", "decision_at": "2026-12-22T12:00:00Z",
    "decision_reason": "", "decision_base_version": 1,
}
REVERSED = {
    **ACCEPTED, "status": ReceivingStatus.REVERSED.value, "reverse_command_id": str(uuid4()), "reversed_by": "gestor",
    "reversed_at": "2026-12-22T13:00:00Z", "reversal_reason": "Peso errado", "reversal_base_version": 2,
}


@pytest.mark.parametrize("record", [PENDING, ACCEPTED, REVERSED, {**PENDING, "previous_receipt_id": str(uuid4())}])
def test_receiving_states_that_make_sense_are_accepted(record):
    _check("Receiving", **record)


@pytest.mark.parametrize(
    ("record", "changes", "message"),
    [
        (PENDING, {"deleted_at": "2026-12-22T00:00:00Z"}, "compensado por estorno"),
        (PENDING, {"previous_receipt_id": ID}, "outro recebimento"),
        (PENDING, {"decision_by": "gestor"}, "não pode conter decisão"),
        (PENDING, {"measurement_mode": "WEIGHED", "gross_quantity": "12", "tare_quantity": "1"}, "diverge da medição"),
        (ACCEPTED, {"decision_base_version": True}, "Versão-base da conferência"),
        (ACCEPTED, {"decision_base_version": 0}, "Versão-base da conferência"),
        (ACCEPTED, {"reversed_by": "gestor"}, "diverge da quantidade aceita"),
        (ACCEPTED, {"status": ReceivingStatus.REJECTED.value}, "diverge da quantidade aceita"),
        (REVERSED, {"reversal_base_version": None}, "Versão-base do estorno"),
        (REVERSED, {"accepted_quantity": "0", "decision_reason": "Estragado"}, "exige uma entrada em custódia"),
    ],
)
def test_receiving_states_that_do_not_make_sense_are_refused(record, changes, message):
    with pytest.raises(ValidationError, match=message):
        _check("Receiving", **{**record, **changes})


def test_production_origin_is_never_deleted():
    origin = {"member_id": ID, "description": "Lote A"}
    _check("ProductionOrigin", **origin)
    with pytest.raises(ValidationError, match="preservada"):
        _check("ProductionOrigin", **origin, deleted_at="2026-12-22T00:00:00Z")


def _transition(before, after, *, resolution=False):
    rules._validate_receiving_transition(before, after, resolution=resolution)


def test_receiving_only_moves_forward():
    _transition(PENDING, ACCEPTED)
    _transition(ACCEPTED, REVERSED)
    _transition(ACCEPTED, {**ACCEPTED, "version": 9})
    _transition(PENDING, REVERSED, resolution=True)  # a resolução de conflito pode juntar as duas etapas


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        (PENDING, {**ACCEPTED, "net_quantity": "99.000"}, "proposta original"),
        (REVERSED, ACCEPTED, "não pode voltar"),
        (PENDING, REVERSED, "conferida antes do estorno"),
        (ACCEPTED, {**ACCEPTED, "decision_by": "outra pessoa"}, "conferência registrada"),
        (ACCEPTED, {**ACCEPTED, "status": ReceivingStatus.REJECTED.value}, "conferência registrada"),
        (REVERSED, {**REVERSED, "reversal_reason": "Outro"}, "conferência registrada"),
        ({**ACCEPTED, "status": ReceivingStatus.REJECTED.value}, REVERSED, "conferência registrada"),
    ],
)
def test_receiving_history_cannot_be_rewritten(before, after, message):
    with pytest.raises(ValidationError, match=message):
        _transition(before, after)


# --- Parcelas da venda (formato 021) --------------------------------------------------------------

def _sale(paid, count, payment_id, situation, total="100.00", **extra):
    return {"total_amount": total, "paid_amount": paid, "installment_count": count, "last_payment_id": payment_id,
            "payment_status": situation, **extra}


def _stored(paid, count, payment_id, status, total="100.00"):
    return SimpleNamespace(
        total_amount=Decimal(total), paid_amount=None if paid is None else Decimal(paid), installment_count=count,
        last_payment_id=payment_id, payment_status=status,
    )


P1, P2 = str(uuid4()), str(uuid4())
PARTIAL, PAID, PENDING_PAY, CANCELLED = (
    s.value for s in (PaymentStatus.PARTIALLY_PAID, PaymentStatus.PAID, PaymentStatus.PENDING, PaymentStatus.CANCELLED)
)


@pytest.mark.parametrize(
    ("payload", "previous"),
    [
        ({"payment_status": PENDING_PAY}, None),
        ({"payment_status": PENDING_PAY}, _stored(None, None, None, PENDING_PAY)),
        (_sale("40.00", 1, P1, PARTIAL), None),
        (_sale("40.00", 1, P1, PARTIAL), _stored(None, None, None, PENDING_PAY)),
        (_sale("40.00", 1, P1, PARTIAL), _stored("40.00", 1, P1, PARTIAL)),  # repetição não é erro
        (_sale("100.00", 2, P2, PAID), _stored("40.00", 1, P1, PARTIAL)),
        (_sale("40.00", 1, P1, CANCELLED, status="CANCELLED"), None),
    ],
)
def test_sale_installments_that_follow_the_previous_ones(payload, previous):
    rules.validate_sale_payment(payload, previous)


@pytest.mark.parametrize(
    ("payload", "previous", "message"),
    [
        ({"payment_status": PENDING_PAY}, _stored("40.00", 1, P1, PARTIAL), "apagar as parcelas"),
        (_sale("40.00", 1, "x", PARTIAL), None, "Identificador"),
        (_sale("40.00", 1, None, PARTIAL), None, "Identificador"),
        (_sale("140.00", 1, P1, PAID), None, "incompatível com a venda"),
        (_sale("40.00", True, P1, PARTIAL), None, "incompatível com a venda"),
        (_sale("40.001", 1, P1, PARTIAL), None, "incompatível com a venda"),
        (_sale("40.00", 1, P1, PAID), None, "Situação do pagamento"),
        (_sale("40.00", 1, P1, PARTIAL), _stored(None, None, None, PENDING_PAY, total="90.00"), "total da venda mudou"),
        (_sale("30.00", 2, P2, PARTIAL), _stored("40.00", 1, P1, PARTIAL), "Sequência"),
        (_sale("60.00", 5, P2, PARTIAL), _stored("40.00", 1, P1, PARTIAL), "Sequência"),
        (_sale("60.00", 2, P1, PARTIAL), _stored("40.00", 1, P1, PARTIAL), "Sequência"),
        (_sale("40.00", 1, P1, PARTIAL), _stored(None, None, None, PARTIAL), "Sequência"),
    ],
)
def test_sale_installments_out_of_sequence_are_refused(payload, previous, message):
    with pytest.raises(ValidationError, match=message):
        rules.validate_sale_payment(payload, previous)


# --- Conversão para a coluna ----------------------------------------------------------------------

def test_remote_values_are_converted_to_the_column_type():
    convert = rules._coerce_column_value
    today = date(2026, 12, 22)
    assert convert(Column("d", Date), today) == convert(Column("d", Date), "2026-12-22") == today
    assert convert(Column("b", Boolean), True) is True
    assert convert(Column("b", Boolean), "true") is True and convert(Column("b", Boolean), "0") is False
    assert convert(Column("i", Integer), "7") == 7 and convert(Column("s", String), "x") == "x"
    assert convert(Column("n", Numeric), "1.23456") == Decimal("1.23456")  # coluna sem escala: nada a arredondar
    for column, value in ((Column("d", Date), "ontem"), (Column("i", Integer), "x"), (Column("t", DateTime), "x"),
                          (Column("n", Numeric(12, 2)), "1.234")):
        with pytest.raises(ValidationError):
            convert(column, value)


def test_only_a_busy_database_is_treated_as_temporary():
    busy, broken = sqlite3.OperationalError("locked"), sqlite3.OperationalError("no such table")
    busy.sqlite_errorcode, broken.sqlite_errorcode = sqlite3.SQLITE_BUSY, sqlite3.SQLITE_ERROR
    assert rules.is_sqlite_contention(OperationalError("s", {}, busy)) is True
    assert rules.is_sqlite_contention(OperationalError("s", {}, broken)) is False
    assert rules.is_sqlite_contention(OperationalError("s", {}, ValueError("x"))) is False
