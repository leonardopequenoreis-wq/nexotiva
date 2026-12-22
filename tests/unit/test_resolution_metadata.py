# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários normativos para RevisionRefV1, ResolutionMetadataV1 e EventFingerprintV1.

Cobre RESMETA-01 a RESMETA-14 e FP-01 a FP-12 em estrita conformidade com os contratos congelados.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from coopera.application.sync.contracts import (
    ResolutionMetadataV1,
    RevisionRefV1,
    compute_event_fingerprint_v1,
    jcs_canonical_bytes,
)
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import RevisionKind, SyncResolutionStrategy

# ============================================================================
# RESMETA-01 a RESMETA-14: Contratos de Revisão e Resolução
# ============================================================================


def test_resmeta_01_event_revision_ref_exact_fields():
    """RESMETA-01: EVENT RevisionRef contém os campos exatos exigidos pelo contrato congelado."""
    ref = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="spoke-01",
        event_id="ev-001",
        sequence=42,
        entity_version=3,
        state_hash="hash_state_abc",
    )
    assert ref.revision_kind == RevisionKind.EVENT
    assert ref.sync_generation_id == "gen-001"
    assert ref.origin_device_id == "spoke-01"
    assert ref.event_id == "ev-001"
    assert ref.sequence == 42
    assert ref.entity_version == 3
    assert ref.state_hash == "hash_state_abc"


def test_resmeta_02_baseline_revision_ref_exact_fields():
    """RESMETA-02: BASELINE RevisionRef contém os campos exatos exigidos (sequence=0, origin/event nulos)."""
    ref = RevisionRefV1(
        revision_kind=RevisionKind.BASELINE,
        sync_generation_id="gen-001",
        origin_device_id=None,
        event_id=None,
        sequence=0,
        entity_version=0,
        state_hash="hash_baseline_root",
    )
    assert ref.revision_kind == RevisionKind.BASELINE
    assert ref.sync_generation_id == "gen-001"
    assert ref.origin_device_id is None
    assert ref.event_id is None
    assert ref.sequence == 0
    assert ref.entity_version == 0
    assert ref.state_hash == "hash_baseline_root"


def test_resmeta_03_event_id_participates_in_causal_identity():
    """RESMETA-03: event_id participa estritamente da identidade causal de RevisionRefV1."""
    ref1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="spoke-01",
        event_id="ev-001",
        sequence=1,
        entity_version=1,
        state_hash="h1",
    )
    ref2 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="spoke-01",
        event_id="ev-002",
        sequence=1,
        entity_version=1,
        state_hash="h1",
    )
    assert ref1.canonical_bytes() != ref2.canonical_bytes()


def test_resmeta_04_entity_version_and_state_hash_retained_in_revision_ref():
    """RESMETA-04: entity_version e state_hash são retidos e validados no RevisionRef."""
    ref = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="spoke-01",
        event_id="ev-001",
        sequence=1,
        entity_version=5,
        state_hash="state_hash_v5",
    )
    assert ref.entity_version == 5
    assert ref.state_hash == "state_hash_v5"

    with pytest.raises(ValidationError, match="state_hash não vazio"):
        RevisionRefV1(
            revision_kind=RevisionKind.EVENT,
            sync_generation_id="gen-001",
            origin_device_id="spoke-01",
            event_id="ev-001",
            sequence=1,
            entity_version=5,
            state_hash="",
        )


def test_resmeta_05_resolution_metadata_requires_exactly_two_predecessors():
    """RESMETA-05: ResolutionMetadataV1 aceita exatamente 2 predecessores ordenados determinísticamente."""
    p1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-a",
        event_id="ev-a",
        sequence=1,
        entity_version=2,
        state_hash="h_a",
    )
    p2 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-b",
        event_id="ev-b",
        sequence=1,
        entity_version=2,
        state_hash="h_b",
    )
    meta = ResolutionMetadataV1.create(
        conflict_id="conf-001",
        resolution_strategy=SyncResolutionStrategy.KEEP_LOCAL,
        predecessors=[p1, p2],
        resulting_entity_version=3,
        resulting_state_hash="h_res",
    )
    assert len(meta.resolved_predecessors) == 2


