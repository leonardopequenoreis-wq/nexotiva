# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Códigos com o rótulo das telas na planilha de relançamento (decisão D1, 5/12/2026).

A planilha do recomeço e da readesão mostrava códigos crus nos Detalhes (``SAIDA``, ``ACCEPTED``,
``ENTRY_PRODUCTION``). Agora mostra o mesmo texto das listas do programa, vindo de uma só fonte
(``coopera.application.code_labels``). Código sem rótulo aparece como está.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from coopera.application import code_labels
from coopera.application.sync.readable_report import NameBook, describe_payload, rejoin_rows
from coopera.domain.receiving import ReceivingStatus
from coopera.domain.value_objects import (
    AllocationMethod,
    BuyerType,
    CostCategory,
    MovementType,
    PaymentMethod,
    PaymentStatus,
    SaleStatus,
    TransactionType,
)


def _details(entity_type, payload):
    return describe_payload(payload, entity_type=entity_type)[1]


@pytest.mark.parametrize(
    ("entity_type", "payload", "expected"),
    [
        ("FinancialTransaction", {"transaction_type": "SAIDA", "payment_method": "TRANSFERENCIA"},
         ["Tipo de lançamento: Saída", "Forma de pagamento: Transferência"]),
        ("FinancialCategory", {"category_type": "SAIDA"}, ["Tipo de categoria: Despesa (Saída)"]),
        ("Receiving", {"status": "ACCEPTED", "measurement_mode": "WEIGHED"},
         ["Situação do registro: Aceito", "Forma de medir: Pesagem com tara"]),
        ("Sale", {"status": "CONFIRMED", "payment_status": "PAID"},
         ["Situação do registro: Confirmada", "Situação do pagamento: Liquidado"]),
        ("InventoryMovement", {"movement_type": "ENTRY_PRODUCTION", "reference_type": "SALE"},
         ["Tipo de movimento: Entrada de Produção", "Referência: Venda"]),
        ("ProductionCost", {"category": "LABOR", "allocation_method": "PROPORTIONAL"},
         ["Categoria: Mão de Obra", "Forma de rateio: Proporcional (Rateio)"]),
        ("Buyer", {"buyer_type": "INSTITUCIONAL"}, ["Tipo de comprador: Institucional (PAA/PNAE)"]),
    ],
)
def test_codes_become_the_screen_labels(entity_type, payload, expected):
    details = _details(entity_type, payload)
    for text in expected:
        assert text in details, (text, details)


def test_free_text_and_unknown_codes_stay_as_they_are():
    assert "Categoria: Frutas" in _details("Product", {"category": "Frutas"})
    assert "Categoria: LABOR" in _details("Product", {"category": "LABOR"})  # categoria de produto é texto livre
    assert "Tipo de movimento: CODIGO_NOVO" in _details("InventoryMovement", {"movement_type": "CODIGO_NOVO"})
    assert "Situação do registro: ACCEPTED" in _details(None, {"status": "ACCEPTED"})  # sem tipo, sem palpite


@pytest.mark.parametrize(
    ("enum", "labels"),
    [
        (TransactionType, code_labels.TRANSACTION_TYPE_LABELS),
        (PaymentMethod, code_labels.PAYMENT_METHOD_LABELS),
        (BuyerType, code_labels.BUYER_TYPE_LABELS),
        (SaleStatus, code_labels.SALE_STATUS_LABELS),
        (PaymentStatus, code_labels.PAYMENT_STATUS_LABELS),
        (MovementType, code_labels.MOVEMENT_TYPE_LABELS),
        (CostCategory, code_labels.COST_CATEGORY_LABELS),
        (AllocationMethod, code_labels.ALLOCATION_METHOD_LABELS),
        (ReceivingStatus, code_labels.RECEIVING_STATUS_LABELS),
    ],
)
def test_every_domain_code_has_a_label(enum, labels):
    missing = [member.value for member in enum if member.value not in labels]
    assert missing == []


def test_screens_use_the_same_source():
    from coopera.presentation.views import receiving_view

    assert receiving_view.STATUS_LABELS is code_labels.RECEIVING_STATUS_LABELS


def test_rejoin_rows_translate_codes_by_record_type(db_session):
    item = SimpleNamespace(
        situation="NAO_CHEGOU_A_PRINCIPAL", entity_type="FinancialTransaction", operation="CREATE",
        created_at_utc="2026-12-05T11:34:00+00:00", origin_device_id="local", sequence=3, entity_id="t1",
        payload_json='{"description": "Frete do açaí", "transaction_type": "SAIDA", "payment_method": "PIX"}',
    )
    row = rejoin_rows(NameBook(db_session, "local"), [item])[0]
    assert "Tipo de lançamento: Saída" in row[5] and "Forma de pagamento: Pix" in row[5]
    assert "SAIDA" not in row[5]
