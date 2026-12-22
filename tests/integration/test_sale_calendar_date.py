# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Data da venda vale como foi escrita (incremento 67, 6/12/2026).

Decisão do responsável pelo produto ("Data como escrita"): sem migração, a coluna ``sales.sale_date``
continua data e hora (meia-noite UTC). Uma regra única lê a data da venda pelo calendário de quem lançou,
sem converter fuso, na gravação local, no recebimento de outra estação e na leitura.

Antes: o recebimento tratava ``sale_date`` como instante e convertia para UTC; uma estação que mandasse
"2026-12-05T23:00:00-03:00" (noite de 5/12 em Belém) ficava com a venda em 06/12.
Bases sintéticas (fixture ``db_session``).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from coopera.domain.entities import Buyer, Sale, sale_calendar_date, sale_storage_datetime
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.database.models import SaleModel
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository

BELEM = timezone(timedelta(hours=-3))
TOQUIO = timezone(timedelta(hours=9))
DIA = date(2026, 12, 5)


@pytest.mark.parametrize("value", [
    DIA,
    datetime(2026, 12, 5),
    datetime(2026, 12, 5, 0, 0, tzinfo=UTC),
    datetime(2026, 12, 5, 23, 0, tzinfo=BELEM),  # em UTC já seria 06/12
    datetime(2026, 12, 5, 0, 30, tzinfo=TOQUIO),  # em UTC ainda seria 04/12
    "2026-12-05",
    "2026-12-05T00:00:00Z",
    "2026-12-05T23:00:00-03:00",
    "2026-12-05T00:30:00+09:00",
    " 2026-12-05 21:00:00 ",
])
def test_calendar_date_is_the_one_written(value):
    assert sale_calendar_date(value) == DIA


@pytest.mark.parametrize("value", [None, "", "05/12/2026", "2026-13-05", 20261205])
def test_unreadable_sale_date_is_refused(value):
    with pytest.raises(ValidationError, match=r"[Dd]ata da venda"):
        sale_calendar_date(value)


def test_storage_is_midnight_utc_of_the_written_day():
    stored = sale_storage_datetime("2026-12-05T23:00:00-03:00")
    assert stored == datetime(2026, 12, 5, 0, 0, tzinfo=UTC)


def test_received_sale_date_keeps_the_written_day():
    """Recebimento de outra estação (o mesmo conversor serve à troca de pacotes e à adesão)."""
    from coopera.application.sync.reconciliation_service import _coerce_column_value

    column = SaleModel.__table__.c.sale_date
    assert _coerce_column_value(column, "2026-12-05T23:00:00-03:00") == datetime(2026, 12, 5, tzinfo=UTC)
    assert _coerce_column_value(column, "2026-12-05T00:30:00+09:00") == datetime(2026, 12, 5, tzinfo=UTC)
    assert _coerce_column_value(column, "2026-12-05T00:00:00Z") == datetime(2026, 12, 5, tzinfo=UTC)
    with pytest.raises(ValidationError):
        _coerce_column_value(column, "não é data")


def test_other_timestamps_are_still_instants():
    """Só a data da venda mudou: os instantes continuam convertidos para UTC e sem fuso são recusados."""
    from coopera.application.sync.reconciliation_service import _coerce_column_value

    column = SaleModel.__table__.c.created_at
    assert _coerce_column_value(column, "2026-12-05T23:00:00-03:00") == datetime(2026, 12, 6, 2, 0, tzinfo=UTC)
    with pytest.raises(ValidationError):
        _coerce_column_value(column, "2026-12-05T23:00:00")


def _buyer(db_session) -> str:
    return BuyerRepository(session=db_session).add(Buyer(name="Mercado da Vila")).id


@pytest.mark.parametrize("written", [DIA, datetime(2026, 12, 5, 23, 0, tzinfo=BELEM),
                                     datetime(2026, 12, 5, 0, 30, tzinfo=TOQUIO)])