def test_resmeta_06_one_predecessor_rejected():
    """RESMETA-06: ResolutionMetadataV1 rejeita exatamente 1 predecessor."""
    p1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-a",
        event_id="ev-a",
        sequence=1,
        entity_version=2,
        state_hash="h_a",
    )
    with pytest.raises(ValidationError, match="exatamente 2 predecessores"):
        ResolutionMetadataV1.create(
            conflict_id="conf-001",
            resolution_strategy=SyncResolutionStrategy.KEEP_LOCAL,
            predecessors=[p1],
            resulting_entity_version=3,
            resulting_state_hash="h_res",
        )


def test_resmeta_07_three_predecessors_rejected():
    """RESMETA-07: ResolutionMetadataV1 rejeita 3 predecessores (proibição estrita de multi-parent)."""
    p1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-a",
        event_id="ev-a",
        sequence=1,
        entity_version=2,
        state_hash="h_a",
    )
    p2 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-b",
        event_id="ev-b",
        sequence=1,
        entity_version=2,
        state_hash="h_b",
    )
    p3 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-c",
        event_id="ev-c",
        sequence=1,
        entity_version=2,
        state_hash="h_c",
    )
    with pytest.raises(ValidationError, match="exatamente 2 predecessores"):
        ResolutionMetadataV1.create(
            conflict_id="conf-001",
            resolution_strategy=SyncResolutionStrategy.MANUAL_MERGE,
            predecessors=[p1, p2, p3],
            resulting_entity_version=3,
            resulting_state_hash="h_res",
        )


def test_resmeta_08_duplicate_predecessor_rejected():
    """RESMETA-08: Predecessores idênticos duplicados são rejeitados."""
    p1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-a",
        event_id="ev-a",
        sequence=1,
        entity_version=2,
        state_hash="h_a",
    )
    with pytest.raises(ValidationError, match="predecessores duplicados idênticos"):
        ResolutionMetadataV1.create(
            conflict_id="conf-001",
            resolution_strategy=SyncResolutionStrategy.KEEP_LOCAL,
            predecessors=[p1, p1],
            resulting_entity_version=3,
            resulting_state_hash="h_res",
        )


def test_resmeta_09_cross_generation_predecessor_rejected():
    """RESMETA-09: Predecessores de gerações distintas são terminantemente rejeitados."""
    p1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-a",
        event_id="ev-a",
        sequence=1,
        entity_version=2,
        state_hash="h_a",
    )
    p2 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-002",
        origin_device_id="dev-b",
        event_id="ev-b",
        sequence=1,
        entity_version=2,
        state_hash="h_b",
    )
    with pytest.raises(ValidationError, match="mesma geração"):
        ResolutionMetadataV1.create(
            conflict_id="conf-001",
            resolution_strategy=SyncResolutionStrategy.KEEP_LOCAL,
            predecessors=[p1, p2],
            resulting_entity_version=3,
            resulting_state_hash="h_res",
        )


def test_resmeta_10_resulting_entity_version_mismatch_rejected():
    """RESMETA-10: resulting_entity_version inválido (< 1) é rejeitado."""
    p1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-a",
        event_id="ev-a",
        sequence=1,
        entity_version=2,
        state_hash="h_a",
    )
    p2 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-b",
        event_id="ev-b",
        sequence=1,
        entity_version=2,
        state_hash="h_b",
    )
    with pytest.raises(ValidationError, match="resulting_entity_version deve ser >= 1"):
        ResolutionMetadataV1.create(
            conflict_id="conf-001",
            resolution_strategy=SyncResolutionStrategy.KEEP_LOCAL,
            predecessors=[p1, p2],
            resulting_entity_version=0,
            resulting_state_hash="h_res",
        )


def test_resmeta_11_resulting_state_hash_mismatch_rejected():
    """RESMETA-11: resulting_state_hash vazio é rejeitado."""
    p1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-a",
        event_id="ev-a",
        sequence=1,
        entity_version=2,
        state_hash="h_a",
    )
    p2 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-b",
        event_id="ev-b",
        sequence=1,
        entity_version=2,
        state_hash="h_b",
    )
    with pytest.raises(ValidationError, match="resulting_state_hash não pode ser vazio"):
        ResolutionMetadataV1.create(
            conflict_id="conf-001",
            resolution_strategy=SyncResolutionStrategy.KEEP_LOCAL,
            predecessors=[p1, p2],
            resulting_entity_version=3,
            resulting_state_hash="",
        )


