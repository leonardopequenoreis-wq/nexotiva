# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import hashlib
import json
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

import rfc8785

from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import RevisionKind, SyncOperation, SyncResolutionStrategy


@dataclass(frozen=True)
class SyncEvent:
    """Representação imutável de uma mutação atômica em entidade sincronizável."""

    event_id: str             # Identificador UUID v4 único deste evento de replicação
    source_device_id: str     # Identificador estável do dispositivo que originou a alteração
    sequence: int             # Número sequencial monotônico para o par (source_device_id, sequence)
    entity_type: str          # Nome canônico da entidade (ex: 'Member', 'Product')
    entity_id: str            # Identificador UUID v4 da entidade de negócio afetada
    operation: SyncOperation  # Tipo da operação
    base_version: int         # Versão que o emissor conhecia antes da alteração (detecção de concorrência)
    new_version: int          # Nova versão resultante da entidade
    payload: dict[str, Any]   # Dados projetados estritamente conforme allowlist
    created_at_utc: datetime  # Timestamp UTC de geração do evento

    @classmethod
    def create(
        cls,
        source_device_id: str,
        sequence: int,
        entity_type: str,
        entity_id: str,
        operation: SyncOperation,
        base_version: int,
        new_version: int,
        payload: dict[str, Any],
        event_id: str | None = None,
        created_at_utc: datetime | None = None,
    ) -> "SyncEvent":
        """Factory method para criação de novos eventos."""
        return cls(
            event_id=event_id or str(uuid.uuid4()),
            source_device_id=source_device_id,
            sequence=sequence,
            entity_type=entity_type,
            entity_id=entity_id,
            operation=operation,
            base_version=base_version,
            new_version=new_version,
            payload=payload,
            created_at_utc=created_at_utc or datetime.now(UTC),
        )


@dataclass(frozen=True)
class SyncBatch:
    """Envelope canônico de intercâmbio contendo um conjunto sequencial de eventos."""

    protocol_version: int          # Versão da especificação do protocolo (ex: 1)
    schema_version: str            # Versão do schema de banco compatível (ex: '006_sync_tracking')
    app_version: str               # Versão semântica do binário COOPERA (ex: '0.8.0')
    batch_id: str                  # UUID v4 único do lote exportado
    source_device_id: str          # Dispositivo que exportou o lote
    created_at_utc: datetime       # Timestamp de geração do lote
    first_sequence: int            # Menor sequência incluída
    last_sequence: int             # Maior sequência incluída
    events_count: int              # Quantidade de eventos presentes
    events: tuple[SyncEvent, ...]  # Tupla imutável de eventos ordenados


def detect_concurrency_conflict(current_local_version: int, event_base_version: int) -> bool:
    """Verifica se existe conflito concorrente entre o estado local e o evento recebido.

    Retorna True se houver conflito (versões divergentes), ou False se a mutação puder ser aplicada.
    """
    return current_local_version != event_base_version


# ============================================================================
# Protocolo COOPERA v0.9 — Contratos Imutáveis e Revisões Causais
# ============================================================================



def normalize_canonical_v1(value: Any) -> Any:
    """Normaliza recursivamente tipos de domínio para primitivos JSON estritamente compatíveis com RFC 8785."""
    if value is None:
        return None

    if isinstance(value, bool):
        return value

    if isinstance(value, int):
        if not (-9007199254740991 <= value <= 9007199254740991):
            raise ValidationError(f"Inteiro fora do intervalo seguro permitido pela RFC 8785: {value}")
        return value

    if isinstance(value, float):
        raise ValidationError(f"Tipo float ({value}) proibido em normalização canônica v0.9.")

    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)

    if isinstance(value, uuid.UUID):
        return str(value).lower()

    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValidationError("Decimal não finito rejeitado em normalização canônica.")
        return f"{value:f}"

    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValidationError("Datetime ingênuo (naive) rejeitado em normalização canônica v0.9.")
        dt_utc = value.astimezone(UTC)
        return dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    if isinstance(value, date):
        return value.isoformat()

    if isinstance(value, Enum):
        return normalize_canonical_v1(value.value)

    if isinstance(value, (list, tuple)):
        return [normalize_canonical_v1(item) for item in value]

    if isinstance(value, (set, frozenset)):
        norm_members = [normalize_canonical_v1(item) for item in value]
        return sorted(norm_members, key=lambda m: rfc8785.dumps(m))

    if isinstance(value, dict):
        norm_dict: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValidationError(f"Chave de dicionário não-string ({type(k)}) rejeitada.")
            norm_k = unicodedata.normalize("NFC", k)
            norm_dict[norm_k] = normalize_canonical_v1(v)
        return norm_dict

    raise ValidationError(f"Tipo desconhecido ({type(value)}) rejeitado em normalização canônica v0.9.")


