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
from coopera.application.sync.contracts import SyncBatchV1, SyncEventV1, SyncRelayV1
from coopera.application.sync.entity_history import state_content
from coopera.application.sync.hub_view import hub_view_for
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.config import config
from coopera.domain.exceptions import SyncCausalError, ValidationError
from coopera.domain.value_objects import (
    AuditAction,
    Permission,
    SyncGenerationStatus,
    SyncInboxStatus,
    SyncOperation,
    SyncPeerRole,
    SyncPeerStatus,
)
from coopera.infrastructure.database.models import (
    SyncDatasetMetadataModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncInboxEventModel,
    SyncOriginStateModel,
    SyncPeerModel,
    SyncPeerStreamCheckpointModel,
)
from coopera.infrastructure.sync.generation_guard import require_operational_generation


def inbox_to_event_v1(row: SyncInboxEventModel) -> SyncEventV1:
    """Reconstrói o evento recebido exatamente como foi autenticado na origem."""
    created = (
        row.event_created_at_utc.replace(tzinfo=UTC)
        if row.event_created_at_utc.tzinfo is None
        else row.event_created_at_utc.astimezone(UTC)
    )
    event = SyncEventV1(
        event_id=row.event_id,
        protocol_version=row.protocol_version,
        sync_generation_id=row.sync_generation_id,
        origin_device_id=row.origin_device_id,
        sequence=row.sequence,
        entity_type=row.entity_type,
        entity_id=row.entity_id,
        operation=SyncOperation(row.operation),
        base_version=row.base_version,
        new_version=row.new_version,
        base_state_hash=row.base_state_hash,
        new_state_hash=row.new_state_hash,
        payload=json.loads(row.payload_json),
        event_fingerprint=row.event_fingerprint,
        created_at_utc=created,
        resolution_metadata_json=row.resolution_metadata_json,
    )
    event.verify_integrity()  # falha fechada: não devolve cópia corrompida
    return event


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
        relayed: bool = False,
    ) -> list[SyncEventV1]:
        if since_sequence < 0:
            raise ValidationError(f"since_sequence não pode ser negativo: {since_sequence}")
        if limit < 1:
            raise ValidationError(f"limit deve ser >= 1: {limit}")
        if relayed:
            rows = self.session.scalars(
                select(SyncInboxEventModel)
                .where(*self._decided_inbox(sync_generation_id, origin_device_id, since_sequence))
                .order_by(SyncInboxEventModel.sequence)
                .limit(limit)
            )
            return [inbox_to_event_v1(row) for row in rows]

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

    def _decided_inbox(self, gen_id: str, origin: str, since: int):
        """Filtro dos eventos de outra estação que esta já decidiu, depois de ``since``.

        O que aguarda dependência ou decisão de conflito não é repassado: a ordem da Sede é a que vale.
        """
        decided = select(SyncOriginStateModel.last_applied_contiguous_sequence).where(
            SyncOriginStateModel.sync_generation_id == gen_id, SyncOriginStateModel.origin_device_id == origin
        ).scalar_subquery()
        return (
            SyncInboxEventModel.protocol_version == 1,
            SyncInboxEventModel.sync_generation_id == gen_id,
            SyncInboxEventModel.origin_device_id == origin,
            SyncInboxEventModel.sequence > since,
            SyncInboxEventModel.sequence <= decided,
        )

    def relayed_origins(self, peer_id: str) -> list[str]:
        """Outras estações cujos lançamentos esta repassa a ``peer_id``. Só a Sede repassa (R19, D5)."""
        gen_id = self._require_active_generation_id()
        peer = self.session.get(SyncPeerModel, peer_id)
        if peer is None or peer.role != SyncPeerRole.SPOKE.value:
            return []
        from coopera.application.sync.device_recovery_service import DeviceRecoveryService

        local = DeviceRecoveryService(self.session).resolve_validated_device_id()
        return list(self.session.scalars(
            select(SyncOriginStateModel.origin_device_id).where(
                SyncOriginStateModel.sync_generation_id == gen_id,
                SyncOriginStateModel.origin_device_id.not_in((local, peer_id)),
            ).order_by(SyncOriginStateModel.origin_device_id)
        ))

    def export_relay_for_peer(self, *, peer_id: str, limit: int, commit: bool = True) -> tuple[SyncRelayV1, int]:
        """Os lançamentos desta estação e os repassados, até ``limit``, e quantos ficaram para depois.

        Com ``commit=False``, quem chama grava o avanço do envio (ou o desfaz, se o arquivo não saiu).
        """
        own = self.export_batch_for_peer(peer_id=peer_id, limit=limit, commit=commit)
        batches, room = [own] if own.events_count else [], limit - own.events_count
        not_applied: dict[str, str] = {}
        origins = self.relayed_origins(peer_id)
        for origin in origins:
            if room < 1:
                break
            if not self.count_pending_events_for_peer(peer_id=peer_id, origin_device_id=origin):
                continue
            batch = self.export_batch_for_peer(
                peer_id=peer_id, origin_device_id=origin, limit=room, commit=commit
            )
            room -= batch.events_count
            batches.append(batch)
            not_applied.update({row.event_id: row.status for row in self.session.scalars(select(SyncInboxEventModel).where(
                *self._decided_inbox(batch.sync_generation_id, origin, batch.first_sequence - 1),
                SyncInboxEventModel.sequence <= batch.last_sequence,
                SyncInboxEventModel.status != SyncInboxStatus.APPLIED.value,
            ))})
        refused = frozenset(item for item, status in not_applied.items() if status == SyncInboxStatus.REJECTED.value)
        batches = batches or [own]
        relay = SyncRelayV1(tuple(batches), frozenset(not_applied), refused, self._joined(batches, peer_id),
                            hub_view_for(self.session, peer_id))
        pending = sum(
            self.count_pending_events_for_peer(peer_id=peer_id, origin_device_id=origin) for origin in [None, *origins]
        )
        return relay, pending - relay.events_count

    def _joined(self, batches: list[SyncBatchV1], peer_id: str) -> dict[str, str]:
        """Com qual lançamento cada um do pacote foi juntado aqui; o do próprio destinatário tem a vez."""
        sent = {event.event_id for batch in batches for event in batch.events}
        rows = [row for row in self.session.execute(select(
            SyncInboxEventModel.event_id, SyncInboxEventModel.resolution_event_id,
            SyncInboxEventModel.origin_device_id, SyncInboxEventModel.payload_json,
        ).where(
            SyncInboxEventModel.sync_generation_id == batches[0].sync_generation_id,
            SyncInboxEventModel.resolution_event_id.is_not(None),
        )) if row.event_id in sent or (row.origin_device_id == peer_id and row.resolution_event_id in sent)]
        others = {row.resolution_event_id for row in rows}
        payloads = {
            event_id: payload for model in (SyncEventModel, SyncInboxEventModel)
            for event_id, payload in self.session.execute(
                select(model.event_id, model.payload_json).where(model.event_id.in_(others)))
        }
        # O mesmo campo guarda também a versão diferente que substituiu esta: essa não é junção.
        rows = [
            row for row in rows if row.resolution_event_id in payloads
            and state_content(json.loads(row.payload_json)) == state_content(json.loads(payloads[row.resolution_event_id]))
        ]
        joined = {row.event_id: row.resolution_event_id for row in rows if row.event_id in sent}
        joined.update({
            row.resolution_event_id: row.event_id for row in rows
            if row.origin_device_id == peer_id and row.resolution_event_id in sent
        })
        return joined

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

        if origin != local_device_id:
            return self.session.scalar(
                select(func.count()).select_from(SyncInboxEventModel).where(
                    *self._decided_inbox(gen_id, origin, effective_since))
            ) or 0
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
        commit: bool = True,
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
                relayed=origin != local_device_id,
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

            if commit:
                self.session.commit()
            else:
                self.session.flush()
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
