# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de exportação de lotes causais v1 (Protocolo COOPERA v0.9)."""

import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coopera.application.session_context import SessionContext
from coopera.application.sync.audit_trail import log_sync_write
from coopera.application.sync.contracts import SyncBatchV1, SyncEventV1
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.config import config
from coopera.domain.exceptions import SyncCausalError, ValidationError
from coopera.domain.value_objects import (
    AuditAction,
    Permission,
    SyncGenerationStatus,
    SyncOperation,
    SyncPeerStatus,
)
from coopera.infrastructure.database.models import (
    SyncDatasetMetadataModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncPeerModel,
    SyncPeerStreamCheckpointModel,
)
from coopera.infrastructure.sync.generation_guard import require_operational_generation


class SyncBatchExportService:
    """Extrai eventos v1 da outbox respeitando fronteiras de geração e checkpoints por peer."""

    def __init__(self, session: Session):
        self.session = session

    def _require_active_generation_id(self) -> str:
        require_operational_generation(self.session)
        meta = self.session.execute(
            select(SyncDatasetMetadataModel).where(SyncDatasetMetadataModel.id == 1)
        ).scalar_one_or_none()
        if meta is None or not meta.current_generation_id:
            raise SyncCausalError("Nenhuma geração v0.9 ativa encontrada em sync_dataset_metadata.")

        gen = self.session.execute(
            select(SyncGenerationModel).where(SyncGenerationModel.generation_id == meta.current_generation_id)
        ).scalar_one_or_none()
        if gen is None or gen.status != SyncGenerationStatus.ACTIVE.value:
            raise SyncCausalError(
                f"Geração {meta.current_generation_id} não está ACTIVE (status atual: {getattr(gen, 'status', None)})."
            )
        return meta.current_generation_id

    @staticmethod
    def _model_to_event_v1(model: SyncEventModel) -> SyncEventV1:
        if model.protocol_version != 1 or not model.sync_generation_id:
            raise SyncCausalError(f"Evento {model.event_id} não pertence ao protocolo v1.")
        if not model.new_state_hash or not model.event_fingerprint:
            raise SyncCausalError(f"Evento v1 {model.event_id} sem new_state_hash ou event_fingerprint.")

        created = (
            model.created_at_utc.replace(tzinfo=UTC)
            if model.created_at_utc.tzinfo is None
            else model.created_at_utc.astimezone(UTC)
        )
        event = SyncEventV1(
            event_id=model.event_id,
            protocol_version=model.protocol_version,
            sync_generation_id=model.sync_generation_id,
            origin_device_id=model.origin_device_id,
            sequence=model.sequence,
            entity_type=model.entity_type,
            entity_id=model.entity_id,
            operation=SyncOperation(model.operation),
            base_version=model.base_version,
            new_version=model.new_version,
            base_state_hash=model.base_state_hash,
            new_state_hash=model.new_state_hash,
            payload=json.loads(model.payload_json),
            event_fingerprint=model.event_fingerprint,
            created_at_utc=created,
            resolution_metadata_json=model.resolution_metadata_json,
        )
        # Verificação fail-closed da integridade causal antes de exportar
        event.verify_integrity()
        return event

    def _query_events_v1(
        self,
        *,
        sync_generation_id: str,
        origin_device_id: str,
        since_sequence: int,
        limit: int,
    ) -> list[SyncEventV1]:
        if since_sequence < 0:
            raise ValidationError(f"since_sequence não pode ser negativo: {since_sequence}")
        if limit < 1:
            raise ValidationError(f"limit deve ser >= 1: {limit}")

        stmt = (
            select(SyncEventModel)
            .where(
                SyncEventModel.protocol_version == 1,
                SyncEventModel.sync_generation_id == sync_generation_id,
                SyncEventModel.origin_device_id == origin_device_id,
                SyncEventModel.sequence > since_sequence,
            )
            .order_by(SyncEventModel.sequence.asc())
            .limit(limit)
        )
        models = self.session.execute(stmt).scalars().all()
        return [self._model_to_event_v1(m) for m in models]

    def export_batch_from_sequence(
        self,
        *,
        origin_device_id: str | None = None,
        since_sequence: int = 0,
        limit: int = 500,
        sender_device_id: str | None = None,
    ) -> SyncBatchV1:
        """Extrai um SyncBatchV1 sem alterar checkpoints de peer (leitura pura)."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        gen_id = self._require_active_generation_id()
        from coopera.application.sync.device_recovery_service import DeviceRecoveryService

        local_device_id = DeviceRecoveryService(self.session).resolve_validated_device_id()
        origin = origin_device_id or local_device_id
        sender = sender_device_id or local_device_id
        events = self._query_events_v1(
            sync_generation_id=gen_id,
            origin_device_id=origin,
            since_sequence=since_sequence,
            limit=limit,
        )
        first_seq = events[0].sequence if events else since_sequence
        last_seq = events[-1].sequence if events else since_sequence
        return SyncBatchV1(
            protocol_version=1,
            schema_version=config.sync.schema_version,
            app_version=config.version,
            batch_id=str(uuid.uuid4()),
            sync_generation_id=gen_id,
            sender_device_id=sender,
            origin_device_id=origin,
            created_at_utc=datetime.now(UTC),
            first_sequence=first_seq,
            last_sequence=last_seq,
            events_count=len(events),
            events=tuple(events),
        )

    def count_pending_events_for_peer(
        self,
        *,
        peer_id: str,
        origin_device_id: str | None = None,
    ) -> int:
        """Conta eventos v1 pendentes de envio para o peer (leitura pura, sem alterar checkpoint)."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        gen_id = self._require_active_generation_id()

        peer = self.session.execute(
            select(SyncPeerModel).where(SyncPeerModel.peer_id == peer_id)
        ).scalar_one_or_none()
        if peer is None:
            raise SyncCausalError(f"Peer '{peer_id}' não registrado em sync_peers.")
        if peer.status == SyncPeerStatus.REVOKED.value:
            raise SyncCausalError(f"Exportação bloqueada: peer '{peer_id}' está REVOKED.")

        from coopera.application.sync.device_recovery_service import DeviceRecoveryService

        local_device_id = DeviceRecoveryService(self.session).resolve_validated_device_id()
        origin = origin_device_id or local_device_id

        checkpoint = self.session.execute(
            select(SyncPeerStreamCheckpointModel).where(
                SyncPeerStreamCheckpointModel.peer_id == peer_id,
                SyncPeerStreamCheckpointModel.sync_generation_id == gen_id,
                SyncPeerStreamCheckpointModel.origin_device_id == origin,
            )
        ).scalar_one_or_none()
        effective_since = checkpoint.last_acknowledged_custody_sequence if checkpoint is not None else 0

        count = self.session.execute(
            select(func.count(SyncEventModel.event_id)).where(
                SyncEventModel.protocol_version == 1,
                SyncEventModel.sync_generation_id == gen_id,
                SyncEventModel.origin_device_id == origin,
                SyncEventModel.sequence > effective_since,
            )
        ).scalar_one()
        return int(count or 0)

    def export_batch_for_peer(
        self,
        *,
        peer_id: str,
        origin_device_id: str | None = None,
        since_sequence: int | None = None,
        limit: int = 500,
        sender_device_id: str | None = None,
    ) -> SyncBatchV1:
        """Extrai lote v1 para um peer autorizado e atualiza last_sent_sequence atomicamente."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        coordinator = LocalSyncMutationCoordinator(self.session)
        coordinator.acquire_begin_immediate()
        try:
            gen_id = self._require_active_generation_id()

            peer = self.session.execute(
                select(SyncPeerModel).where(SyncPeerModel.peer_id == peer_id)
            ).scalar_one_or_none()
            if peer is None:
                raise SyncCausalError(f"Peer '{peer_id}' não registrado em sync_peers.")
            if peer.status == SyncPeerStatus.REVOKED.value:
                raise SyncCausalError(f"Exportação bloqueada: peer '{peer_id}' está REVOKED.")

            from coopera.application.sync.device_recovery_service import DeviceRecoveryService

            local_device_id = DeviceRecoveryService(self.session).resolve_validated_device_id()
            origin = origin_device_id or local_device_id
            sender = sender_device_id or local_device_id

            checkpoint = self.session.execute(
                select(SyncPeerStreamCheckpointModel).where(
                    SyncPeerStreamCheckpointModel.peer_id == peer_id,
                    SyncPeerStreamCheckpointModel.sync_generation_id == gen_id,
                    SyncPeerStreamCheckpointModel.origin_device_id == origin,
                )
            ).scalar_one_or_none()

            effective_since = (
                since_sequence
                if since_sequence is not None
                else (checkpoint.last_acknowledged_custody_sequence if checkpoint is not None else 0)
            )

            events = self._query_events_v1(
                sync_generation_id=gen_id,
                origin_device_id=origin,
                since_sequence=effective_since,
                limit=limit,
            )

            first_seq = events[0].sequence if events else effective_since
            last_seq = events[-1].sequence if events else effective_since
            now = datetime.now(UTC)
            previous_sent = checkpoint.last_sent_sequence if checkpoint is not None else 0

            if checkpoint is None:
                checkpoint = SyncPeerStreamCheckpointModel(
                    peer_id=peer_id,
                    sync_generation_id=gen_id,
                    origin_device_id=origin,
                    last_acknowledged_custody_sequence=0,
                    last_sent_sequence=last_seq,
                    updated_at_utc=now,
                )
                self.session.add(checkpoint)
            else:
                checkpoint.last_sent_sequence = max(checkpoint.last_sent_sequence, last_seq)
                checkpoint.updated_at_utc = now

            # A-N08 (Inc 186): o avanço do ponto de controle de envio vai para a trilha, na mesma
            # transação. Exportação sem nada novo não muda o ponto e não gera linha.
            if checkpoint.last_sent_sequence != previous_sent:
                log_sync_write(
                    self.session,
                    action=AuditAction.UPDATE,
                    entity_name="SyncPeerStreamCheckpoint",
                    entity_id=f"{peer_id}:{gen_id}:{origin}",
                    details={
                        "event": "batch_exported",
                        "peer_id": peer_id,
                        "sync_generation_id": gen_id,
                        "origin_device_id": origin,
                        "previous_last_sent_sequence": previous_sent,
                        "last_sent_sequence": checkpoint.last_sent_sequence,
                        "events_count": len(events),
                    },
                )

            self.session.commit()
            return SyncBatchV1(
                protocol_version=1,
                schema_version=config.sync.schema_version,
                app_version=config.version,
                batch_id=str(uuid.uuid4()),
                sync_generation_id=gen_id,
                sender_device_id=sender,
                origin_device_id=origin,
                created_at_utc=now,
                first_sequence=first_seq,
                last_sequence=last_seq,
                events_count=len(events),
                events=tuple(events),
            )
        except Exception:
            self.session.rollback()
            raise