def jcs_canonical_bytes(obj: Any) -> bytes:
    """Serialização canônica determinística RFC 8785 (JCS) em bytes UTF-8 com normalização v1.

    S14 (Inc 158): estrutura aninhada a ponto de estourar a recursão (manifesto ainda não
    autenticado, por exemplo) vira ``ValidationError``, nunca ``RecursionError`` cru.
    """
    try:
        return rfc8785.dumps(normalize_canonical_v1(obj))
    except RecursionError as exc:
        raise ValidationError("Estrutura de dados aninhada demais: arquivo malformado ou adulterado.") from exc


@dataclass(frozen=True)
class RevisionRefV1:
    """Referência causal de revisão delimitada por geração (RevisionRefV1)."""

    revision_kind: RevisionKind
    sync_generation_id: str
    origin_device_id: str | None
    event_id: str | None
    sequence: int
    entity_version: int
    state_hash: str

    def __post_init__(self) -> None:
        if not self.sync_generation_id:
            raise ValidationError("RevisionRefV1 requer sync_generation_id não vazio.")
        if not self.state_hash:
            raise ValidationError("RevisionRefV1 requer state_hash não vazio.")

        kind = self.revision_kind.value if hasattr(self.revision_kind, "value") else str(self.revision_kind)
        if kind == RevisionKind.BASELINE.value:
            if self.origin_device_id is not None:
                raise ValidationError("BASELINE RevisionRef deve conter origin_device_id nulo.")
            if self.event_id is not None:
                raise ValidationError("BASELINE RevisionRef deve conter event_id nulo.")
            if self.sequence != 0:
                raise ValidationError("BASELINE RevisionRef deve conter sequence estritamente igual a 0.")
            if self.entity_version < 0:
                raise ValidationError("BASELINE RevisionRef não pode conter entity_version negativo.")
        elif kind == RevisionKind.EVENT.value:
            if not self.origin_device_id:
                raise ValidationError("EVENT RevisionRef requer origin_device_id não vazio.")
            if not self.event_id:
                raise ValidationError("EVENT RevisionRef requer event_id não vazio.")
            if self.sequence < 1:
                raise ValidationError("EVENT RevisionRef requer sequence >= 1.")
            if self.entity_version < 1:
                raise ValidationError("EVENT RevisionRef requer entity_version >= 1.")
        else:
            raise ValidationError(f"revision_kind desconhecido: {self.revision_kind}")

    def to_dict(self) -> dict[str, Any]:
        kind = self.revision_kind.value if hasattr(self.revision_kind, "value") else str(self.revision_kind)
        return {
            "revision_kind": kind,
            "sync_generation_id": self.sync_generation_id,
            "origin_device_id": self.origin_device_id,
            "event_id": self.event_id,
            "sequence": self.sequence,
            "entity_version": self.entity_version,
            "state_hash": self.state_hash,
        }

    def canonical_bytes(self) -> bytes:
        return jcs_canonical_bytes(self.to_dict())

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "RevisionRefV1":
        kind_str = d["revision_kind"]
        kind = RevisionKind(kind_str) if isinstance(kind_str, str) else kind_str
        return cls(
            revision_kind=kind,
            sync_generation_id=d["sync_generation_id"],
            origin_device_id=d.get("origin_device_id"),
            event_id=d.get("event_id"),
            sequence=int(d["sequence"]),
            entity_version=int(d["entity_version"]),
            state_hash=d["state_hash"],
        )


