# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para validação de serialização estrita de datetimes no protocolo de sincronização."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from coopera.utils.serialization import CooperaJsonSerializer


def test_utc_datetime_serializes_with_trailing_z():
    """Datetime em UTC deve serializar no formato ISO-8601 com sufixo Z."""
    dt = datetime(2026, 10, 7, 14, 30, 45, tzinfo=UTC)
    payload = {"timestamp": dt}

    json_str = CooperaJsonSerializer.dumps(payload)
    assert '"timestamp":"2026-10-07T14:30:45Z"' in json_str


def test_offset_datetime_normalizes_to_utc_with_z():
    """Datetime com fuso horário com offset (ex: -03:00 ou +05:30) deve ser convertido para UTC com sufixo Z."""
    # Fuso horário de Brasília (-03:00)
    tz_brt = timezone(timedelta(hours=-3))
    dt_brt = datetime(2026, 10, 7, 11, 30, 45, tzinfo=tz_brt)
    payload_brt = {"timestamp": dt_brt}
    json_brt = CooperaJsonSerializer.dumps(payload_brt)
    assert '"timestamp":"2026-10-07T14:30:45Z"' in json_brt

    # Fuso horário da Índia (+05:30)
    tz_ist = timezone(timedelta(hours=5, minutes=30))
    dt_ist = datetime(2026, 10, 7, 20, 0, 45, tzinfo=tz_ist)
    payload_ist = {"timestamp": dt_ist}
    json_ist = CooperaJsonSerializer.dumps(payload_ist)
    assert '"timestamp":"2026-10-07T14:30:45Z"' in json_ist


def test_naive_datetime_raises_value_error():
    """Datetimes sem informação de timezone (naive) devem ser estritamente rejeitados com ValueError."""
    naive_dt = datetime(2026, 10, 7, 14, 30, 45)
    payload = {"timestamp": naive_dt}

    with pytest.raises(ValueError, match="não podem ser naive"):
        CooperaJsonSerializer.dumps(payload)


def test_utc_datetime_with_microseconds_preserves_precision():
    """Datetime com microssegundos != 0 deve preservar a precisão exata com sufixo Z."""
    dt = datetime(2026, 10, 7, 12, 30, 15, 123456, tzinfo=UTC)
    payload = {"timestamp": dt}

    json_str = CooperaJsonSerializer.dumps(payload)
    assert '"timestamp":"2026-10-07T12:30:15.123456Z"' in json_str


def test_offset_datetime_with_microseconds_converts_to_utc_and_preserves():
    """Datetime com offset regional e microssegundos deve converter para UTC e preservar microssegundos."""
    # 09:30:15.654321 em Belém/Santarém (-03:00) equivale a 12:30:15.654321 em UTC
    tz_belem = timezone(timedelta(hours=-3))
    dt_belem = datetime(2026, 10, 7, 9, 30, 15, 654321, tzinfo=tz_belem)
    payload = {"timestamp": dt_belem}

    json_str = CooperaJsonSerializer.dumps(payload)
    assert '"timestamp":"2026-10-07T12:30:15.654321Z"' in json_str


def test_roundtrip_textual_datetime_deserialization():
    """Verifica round-trip determinístico entre serialização e deserialização via CooperaJsonSerializer."""
    dt = datetime(2026, 10, 7, 12, 30, 15, 999999, tzinfo=UTC)
    data = {"created_at": dt, "label": "test_event"}

    json_str = CooperaJsonSerializer.dumps(data)
    loaded = CooperaJsonSerializer.loads(json_str)

    assert loaded["created_at"] == "2026-10-07T12:30:15.999999Z"
    # Faz parsing da string ISO de volta para datetime
    parsed_dt = datetime.fromisoformat(loaded["created_at"])
    assert parsed_dt == dt
    assert parsed_dt.microsecond == 999999