def test_saved_sale_keeps_the_written_day(db_session, written):
    repo = SaleRepository(session=db_session)
    sale = repo.add(Sale(buyer_id=_buyer(db_session), sale_date=written))
    model = db_session.get(SaleModel, sale.id)
    assert (model.sale_date.year, model.sale_date.month, model.sale_date.day) == (2026, 12, 5)
    assert (model.sale_date.hour, model.sale_date.minute) == (0, 0)
    db_session.expire_all()
    assert repo.get_by_id(sale.id).sale_date == DIA


def test_sale_read_from_a_stored_text_value_keeps_the_day(db_session):
    """Valor que chegou como texto (por exemplo, gravado fora do ORM) também é lido pelo calendário."""
    repo = SaleRepository(session=db_session)
    sale = repo.add(Sale(buyer_id=_buyer(db_session), sale_date=DIA))
    model = db_session.get(SaleModel, sale.id)
    assert repo._to_domain(type("M", (), {**{c.name: getattr(model, c.name) for c in SaleModel.__table__.c},
                                         "sale_date": "2026-12-05T23:00:00-03:00"})()).sale_date == DIA


# Incremento 68: recebimento só aceita o que, guardado, reproduz a impressão enviada.
def _canonical_sale_payload():
    import hashlib

    from coopera.application.sync.activation_service import extract_entity_dict
    from coopera.application.sync.contracts import jcs_canonical_bytes
    from coopera.application.sync.projections import project_sync_payload

    instance = SaleRepository(session=None)._to_model(Sale(buyer_id="comprador-sintetico", sale_date=DIA))
    payload = project_sync_payload("Sale", extract_entity_dict(instance))
    return instance, payload, hashlib.sha256(jcs_canonical_bytes(payload)).hexdigest()


def test_canonical_received_sale_is_accepted():
    from coopera.application.sync.reconciliation_service import require_canonical_storage

    instance, payload, state_hash = _canonical_sale_payload()
    assert payload["sale_date"] == "2026-12-05T00:00:00Z"
    require_canonical_storage("Sale", instance, payload, state_hash)


def test_received_sale_written_with_offset_is_refused_with_the_field():
    import hashlib

    from coopera.application.sync.contracts import jcs_canonical_bytes
    from coopera.application.sync.reconciliation_service import require_canonical_storage
    from coopera.domain.exceptions import SyncNonCanonicalPayloadError

    instance, payload, _ = _canonical_sale_payload()
    sent = {**payload, "sale_date": "2026-12-05T23:00:00-03:00"}
    sent_hash = hashlib.sha256(jcs_canonical_bytes(sent)).hexdigest()
    with pytest.raises(SyncNonCanonicalPayloadError) as refused:
        require_canonical_storage("Sale", instance, sent, sent_hash)
    message = str(refused.value)
    assert "sale_date" in message and "2026-12-05T23:00:00-03:00" in message and "2026-12-05T00:00:00Z" in message
    assert "Nada foi gravado" in message
    assert isinstance(refused.value, ValidationError)  # o recebimento recusa sem travar a importação


def test_received_payload_missing_an_empty_field_is_refused_naming_it():
    """Campo vazio omitido (o Nexotiva envia "notes": null): guardado, o registro teria o campo e a
    impressão mudaria. A mensagem diz qual campo faltou em vez de "impressão do estado diferente"."""
    import hashlib

    from coopera.application.sync.contracts import jcs_canonical_bytes
    from coopera.application.sync.reconciliation_service import require_canonical_storage
    from coopera.domain.exceptions import SyncNonCanonicalPayloadError

    instance, payload, _ = _canonical_sale_payload()
    assert "notes" in payload and payload["notes"] is None
    sent = {k: v for k, v in payload.items() if k != "notes"}
    with pytest.raises(SyncNonCanonicalPayloadError, match="notes: enviado ausente, ficaria None"):
        require_canonical_storage("Sale", instance, sent, hashlib.sha256(jcs_canonical_bytes(sent)).hexdigest())
