# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regras dos contratos de sincronização: cada violação é recusada com a mensagem certa.

Os contratos chegam de outra estação, em arquivo. Uma regra que deixasse de valer gravaria um evento
fora de ordem, de outra geração ou sem a revisão de origem.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from coopera.application.sync.contracts import (
    ResolutionMetadataV1,
    RevisionRefV1,
    SyncAckV1,
    SyncBatchV1,
    SyncEventV1,
    _parse_utc_iso,
    compute_event_fingerprint_v1,
    jcs_canonical_bytes,
    normalize_canonical_v1,
)
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import RevisionKind, SyncOperation, SyncResolutionStrategy

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
NAIVE = datetime(2026, 12, 22, 12, 0)

BASELINE = RevisionRefV1(RevisionKind.BASELINE, "ger-1", None, None, 0, 0, "aa")
EVENT = RevisionRefV1(RevisionKind.EVENT, "ger-1", "est-1", "ev-1", 3, 2, "bb")
CREATE = SyncEventV1(
    event_id="ev-1", protocol_version=1, sync_generation_id="ger-1", origin_device_id="est-1", sequence=1,
    entity_type="Member", entity_id="m-1", operation=SyncOperation.CREATE, base_version=0, new_version=1,
    base_state_hash=None, new_state_hash="aa", payload={"name": "Ana"}, event_fingerprint="ff", created_at_utc=NOW,
)
BATCH = SyncBatchV1(
    protocol_version=1, schema_version="024", app_version="0.9.4", batch_id="lote-1", sync_generation_id="ger-1",
    sender_device_id="est-1", origin_device_id="est-1", created_at_utc=NOW, first_sequence=1, last_sequence=2,
    events_count=2, events=(CREATE, dataclasses.replace(CREATE, event_id="ev-2", sequence=2)),
)
ACK = SyncAckV1(
    protocol_version=1, ack_id="ack-1", batch_id="lote-1", sync_generation_id="ger-1", responder_device_id="est-2",
    origin_device_id="est-1", acknowledged_custody_sequence=2, applied_contiguous_sequence=1,
    highest_seen_sequence=3, created_at_utc=NOW,
)
RESOLUTION = ResolutionMetadataV1.create("c-1", SyncResolutionStrategy.KEEP_LOCAL, [EVENT, BASELINE], 3, "cc")


def _refused(valid, message, **changes):
    with pytest.raises(ValidationError, match=message):
        dataclasses.replace(valid, **changes)


# --- Normalização canônica ------------------------------------------------------------------------

def test_canonical_form_does_not_depend_on_how_the_value_was_built():
    identifier = uuid.UUID("12345678-1234-4234-8234-1234567890AB")
    assert normalize_canonical_v1(identifier) == "12345678-1234-4234-8234-1234567890ab"
    assert normalize_canonical_v1(SyncOperation.CREATE) == SyncOperation.CREATE.value
    assert normalize_canonical_v1(date(2026, 12, 22)) == "2026-12-22"
    assert normalize_canonical_v1({"b", "a"}) == normalize_canonical_v1(frozenset(["a", "b"])) == ["a", "b"]
    assert normalize_canonical_v1("Jose\u0301") == "José"
    local = datetime(2026, 12, 22, 9, 0, tzinfo=timezone(timedelta(hours=-3)))
    assert normalize_canonical_v1(local) == normalize_canonical_v1(NOW)
    assert jcs_canonical_bytes({"b": 1, "a": (Decimal("1.50"), None, True)}) == b'{"a":["1.50",null,true],"b":1}'


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (2**53, "intervalo seguro"), (-(2**53), "intervalo seguro"), (1.5, "float"), (Decimal("NaN"), "não finito"),
        (NAIVE, "ingênuo"), ({1: "x"}, "não-string"), (object(), "Tipo desconhecido"),
    ],
)
def test_values_without_a_single_canonical_form_are_refused(value, message):
    with pytest.raises(ValidationError, match=message):
        normalize_canonical_v1(value)


