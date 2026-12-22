# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de canonicalização determinística RFC 8785 (JCS) com normalização Unicode NFC e tipagem estrita."""

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import rfc8785

from coopera.application.sync.contracts import (
    ResolutionMetadataV1,
    RevisionRefV1,
    jcs_canonical_bytes,
    normalize_canonical_v1,
)
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import RevisionKind, SyncResolutionStrategy


def test_canon_01_unicode_nfc_normalization():
    """CANON-01: Strings Unicode compostas e decompostas (NFC vs NFD) produzem bytes idênticos."""
    # 'café' composto (NFC) vs decomposto 'cafe\u0301' (NFD)
    nfc_str = "caf\u00e9"
    nfd_str = "cafe\u0301"
    assert nfc_str != nfd_str  # em representação Python crua são pontos de código diferentes

    bytes_nfc = jcs_canonical_bytes({"name": nfc_str})
    bytes_nfd = jcs_canonical_bytes({"name": nfd_str})
    assert bytes_nfc == bytes_nfd


def test_canon_02_different_unicode_strings_differ():
    """CANON-02: Strings semanticamente distintas permanecem distintas."""
    bytes_1 = jcs_canonical_bytes({"name": "café"})
    bytes_2 = jcs_canonical_bytes({"name": "cafe"})
    assert bytes_1 != bytes_2


def test_canon_03_dict_key_ordering():
    """CANON-03: A ordem de inserção das chaves do dicionário não afeta os bytes canônicos."""
    dict_a = {"alpha": 1, "beta": 2, "gamma": 3}
    dict_b = {"gamma": 3, "alpha": 1, "beta": 2}
    assert jcs_canonical_bytes(dict_a) == jcs_canonical_bytes(dict_b)


def test_canon_04_decimal_normalization():
    """CANON-04: Decimal é formatado como string determinística sem usar conversão para float."""
    dec_val = Decimal("1234.56")
    normalized = normalize_canonical_v1(dec_val)
    assert normalized == "1234.56"
    assert isinstance(normalized, str)
    assert jcs_canonical_bytes({"amount": dec_val}) == b'{"amount":"1234.56"}'


def test_canon_05_timezone_equivalent_datetimes():
    """CANON-05: Datetimes equivalentes em fusos horários distintos canonicalizam identicamente em UTC."""
    tz_sp = timezone(timedelta(hours=-3))
    dt_sp = datetime(2026, 5, 10, 15, 30, 0, 123456, tzinfo=tz_sp)
    dt_utc = datetime(2026, 5, 10, 18, 30, 0, 123456, tzinfo=UTC)

    bytes_sp = jcs_canonical_bytes({"ts": dt_sp})
    bytes_utc = jcs_canonical_bytes({"ts": dt_utc})
    assert bytes_sp == bytes_utc
    assert b"2026-05-10T18:30:00.123456Z" in bytes_sp


def test_canon_06_naive_datetime_rejected():
    """CANON-06: Datetime ingênuo (sem timezone) é rejeitado com ValidationError."""
    dt_naive = datetime(2026, 5, 10, 12, 0, 0)
    with pytest.raises(ValidationError, match="Datetime ingênuo"):
        jcs_canonical_bytes({"ts": dt_naive})


def test_canon_07_uuid_lowercase():
    """CANON-07: UUID é serializado na forma canônica minúscula."""
    u = uuid.UUID("A1B2C3D4-E5F6-7890-ABCD-EF1234567890")
    b = jcs_canonical_bytes({"id": u})
    assert b == b'{"id":"a1b2c3d4-e5f6-7890-abcd-ef1234567890"}'


def test_canon_08_float_rejected_fail_closed():
    """CANON-08: Tipo float ou desconhecido falha com erro controlado fail-closed."""
    with pytest.raises(ValidationError, match=r"Tipo float .* proibido"):
        jcs_canonical_bytes({"val": 12.34})

    class ObjetoDesconhecido:
        pass

    with pytest.raises(ValidationError, match="Tipo desconhecido"):
        jcs_canonical_bytes({"obj": ObjetoDesconhecido()})


def test_canon_09_rfc8785_library_used():
    """CANON-09: A serialização é estritamente realizada pelo pacote rfc8785."""
    sample = {"b": 2, "a": 1}
    lib_bytes = rfc8785.dumps(sample)
    helper_bytes = jcs_canonical_bytes(sample)
    assert helper_bytes == lib_bytes


def test_canon_10_resolution_metadata_ordering_invariance():
    """CANON-10: Estruturas ResolutionMetadataV1 equivalentes com ordens distintas produzem representação idêntica."""
    p1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-1",
        origin_device_id="dev-a",
        event_id="ev-1",
        sequence=1,
        entity_version=2,
        state_hash=hashlib.sha256(b"state-1").hexdigest(),
    )
    p2 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-1",
        origin_device_id="dev-b",
        event_id="ev-2",
        sequence=1,
        entity_version=2,
        state_hash=hashlib.sha256(b"state-2").hexdigest(),
    )

    res1 = ResolutionMetadataV1.create(
        conflict_id="conf-1",
        resolution_strategy=SyncResolutionStrategy.MANUAL_MERGE,
        predecessors=[p1, p2],
        resulting_entity_version=3,
        resulting_state_hash=hashlib.sha256(b"state-resolved").hexdigest(),
    )
    res2 = ResolutionMetadataV1.create(
        conflict_id="conf-1",
        resolution_strategy=SyncResolutionStrategy.MANUAL_MERGE,
        predecessors=[p2, p1],  # ordem invertida
        resulting_entity_version=3,
        resulting_state_hash=hashlib.sha256(b"state-resolved").hexdigest(),
    )

    assert res1.canonical_json() == res2.canonical_json()
    assert jcs_canonical_bytes(res1.to_dict()) == jcs_canonical_bytes(res2.to_dict())


def test_canon_11_payload_round_trip():
    """CANON-11: Payload canônico persistido faz round-trip para o mesmo objeto semântico normalizado."""
    payload = {
        "name": "Cooperado João",
        "cpf": "123.456.789-00",
        "quota": Decimal("150.00"),
        "is_active": True,
        "notes": None,
    }
    canon_bytes = jcs_canonical_bytes(payload)
    canon_json = canon_bytes.decode("utf-8")
    loaded = json.loads(canon_json)

    # Re-canonicalização produz exatamente os mesmos bytes
    assert jcs_canonical_bytes(loaded) == canon_bytes
