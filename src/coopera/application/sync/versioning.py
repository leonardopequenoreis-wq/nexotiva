# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Classificação e discriminação estrita de namespaces de versão de artefatos de sincronização."""

from enum import Enum
from typing import Any


class ArtifactClassification(str, Enum):
    """Classificação estrita de artefatos de sincronização recebidos."""
    V09_CAUSAL_PACKAGE = "V09_CAUSAL_PACKAGE"
    LEGACY_EXPORT_ARTIFACT_UNSUPPORTED = "LEGACY_EXPORT_ARTIFACT_UNSUPPORTED"
    INVALID_ARTIFACT = "INVALID_ARTIFACT"


def classify_sync_artifact(data: dict[str, Any]) -> ArtifactClassification:
    """Discrimina envelopes legados v0.8 de pacotes causais v0.9 autenticados.

    Regra estrita de segurança:
    A presença do inteiro protocol_version=1 em arquivos legados v0.8 (SyncBatch)
    NUNCA deve ser interpretada como um pacote causal v0.9 SyncEventV1.
    """
    if not isinstance(data, dict):
        return ArtifactClassification.INVALID_ARTIFACT

    # 1. Detecção de lote de exportação legado (v0.8 SyncBatch)
    schema_ver = data.get("schema_version")
    if schema_ver in ("006_sync_tracking", "005_sync_outbox"):
        return ArtifactClassification.LEGACY_EXPORT_ARTIFACT_UNSUPPORTED

    # Se possui campo 'protocol_version' mas carece de campos causais v0.9 obrigatórios
    has_generation = "sync_generation_id" in data or "generation_id" in data
    has_state_hash = "baseline_state_hash" in data or "new_state_hash" in data

    if data.get("protocol_version") == 1 and not (has_generation and has_state_hash):
        return ArtifactClassification.LEGACY_EXPORT_ARTIFACT_UNSUPPORTED

    # 2. Validação de pacote v0.9 genuíno
    if (
        data.get("package_protocol_version") == 1
        and data.get("event_protocol_version") == 1
        and has_generation
    ):
        return ArtifactClassification.V09_CAUSAL_PACKAGE

    return ArtifactClassification.INVALID_ARTIFACT


def assert_causal_ingestion_supported(data: dict[str, Any]) -> None:
    """Lança exceção fail-closed se o artefato não for um pacote v0.9 suportado."""
    classification = classify_sync_artifact(data)
    if classification == ArtifactClassification.LEGACY_EXPORT_ARTIFACT_UNSUPPORTED:
        raise ValueError(
            "Artefato de exportação legado v0.8 detectado (LEGACY_EXPORT_ARTIFACT_UNSUPPORTED). "
            "Arquivos de exportação pré-v0.9 não podem ser ingeridos como histórico causal v0.9."
        )
    if classification != ArtifactClassification.V09_CAUSAL_PACKAGE:
        raise ValueError(f"Pacote inválido ou não suportado para ingestão causal: {classification}")