# --- Revisões -------------------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("valid", "changes", "message"),
    [
        (BASELINE, {"sync_generation_id": ""}, "sync_generation_id"),
        (BASELINE, {"state_hash": ""}, "state_hash"),
        (BASELINE, {"origin_device_id": "est-1"}, "origin_device_id nulo"),
        (BASELINE, {"event_id": "ev-1"}, "event_id nulo"),
        (BASELINE, {"sequence": 1}, "igual a 0"),
        (BASELINE, {"entity_version": -1}, "negativo"),
        (EVENT, {"origin_device_id": None}, "origin_device_id não vazio"),
        (EVENT, {"event_id": ""}, "event_id não vazio"),
        (EVENT, {"sequence": 0}, "sequence >= 1"),
        (EVENT, {"entity_version": 0}, "entity_version >= 1"),
        (EVENT, {"revision_kind": "OUTRO"}, "desconhecido"),
    ],
)
def test_revision_reference_rules(valid, changes, message):
    _refused(valid, message, **changes)


def test_revision_and_resolution_survive_a_round_trip():
    for reference in (BASELINE, EVENT):
        assert RevisionRefV1.from_dict(reference.to_dict()) == reference
    assert ResolutionMetadataV1.from_dict(RESOLUTION.to_dict()) == RESOLUTION
    # A ordem em que as duas revisões são informadas não muda o resultado.
    assert ResolutionMetadataV1.create("c-1", SyncResolutionStrategy.KEEP_LOCAL, [BASELINE, EVENT], 3, "cc") == RESOLUTION


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"schema_version": 2}, "deve ser 1"),
        ({"conflict_id": ""}, "conflict_id"),
        ({"resolved_predecessors": (EVENT,)}, "exatamente 2"),
        ({"resolved_predecessors": (EVENT, EVENT)}, "duplicados"),
        ({"resolved_predecessors": RESOLUTION.resolved_predecessors[::-1]}, "ordenados"),
        ({"resolved_predecessors": (BASELINE, dataclasses.replace(EVENT, sync_generation_id="ger-2"))}, "mesma geração"),
        ({"resulting_entity_version": 0}, ">= 1"),
        ({"resulting_state_hash": ""}, "vazio"),
    ],
)
def test_resolution_metadata_rules(changes, message):
    _refused(RESOLUTION, message, **changes)


def test_resolution_needs_exactly_two_revisions():
    with pytest.raises(ValidationError, match="exatamente 2"):
        ResolutionMetadataV1.create("c-1", SyncResolutionStrategy.KEEP_LOCAL, [EVENT], 3, "cc")
    broken = {**RESOLUTION.to_dict(), "resolved_predecessors": [EVENT.to_dict()]}
    with pytest.raises(ValidationError, match="exatamente 2"):
        ResolutionMetadataV1.from_dict(broken)


# --- Eventos --------------------------------------------------------------------------------------

UPDATE = dataclasses.replace(CREATE, operation=SyncOperation.UPDATE, base_version=1, new_version=2, base_state_hash="aa")
RESOLVED = dataclasses.replace(
    UPDATE, operation=SyncOperation.RESOLUTION_UPDATE, resolution_metadata_json=RESOLUTION.canonical_json()
)