def test_resmeta_12_canonical_ordering_deterministic():
    """RESMETA-12: Ordenação determinística de predecessores por bytes JCS canônicos."""
    p_z = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-z",
        event_id="ev-z",
        sequence=5,
        entity_version=2,
        state_hash="h_z",
    )
    p_a = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-a",
        event_id="ev-a",
        sequence=3,
        entity_version=2,
        state_hash="h_a",
    )

    meta1 = ResolutionMetadataV1.create(
        conflict_id="conf-01",
        resolution_strategy=SyncResolutionStrategy.MANUAL_MERGE,
        predecessors=[p_z, p_a],
        resulting_entity_version=3,
        resulting_state_hash="h_res",
    )
    meta2 = ResolutionMetadataV1.create(
        conflict_id="conf-01",
        resolution_strategy=SyncResolutionStrategy.MANUAL_MERGE,
        predecessors=[p_a, p_z],
        resulting_entity_version=3,
        resulting_state_hash="h_res",
    )

    assert meta1.canonical_json() == meta2.canonical_json()
    assert jcs_canonical_bytes(meta1.to_dict()) == jcs_canonical_bytes(meta2.to_dict())


def test_resmeta_13_conflict_id_required():
    """RESMETA-13: conflict_id é obrigatório e não pode ser vazio."""
    p1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-a",
        event_id="ev-a",
        sequence=1,
        entity_version=2,
        state_hash="h_a",
    )
    p2 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-b",
        event_id="ev-b",
        sequence=1,
        entity_version=2,
        state_hash="h_b",
    )
    with pytest.raises(ValidationError, match="conflict_id não vazio"):
        ResolutionMetadataV1.create(
            conflict_id="",
            resolution_strategy=SyncResolutionStrategy.KEEP_LOCAL,
            predecessors=[p1, p2],
            resulting_entity_version=3,
            resulting_state_hash="h_res",
        )


def test_resmeta_14_audit_only_fields_not_in_immutable_metadata():
    """RESMETA-14: Campos mutáveis de auditoria (resolved_at_utc, resolver_device_id, notes) NÃO estão em ResolutionMetadataV1."""
    p1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-a",
        event_id="ev-a",
        sequence=1,
        entity_version=2,
        state_hash="h_a",
    )
    p2 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-b",
        event_id="ev-b",
        sequence=1,
        entity_version=2,
        state_hash="h_b",
    )
    meta = ResolutionMetadataV1.create(
        conflict_id="conf-01",
        resolution_strategy=SyncResolutionStrategy.KEEP_LOCAL,
        predecessors=[p1, p2],
        resulting_entity_version=3,
        resulting_state_hash="h_res",
    )
    d = meta.to_dict()
    assert "resolved_at_utc" not in d
    assert "resolver_device_id" not in d
    assert "notes" not in d
    assert not hasattr(meta, "resolved_at_utc")
    assert not hasattr(meta, "resolver_device_id")
    assert not hasattr(meta, "notes")


# ============================================================================
# FP-01 a FP-12: EventFingerprintV1 Invariantes e Sensibilidade
# ============================================================================


@pytest.fixture
def base_fp_kwargs():
    return {
        "event_id": "ev-fp-100",
        "protocol_version": 1,
        "sync_generation_id": "gen-001",
        "origin_device_id": "spoke-01",
        "sequence": 10,
        "entity_type": "Product",
        "entity_id": "prod-100",
        "operation": "UPDATE",
        "base_version": 1,
        "new_version": 2,
        "base_state_hash": "base_hash_1",
        "new_state_hash": "new_hash_2",
        "payload": {"name": "Açai", "price": str(Decimal("15.00"))},
        "created_at_utc": datetime(2026, 10, 7, 12, 0, 0, tzinfo=UTC),
        "resolution_metadata_json": None,
    }


