# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório para persistência atômica e consulta de eventos de sincronização (Outbox)."""

import hashlib
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from coopera.application.sync.contracts import (
    SyncEvent,
    compute_event_fingerprint_v1,
    jcs_canonical_bytes,
)
from coopera.application.sync.projections import project_sync_payload
from coopera.config import config
from coopera.domain.exceptions import SyncCausalError, SyncSequenceStateError
from coopera.domain.value_objects import SyncOperation
from coopera.infrastructure.database.models import SyncEventModel
from coopera.infrastructure.repositories.base_repo import BaseRepository
from coopera.infrastructure.sync.generation_guard import require_operational_generation
from coopera.utils.serialization import CooperaJsonSerializer


class SyncEventRepository(BaseRepository):
    """Gerencia a inserção e consulta de eventos na outbox sync_events."""

    def _to_contract(self, model: SyncEventModel) -> SyncEvent:
        return SyncEvent(
            event_id=model.event_id,
            source_device_id=model.source_device_id,
            sequence=model.sequence,
            entity_type=model.entity_type,
            entity_id=model.entity_id,
            operation=SyncOperation(model.operation),
            base_version=model.base_version,
            new_version=model.new_version,
            payload=CooperaJsonSerializer.loads(model.payload_json),
            created_at_utc=model.created_at_utc.replace(tzinfo=UTC) if model.created_at_utc.tzinfo is None else model.created_at_utc,
        )

    def _get_active_generation_id(self, session: Session) -> str | None:
        return require_operational_generation(session)

    def get_next_sequence(
        self,
        source_device_id: str,
        session: Session | None = None,
        sync_generation_id: str | None = None,
    ) -> int:
        """Obtém o próximo número sequencial atômico para o dispositivo emissor."""
        target_session = session or self.session
        gen_id = require_operational_generation(target_session, sync_generation_id)

        if gen_id:
            now = datetime.now(UTC)
            # 1. Verificar autoritativamente o contador persistido para (generation_id, device_id)
            check_stmt = text("""
                SELECT
                    (SELECT last_sequence FROM sync_sequence_counters WHERE sync_generation_id = :gen_id AND origin_device_id = :device_id) AS last_seq,
                    (SELECT MAX(sequence) FROM sync_events WHERE sync_generation_id = :gen_id AND origin_device_id = :device_id AND protocol_version = 1) AS max_committed
            """)
            row = target_session.execute(check_stmt, {"gen_id": gen_id, "device_id": source_device_id}).one()
            last_seq = row.last_seq
            max_committed = row.max_committed

            if last_seq is None:
                raise SyncSequenceStateError(
                    f"Contador de sequência ausente para geração {gen_id} e dispositivo {source_device_id}."
                )

            if max_committed is not None and last_seq < max_committed:
                raise SyncSequenceStateError(
                    f"Contador de sequência ({last_seq}) inconsistente: inferior ao maior sequence registrado ({max_committed}) para geração {gen_id} e dispositivo {source_device_id}."
                )

            update_stmt = text("""
                UPDATE sync_sequence_counters
                SET last_sequence = last_sequence + 1,
                    updated_at_utc = :now
                WHERE sync_generation_id = :gen_id AND origin_device_id = :device_id
                RETURNING last_sequence;
            """)
            result = target_session.execute(
                update_stmt, {"gen_id": gen_id, "device_id": source_device_id, "now": now}
            ).scalar_one_or_none()
            if result is None:
                raise SyncSequenceStateError(
                    f"Falha ao incrementar contador de sequência para geração {gen_id} e dispositivo {source_device_id}."
                )
            return result

        try:
            upsert_stmt = text("""
                INSERT INTO sync_legacy_sequence_counters (source_device_id, last_sequence)
                VALUES (
                    :device_id,
                    COALESCE((SELECT MAX(sequence) FROM sync_events WHERE origin_device_id = :device_id AND protocol_version = 0), 0) + 1
                )
                ON CONFLICT(source_device_id) DO UPDATE SET
                    last_sequence = MAX(
                        sync_legacy_sequence_counters.last_sequence + 1,
                        COALESCE((SELECT MAX(sequence) FROM sync_events WHERE origin_device_id = :device_id AND protocol_version = 0), 0) + 1
                    )
                RETURNING last_sequence;
            """)
            return target_session.execute(upsert_stmt, {"device_id": source_device_id}).scalar_one()
        except Exception:
            upsert_stmt = text("""
                INSERT INTO sync_sequence_counters (source_device_id, last_sequence)
                VALUES (
                    :device_id,
                    COALESCE((SELECT MAX(sequence) FROM sync_events WHERE source_device_id = :device_id), 0) + 1
                )
                ON CONFLICT(source_device_id) DO UPDATE SET
                    last_sequence = MAX(
                        sync_sequence_counters.last_sequence + 1,
                        COALESCE((SELECT MAX(sequence) FROM sync_events WHERE source_device_id = :device_id), 0) + 1
                    )
                RETURNING last_sequence;
            """)
            return target_session.execute(upsert_stmt, {"device_id": source_device_id}).scalar_one()

    def record_event(
        self,
        entity_type: str,
        entity_id: str,
        operation: SyncOperation,
        base_version: int,
        new_version: int,
        raw_payload: dict[str, Any],
        source_device_id: str | None = None,
        event_id: str | None = None,
        created_at_utc: datetime | None = None,
        session: Session | None = None,
        sync_generation_id: str | None = None,
        base_state_hash: str | None = None,
        new_state_hash: str | None = None,
        event_fingerprint: str | None = None,
        resolution_metadata_json: str | None = None,
    ) -> SyncEvent:
        """Registra um evento de mutação atômico na mesma sessão transacional da entidade."""
        target_session = session or self.session
        dev_id = source_device_id or config.sync.device_id
        gen_id = sync_generation_id or self._get_active_generation_id(target_session)
        seq = self.get_next_sequence(dev_id, session=target_session, sync_generation_id=gen_id)

        # Projeta estritamente conforme allowlist da entidade
        sanitized_payload = project_sync_payload(entity_type, raw_payload)

        ev_id = event_id or str(uuid.uuid4())
        ev_created = created_at_utc or datetime.now(UTC)
        protocol_version = 1 if gen_id else 0
        op_str = operation.value if hasattr(operation, "value") else str(operation)

        if gen_id and protocol_version == 1:
            canonical_bytes = jcs_canonical_bytes(sanitized_payload)
            payload_str = canonical_bytes.decode("utf-8")
            if not new_state_hash:
                new_state_hash = hashlib.sha256(canonical_bytes).hexdigest()

            if op_str == "CREATE":
                base_state_hash = None
            elif op_str in ("UPDATE", "DELETE", "RESOLUTION_UPDATE"):
                if base_state_hash is None:
                    raise SyncCausalError(
                        f"base_state_hash obrigatório para {op_str} no protocolo v1 ({entity_type} {entity_id})."
                    )

            if not event_fingerprint:
                event_fingerprint = compute_event_fingerprint_v1(
                    event_id=ev_id,
                    protocol_version=protocol_version,
                    sync_generation_id=gen_id,
                    origin_device_id=dev_id,
                    sequence=seq,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    operation=op_str,
                    base_version=base_version,
                    new_version=new_version,
                    base_state_hash=base_state_hash,
                    new_state_hash=new_state_hash,
                    payload=sanitized_payload,
                    created_at_utc=ev_created,
                    resolution_metadata_json=resolution_metadata_json,
                )
        else:
            payload_str = CooperaJsonSerializer.dumps(sanitized_payload)

        model = SyncEventModel(
            event_id=ev_id,
            origin_device_id=dev_id,
            sequence=seq,
            protocol_version=protocol_version,
            sync_generation_id=gen_id,
            entity_type=entity_type,
            entity_id=entity_id,
            operation=op_str,
            base_version=base_version,
            new_version=new_version,
            base_state_hash=base_state_hash,
            new_state_hash=new_state_hash,
            payload_json=payload_str,
            event_fingerprint=event_fingerprint,
            resolution_metadata_json=resolution_metadata_json,
            created_at_utc=ev_created,
        )

        target_session.add(model)
        # Atenção: NÃO comita aqui. A sessão deve ser commitada pelo repositório de negócio.
        return self._to_contract(model)

    def get_events_since(
        self,
        source_device_id: str | None = None,
        since_sequence: int = 0,
        limit: int = 500,
    ) -> list[SyncEvent]:
        """Consulta eventos ordenados por sequência gerados após determinado ponto de checkpoint."""
        dev_id = source_device_id or config.sync.device_id
        stmt = (
            select(SyncEventModel)
            .where(
                SyncEventModel.source_device_id == dev_id,
                SyncEventModel.sequence > since_sequence,
                SyncEventModel.protocol_version == 0,
            )
            .order_by(SyncEventModel.sequence.asc())
            .limit(limit)
        )
        models = self.session.execute(stmt).scalars().all()
        return [self._to_contract(m) for m in models]

    def get_event_by_id(self, event_id: str) -> SyncEvent | None:
        """Busca evento pelo identificador único de replicação."""
        stmt = select(SyncEventModel).where(SyncEventModel.event_id == event_id)
        model = self.session.execute(stmt).scalar_one_or_none()
        return self._to_contract(model) if model else None

    def get_last_sequence(self, source_device_id: str | None = None) -> int:
        """Retorna o maior sequence registrado para o dispositivo."""
        dev_id = source_device_id or config.sync.device_id
        stmt = select(func.coalesce(func.max(SyncEventModel.sequence), 0)).where(
            SyncEventModel.source_device_id == dev_id
        )
        return self.session.execute(stmt).scalar_one()

    def count_events(self, source_device_id: str | None = None) -> int:
        """Retorna a contagem total de eventos registrados na outbox."""
        stmt = select(func.count(SyncEventModel.event_id))
        if source_device_id:
            stmt = stmt.where(SyncEventModel.source_device_id == source_device_id)
        return self.session.execute(stmt).scalar_one()