@dataclass(frozen=True)
class ResolutionMetadataV1:
    """Metadados normativos imutáveis de resolução de conflito determinística."""

    conflict_id: str
    resolution_strategy: SyncResolutionStrategy
    resolved_predecessors: tuple[RevisionRefV1, RevisionRefV1]
    resulting_entity_version: int
    resulting_state_hash: str
    schema_version: int = 1

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValidationError(f"schema_version de ResolutionMetadataV1 deve ser 1, recebido: {self.schema_version}")
        if not self.conflict_id:
            raise ValidationError("ResolutionMetadataV1 requer conflict_id não vazio.")
        if len(self.resolved_predecessors) != 2:
            raise ValidationError(f"ResolutionMetadataV1 requer exatamente 2 predecessores, recebido: {len(self.resolved_predecessors)}")

        p1, p2 = self.resolved_predecessors
        if p1.sync_generation_id != p2.sync_generation_id:
            raise ValidationError("Predecessores de ResolutionMetadataV1 devem pertencer à mesma geração (sync_generation_id).")

        b1 = p1.canonical_bytes()
        b2 = p2.canonical_bytes()
        if b1 == b2:
            raise ValidationError("ResolutionMetadataV1 não aceita predecessores duplicados idênticos.")
        if b1 > b2:
            raise ValidationError("Predecessores de ResolutionMetadataV1 devem ser ordenados estritamente por bytes canônicos JCS.")

        if self.resulting_entity_version < 1:
            raise ValidationError("resulting_entity_version deve ser >= 1.")
        if not self.resulting_state_hash:
            raise ValidationError("resulting_state_hash não pode ser vazio.")

    @classmethod
    def create(
        cls,
        conflict_id: str,
        resolution_strategy: SyncResolutionStrategy,
        predecessors: list[RevisionRefV1] | tuple[RevisionRefV1, ...],
        resulting_entity_version: int,
        resulting_state_hash: str,
    ) -> "ResolutionMetadataV1":
        if len(predecessors) != 2:
            raise ValidationError(f"ResolutionMetadataV1 requer exatamente 2 predecessores, recebido: {len(predecessors)}")

        # Ordenação determinística estrita por bytes canônicos JCS
        sorted_preds = tuple(sorted(predecessors, key=lambda p: p.canonical_bytes()))
        return cls(
            conflict_id=conflict_id,
            resolution_strategy=resolution_strategy,
            resolved_predecessors=(sorted_preds[0], sorted_preds[1]),
            resulting_entity_version=resulting_entity_version,
            resulting_state_hash=resulting_state_hash,
        )

    def to_dict(self) -> dict[str, Any]:
        strat = self.resolution_strategy.value if hasattr(self.resolution_strategy, "value") else str(self.resolution_strategy)
        return {
            "schema_version": self.schema_version,
            "conflict_id": self.conflict_id,
            "resolution_strategy": strat,
            "resolved_predecessors": [p.to_dict() for p in self.resolved_predecessors],
            "resulting_entity_version": self.resulting_entity_version,
            "resulting_state_hash": self.resulting_state_hash,
        }

    def canonical_json(self) -> str:
        return jcs_canonical_bytes(self.to_dict()).decode("utf-8")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ResolutionMetadataV1":
        strat_val = d["resolution_strategy"]
        strat = SyncResolutionStrategy(strat_val) if isinstance(strat_val, str) else strat_val
        preds = tuple(RevisionRefV1.from_dict(p) for p in d["resolved_predecessors"])
        if len(preds) != 2:
            raise ValidationError("resolved_predecessors deve conter exatamente 2 elementos.")
        return cls(
            schema_version=int(d.get("schema_version", 1)),
            conflict_id=d["conflict_id"],
            resolution_strategy=strat,
            resolved_predecessors=(preds[0], preds[1]),
            resulting_entity_version=int(d["resulting_entity_version"]),
            resulting_state_hash=d["resulting_state_hash"],
        )


