# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de ingestão, custódia idempotente, detecção de equívoco e ACK (Protocolo COOPERA v0.9)."""

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from coopera.application.session_context import SessionContext
from coopera.application.sync.audit_trail import log_sync_write
from coopera.application.sync.contracts import SyncAckV1, SyncBatchV1, jcs_canonical_bytes
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.config import config
from coopera.domain.exceptions import (
    SyncCausalError,
    SyncEquivocationError,
    SyncOriginSuspendedError,
    SyncStaleGenerationError,
    ValidationError,
)
from coopera.domain.value_objects import (
    AuditAction,
    Permission,
    SyncGenerationStatus,
    SyncInboxStatus,
    SyncOriginStreamStatus,
    SyncPeerStatus,
)
from coopera.infrastructure.database.models import (
    SyncDatasetMetadataModel,
    SyncGenerationModel,
    SyncInboxEventModel,
    SyncOriginStateModel,
    SyncPeerModel,
    SyncPeerStreamCheckpointModel,
    SyncSequenceCounterModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.sync.generation_guard import require_operational_generation

NOT_APPLIED_AT_HUB = "NOT_APPLIED_AT_HUB"
SUPERSEDED_AT_HUB = "SUPERSEDED_AT_HUB"
DECIDED_AT_HUB_CODES = (NOT_APPLIED_AT_HUB, SUPERSEDED_AT_HUB)
_AT_HUB_REASONS = {
    NOT_APPLIED_AT_HUB: "A estação principal recusou ou descartou este lançamento, que também não entra aqui.",
    SUPERSEDED_AT_HUB: "Uma versão mais nova deste registro, já decidida na estação principal, substitui esta.",
}


class SyncInboxService:
    """Gerencia custódia durável de lotes recebidos, marcas d'água monotônicas e confirmação (ACK)."""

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
            raise SyncCausalError(f"Geração {meta.current_generation_id} não está ACTIVE.")
        return meta.current_generation_id

    def _get_or_create_origin_state(self, sync_generation_id: str, origin_device_id: str, now: datetime) -> SyncOriginStateModel:
        state = self.session.execute(
            select(SyncOriginStateModel).where(
                SyncOriginStateModel.sync_generation_id == sync_generation_id,
                SyncOriginStateModel.origin_device_id == origin_device_id,
            )
        ).scalar_one_or_none()
        if state is None:
            state = SyncOriginStateModel(
                sync_generation_id=sync_generation_id,
                origin_device_id=origin_device_id,
                status=SyncOriginStreamStatus.ACTIVE.value,
                baseline_frontier_sequence=0,
                last_applied_contiguous_sequence=0,
                custody_contiguous_sequence=0,
                highest_seen_sequence=0,
                suspended_at_utc=None,
                suspension_reason=None,
                updated_at_utc=now,
            )
            self.session.add(state)
            self.session.flush()
        return state

    def _recompute_custody_contiguous(self, origin_state: SyncOriginStateModel) -> int:
        """Avança custody_contiguous_sequence sobre a cadeia contígua custodiada sem lacunas."""
        current = origin_state.custody_contiguous_sequence
        stmt = (
            select(SyncInboxEventModel.sequence)
            .where(
                SyncInboxEventModel.sync_generation_id == origin_state.sync_generation_id,
                SyncInboxEventModel.origin_device_id == origin_state.origin_device_id,
                SyncInboxEventModel.sequence > current,
                or_(
                    SyncInboxEventModel.status != SyncInboxStatus.REJECTED.value,
                    SyncInboxEventModel.rejection_code.in_(DECIDED_AT_HUB_CODES),
                ),
            )
            .order_by(SyncInboxEventModel.sequence.asc())
        )
        seqs = self.session.execute(stmt).scalars().all()
        for seq in seqs:
            if seq == current + 1:
                current = seq
            elif seq > current + 1:
                break
        return current

    def ingest_batch(
        self,
        batch: SyncBatchV1,
        *,
        responder_device_id: str | None = None,
        not_applied: frozenset[str] = frozenset(),
        refused: frozenset[str] = frozenset(),
        joined: Mapping[str, str] | None = None,
    ) -> SyncAckV1:
        """Valida e custodia atomicamente um SyncBatchV1, retornando SyncAckV1 com fronteira contígua.

        ``not_applied``: eventos repassados que a Sede não aplicou; ficam guardados, sem entrar (R19).
        ``refused``: os que, entre esses, a Sede recusou ou descartou (os outros foram substituídos).
        ``joined``: com qual lançamento a Sede juntou uma versão igual, por ``event_id``.
        """
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        coordinator = LocalSyncMutationCoordinator(self.session)
        coordinator.acquire_begin_immediate()

        equivocation_error: SyncCausalError | None = None
        try:
            active_gen = self._require_active_generation_id()
            if batch.sync_generation_id != active_gen:
                raise SyncStaleGenerationError(
                    f"Geração divergente no lote {batch.batch_id}: "
                    f"esperada {active_gen}, recebida {batch.sync_generation_id}."
                )

            now = datetime.now(UTC)
            origin_state = self._get_or_create_origin_state(active_gen, batch.origin_device_id, now)
            if origin_state.status != SyncOriginStreamStatus.ACTIVE.value:
                raise SyncOriginSuspendedError(
                    f"Fluxo da origem '{batch.origin_device_id}' não está ACTIVE (status: {origin_state.status}).",
                    origin_device_id=batch.origin_device_id,
                    reason=origin_state.suspension_reason,
                )

            accepted_ids: list[str] = []
            duplicate_ids: list[str] = []
            rejected_events: list[dict[str, str]] = []
            max_seen = origin_state.highest_seen_sequence
            batch_event_ids: set[str] = set()
            # S05 (Inc 153): os eventos do lote ficam num ponto de salvamento. Num equívoco, o lote é
            # desfeito inteiro e só a suspensão da origem (criada antes do ponto) é gravada.
            batch_savepoint = self.session.begin_nested()

            for ev in batch.events:
                try:
                    ev.verify_integrity()
                except ValidationError as exc:
                    rejected_events.append(
                        {"event_id": ev.event_id, "code": "INTEGRITY_FAILED", "reason": str(exc)}
                    )
                    continue

                # 1. Verificar slot causal (sync_generation_id, origin_device_id, sequence)
                existing_slot = self.session.execute(
                    select(SyncInboxEventModel).where(
                        SyncInboxEventModel.sync_generation_id == active_gen,
                        SyncInboxEventModel.origin_device_id == ev.origin_device_id,
                        SyncInboxEventModel.sequence == ev.sequence,
                    )
                ).scalar_one_or_none()

                if existing_slot is not None:
                    if (
                        existing_slot.event_fingerprint == ev.event_fingerprint
                        and existing_slot.event_id == ev.event_id
                    ):
                        duplicate_ids.append(ev.event_id)
                        max_seen = max(max_seen, ev.sequence)
                        continue
                    # Equívoco causal: mesmo (gen, origin, seq) com fingerprint ou event_id distinto!
                    origin_state.status = SyncOriginStreamStatus.SUSPENDED.value
                    origin_state.suspended_at_utc = now
                    origin_state.suspension_reason = "EQUIVOCATION_DETECTED"
                    origin_state.updated_at_utc = now
                    equivocation_error = SyncEquivocationError(
                        f"EQUIVOCATION_DETECTED: conflito de fingerprint no slot "
                        f"({active_gen}, {ev.origin_device_id}, seq={ev.sequence}). Origem suspensa.",
                        origin_device_id=ev.origin_device_id,
                        sequence=ev.sequence,
                    )
                    break

                # 2. Verificar unicidade global de event_id
                existing_by_id = self.session.execute(
                    select(SyncInboxEventModel).where(SyncInboxEventModel.event_id == ev.event_id)
                ).scalar_one_or_none()
                if existing_by_id is not None or ev.event_id in batch_event_ids:
                    origin_state.status = SyncOriginStreamStatus.SUSPENDED.value
                    origin_state.suspended_at_utc = now
                    origin_state.suspension_reason = "EQUIVOCATION_DETECTED"
                    origin_state.updated_at_utc = now
                    equivocation_error = SyncEquivocationError(
                        f"EQUIVOCATION_DETECTED: event_id '{ev.event_id}' reutilizado em outra sequência. Origem suspensa.",
                        origin_device_id=ev.origin_device_id,
                        sequence=ev.sequence,
                    )
                    break

                payload_str = jcs_canonical_bytes(ev.payload).decode("utf-8")
                skipped = ev.event_id in not_applied
                skip_code = NOT_APPLIED_AT_HUB if ev.event_id in refused else SUPERSEDED_AT_HUB
                inbox_row = SyncInboxEventModel(
                    inbox_event_id=str(uuid.uuid4()),
                    event_id=ev.event_id,
                    protocol_version=ev.protocol_version,
                    sync_generation_id=ev.sync_generation_id,
                    origin_device_id=ev.origin_device_id,
                    sequence=ev.sequence,
                    entity_type=ev.entity_type,
                    entity_id=ev.entity_id,
                    operation=ev.operation.value if hasattr(ev.operation, "value") else str(ev.operation),
                    base_version=ev.base_version,
                    new_version=ev.new_version,
                    base_state_hash=ev.base_state_hash,
                    new_state_hash=ev.new_state_hash,
                    payload_json=payload_str,
                    event_fingerprint=ev.event_fingerprint,
                    resolution_metadata_json=ev.resolution_metadata_json,
                    event_created_at_utc=ev.created_at_utc,
                    status=(SyncInboxStatus.REJECTED if skipped else SyncInboxStatus.RECEIVED).value,
                    received_at_utc=now,
                    applied_at_utc=None,
                    conflict_id=None,
                    resolution_event_id=(joined or {}).get(ev.event_id),
                    rejection_code=skip_code if skipped else None,
                    rejection_reason=_AT_HUB_REASONS[skip_code] if skipped else None,
                )
                self.session.add(inbox_row)
                batch_event_ids.add(ev.event_id)
                accepted_ids.append(ev.event_id)
                max_seen = max(max_seen, ev.sequence)

            if equivocation_error is not None:
                # Desfaz os eventos do lote e grava só a suspensão da origem antes do erro fail-closed.
                batch_savepoint.rollback()
                origin_state.status = SyncOriginStreamStatus.SUSPENDED.value
                origin_state.suspended_at_utc = now
                origin_state.suspension_reason = "EQUIVOCATION_DETECTED"
                origin_state.updated_at_utc = now
                try:
                    # N08 (Inc 169): a suspensão entra na trilha, na mesma transação. C-08 (Inc 181):
                    # dentro do try, para que a falha da trilha também desfaça a sessão.
                    AuditRepository(self.session).log(
                        action=AuditAction.UPDATE,
                        entity_name="SyncOriginState",
                        entity_id=batch.origin_device_id,
                        user=(
                            SessionContext.get_current_username()
                            if SessionContext.is_authenticated() else "sistema"
                        ),
                        user_id=SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None,
                        details={
                            "status": origin_state.status,
                            "reason": origin_state.suspension_reason,
                            "sync_generation_id": active_gen,
                            "batch_id": batch.batch_id,
                        },
                        session=self.session,
                        commit=False,
                    )
                    self.session.commit()
                except Exception:
                    # N12a (Inc 169): commit que falha não deixa a sessão pela metade.
                    self.session.rollback()
                    raise
                raise equivocation_error

            self.session.flush()  # o commit final libera também o ponto de salvamento do lote
            new_custody = self._recompute_custody_contiguous(origin_state)
            origin_state.custody_contiguous_sequence = max(origin_state.custody_contiguous_sequence, new_custody)
            origin_state.highest_seen_sequence = max(max_seen, origin_state.custody_contiguous_sequence)
            origin_state.updated_at_utc = now
            skipped_ids = [event_id for event_id in accepted_ids if event_id in not_applied]
            if skipped_ids:
                log_sync_write(
                    self.session,
                    action=AuditAction.UPDATE,
                    entity_name="SyncOriginState",
                    entity_id=batch.origin_device_id,
                    details={"event": "not_applied_at_hub", "batch_id": batch.batch_id, "event_ids": skipped_ids},
                )

            self.session.commit()

            return SyncAckV1(
                protocol_version=1,
                ack_id=str(uuid.uuid4()),
                batch_id=batch.batch_id,
                sync_generation_id=active_gen,
                responder_device_id=responder_device_id or config.sync.device_id,
                origin_device_id=batch.origin_device_id,
                acknowledged_custody_sequence=origin_state.custody_contiguous_sequence,
                applied_contiguous_sequence=origin_state.last_applied_contiguous_sequence,
                highest_seen_sequence=origin_state.highest_seen_sequence,
                created_at_utc=now,
                accepted_event_ids=tuple(accepted_ids),
                duplicate_event_ids=tuple(duplicate_ids),
                rejected_events=tuple(rejected_events),
            )
        except Exception as exc:
            # C-08 (Inc 181): só o próprio erro de equívoco sai sem rollback (a suspensão já foi
            # gravada); qualquer outra falha desfaz a sessão.
            if exc is not equivocation_error:
                self.session.rollback()
            raise

    def apply_ack(self, ack: SyncAckV1, *, peer_id: str) -> SyncPeerStreamCheckpointModel:
        """Processa SyncAckV1 no emissor, avançando last_acknowledged_custody_sequence monotonicamente."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        coordinator = LocalSyncMutationCoordinator(self.session)
        coordinator.acquire_begin_immediate()
        try:
            active_gen = self._require_active_generation_id()
            if ack.sync_generation_id != active_gen:
                raise SyncCausalError(
                    f"ACK {ack.ack_id} pertence a geração divergente: esperada {active_gen}, recebida {ack.sync_generation_id}."
                )

            peer = self.session.execute(
                select(SyncPeerModel).where(SyncPeerModel.peer_id == peer_id)
            ).scalar_one_or_none()
            if peer is None:
                raise SyncCausalError(f"Peer '{peer_id}' não encontrado em sync_peers.")
            if peer.status == SyncPeerStatus.REVOKED.value:
                raise SyncCausalError(f"ACK recusado: peer '{peer_id}' está REVOKED.")

            cp = self.session.execute(
                select(SyncPeerStreamCheckpointModel).where(
                    SyncPeerStreamCheckpointModel.peer_id == peer_id,
                    SyncPeerStreamCheckpointModel.sync_generation_id == active_gen,
                    SyncPeerStreamCheckpointModel.origin_device_id == ack.origin_device_id,
                )
            ).scalar_one_or_none()
            if cp is None:
                raise SyncCausalError(
                    f"Checkpoint ausente para ({peer_id}, {active_gen}, {ack.origin_device_id})."
                )

            acknowledged = ack.acknowledged_custody_sequence
            if ack.origin_device_id != config.sync.device_id:
                # Repasse: depois de restaurar a Sede, o posto pode já ter mais do que ela enviou de novo.
                # O que passar do enviado vai outra vez e é reconhecido como repetido.
                acknowledged = min(acknowledged, cp.last_sent_sequence)
            elif acknowledged > cp.last_sent_sequence:
                # X-04 (27/12/2026): a marca do que foi enviado volta no tempo com a cópia restaurada, e um pacote
                # leva no máximo 2.000 lançamentos. O posto que já tinha todos confirma além do enviado, e recusar
                # parava a troca para sempre. O limite é o que esta estação lançou de fato: acima dele, o par conhece
                # números que esta base não tem (cópia antiga trazida à mão), e o comprovante continua recusado.
                recorded = self.session.scalar(select(SyncSequenceCounterModel.last_sequence).where(
                    SyncSequenceCounterModel.sync_generation_id == active_gen,
                    SyncSequenceCounterModel.origin_device_id == ack.origin_device_id,
                )) or 0
                if acknowledged > recorded:
                    raise SyncCausalError(
                        f"ACK inválido: acknowledged_custody_sequence ({acknowledged}) excede o último número "
                        f"lançado nesta estação ({recorded})."
                    )
                cp.last_sent_sequence = acknowledged

            previous_ack = cp.last_acknowledged_custody_sequence
            cp.last_acknowledged_custody_sequence = max(
                cp.last_acknowledged_custody_sequence, acknowledged
            )
            cp.updated_at_utc = datetime.now(UTC)
            # A-N08 (Inc 186): o avanço da confirmação recebida vai para a trilha, na mesma transação.
            if cp.last_acknowledged_custody_sequence != previous_ack:
                log_sync_write(
                    self.session,
                    action=AuditAction.UPDATE,
                    entity_name="SyncPeerStreamCheckpoint",
                    entity_id=f"{peer_id}:{active_gen}:{ack.origin_device_id}",
                    details={
                        "event": "ack_applied",
                        "peer_id": peer_id,
                        "sync_generation_id": active_gen,
                        "origin_device_id": ack.origin_device_id,
                        "ack_id": ack.ack_id,
                        "previous_last_acknowledged_custody_sequence": previous_ack,
                        "last_acknowledged_custody_sequence": cp.last_acknowledged_custody_sequence,
                    },
                )
            self.session.commit()
            return cp
        except Exception:
            self.session.rollback()
            raise