@pytest.mark.parametrize(
    ("valid", "changes", "message"),
    [
        (CREATE, {"protocol_version": 2}, "protocol_version == 1"),
        (CREATE, {"event_id": ""}, "não vazios"),
        (CREATE, {"sync_generation_id": ""}, "não vazios"),
        (CREATE, {"origin_device_id": ""}, "não vazios"),
        (CREATE, {"sequence": 0}, "sequence >= 1"),
        (CREATE, {"new_version": 0}, "new_version"),
        (CREATE, {"created_at_utc": NAIVE}, "timezone-aware"),
        (CREATE, {"base_state_hash": "aa"}, "CREATE v1 requer"),
        (UPDATE, {"base_version": 0}, "base_version >= 1"),
        (UPDATE, {"base_state_hash": None}, "base_state_hash"),
        (UPDATE, {"resolution_metadata_json": "{}"}, "não pode conter"),
        (UPDATE, {"operation": SyncOperation.DELETE, "base_state_hash": ""}, "DELETE v1 requer"),
        (RESOLVED, {"resolution_metadata_json": None}, "RESOLUTION_UPDATE v1 requer"),
        (RESOLVED, {"base_state_hash": None}, "RESOLUTION_UPDATE v1 requer"),
    ],
)
def test_event_rules_by_operation(valid, changes, message):
    _refused(valid, message, **changes)


def _fingerprint(resolution=None, created_at=NOW):
    return compute_event_fingerprint_v1(
        "ev-1", 1, "ger-1", "est-1", 1, "Member", "m-1", SyncOperation.CREATE, 0, 1, None, "aa", {"name": "Ana"},
        created_at, resolution,
    )


def test_fingerprint_is_the_same_for_equivalent_resolution_formats():
    expected = _fingerprint(RESOLUTION)
    assert expected == _fingerprint(RESOLUTION.to_dict()) == _fingerprint(RESOLUTION.canonical_json())
    assert expected != _fingerprint(None)


@pytest.mark.parametrize(
    ("resolution", "created_at", "message"),
    [("{", NOW, "JSON válido"), (["x"], NOW, "Tipo inválido"), (None, NAIVE, "timezone-aware")],
)
def test_fingerprint_refuses_what_it_cannot_represent(resolution, created_at, message):
    with pytest.raises(ValidationError, match=message):
        _fingerprint(resolution, created_at)


def test_received_timestamps_need_a_timezone():
    assert _parse_utc_iso(NOW) == _parse_utc_iso("2026-12-22T12:00:00Z") == _parse_utc_iso("2026-12-22T09:00:00-03:00")
    for value in (NAIVE, "", "  ", None, 5, "ontem", "2026-12-22T12:00:00"):
        with pytest.raises(ValidationError):
            _parse_utc_iso(value)


# --- Lotes e confirmações -------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"protocol_version": 2}, "protocol_version == 1"),
        ({"batch_id": ""}, "requer batch_id"),
        ({"sender_device_id": ""}, "requer batch_id"),
        ({"events_count": 3}, "diverge de len"),
        ({"created_at_utc": NAIVE}, "timezone-aware"),
        ({"events": BATCH.events[::-1]}, "estritamente crescente"),
        ({"events": (CREATE, CREATE)}, "estritamente crescente"),
        ({"last_sequence": 5}, "divergem dos eventos"),
        ({"sync_generation_id": "ger-2"}, "mesma sync_generation_id"),
        ({"origin_device_id": "est-9"}, "mesmo origin_device_id"),
    ],
)
def test_batch_rules(changes, message):
    _refused(BATCH, message, **changes)


def test_batch_round_trip_and_malformed_event_list():
    assert SyncBatchV1.from_dict(BATCH.to_dict()) == BATCH
    empty = dataclasses.replace(BATCH, events=(), events_count=0, first_sequence=0, last_sequence=0)
    assert empty.events == ()
    with pytest.raises(ValidationError, match="lista"):
        SyncBatchV1.from_dict({**BATCH.to_dict(), "events": {"0": CREATE.to_dict()}})


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"protocol_version": 2}, "protocol_version == 1"),
        ({"ack_id": ""}, "não vazios"),
        ({"applied_contiguous_sequence": 3}, "."),
        ({"highest_seen_sequence": 1}, "."),
        ({"created_at_utc": NAIVE}, "timezone-aware"),
    ],
)
def test_acknowledgement_rules(changes, message):
    _refused(ACK, message, **changes)