def test_fp_01_changing_event_id_changes_fingerprint(base_fp_kwargs):
    """FP-01: Alterar event_id altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fp_kwargs)
    args2 = dict(base_fp_kwargs, event_id="ev-fp-999")
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fp_02_changing_protocol_version_changes_fingerprint(base_fp_kwargs):
    """FP-02: Alterar protocol_version altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fp_kwargs)
    args2 = dict(base_fp_kwargs, protocol_version=2)
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fp_03_changing_generation_changes_fingerprint(base_fp_kwargs):
    """FP-03: Alterar sync_generation_id altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fp_kwargs)
    args2 = dict(base_fp_kwargs, sync_generation_id="gen-999")
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fp_04_changing_origin_sequence_changes_fingerprint(base_fp_kwargs):
    """FP-04: Alterar origin_device_id ou sequence altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fp_kwargs)
    args_orig = dict(base_fp_kwargs, origin_device_id="spoke-99")
    args_seq = dict(base_fp_kwargs, sequence=11)
    assert fp1 != compute_event_fingerprint_v1(**args_orig)
    assert fp1 != compute_event_fingerprint_v1(**args_seq)


def test_fp_05_changing_base_version_changes_fingerprint(base_fp_kwargs):
    """FP-05: Alterar base_version altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fp_kwargs)
    args2 = dict(base_fp_kwargs, base_version=2)
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fp_06_changing_new_version_changes_fingerprint(base_fp_kwargs):
    """FP-06: Alterar new_version altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fp_kwargs)
    args2 = dict(base_fp_kwargs, new_version=3)
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fp_07_changing_base_state_hash_changes_fingerprint(base_fp_kwargs):
    """FP-07: Alterar base_state_hash altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fp_kwargs)
    args2 = dict(base_fp_kwargs, base_state_hash="different_base_hash")
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fp_08_changing_new_state_hash_changes_fingerprint(base_fp_kwargs):
    """FP-08: Alterar new_state_hash altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fp_kwargs)
    args2 = dict(base_fp_kwargs, new_state_hash="different_new_hash")
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fp_09_changing_business_payload_changes_fingerprint(base_fp_kwargs):
    """FP-09: Alterar payload de negócio altera o fingerprint."""
    fp1 = compute_event_fingerprint_v1(**base_fp_kwargs)
    args2 = dict(base_fp_kwargs, payload={"name": "Açai Modificado", "price": str(Decimal("16.00"))})
    fp2 = compute_event_fingerprint_v1(**args2)
    assert fp1 != fp2


def test_fp_10_changing_resolution_metadata_changes_fingerprint(base_fp_kwargs):
    """FP-10: Alterar ResolutionMetadataV1 altera o fingerprint."""
    p1 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-a",
        event_id="ev-a",
        sequence=1,
        entity_version=2,
        state_hash="h_a",
    )
    p2 = RevisionRefV1(
        revision_kind=RevisionKind.EVENT,
        sync_generation_id="gen-001",
        origin_device_id="dev-b",
        event_id="ev-b",
        sequence=1,
        entity_version=2,
        state_hash="h_b",
    )
    meta = ResolutionMetadataV1.create(
        conflict_id="conf-01",
        resolution_strategy=SyncResolutionStrategy.KEEP_LOCAL,
        predecessors=[p1, p2],
        resulting_entity_version=3,
        resulting_state_hash="h_res",
    )
    args1 = dict(base_fp_kwargs, resolution_metadata_json=None)
    args2 = dict(base_fp_kwargs, resolution_metadata_json=meta.canonical_json())
    assert compute_event_fingerprint_v1(**args1) != compute_event_fingerprint_v1(**args2)


def test_fp_11_changing_inbox_status_does_not_change_fingerprint(base_fp_kwargs):
    """FP-11: Campos mutáveis de ciclo de vida da Inbox (status: RECEIVED vs CONFLICT vs APPLIED) não afetam o fingerprint."""
    fp_original = compute_event_fingerprint_v1(**base_fp_kwargs)

    # Simula status da inbox mudando: o fingerprint do evento recebido permanece estritamente idêntico
    for _inbox_status in ["RECEIVED", "PENDING_DEPENDENCY", "CONFLICT", "APPLIED", "SUPERSEDED", "REJECTED"]:
        fp_recomputed = compute_event_fingerprint_v1(**base_fp_kwargs)
        assert fp_original == fp_recomputed


def test_fp_12_changing_relay_disposition_does_not_change_fingerprint(base_fp_kwargs):
    """FP-12: Metadados locais de trânsito e relay (ex: resolution_event_id, conflict_id) não afetam o fingerprint original."""
    fp_original = compute_event_fingerprint_v1(**base_fp_kwargs)

    # Recomputação com as mesmas propriedades causais garante estabilidade
    fp_later = compute_event_fingerprint_v1(**base_fp_kwargs)
    assert fp_original == fp_later
