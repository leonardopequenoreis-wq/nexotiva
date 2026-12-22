# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Legibilidade da planilha de relançamento: achados da conferência no exe9 (incremento 60, 5/12/2026).

1. "Item de Venda" mostrava "Venda: <identificador>": agora mostra o comprador e a data da venda,
   vindos desta base ou de outra linha da mesma planilha.
2. "Recebimento" mostrava "Coletado por: <identificador do operador>": agora mostra o nome.
3. "Recebimento" repetia "Cooperado" e "Cooperado (nome)", "Origem" e "Origem (descrição)",
   "Produto" e "Produto (nome)": agora mostra um só, o nome gravado no lançamento, e acrescenta o
   nome de hoje só quando o cadastro mudou de nome.
Bases sintéticas.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from coopera.application.sync.readable_report import NameBook, describe_payload, rejoin_rows
from coopera.infrastructure.database.models import BuyerModel, SaleModel, UserModel

RECEIVING = {
    "member_id": "m1", "member_name": "Dona Raimunda", "origin_id": "o1", "origin_description": "Ramal do Igarapé",
    "product_id": "p1", "product_name": "Açaí em fruto", "unit": "kg", "status": "ACCEPTED",
}


def _names(mapping):
    return lambda field, value: mapping.get((field, value))


def test_reference_and_recorded_name_appear_once():
    _summary, details = describe_payload(RECEIVING, _names({
        ("member_id", "m1"): "Dona Raimunda", ("origin_id", "o1"): "Ramal do Igarapé",
        ("product_id", "p1"): "Açaí em fruto",
    }), entity_type="Receiving")
    assert "Cooperado: Dona Raimunda" in details and details.count("Dona Raimunda") == 1
    assert "Origem: Ramal do Igarapé" in details and details.count("Ramal do Igarapé") == 1
    assert "Produto: Açaí em fruto" in details and details.count("Açaí em fruto") == 1
    assert "(nome)" not in details and "(descrição)" not in details


def test_unknown_reference_uses_the_recorded_name_instead_of_the_identifier():
    _summary, details = describe_payload(RECEIVING, entity_type="Receiving")
    assert "Cooperado: Dona Raimunda" in details and "Origem: Ramal do Igarapé" in details
    assert "Produto: Açaí em fruto" in details
    assert "m1" not in details and "o1" not in details and "p1" not in details


def test_renamed_record_shows_the_recorded_name_and_todays_name():
    _summary, details = describe_payload(RECEIVING, _names({("member_id", "m1"): "Raimunda Silva"}),
                                         entity_type="Receiving")
    assert "Cooperado: Dona Raimunda (hoje: Raimunda Silva)" in details


def test_reference_without_recorded_name_keeps_working():
    _summary, details = describe_payload({"member_id": "m1"}, _names({("member_id", "m1"): "Maria"}))
    assert details == "Cooperado: Maria"


def _user(db_session, full_name="Ana Coletora", username="ana.coletora"):
    user = UserModel(id=str(uuid.uuid4()), username=username, full_name=full_name, role="OPERADOR",
                     password_hash=None, is_active=True)
    db_session.add(user)
    db_session.commit()
    return user.id


def test_collector_appears_by_name(db_session):
    user_id = _user(db_session)
    _summary, details = describe_payload({"collected_by_id": user_id}, NameBook(db_session, "local").reference)
    assert details == "Coletado por: Ana Coletora"


def test_unknown_collector_is_explained(db_session):
    _summary, details = describe_payload({"collected_by_id": "u-de-outra-estacao"},
                                         NameBook(db_session, "local").reference)
    assert details == "Coletado por: operador não cadastrado nesta estação (u-de-outra-estacao)"


def _sale(db_session):
    buyer = BuyerModel(id=str(uuid.uuid4()), name="Mercado da Vila", buyer_type="MERCADO")
    sale = SaleModel(id=str(uuid.uuid4()), buyer_id=buyer.id, sale_date=datetime(2026, 12, 5),
                     status="CONFIRMADA", payment_status="AGUARDANDO", total_amount=Decimal("90.00"))
    db_session.add_all([buyer, sale])
    db_session.commit()
    return sale.id


def test_sale_item_shows_buyer_and_date_from_this_base(db_session):
    sale_id = _sale(db_session)
    _summary, details = describe_payload({"sale_id": sale_id, "subtotal": "90"}, NameBook(db_session, "local").reference,
                                         entity_type="SaleItem")
    assert "Venda: Mercado da Vila, 05/12/2026" in details and sale_id not in details


def _event(entity_type, entity_id, payload, sequence):
    import json

    return SimpleNamespace(
        situation="NAO_CHEGOU_A_PRINCIPAL", entity_type=entity_type, operation="CREATE",
        created_at_utc=datetime(2026, 12, 5, 23, 40, tzinfo=UTC).isoformat(), origin_device_id="local",
        sequence=sequence, entity_id=entity_id, payload_json=json.dumps(payload),
    )


def test_sale_item_uses_the_sale_in_the_same_spreadsheet(db_session):
    """Venda e comprador que só existem na planilha (lançados na outra estação)."""
    rows = rejoin_rows(NameBook(db_session, "local"), [
        _event("Buyer", "b-outra", {"name": "Feira do Porto", "buyer_type": "FEIRA"}, 1),
        _event("Sale", "s-outra", {"buyer_id": "b-outra", "sale_date": "2026-12-05T00:00:00Z",
                                   "status": "CONFIRMADA", "total_amount": "40.00"}, 2),
        _event("SaleItem", "i-outra", {"sale_id": "s-outra", "product_id": "p-x", "product_name": "Farinha",
                                       "quantity": "4", "unit_price": "10.00", "subtotal": "40.00"}, 3),
    ])
    sale_row, item_row = rows[1], rows[2]
    assert "Comprador: Feira do Porto" in sale_row[5]
    assert "Venda: Feira do Porto, 05/12/2026" in item_row[5] and "s-outra" not in item_row[5]
    assert "Produto: Farinha" in item_row[5] and "p-x" not in item_row[5]


def test_unknown_sale_is_explained(db_session):
    _summary, details = describe_payload({"sale_id": "s-sumida"}, NameBook(db_session, "local").reference,
                                         entity_type="SaleItem")
    assert details == "Venda: venda não encontrada nesta estação (s-sumida)"


def test_rotation_sheet_also_uses_names_from_its_own_rows(db_session):
    """Planilha do recomeço: o item de venda descartado mostra comprador e data da venda descartada."""
    from coopera.application.sync.readable_report import rotation_rows

    def version(entity_type, entity_id, payload, sequence):
        event = SimpleNamespace(entity_type=entity_type, operation="CREATE", origin_device_id="outra",
                                created_at_utc=datetime(2026, 12, 5, 23, 40, tzinfo=UTC).isoformat(),
                                payload=payload, sequence=sequence, entity_id=entity_id)
        return SimpleNamespace(event=event, returned_by="outra")

    rows = rotation_rows(NameBook(db_session, "local"), [
        version("SaleItem", "i-r", {"sale_id": "s-r", "subtotal": "12.00"}, 3),
        version("Sale", "s-r", {"buyer_id": "b-r", "sale_date": "2026-12-04T00:00:00Z"}, 2),
        version("Buyer", "b-r", {"name": "Quitanda da Ponte", "buyer_type": "MERCADO"}, 1),
    ])
    assert "Venda: Quitanda da Ponte, 04/12/2026" in rows[0][4] and "s-r" not in rows[0][4]
