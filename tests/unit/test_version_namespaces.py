# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para discriminação e proteção de namespaces de versão (VER-01 a VER-04)."""

import pytest

from coopera.application.sync.versioning import (
    ArtifactClassification,
    assert_causal_ingestion_supported,
    classify_sync_artifact,
)


def test_ver_01_legacy_batch_with_protocol_version_1_classified_unsupported():
    """VER-01: Arquivo JSON de SyncBatch v0.8 contendo protocol_version=1 é classificado como LEGACY_EXPORT_ARTIFACT_UNSUPPORTED."""
    legacy_payload = {
        "protocol_version": 1,  # Formato de exportação do v0.8!
        "schema_version": "006_sync_tracking",
        "app_version": "0.8.0",
        "source_device_id": "dev-legacy-1",
        "first_sequence": 1,
        "last_sequence": 5,
        "events_count": 5,
        "events": [],
    }
    classification = classify_sync_artifact(legacy_payload)
    assert classification == ArtifactClassification.LEGACY_EXPORT_ARTIFACT_UNSUPPORTED


def test_ver_02_legacy_artifact_fails_closed_in_ingestion_guard():
    """VER-02: Tentativa de ingestão causal de artefato legado v0.8 falha fechada com erro explícito."""
    legacy_payload = {
        "protocol_version": 1,
        "source_device_id": "dev-legacy-1",
        "events": [],
    }
    with pytest.raises(ValueError, match="LEGACY_EXPORT_ARTIFACT_UNSUPPORTED"):
        assert_causal_ingestion_supported(legacy_payload)


def test_ver_03_genuine_v09_causal_package_classification():
    """VER-03: Pacote genuíno com envelope v0.9 é classificado como V09_CAUSAL_PACKAGE."""
    v09_package = {
        "package_protocol_version": 1,
        "event_protocol_version": 1,
        "sync_generation_id": "gen-v09-uuid",
        "origin_device_id": "spoke-01",
        "baseline_state_hash": "sha256_hash_abc",
        "events": [],
    }
    classification = classify_sync_artifact(v09_package)
    assert classification == ArtifactClassification.V09_CAUSAL_PACKAGE


def test_ver_04_invalid_and_corrupt_artifacts_rejected():
    """VER-04: Envelopes malformados, tipos inválidos ou sem campos essenciais são classificados como INVALID_ARTIFACT."""
    assert classify_sync_artifact("string_invalida") == ArtifactClassification.INVALID_ARTIFACT  # type: ignore[arg-type]
    assert classify_sync_artifact({}) == ArtifactClassification.INVALID_ARTIFACT
    assert classify_sync_artifact({"unknown": 123}) == ArtifactClassification.INVALID_ARTIFACT

    with pytest.raises(ValueError, match="Pacote inválido ou não suportado"):
        assert_causal_ingestion_supported({"bad": True})
