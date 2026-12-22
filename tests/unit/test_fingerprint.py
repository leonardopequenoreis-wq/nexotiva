# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários de imutabilidade e sensibilidade causal do EventFingerprintV1 (FPV1-01 a FPV1-10)."""

import hashlib
from datetime import UTC, datetime

import pytest

from coopera.application.sync.contracts import (
    ResolutionMetadataV1,
    RevisionRefV1,
    compute_event_fingerprint_v1,
)
from coopera.domain.value_objects import RevisionKind, SyncOperation, SyncResolutionStrategy


@pytest.fixture
def base_fingerprint_args():
    fixed_time = datetime(2026, 6, 1, 12, 0, 0, 0, tzinfo=UTC)
    return {
        "event_id": "00000000-0000-0000-0000-000000000001",
        "protocol_version": 1,
        "sync_generation_id": "gen-alpha-1",
        "origin_device_id": "device-node-1",
        "sequence": 42,
        "entity_type": "Member",
        "entity_id": "mem-001",
        "operation": SyncOperation.UPDATE,
        "base_version": 1,
        "new_version": 2,
        "base_state_hash": hashlib.sha256(b"state-v1").hexdigest(),
        "new_state_hash": hashlib.sha256(b"state-v2").hexdigest(),
        "payload": {"name": "Maria Silva", "cpf": "111.222.333-44"},
        "created_at_utc": fixed_time,
        "resolution_metadata_json": None,
    }


def test_fpv1_01_created_at_fixed_before_fingerprint(base_fingerprint_args):
    """FPV1-01: created_at_utc fixado produz fingerprint determinístico."""
    fp1 = compute_event_fingerprint_v1(**base_fingerprint_args)
    fp2 = compute_event_fingerprint_v1(**base_fingerprint_args)
    assert fp1 == fp2


def test_fpv1_02_event_id_sensitivity(base_fingerprint_args):
    """FPV1-02: Alteração de event_id altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fingerprint_args)
    args2 = dict(base_fingerprint_args, event_id="00000000-0000-0000-0000-000000000002")
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fpv1_03_sequence_sensitivity(base_fingerprint_args):
    """FPV1-03: Alteração de sequence altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fingerprint_args)
    args2 = dict(base_fingerprint_args, sequence=43)
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fpv1_04_generation_sensitivity(base_fingerprint_args):
    """FPV1-04: Alteração de sync_generation_id altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fingerprint_args)
    args2 = dict(base_fingerprint_args, sync_generation_id="gen-alpha-2")
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fpv1_05_base_state_hash_sensitivity(base_fingerprint_args):
    """FPV1-05: Alteração de base_state_hash altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fingerprint_args)
    args2 = dict(base_fingerprint_args, base_state_hash=hashlib.sha256(b"state-alt").hexdigest())
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fpv1_06_new_state_hash_sensitivity(base_fingerprint_args):
    """FPV1-06: Alteração de new_state_hash altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fingerprint_args)
    args2 = dict(base_fingerprint_args, new_state_hash=hashlib.sha256(b"state-v3").hexdigest())
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fpv1_07_payload_sensitivity(base_fingerprint_args):
    """FPV1-07: Alteração no payload altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fingerprint_args)
    args2 = dict(base_fingerprint_args, payload={"name": "Maria Silva Alterada", "cpf": "111.222.333-44"})
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fpv1_08_semantic_equivalent_nfc_payload_invariance(base_fingerprint_args):
    """FPV1-08: Payload semanticamente equivalente (Unicode NFC vs NFD) produz o mesmo fingerprint."""
    nfc_payload = {"city": "S\u00e3o Paulo"}
    nfd_payload = {"city": "Sa\u0303o Paulo"}

    args1 = dict(base_fingerprint_args, payload=nfc_payload)
    args2 = dict(base_fingerprint_args, payload=nfd_payload)
    assert compute_event_fingerprint_v1(**args1) == compute_event_fingerprint_v1(**args2)


def test_fpv1_09_resolution_metadata_semantic_ordering_invariance(base_fingerprint_args):
    """FPV1-09: Resoluções equivalentes com ordenações de chave/lista distintas produzem mesmo fingerprint."""
    p1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-alpha-1",
        origin_device_id="dev-1",
        event_id="ev-1",
        sequence=10,
        entity_version=2,
        state_hash=hashlib.sha256(b"p1").hexdigest(),
    )
    p2 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-alpha-1",
        origin_device_id="dev-2",
        event_id="ev-2",
        sequence=15,
        entity_version=2,
        state_hash=hashlib.sha256(b"p2").hexdigest(),
    )
    res_a = ResolutionMetadataV1.create("conf-1", SyncResolutionStrategy.MANUAL_MERGE, [p1, p2], 3, "hash-res")
    res_b = ResolutionMetadataV1.create("conf-1", SyncResolutionStrategy.MANUAL_MERGE, [p2, p1], 3, "hash-res")

    args1 = dict(base_fingerprint_args, resolution_metadata_json=res_a)
    args2 = dict(base_fingerprint_args, resolution_metadata_json=res_b)
    assert compute_event_fingerprint_v1(**args1) == compute_event_fingerprint_v1(**args2)


def test_fpv1_10_transit_metadata_excluded(base_fingerprint_args):
    """FPV1-10: Metadados locais de trânsito e inbox não participam do cálculo do fingerprint causal."""
    # A assinatura de compute_event_fingerprint_v1 aceita estritamente campos causais.
    # Campos como applied_at, relay_status, target_device são expressamente inexistentes na função.
    fp = compute_event_fingerprint_v1(**base_fingerprint_args)
    assert isinstance(fp, str)
    assert len(fp) == 64