def compute_event_fingerprint_v1(
    event_id: str,
    protocol_version: int,
    sync_generation_id: str,
    origin_device_id: str,
    sequence: int,
    entity_type: str,
    entity_id: str,
    operation: SyncOperation | str,
    base_version: int,
    new_version: int,
    base_state_hash: str | None,
    new_state_hash: str,
    payload: dict[str, Any],
    created_at_utc: datetime,
    resolution_metadata_json: str | dict[str, Any] | ResolutionMetadataV1 | None = None,
) -> str:
    """Calcula o EventFingerprintV1 imutável sobre campos causais estritos.

    Campos mutáveis de ciclo de vida local e trânsito (Inbox status, conflict_id,
    resolution_event_id, applied_at, rejection metadata) são expressamente excluídos.
    """
    if created_at_utc.tzinfo is None or created_at_utc.utcoffset() is None:
        raise ValidationError("created_at_utc deve ser timezone-aware (UTC).")
    dt_utc = created_at_utc.astimezone(UTC)
    iso_time = dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    op_str = operation.value if hasattr(operation, "value") else str(operation)

    canonical_res_json: str | None = None
    if resolution_metadata_json is not None:
        if isinstance(resolution_metadata_json, ResolutionMetadataV1):
            canonical_res_json = resolution_metadata_json.canonical_json()
        elif isinstance(resolution_metadata_json, dict):
            canonical_res_json = jcs_canonical_bytes(resolution_metadata_json).decode("utf-8")
        elif isinstance(resolution_metadata_json, str):
            try:
                parsed = json.loads(resolution_metadata_json)
            except (ValueError, RecursionError) as exc:  # N10 (Inc 169)
                raise ValidationError("resolution_metadata_json não contém JSON válido.") from exc
            canonical_res_json = jcs_canonical_bytes(parsed).decode("utf-8")
        else:
            raise ValidationError(f"Tipo inválido para resolution_metadata_json: {type(resolution_metadata_json)}")

    causal_dict = {
        "event_id": event_id,
        "protocol_version": protocol_version,
        "sync_generation_id": sync_generation_id,
        "origin_device_id": origin_device_id,
        "sequence": sequence,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "operation": op_str,
        "base_version": base_version,
        "new_version": new_version,
        "base_state_hash": base_state_hash,
        "new_state_hash": new_state_hash,
        "payload": payload,
        "created_at_utc": iso_time,
        "resolution_metadata_json": canonical_res_json,
    }
    canonical_bytes = jcs_canonical_bytes(causal_dict)
    return hashlib.sha256(canonical_bytes).hexdigest()


def _parse_utc_iso(value: str | datetime) -> datetime:
    """Converte string ISO-8601 UTC ou datetime timezone-aware para datetime em UTC."""
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValidationError("Datetime ingênuo (naive) rejeitado no protocolo v0.9.")
        return value.astimezone(UTC)
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"Timestamp UTC inválido: {value!r}")
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValidationError(f"Timestamp ISO-8601 inválido: {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValidationError(f"Timestamp sem fuso horário rejeitado: {value!r}")
    return parsed.astimezone(UTC)


@dataclass(frozen=True)
class SyncEventV1:
    """Contrato imutável de evento causal v1 (Protocolo COOPERA v0.9)."""

    event_id: str
    protocol_version: int
    sync_generation_id: str
    origin_device_id: str
    sequence: int
    entity_type: str
    entity_id: str
    operation: SyncOperation
    base_version: int
    new_version: int
    base_state_hash: str | None
    new_state_hash: str
    payload: dict[str, Any]
    event_fingerprint: str
    created_at_utc: datetime
    resolution_metadata_json: str | None = None

    def __post_init__(self) -> None:
        if self.protocol_version != 1:
            raise ValidationError(f"SyncEventV1 requer protocol_version == 1, recebido: {self.protocol_version}")
        if not self.event_id or not self.sync_generation_id or not self.origin_device_id:
            raise ValidationError("SyncEventV1 requer event_id, sync_generation_id e origin_device_id não vazios.")
        if self.sequence < 1:
            raise ValidationError(f"SyncEventV1 requer sequence >= 1, recebido: {self.sequence}")
        if self.new_version <= self.base_version:
            raise ValidationError(
                f"SyncEventV1 requer new_version ({self.new_version}) > base_version ({self.base_version})."
            )
        if self.created_at_utc.tzinfo is None or self.created_at_utc.utcoffset() is None:
            raise ValidationError("SyncEventV1 requer created_at_utc timezone-aware (UTC).")

        op_str = self.operation.value if hasattr(self.operation, "value") else str(self.operation)
        if op_str == SyncOperation.CREATE.value:
            if self.base_version != 0 or self.base_state_hash is not None:
                raise ValidationError("Evento CREATE v1 requer base_version == 0 e base_state_hash == None.")
        elif op_str in (SyncOperation.UPDATE.value, SyncOperation.DELETE.value):
            if self.base_version < 1 or not self.base_state_hash:
                raise ValidationError(f"Evento {op_str} v1 requer base_version >= 1 e base_state_hash não vazio.")
            if self.resolution_metadata_json is not None:
                raise ValidationError(f"Evento {op_str} v1 não pode conter resolution_metadata_json.")
        elif op_str == SyncOperation.RESOLUTION_UPDATE.value:
            if self.base_version < 1 or not self.base_state_hash or not self.resolution_metadata_json:
                raise ValidationError(
                    "Evento RESOLUTION_UPDATE v1 requer base_version >= 1, base_state_hash e resolution_metadata_json."
                )

    def verify_integrity(self) -> None:
        """Recalcula new_state_hash (JCS SHA-256) e event_fingerprint, falhando closed em divergência."""
        canonical_payload = jcs_canonical_bytes(self.payload)
        expected_state_hash = hashlib.sha256(canonical_payload).hexdigest()
        if expected_state_hash != self.new_state_hash:
            raise ValidationError(
                f"Integridade violada em SyncEventV1 {self.event_id}: "
                f"new_state_hash esperado {expected_state_hash}, recebido {self.new_state_hash}."
            )
        expected_fp = compute_event_fingerprint_v1(
            event_id=self.event_id,
            protocol_version=self.protocol_version,
            sync_generation_id=self.sync_generation_id,
            origin_device_id=self.origin_device_id,
            sequence=self.sequence,
            entity_type=self.entity_type,
            entity_id=self.entity_id,
            operation=self.operation,
            base_version=self.base_version,
            new_version=self.new_version,
            base_state_hash=self.base_state_hash,
            new_state_hash=self.new_state_hash,
            payload=self.payload,
            created_at_utc=self.created_at_utc,
            resolution_metadata_json=self.resolution_metadata_json,
        )
        if expected_fp != self.event_fingerprint:
            raise ValidationError(
                f"EventFingerprintV1 inválido em {self.event_id}: esperado {expected_fp}, recebido {self.event_fingerprint}."
            )

    def to_dict(self) -> dict[str, Any]:
        op_str = self.operation.value if hasattr(self.operation, "value") else str(self.operation)
        dt_utc = self.created_at_utc.astimezone(UTC)
        return {
            "event_id": self.event_id,
            "protocol_version": self.protocol_version,
            "sync_generation_id": self.sync_generation_id,
            "origin_device_id": self.origin_device_id,
            "sequence": self.sequence,
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "operation": op_str,
            "base_version": self.base_version,
            "new_version": self.new_version,
            "base_state_hash": self.base_state_hash,
            "new_state_hash": self.new_state_hash,
            "payload": self.payload,
            "event_fingerprint": self.event_fingerprint,
            "created_at_utc": dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "resolution_metadata_json": self.resolution_metadata_json,
        }

    def canonical_bytes(self) -> bytes:
        return jcs_canonical_bytes(self.to_dict())

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SyncEventV1":
        op_val = d["operation"]
        op = SyncOperation(op_val) if isinstance(op_val, str) else op_val
        payload = d["payload"]
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (ValueError, RecursionError) as exc:  # N10 (Inc 169)
                raise ValidationError("payload de SyncEventV1 não contém JSON válido.") from exc
        if not isinstance(payload, dict):
            raise ValidationError("payload de SyncEventV1 deve ser um dicionário JSON.")
        return cls(
            event_id=str(d["event_id"]),
            protocol_version=int(d["protocol_version"]),
            sync_generation_id=str(d["sync_generation_id"]),
            origin_device_id=str(d["origin_device_id"]),
            sequence=int(d["sequence"]),
            entity_type=str(d["entity_type"]),
            entity_id=str(d["entity_id"]),
            operation=op,
            base_version=int(d["base_version"]),
            new_version=int(d["new_version"]),
            base_state_hash=d.get("base_state_hash"),
            new_state_hash=str(d["new_state_hash"]),
            payload=payload,
            event_fingerprint=str(d["event_fingerprint"]),
            created_at_utc=_parse_utc_iso(d["created_at_utc"]),
            resolution_metadata_json=d.get("resolution_metadata_json"),
        )


@dataclass(frozen=True)
class SyncBatchV1:
    """Envelope canônico v1 de intercâmbio de eventos causais (Protocolo COOPERA v0.9)."""

    protocol_version: int
    schema_version: str
    app_version: str
    batch_id: str
    sync_generation_id: str
    sender_device_id: str
    origin_device_id: str
    created_at_utc: datetime
    first_sequence: int
    last_sequence: int
    events_count: int
    events: tuple[SyncEventV1, ...]

    def __post_init__(self) -> None:
        if self.protocol_version != 1:
            raise ValidationError(f"SyncBatchV1 requer protocol_version == 1, recebido: {self.protocol_version}")
        if not self.batch_id or not self.sync_generation_id or not self.sender_device_id or not self.origin_device_id:
            raise ValidationError("SyncBatchV1 requer batch_id, sync_generation_id, sender_device_id e origin_device_id.")
        if self.events_count != len(self.events):
            raise ValidationError(
                f"SyncBatchV1 events_count ({self.events_count}) diverge de len(events) ({len(self.events)})."
            )
        if self.created_at_utc.tzinfo is None or self.created_at_utc.utcoffset() is None:
            raise ValidationError("SyncBatchV1 requer created_at_utc timezone-aware (UTC).")
        if self.events:
            seqs = [ev.sequence for ev in self.events]
            if seqs != sorted(seqs) or len(set(seqs)) != len(seqs):
                raise ValidationError("Eventos em SyncBatchV1 devem estar em ordem estritamente crescente de sequence.")
            if self.first_sequence != seqs[0] or self.last_sequence != seqs[-1]:
                raise ValidationError("first_sequence/last_sequence de SyncBatchV1 divergem dos eventos contidos.")
            for ev in self.events:
                if ev.sync_generation_id != self.sync_generation_id:
                    raise ValidationError("Todos os eventos de SyncBatchV1 devem pertencer à mesma sync_generation_id.")
                if ev.origin_device_id != self.origin_device_id:
                    raise ValidationError("Todos os eventos de SyncBatchV1 devem pertencer ao mesmo origin_device_id.")

    def to_dict(self) -> dict[str, Any]:
        dt_utc = self.created_at_utc.astimezone(UTC)
        return {
            "protocol_version": self.protocol_version,
            "schema_version": self.schema_version,
            "app_version": self.app_version,
            "batch_id": self.batch_id,
            "sync_generation_id": self.sync_generation_id,
            "sender_device_id": self.sender_device_id,
            "origin_device_id": self.origin_device_id,
            "created_at_utc": dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "first_sequence": self.first_sequence,
            "last_sequence": self.last_sequence,
            "events_count": self.events_count,
            "events": [ev.to_dict() for ev in self.events],
        }

    def canonical_bytes(self) -> bytes:
        return jcs_canonical_bytes(self.to_dict())

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SyncBatchV1":
        raw_events = d.get("events")
        if not isinstance(raw_events, list):
            raise ValidationError("Campo 'events' de SyncBatchV1 deve ser uma lista.")
        events = tuple(SyncEventV1.from_dict(item) for item in raw_events)
        return cls(
            protocol_version=int(d["protocol_version"]),
            schema_version=str(d["schema_version"]),
            app_version=str(d["app_version"]),
            batch_id=str(d["batch_id"]),
            sync_generation_id=str(d["sync_generation_id"]),
            sender_device_id=str(d["sender_device_id"]),
            origin_device_id=str(d["origin_device_id"]),
            created_at_utc=_parse_utc_iso(d["created_at_utc"]),
            first_sequence=int(d["first_sequence"]),
            last_sequence=int(d["last_sequence"]),
            events_count=int(d["events_count"]),
            events=events,
        )


@dataclass(frozen=True)
class SyncAckV1:
    """Confirmação de custódia e aplicação contígua retornada pelo receptor (Protocolo COOPERA v0.9)."""

    protocol_version: int
    ack_id: str
    batch_id: str
    sync_generation_id: str
    responder_device_id: str
    origin_device_id: str
    acknowledged_custody_sequence: int
    applied_contiguous_sequence: int
    highest_seen_sequence: int
    created_at_utc: datetime
    accepted_event_ids: tuple[str, ...] = ()
    duplicate_event_ids: tuple[str, ...] = ()
    rejected_events: tuple[dict[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.protocol_version != 1:
            raise ValidationError(f"SyncAckV1 requer protocol_version == 1, recebido: {self.protocol_version}")
        if not self.ack_id or not self.batch_id or not self.sync_generation_id:
            raise ValidationError("SyncAckV1 requer ack_id, batch_id e sync_generation_id não vazios.")
        if not (
            0
            <= self.applied_contiguous_sequence
            <= self.acknowledged_custody_sequence
            <= self.highest_seen_sequence
        ):
            raise ValidationError(
                "Marcas d'água de SyncAckV1 devem satisfazer "
                "0 <= applied_contiguous <= acknowledged_custody <= highest_seen."
            )
        if self.created_at_utc.tzinfo is None or self.created_at_utc.utcoffset() is None:
            raise ValidationError("SyncAckV1 requer created_at_utc timezone-aware (UTC).")

    def to_dict(self) -> dict[str, Any]:
        dt_utc = self.created_at_utc.astimezone(UTC)
        return {
            "protocol_version": self.protocol_version,
            "ack_id": self.ack_id,
            "batch_id": self.batch_id,
            "sync_generation_id": self.sync_generation_id,
            "responder_device_id": self.responder_device_id,
            "origin_device_id": self.origin_device_id,
            "acknowledged_custody_sequence": self.acknowledged_custody_sequence,
            "applied_contiguous_sequence": self.applied_contiguous_sequence,
            "highest_seen_sequence": self.highest_seen_sequence,
            "created_at_utc": dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "accepted_event_ids": list(self.accepted_event_ids),
            "duplicate_event_ids": list(self.duplicate_event_ids),
            "rejected_events": list(self.rejected_events),
        }

    def canonical_bytes(self) -> bytes:
        return jcs_canonical_bytes(self.to_dict())

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SyncAckV1":
        return cls(
            protocol_version=int(d["protocol_version"]),
            ack_id=str(d["ack_id"]),
            batch_id=str(d["batch_id"]),
            sync_generation_id=str(d["sync_generation_id"]),
            responder_device_id=str(d["responder_device_id"]),
            origin_device_id=str(d["origin_device_id"]),
            acknowledged_custody_sequence=int(d["acknowledged_custody_sequence"]),
            applied_contiguous_sequence=int(d["applied_contiguous_sequence"]),
            highest_seen_sequence=int(d["highest_seen_sequence"]),
            created_at_utc=_parse_utc_iso(d["created_at_utc"]),
            accepted_event_ids=tuple(str(x) for x in d.get("accepted_event_ids", ())),
            duplicate_event_ids=tuple(str(x) for x in d.get("duplicate_event_ids", ())),
            rejected_events=tuple(dict(x) for x in d.get("rejected_events", ())),
        )


@dataclass(frozen=True)
class SyncHubViewV1:
    """A versão que ficou valendo na Sede em cada registro com mudanças paralelas (24/12/2026).

    Cada estação compara as versões com o que já recebeu, e a ordem dos pacotes muda a resposta: uma podia
    terminar com outro valor, sem aviso. ``records`` traz, por ``tipo:id`` do registro, os lançamentos que a
    Sede já decidiu; o primeiro é o que vale nela. Quem recebe só segue a Sede se todos os seus lançamentos
    do registro estão na lista. Vai a identidade, e não o número: uma base que volta por fora do programa
    reusa os números em lançamentos que a Sede nunca viu.
    """

    records: Mapping[str, tuple[str, ...]]

    @staticmethod
    def key(entity_type: str, entity_id: str) -> str:
        return f"{entity_type}:{entity_id}"

    def to_dict(self) -> dict[str, Any]:
        return {key: list(event_ids) for key, event_ids in self.records.items()}

    @classmethod
    def from_dict(cls, d: Any) -> "SyncHubViewV1 | None":
        """``None`` quando o pacote não traz o campo: versão anterior, ou nenhum registro com mudanças paralelas."""
        if d is None:
            return None
        if not isinstance(d, dict) or not all(
            isinstance(event_ids, list) and event_ids and all(isinstance(item, str) and item for item in event_ids)
            for event_ids in d.values()
        ):
            raise ValidationError("O pacote traz uma lista inválida das versões que valem na estação principal.")
        return cls({key: tuple(event_ids) for key, event_ids in d.items()})


@dataclass(frozen=True)
class SyncRelayV1:
    """Vários lotes num só pacote: os da Sede e os que ela recebeu das outras estações (R19).

    ``not_applied`` traz os eventos repassados que a Sede não aplicou (recusados, descartados ou
    perdidos na solução de um conflito). Quem recebe guarda a numeração deles, sem aplicar; senão, o
    lado descartado de um conflito voltaria como conflito novo em cada estação. ``refused`` são os
    recusados ou descartados pela Sede, entre esses: quem recebe é avisado deles.

    ``joined`` diz com qual outro lançamento a Sede juntou, sem perguntar, uma versão igual. Sem isto,
    a mudança feita depois sobre uma delas seria conflito só nas estações que não viram a junção.
    """

    batches: tuple[SyncBatchV1, ...]
    not_applied: frozenset[str] = frozenset()
    refused: frozenset[str] = frozenset()
    joined: Mapping[str, str] = field(default_factory=dict)
    hub_view: SyncHubViewV1 | None = None

    def __post_init__(self) -> None:
        if not self.batches:
            raise ValidationError("O pacote precisa ter ao menos um lote.")
        if len({(b.sync_generation_id, b.sender_device_id) for b in self.batches}) != 1:
            raise ValidationError("Os lotes do pacote precisam ser do mesmo remetente e da mesma geração.")
        if len({b.origin_device_id for b in self.batches}) != len(self.batches):
            raise ValidationError("O pacote repete a mesma estação de origem.")
        relayed = {ev.event_id for b in self.batches if b.origin_device_id != b.sender_device_id for ev in b.events}
        if not self.not_applied <= relayed:
            raise ValidationError("O pacote cita como não aplicado um lançamento que não foi repassado.")
        if not self.refused <= self.not_applied:
            raise ValidationError("O pacote cita como recusado um lançamento que a estação principal aplicou.")
        if not self.joined.keys() <= {ev.event_id for b in self.batches for ev in b.events}:
            raise ValidationError("O pacote cita como igual a outro um lançamento que não veio nele.")

    @property
    def events_count(self) -> int:
        return sum(b.events_count for b in self.batches)

    def canonical_bytes(self) -> bytes:
        return jcs_canonical_bytes({
            "batches": [b.to_dict() for b in self.batches],
            "not_applied": sorted(self.not_applied),
            "refused": sorted(self.refused),
            "joined": dict(self.joined),
            **({"hub_view": self.hub_view.to_dict()} if self.hub_view else {}),
        })

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SyncRelayV1":
        batches, skipped, refused, joined = (d.get(k) for k in ("batches", "not_applied", "refused", "joined"))
        if not all(isinstance(item, list) for item in (batches, skipped, refused)) or not isinstance(joined, dict):
            raise ValidationError("Pacote de repasse sem os campos 'batches', 'not_applied', 'refused' e 'joined'.")
        return cls(
            tuple(SyncBatchV1.from_dict(b) for b in batches),
            frozenset(str(e) for e in skipped),
            frozenset(str(e) for e in refused),
            {str(one): str(other) for one, other in joined.items()},
            SyncHubViewV1.from_dict(d.get("hub_view")),
        )
