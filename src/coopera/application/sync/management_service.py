# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de fachada da camada de aplicação para a tela SyncView (COOPERA v0.9).

Isola completamente a camada de apresentação (PySide6) de sessões SQLAlchemy e
modelos ORM, expondo exclusivamente DTOs imutáveis e operações protegidas por RBAC.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import uuid
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

from sqlalchemy import String, func, literal, select, union_all
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from coopera.application.private_cash import correct_contribution_cash, count_outdated_cash
from coopera.application.receiving_stock import align_receiving_stock
from coopera.application.session_context import SessionContext
from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.batch_export_service import SyncBatchExportService
from coopera.application.sync.batch_export_service import inbox_to_event_v1 as _inbox_to_event_v1
from coopera.application.sync.bootstrap_service import has_any_local_business_records
from coopera.application.sync.contracts import SyncAckV1, SyncBatchV1, SyncEventV1, SyncHubViewV1
from coopera.application.sync.generation_rotation import (
    RESTARTED_ON_NEW_COMPUTER,
    DiscardedVersion,
    GenerationRotationResultDTO,
    rotate_generation,
    write_discarded_report,
)
from coopera.application.sync.hub_view import WAITING_STATUSES, hub_view_for
from coopera.application.sync.inbox_service import SyncInboxService
from coopera.application.sync.keystore import (
    SecureChannelKeyStoreProtocol,
    get_default_channel_keystore,
)
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.application.sync.readable_report import REFERENCE_FIELDS, NameBook, describe_payload
from coopera.application.sync.reconciliation_service import (
    SUSPENDED_ORIGIN_DEFERRED,
    ReconciliationSummary,
    SyncReconciliationService,
    awaits_station_update,
    is_sqlite_contention,
)
from coopera.application.sync.recovery_apply import (
    RecoveryApplyResultDTO,
    RecoveryQuarantineApplier,
    dependents_of,
    known_state,
)
from coopera.application.sync.recovery_apply import summary_details as apply_summary_details
from coopera.application.sync.recovery_evidence import (
    CAPTURED_AT_FORMAT,
    FRESHNESS_CHALLENGE_REUSED,
    FRESHNESS_PROVEN,
    FRESHNESS_UNKNOWN_CHALLENGE,
    FRESHNESS_UNSOLICITED,
    JOURNAL_STATE,
    RecoveryChallengeDTO,
    RecoveryComparisonDTO,
    RecoveryEventEvidenceDTO,
    RecoveryEvidenceDTO,
    RecoveryInventoryDTO,
    RecoveryObservationDTO,
    RecoveryOriginFrontierDTO,
    RecoveryPeerStatusDTO,
    compare_recovery_evidence,
)
from coopera.application.sync.recovery_guidance import ConsultModeDTO, next_recovery_step
from coopera.application.sync.recovery_quarantine import (
    MAX_RECOVERY_EVENTS,
    RecoveryCoverageDTO,
    RecoveryEventsPackageDTO,
    RecoveryQuarantineResultDTO,
    classify_recovered_events,
    expand_ranges,
    expand_slots,
    sequence_ranges,
    slots_by_origin,
)
from coopera.application.sync.recovery_readiness import (
    NEW_COMPUTER,
    NO_REQUIRED_PEERS,
    PEER_DIVERGENCE,
    PeerConfirmationFacts,
    PeerFacts,
    RecoveryReadinessDTO,
    RecoveryReleaseResultDTO,
    evaluate_recovery_readiness,
    restart_overrides,
)
from coopera.application.sync.spoke_join import (
    SPOKE_JOIN_AUDIT_ENTITY,
    JoinAcceptedDTO,
    JoinPackageIssuedDTO,
    JoinPreparationCheckDTO,
    RejoinPreviewDTO,
    SpokeJoinExporter,
    SpokeJoinImporter,
    fit_station_name,
    identity_took_part,
    own_identities,
    read_join_package,
)
from coopera.application.sync.station_local import (
    raise_if_station_local_data,
    station_local_counts,
    station_local_labels,
)
from coopera.config import config
from coopera.domain.backup_exceptions import DatabaseUnderMaintenanceError
from coopera.domain.exceptions import (
    SyncCausalError,
    SyncEquivocationError,
    SyncOperationAlreadyDoneError,
    SyncOriginSuspendedError,
    SyncPairingNotActiveError,
    SyncPeersDisagreeError,
    SyncQuarantineNotAppliedError,
    SyncRecoveryBlockedError,
    ValidationError,
)
from coopera.domain.value_objects import (
    AuditAction,
    Permission,
    SyncConflictStatus,
    SyncGenerationStatus,
    SyncInboxStatus,
    SyncPairingStatus,
    SyncPeerRole,
    SyncPeerStatus,
    SyncResolutionStrategy,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    AuditLogModel,
    CooperativeModel,
    SyncConflictModel,
    SyncDatasetMetadataModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncInboxEventModel,
    SyncOriginStateModel,
    SyncPairingModel,
    SyncPeerModel,
    SyncPeerStreamCheckpointModel,
    SyncSequenceCounterModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.sync.package_transport import (
    MAX_PACKAGE_ARCHIVE_BYTES,
    SyncPackageTransport,
    _validate_safe_package_path,
)
from coopera.utils import formatting
from coopera.utils.atomic_io import safe_create_temp_file
from coopera.utils.device import renew_device_id

__all__ = [
    "GenerationRotationResultDTO",
    "JoinAcceptedDTO",
    "JoinPackageIssuedDTO",
    "PeerRevocationResultDTO",
    "RecoveryApplyResultDTO",
    "RecoveryChallengeDTO",
    "RecoveryComparisonDTO",
    "RecoveryCoverageDTO",
    "RecoveryEventEvidenceDTO",
    "RecoveryEvidenceDTO",
    "RecoveryInventoryDTO",
    "RecoveryObservationDTO",
    "RecoveryOriginFrontierDTO",
    "RecoveryPeerStatusDTO",
    "RecoveryQuarantineResultDTO",
    "RecoveryReadinessDTO",
    "RecoveryReleaseResultDTO",
    "SyncManagementService",
]


@dataclass(frozen=True)
class PeerRevocationResultDTO:
    """Resultado da revogação auditada de um dispositivo."""

    peer_id: str
    device_name: str
    revoked_at_utc: str
    revoked_pairings: int
    during_recovery: bool
    keys_removed: bool
    discarded_events: int = 0  # devolvidos por ele que não entraram nesta base
    report_path: str | None = None  # planilha com eles


@dataclass(frozen=True)
class RejoinIdentityDTO:
    """Identidade deste computador para a readesão."""

    device_id: str
    renewable: bool = False  # base restaurada de um posto, sem numeração desta identidade
    already_used: bool = False  # a própria cópia mostra que esta identidade já participou: a principal vai recusar


@dataclass(frozen=True)
class SyncOverviewDTO:
    """Resumo operacional de sincronização exibido nos indicadores da SyncView."""

    active_generation_id: str | None
    local_device_id: str
    peers_count: int
    open_conflicts_count: int
    pending_inbox_count: int
    recovery_required: bool = False


@dataclass(frozen=True)
class RecoveryDiagnosticDTO:
    generation_id: str | None
    recovery_required: bool
    local_event_count: int
    last_local_sequence: int


logger = logging.getLogger(__name__)

RECOVERY_CHALLENGE_ENTITY = "SyncRecoveryChallenge"
RECOVERY_RESPONSE_ENTITY = "SyncRecoveryChallengeResponse"
RECOVERY_COMPARISON_ENTITY = "SyncRecoveryComparison"
RECOVERY_EVENTS_RESPONSE_ENTITY = "SyncRecoveryEventsResponse"
RECOVERY_QUARANTINE_ENTITY = "SyncRecoveryQuarantine"
RECOVERY_APPLY_ENTITY = "SyncRecoveryQuarantineApply"
RECOVERY_RELEASE_ENTITY = "SyncRecoveryRelease"
SPOKE_JOIN_ENTITY = SPOKE_JOIN_AUDIT_ENTITY
PEER_REVOCATION_ENTITY = "SyncPeerRevocation"
GENERATION_ROTATION_ENTITY = "SyncGenerationRotation"
SYNC_ACTIVATION_ENTITY = "SyncGenerationActivation"
_HEX64_CHARS = frozenset("0123456789abcdef")


def quarantine_problems(damaged: int, unreadable: int) -> list[str]:
    """Partes da recusa de aplicar a quarentena, cada uma concordando com a sua contagem."""
    plural = formatting.plural
    problems = []
    if damaged:
        problems.append(f"{formatting.format_count(damaged)} {plural(damaged, 'cópia guardada danificada', 'cópias guardadas danificadas')}")
    if unreadable:
        problems.append(
            f"{formatting.format_count(unreadable)} {plural(unreadable, 'registro de guarda ilegível', 'registros de guarda ilegíveis')}"
        )
    return problems


def _is_legacy_copy(path: Path) -> bool:
    """N02 (Inc 170): cópia guardada no formato antigo, sem criptografia, que a leitura recusa."""
    from coopera.infrastructure.sync.package_transport import is_legacy_package

    return is_legacy_package(path)


def _left_out_slots(applications, generation_id: str) -> set[tuple[str, int]]:
    """Posições que o administrador deixou de fora ao aplicar a quarentena desta geração."""
    return {
        slot for _, details in applications if details and details.get("generation_id") == generation_id
        for slot in expand_slots(details.get("excluded_divergent") or {}) or ()
    }


def guarded_loss_text(device_name: str, count: int, versions: int) -> str:
    """X-03 (27/12/2026): o que o dispositivo devolveu, não entrou nesta base e deixa de se abrir sem a chave dele."""
    plural = formatting.plural
    text = (
        f"«{device_name}» devolveu {formatting.format_count(count)} "
        f"{plural(count, 'lançamento que está guardado', 'lançamentos que estão guardados')} aqui e não "
        f"{plural(count, 'entrou', 'entraram')} nesta base."
    )
    if versions:
        text += (
            f" {formatting.format_count(versions)} {plural(versions, 'é outra versão', 'são outras versões')} do que está "
            "aqui, ou ficou de fora por decisão do Administrador: só sai numa planilha."
        )
    if count > versions:
        text += " Use “Aplicar eventos guardados” antes de revogar, para não perder o que ainda pode entrar."
    return text + " Depois da revogação, a cópia guardada não se abre mais."


def divergence_refusal(divergent: int) -> str:
    """Recusa de aplicar a quarentena enquanto houver divergências sem decisão humana."""
    plural = formatting.plural
    return (
        f"Há {formatting.format_count(divergent)} {plural(divergent, 'divergência', 'divergências')} entre a base e as devoluções. "
        f"{plural(divergent, 'Ela precisa', 'Elas precisam')} de decisão humana antes de qualquer aplicação. "
        "Nada foi aplicado."
    )


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX64_CHARS


def _aware_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _restored_at(recovery_metadata_json: str | None) -> datetime | None:
    """Momento da última restauração registrado pelo coordenador; ``None`` se ilegível."""
    try:
        metadata = json.loads(recovery_metadata_json or "")
        value = metadata["restored_at_utc"] if isinstance(metadata, dict) else None
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else None
    except (ValueError, KeyError, TypeError):
        return None
    if parsed is None or parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _own_baseline(session: Session, generation_id: str, local_id: str) -> int:
    """Numeração que este computador já tinha quando esta geração começou nele (zero, se nada havia)."""
    return session.scalar(select(SyncOriginStateModel.baseline_frontier_sequence).where(
        SyncOriginStateModel.sync_generation_id == generation_id,
        SyncOriginStateModel.origin_device_id == local_id,
    )) or 0


@dataclass(frozen=True)
class _GuardedPackage:
    """Cópia que um dispositivo devolveu, com o que a auditoria da guarda registrou dela."""

    digest: str
    peer_id: str
    path: Path
    condition: str  # OPENS, LOST, DAMAGED, LEGACY ou REPLACED
    recovered: frozenset[tuple[str, int]]
    divergent: frozenset[tuple[str, int]]

    OPENS: ClassVar[str] = "ABRE"
    LOST: ClassVar[str] = "SEM_CHAVE"  # o dispositivo foi revogado
    DAMAGED: ClassVar[str] = "DANIFICADA"
    # N02 (Inc 170): guardada antes do Inc 159, no formato sem criptografia que a leitura recusa. Não promete
    # cobertura; continua guardada como evidência.
    LEGACY: ClassVar[str] = "SEM_CRIPTOGRAFIA"
    # 27/12/2026: danificada, mas nada depende mais dela. Sem isto, o arquivo original perdido prendia a base.
    REPLACED: ClassVar[str] = "SUBSTITUIDA"

    @property
    def slots(self) -> frozenset[tuple[str, int]]:
        return self.recovered | self.divergent


def _revoked_peers(session: Session) -> set[str]:
    """Dispositivos revogados: a chave do canal foi apagada, e nada que eles mandaram se abre mais."""
    return set(session.scalars(select(SyncPeerModel.peer_id).where(
        SyncPeerModel.status == SyncPeerStatus.REVOKED.value)))


def _known_events(session: Session, generation_id: str) -> dict[tuple[str, int], tuple[str, str]]:
    """Posições que esta estação tem (journal e inbox, qualquer situação) e suas identidades."""
    known: dict[tuple[str, int], tuple[str, str]] = {}
    for origin, sequence, event_id, fingerprint, _state in _read_evidence_events(session, generation_id):
        known.setdefault((origin, sequence), (event_id, fingerprint))
    return known


def recovery_quarantine_dir() -> Path:
    """Pasta dos pacotes de devolução guardados sem aplicar (dentro do diretório de dados)."""
    return config.data_dir / "recovery" / "quarantine"


def _file_sha256(path: Path, *, limited: bool = True) -> str:
    """SHA-256 de um arquivo guardado; com ``limited`` recusa o que passa do teto do pacote (A-N06)."""
    digest = hashlib.sha256()
    total = 0
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                total += len(chunk)
                if limited and total > MAX_PACKAGE_ARCHIVE_BYTES:
                    raise ValidationError("Arquivo de evidência excede o tamanho máximo.")
                digest.update(chunk)
    except OSError as exc:
        raise ValidationError(f"Arquivo de evidência inacessível: {path}") from exc
    return digest.hexdigest()


def _read_package_once(path: Path, label: str) -> bytes:
    """Lê o pacote recebido uma única vez, com teto (A-N06, Inc 185).

    Autenticação, resumo e cópia usam estes bytes. Ler o caminho de novo permitiria trocar o arquivo
    entre as leituras e devolvê-lo depois (A-B-A): a estação autenticaria um conteúdo e guardaria outro.
    """
    _validate_safe_package_path(path)
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_PACKAGE_ARCHIVE_BYTES + 1)
    except OSError as exc:
        raise ValidationError(f"Arquivo de {label} inacessível: {path}") from exc
    if len(data) > MAX_PACKAGE_ARCHIVE_BYTES:
        raise ValidationError(f"Arquivo de {label} excede o tamanho máximo.")
    return data


def _observation(row: AuditLogModel, details: dict | None) -> RecoveryObservationDTO | None:
    """Converte um registro de comparação; registros alterados ou incompletos retornam None."""
    ints = ("matching_count", "only_local_count", "only_remote_count", "divergent_count", "state_difference_count")
    strs = ("peer_device_id", "generation_id", "package_sha256", "freshness", "remote_captured_at_utc")
    if (
        details is None
        or any(not isinstance(details.get(key), str) for key in strs)
        or any(type(details.get(key)) is not int for key in ints)
        or type(details.get("sequence_reuse_risk")) is not bool
        or not (details.get("challenge_id") is None or isinstance(details.get("challenge_id"), str))
    ):
        return None
    return RecoveryObservationDTO(
        peer_device_id=details["peer_device_id"],
        recorded_at_utc=row.timestamp.strftime(CAPTURED_AT_FORMAT) if row.timestamp else "",
        operator=row.user,
        package_sha256=details["package_sha256"],
        freshness=details["freshness"],
        challenge_id=details["challenge_id"],
        remote_captured_at_utc=details["remote_captured_at_utc"],
        sequence_reuse_risk=details["sequence_reuse_risk"],
        **{key: details[key] for key in ints},
    )


def _read_evidence_events(session: Session, generation_id: str) -> list:
    """Referências do journal local e da inbox, com o estado de cada uma."""
    local_events = select(
        SyncEventModel.origin_device_id, SyncEventModel.sequence,
        SyncEventModel.event_id, SyncEventModel.event_fingerprint,
        literal(JOURNAL_STATE, type_=String),
    ).where(SyncEventModel.sync_generation_id == generation_id,
            SyncEventModel.protocol_version == 1)
    received_events = select(
        SyncInboxEventModel.origin_device_id, SyncInboxEventModel.sequence,
        SyncInboxEventModel.event_id, SyncInboxEventModel.event_fingerprint,
        SyncInboxEventModel.status,
    ).where(SyncInboxEventModel.sync_generation_id == generation_id)
    return list(session.execute(union_all(local_events, received_events)).all())


def _read_evidence_frontiers(session: Session, generation_id: str) -> tuple[RecoveryOriginFrontierDTO, ...]:
    """Contadores e marcas d'água por origem na mesma fotografia das referências."""
    counters = dict(session.execute(
        select(SyncSequenceCounterModel.origin_device_id, SyncSequenceCounterModel.last_sequence)
        .where(SyncSequenceCounterModel.sync_generation_id == generation_id)
    ).all())
    states = {
        row.origin_device_id: row for row in session.execute(
            select(
                SyncOriginStateModel.origin_device_id,
                SyncOriginStateModel.highest_seen_sequence,
                SyncOriginStateModel.custody_contiguous_sequence,
                SyncOriginStateModel.last_applied_contiguous_sequence,
            ).where(SyncOriginStateModel.sync_generation_id == generation_id)
        ).all()
    }
    return tuple(
        RecoveryOriginFrontierDTO(
            origin_device_id=origin,
            counter_last_sequence=counters.get(origin),
            highest_seen_sequence=states[origin].highest_seen_sequence if origin in states else None,
            custody_contiguous_sequence=(
                states[origin].custody_contiguous_sequence if origin in states else None
            ),
            last_applied_contiguous_sequence=(
                states[origin].last_applied_contiguous_sequence if origin in states else None
            ),
        )
        for origin in sorted(counters.keys() | states.keys())
    )


@dataclass(frozen=True)
class SyncPeerSummaryDTO:
    """Resumo de dispositivo remoto e seu checkpoint na geração ativa."""

    peer_id: str
    device_name: str
    role: str
    status: str
    last_sent_sequence: int
    last_acknowledged_custody_sequence: int
    has_active_pairing: bool = False


@dataclass(frozen=True)
class SyncConflictDTO:
    """DTO de conflito concorrente em aberto para comparação lado a lado na UI."""

    conflict_id: str
    entity_type: str
    entity_id: str
    detected_at_utc: datetime
    local_version: int
    remote_version: int
    remote_origin_device_id: str | None
    local_payload_pretty: str
    remote_payload_pretty: str
    names: dict[str, str] = field(default_factory=dict)  # identificador citado -> nome do cadastro


@dataclass(frozen=True)
class SyncPendingEventDTO:
    """DTO de evento remoto em estado PENDING_DEPENDENCY aguardando entidade referenciada."""

    event_id: str
    origin_device_id: str
    sequence: int
    entity_type: str
    entity_id: str
    operation: str
    received_at_utc: datetime
    # Incremento 69: registro recebido e recusado que esta alteração espera (None se ainda não chegou)
    waiting_on_entity_type: str | None = None
    waiting_on_entity_id: str | None = None
    waiting_on_rejection_code: str | None = None
    waiting_on_rejection_reason: str | None = None
    # Alterações seguintes da mesma origem guardadas sem aplicar enquanto esta espera
    blocked_after_count: int = 0
    # Inc 213: tipo de registro de uma versão mais nova; espera a atualização e não pode ser descartado
    needs_update: bool = False


@dataclass(frozen=True)
class PendingDiscardDTO:
    """Pendência descartada (com auditoria) e se o recebimento daquela origem retomou depois dela."""

    event_id: str
    origin_device_id: str
    sequence: int
    entity_type: str
    entity_id: str
    operation: str
    resumed: bool


@dataclass(frozen=True)
class SyncPackageResultDTO:
    """Resultado consolidado de exportação ou importação de pacote .coopera-data."""

    operation: str
    package_path: str
    events_count: int
    applied_count: int = 0
    conflict_count: int = 0
    rejected_count: int = 0
    ack_path: str | None = None
    ack_error: str | None = None
    pending_origins_deferred: bool = False
    relayed_count: int = 0  # incluídos que vieram de outras estações (R19)
    remaining_count: int = 0  # ficaram para o próximo pacote (R20)
    refused_at_hub: tuple[tuple[str, str], ...] = ()  # (tipo, resumo) do que a Sede recusou de outras estações
    refused_origins: int = 0  # estações de origem suspensas, cujos lançamentos não entraram
    followed_hub: int = 0  # registros que passaram a mostrar a versão que vale na Sede


# R20: teto de lançamentos por pacote. A fila só anda quando o comprovante volta; com 500, uma carga
# inicial comum pedia várias viagens de pendrive. A leitura aceita até 50 MiB descompactados.
MAX_PACKAGE_EVENTS = 2000


def _pretty_json(raw: str) -> str:
    try:
        return json.dumps(json.loads(raw), indent=2, ensure_ascii=False, sort_keys=True)
    except Exception:
        return raw


class SyncManagementService:
    """Orquestrador de alto nível da sincronização local v0.9 para consumo pela UI."""

    def __init__(
        self,
        session: Session | None = None,
        keystore: SecureChannelKeyStoreProtocol | None = None,
    ):
        self._injected_session = session
        self._keystore: SecureChannelKeyStoreProtocol = keystore or get_default_channel_keystore()

    def _get_session(self) -> tuple[Session, bool]:
        if self._injected_session is not None:
            return self._injected_session, False
        return get_session_factory()(), True

    def _require_sync_view_access(self) -> None:
        SessionContext.require_any_permission(
            Permission.SYNC_EXECUTE,
            Permission.SYNC_RESOLVE_CONFLICT,
            Permission.SYNC_MANAGE_DEVICE,
        )

    def get_recovery_diagnostic(self) -> RecoveryDiagnosticDTO:
        """Resume apenas o journal local; não compara pares nem autoriza retomada."""
        self._require_sync_view_access()
        session, should_close = self._get_session()
        try:
            meta = session.get(SyncDatasetMetadataModel, 1)
            generation_id = meta.current_generation_id if meta else None
            generation = session.get(SyncGenerationModel, generation_id) if generation_id else None
            count, last = session.execute(
                select(func.count(SyncEventModel.event_id), func.max(SyncEventModel.sequence)).where(
                    SyncEventModel.sync_generation_id == generation_id,
                    SyncEventModel.origin_device_id == config.sync.device_id,
                    SyncEventModel.protocol_version == 1,
                )
            ).one()
            return RecoveryDiagnosticDTO(
                generation_id=generation_id,
                recovery_required=bool(generation_id and (generation is None or generation.status != "ACTIVE")),
                local_event_count=int(count),
                last_local_sequence=int(last or 0),
            )
        finally:
            if should_close:
                session.close()

    def get_recovery_evidence(self) -> RecoveryEvidenceDTO:
        """Captura referências locais e fronteiras numa única fotografia de leitura.

        Não autentica, não autoriza retomada e não substitui os pares. Com sessão própria,
        um ``BEGIN`` explícito impede que um commit concorrente entre as consultas misture
        estados diferentes (o SQLite legado não abre fotografia apenas com SELECT).
        """
        self._require_sync_view_access()
        session, should_close = self._get_session()
        try:
            if should_close:
                session.connection().exec_driver_sql("BEGIN")
            meta = session.scalar(
                select(SyncDatasetMetadataModel)
                .where(SyncDatasetMetadataModel.id == 1)
                .execution_options(populate_existing=True)
            )
            if meta is None or not meta.current_generation_id:
                raise SyncCausalError("Nenhuma geração de sincronização disponível para diagnóstico.")
            generation = session.scalar(
                select(SyncGenerationModel)
                .where(SyncGenerationModel.generation_id == meta.current_generation_id)
                .execution_options(populate_existing=True)
            )
            if generation is None or generation.status not in {"ACTIVE", "RECOVERY_INCOMPLETE"}:
                raise SyncCausalError("A geração atual não permite diagnóstico de recuperação.")
            rows = _read_evidence_events(session, meta.current_generation_id)
            frontiers = _read_evidence_frontiers(session, meta.current_generation_id)
            by_slot: dict[tuple[str, int], RecoveryEventEvidenceDTO] = {}
            for row in rows:
                key = (row[0], row[1])
                value = RecoveryEventEvidenceDTO(*row)
                if key in by_slot and by_slot[key] != value:
                    raise SyncCausalError("Referências locais divergentes para a mesma origem e sequência.")
                by_slot[key] = value
            return RecoveryEvidenceDTO(
                dataset_id=meta.dataset_id,
                generation_id=meta.current_generation_id,
                producer_device_id=config.sync.device_id,
                generation_status=generation.status,
                captured_at_utc=datetime.now(UTC).strftime(CAPTURED_AT_FORMAT),
                frontiers=frontiers,
                events=tuple(by_slot[key] for key in sorted(by_slot)),
            )
        finally:
            if should_close:
                session.rollback()
                session.close()

    def compare_recovery_evidence(self, remote: RecoveryEvidenceDTO) -> RecoveryComparisonDTO:
        """Compara referências declaradas; não autentica, aplica eventos ou libera recuperação."""
        self._require_sync_view_access()
        if not isinstance(remote, RecoveryEvidenceDTO):
            raise SyncCausalError("Evidência de recuperação inválida.")
        return compare_recovery_evidence(
            self.get_recovery_evidence(), remote, local_device_id=config.sync.device_id
        )

    def export_recovery_evidence(self, *, peer_id: str, output_path: Path | str) -> Path:
        """Exporta referências autenticadas sem avançar checkpoints de sincronização.

        Sem pedido do par, a evidência é marcada como não solicitada: o receptor não pode
        comprovar que ela é posterior a qualquer momento conhecido por ele.
        """
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        from coopera.infrastructure.sync.recovery_transport import RecoveryEvidenceTransport

        evidence = self.get_recovery_evidence()
        session, should_close = self._get_session()
        try:
            return RecoveryEvidenceTransport(session, self._keystore).export_evidence(
                evidence, peer_id, Path(output_path)
            )
        finally:
            if should_close:
                session.close()

    def export_recovery_challenge(self, *, peer_id: str, output_path: Path | str) -> RecoveryChallengeDTO:
        """Emite pedido de evidência com valor aleatório, registrado em ``audit_logs`` antes do envio.

        Permitido também com a geração em ``RECOVERY_INCOMPLETE``: não cria evento de
        sincronização, não altera contadores nem a geração.
        """
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        from coopera.infrastructure.sync.recovery_transport import RecoveryEvidenceTransport

        session, should_close = self._get_session()
        dest = Path(output_path)
        written = False
        try:
            meta = session.get(SyncDatasetMetadataModel, 1)
            if meta is None or not meta.current_generation_id:
                raise SyncCausalError("Nenhuma geração de sincronização disponível para recuperação.")
            local_id = config.sync.device_id
            if peer_id == local_id:
                raise ValidationError("O pedido precisa ser dirigido a outro dispositivo pareado.")
            challenge = RecoveryChallengeDTO(
                challenge_id=str(uuid.uuid4()),
                dataset_id=meta.dataset_id,
                generation_id=meta.current_generation_id,
                requester_device_id=local_id,
                responder_device_id=peer_id,
                nonce=secrets.token_hex(32),
                issued_at_utc=datetime.now(UTC).strftime(CAPTURED_AT_FORMAT),
            )
            self._audit(session, RECOVERY_CHALLENGE_ENTITY, challenge.challenge_id, {
                "challenge_id": challenge.challenge_id,
                "peer_device_id": peer_id,
                "dataset_id": challenge.dataset_id,
                "generation_id": challenge.generation_id,
                "nonce": challenge.nonce,
                "issued_at_utc": challenge.issued_at_utc,
            })
            RecoveryEvidenceTransport(session, self._keystore).export_challenge(challenge, dest)
            written = True
            session.commit()
            return challenge
        except Exception:
            session.rollback()
            if written:
                dest.unlink(missing_ok=True)
            raise
        finally:
            if should_close:
                session.close()

    def respond_recovery_challenge(
        self, *, peer_id: str, challenge_path: Path | str, output_path: Path | str
    ) -> Path:
        """Autentica o pedido do par e devolve evidência que contém o valor do pedido."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        from coopera.infrastructure.sync.recovery_transport import RecoveryEvidenceTransport

        session, should_close = self._get_session()
        dest = Path(output_path)
        written = False
        try:
            transport = RecoveryEvidenceTransport(session, self._keystore)
            challenge = transport.import_challenge(peer_id, Path(challenge_path))
            evidence = replace(self.get_recovery_evidence(), challenge_nonce=challenge.nonce)
            if evidence.generation_id != challenge.generation_id:
                raise SyncCausalError("A geração mudou durante a resposta ao pedido.")
            self._audit(session, RECOVERY_RESPONSE_ENTITY, challenge.challenge_id, {
                "challenge_id": challenge.challenge_id,
                "requester_device_id": challenge.requester_device_id,
                "generation_id": challenge.generation_id,
                "captured_at_utc": evidence.captured_at_utc,
                "events_count": len(evidence.events),
            })
            transport.export_evidence(evidence, peer_id, dest)
            written = True
            session.commit()
            return dest
        except Exception:
            session.rollback()
            if written:
                dest.unlink(missing_ok=True)
            raise
        finally:
            if should_close:
                session.close()

    def compare_recovery_package(self, *, peer_id: str, package_path: Path | str) -> RecoveryComparisonDTO:
        """Autentica a evidência do par, compara e registra o resultado em ``audit_logs``.

        Não altera geração, contadores, eventos nem registros de negócio. A atualidade só é
        ``COMPROVADA`` quando a evidência contém o valor de um pedido emitido por esta estação
        para este par e geração, e esse pedido não foi usado por outro arquivo.
        """
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        from coopera.infrastructure.sync.recovery_transport import RecoveryEvidenceTransport

        path = Path(package_path)
        session, should_close = self._get_session()
        try:
            data = _read_package_once(path, "evidência")
            before = hashlib.sha256(data).hexdigest()
            evidence = RecoveryEvidenceTransport(session, self._keystore).import_evidence(
                peer_id, path, package_bytes=data
            )
            comparison = self.compare_recovery_evidence(evidence)
            challenge_id, freshness = self._evidence_freshness(session, evidence, peer_id, before)
            comparison = replace(
                comparison, peer_device_id=peer_id, freshness=freshness,
                challenge_id=challenge_id, package_sha256=before,
            )
            self._audit(session, RECOVERY_COMPARISON_ENTITY, str(uuid.uuid4()), {
                "peer_device_id": peer_id,
                "generation_id": evidence.generation_id,
                "package_sha256": before,
                "freshness": freshness,
                "challenge_id": challenge_id,
                "remote_captured_at_utc": evidence.captured_at_utc,
                "sequence_reuse_risk": comparison.sequence_reuse_risk,
                "matching_count": comparison.matching_count,
                "only_local_count": len(comparison.only_local),
                "only_remote_count": len(comparison.only_remote),
                "only_remote_other_origins_count": sum(
                    1 for origin, _ in comparison.only_remote if origin != comparison.local_device_id
                ),
                "only_remote_other_origins": slots_by_origin(
                    slot for slot in comparison.only_remote if slot[0] != comparison.local_device_id
                ),
                "divergent_count": len(comparison.divergent),
                "state_difference_count": len(comparison.state_differences),
                "local_origin_counter": comparison.local_origin_counter,
                "remote_highest_local_origin_sequence": comparison.remote_highest_local_origin_sequence,
            })
            session.commit()
            return comparison
        except Exception:
            session.rollback()
            raise
        finally:
            if should_close:
                session.close()

    @staticmethod
    def _audit(session: Session, entity_name: str, entity_id: str, details: dict) -> None:
        AuditRepository(session).log(
            action=AuditAction.CREATE,
            entity_name=entity_name,
            entity_id=entity_id,
            user=SessionContext.get_current_username(),
            user_id=SessionContext.get_current_user_id(),
            details=details,
            commit=False,
        )

    @staticmethod
    def _audit_details(session: Session, entity_name: str) -> list[tuple[AuditLogModel, dict | None]]:
        rows = session.scalars(
            select(AuditLogModel)
            .where(AuditLogModel.entity_name == entity_name)
            .order_by(AuditLogModel.timestamp, AuditLogModel.id)
        ).all()
        result = []
        for row in rows:
            try:
                details = json.loads(row.details_json or "")
            except ValueError:
                details = None
            result.append((row, details if isinstance(details, dict) else None))
        return result

    def _evidence_freshness(
        self,
        session: Session,
        evidence: RecoveryEvidenceDTO | RecoveryEventsPackageDTO,
        peer_id: str,
        package_sha256: str,
        entity: str = RECOVERY_COMPARISON_ENTITY,
    ) -> tuple[str | None, str]:
        """Atualidade de um arquivo do par; cada pedido aceita um arquivo comprovado por tipo."""
        if evidence.challenge_nonce is None:
            return None, FRESHNESS_UNSOLICITED
        challenge_id = next((
            details.get("challenge_id") for _, details in self._audit_details(session, RECOVERY_CHALLENGE_ENTITY)
            if details is not None
            and details.get("nonce") == evidence.challenge_nonce
            and details.get("peer_device_id") == peer_id
            and details.get("generation_id") == evidence.generation_id
            and details.get("dataset_id") == evidence.dataset_id
        ), None)
        if not isinstance(challenge_id, str):
            return None, FRESHNESS_UNKNOWN_CHALLENGE
        reused = any(
            details is not None
            and details.get("challenge_id") == challenge_id
            and details.get("freshness") == FRESHNESS_PROVEN
            and details.get("package_sha256") != package_sha256
            for _, details in self._audit_details(session, entity)
        )
        return challenge_id, FRESHNESS_CHALLENGE_REUSED if reused else FRESHNESS_PROVEN

    def get_recovery_inventory(self) -> RecoveryInventoryDTO:
        """Situação de cada par na geração atual a partir das comparações registradas.

        Um par sem comparação de atualidade comprovada aparece com ``last_fresh_comparison``
        vazio. O inventário não decide quais pares são necessários nem autoriza retomada.
        """
        self._require_sync_view_access()
        session, should_close = self._get_session()
        try:
            meta = session.get(SyncDatasetMetadataModel, 1)
            generation_id = meta.current_generation_id if meta else None
            if not generation_id:
                raise SyncCausalError("Nenhuma geração de sincronização disponível para recuperação.")
            paired = set(session.scalars(select(SyncPairingModel.peer_id).where(
                SyncPairingModel.sync_generation_id == generation_id,
                SyncPairingModel.status == SyncPairingStatus.ACTIVE.value,
            )))
            observations: dict[str, list[RecoveryObservationDTO]] = {}
            unreadable = 0
            for row, details in self._audit_details(session, RECOVERY_COMPARISON_ENTITY):
                observation = _observation(row, details)
                if observation is None:
                    unreadable += 1
                    continue
                if details["generation_id"] == generation_id:
                    observations.setdefault(observation.peer_device_id, []).append(observation)
            peers = session.scalars(select(SyncPeerModel).order_by(SyncPeerModel.device_name)).all()
            return RecoveryInventoryDTO(
                generation_id=generation_id,
                unreadable_records=unreadable,
                peers=tuple(
                    RecoveryPeerStatusDTO(
                        peer_device_id=peer.peer_id,
                        device_name=peer.device_name,
                        peer_status=peer.status,
                        has_active_pairing=peer.peer_id in paired,
                        last_fresh_comparison=next((
                            item for item in reversed(observations.get(peer.peer_id, []))
                            if item.freshness == FRESHNESS_PROVEN
                        ), None),
                        comparisons_count=len(observations.get(peer.peer_id, [])),
                    )
                    for peer in peers
                ),
            )
        finally:
            if should_close:
                session.close()

    def respond_recovery_events(
        self, *, peer_id: str, challenge_path: Path | str, output_path: Path | str
    ) -> Path:
        """Devolve ao par solicitante cópias completas de todos os eventos desta geração aqui.

        Lê o journal e a inbox desta estação (qualquer origem, qualquer situação), reconstrói e
        verifica cada evento e registra a resposta em ``audit_logs`` sem conteúdo de negócio.
        Duas cópias diferentes da mesma posição aqui interrompem a resposta (falha fechada). Não
        altera inbox, contadores, checkpoints nem a geração local.
        """
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        from coopera.infrastructure.sync.recovery_transport import RecoveryEvidenceTransport

        session, should_close = self._get_session()
        dest = Path(output_path)
        written = False
        try:
            transport = RecoveryEvidenceTransport(session, self._keystore)
            challenge = transport.import_challenge(peer_id, Path(challenge_path))
            journal_rows = session.scalars(
                select(SyncEventModel)
                .where(
                    SyncEventModel.sync_generation_id == challenge.generation_id,
                    SyncEventModel.protocol_version == 1,
                )
                .limit(MAX_RECOVERY_EVENTS + 1)
            ).all()
            inbox_rows = session.scalars(
                select(SyncInboxEventModel)
                .where(
                    SyncInboxEventModel.sync_generation_id == challenge.generation_id,
                    SyncInboxEventModel.protocol_version == 1,
                )
                .limit(MAX_RECOVERY_EVENTS + 1)
            ).all()
            by_slot: dict[tuple[str, int], SyncEventV1] = {}
            candidates = [SyncBatchExportService._model_to_event_v1(row) for row in journal_rows]
            candidates += [_inbox_to_event_v1(row) for row in inbox_rows]
            for event in candidates:
                slot = (event.origin_device_id, event.sequence)
                previous = by_slot.get(slot)
                if previous is not None and previous.event_fingerprint != event.event_fingerprint:
                    raise SyncCausalError("Cópias locais divergentes para a mesma origem e sequência.")
                by_slot[slot] = event
            if len(by_slot) > MAX_RECOVERY_EVENTS:
                raise ValidationError(
                    f"Devolução de eventos inválida: excede o limite de {MAX_RECOVERY_EVENTS} eventos."
                )
            package = RecoveryEventsPackageDTO(
                dataset_id=challenge.dataset_id,
                generation_id=challenge.generation_id,
                producer_device_id=config.sync.device_id,
                requester_device_id=challenge.requester_device_id,
                captured_at_utc=datetime.now(UTC).strftime(CAPTURED_AT_FORMAT),
                events=tuple(by_slot[slot] for slot in sorted(by_slot)),
                challenge_nonce=challenge.nonce,
            )
            self._audit(session, RECOVERY_EVENTS_RESPONSE_ENTITY, challenge.challenge_id, {
                "challenge_id": challenge.challenge_id,
                "requester_device_id": challenge.requester_device_id,
                "generation_id": challenge.generation_id,
                "captured_at_utc": package.captured_at_utc,
                "events_count": len(package.events),
                "slots_by_origin": slots_by_origin(
                    (event.origin_device_id, event.sequence) for event in package.events
                ),
            })
            transport.export_events(package, peer_id, dest)
            written = True
            session.commit()
            return dest
        except Exception:
            session.rollback()
            if written:
                dest.unlink(missing_ok=True)
            raise
        finally:
            if should_close:
                session.close()

    def quarantine_recovery_events(self, *, peer_id: str, package_path: Path | str) -> RecoveryQuarantineResultDTO:
        """Autentica a devolução do par, classifica e guarda o pacote **sem aplicar**.

        O pacote verificado é copiado byte a byte para ``recovery_quarantine_dir()`` com o
        SHA-256 no nome; a classificação (sem conteúdo de negócio) vai para ``audit_logs``.
        Journal, contadores, inbox, geração e dados de negócio não são alterados. Reimportar o
        mesmo pacote não cria nova cópia nem novo registro.
        """
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        from coopera.infrastructure.sync.recovery_transport import RecoveryEvidenceTransport

        path = Path(package_path)
        session, should_close = self._get_session()
        target: Path | None = None
        created = False
        try:
            # S07 (Inc 158) e A-N06 (Inc 185): uma leitura só, com limite; a autenticação, o resumo e
            # a cópia usam os mesmos bytes.
            data = _read_package_once(path, "devolução")
            digest = hashlib.sha256(data).hexdigest()
            package = RecoveryEvidenceTransport(session, self._keystore).import_events(
                peer_id, path, package_bytes=data
            )
            local_id = config.sync.device_id
            classification = classify_recovered_events(
                package.events, _known_events(session, package.generation_id), local_device_id=local_id
            )
            challenge_id, freshness = self._evidence_freshness(
                session, package, peer_id, digest, entity=RECOVERY_QUARANTINE_ENTITY
            )
            directory = recovery_quarantine_dir()
            target = directory / f"{digest}.coopera-data"
            intact = target.is_file() and _file_sha256(target) == digest
            already = intact and any(
                details is not None
                and details.get("package_sha256") == digest
                and details.get("generation_id") == package.generation_id
                for _, details in self._audit_details(session, RECOVERY_QUARANTINE_ENTITY)
            )
            if not already:
                if not intact:
                    directory.mkdir(parents=True, exist_ok=True)
                    # S07 (Inc 158): nome temporário exclusivo (O_CREAT|O_EXCL), não previsível.
                    fd, temporary = safe_create_temp_file(directory, prefix=".coopera_quar_", suffix=".tmp")
                    try:
                        with os.fdopen(fd, "wb") as out:
                            out.write(data)
                        os.replace(temporary, target)
                    except BaseException:
                        Path(temporary).unlink(missing_ok=True)
                        raise
                    created = True
                self._audit(session, RECOVERY_QUARANTINE_ENTITY, str(uuid.uuid4()), {
                    "peer_device_id": peer_id,
                    "dataset_id": package.dataset_id,
                    "generation_id": package.generation_id,
                    "package_sha256": digest,
                    "quarantine_file": target.name,
                    "freshness": freshness,
                    "challenge_id": challenge_id,
                    "remote_captured_at_utc": package.captured_at_utc,
                    "events_count": len(package.events),
                    "recovered_ranges": sequence_ranges(classification.recovered_sequences),
                    "already_present_ranges": sequence_ranges(classification.already_present_sequences),
                    "divergent_ranges": sequence_ranges(classification.divergent_sequences),
                    "other_recovered": slots_by_origin(classification.other_recovered),
                    "other_already_present_count": classification.other_already_present_count,
                    "other_divergent": slots_by_origin(classification.other_divergent),
                })
                session.commit()
            return RecoveryQuarantineResultDTO(
                peer_device_id=peer_id,
                generation_id=package.generation_id,
                package_sha256=digest,
                quarantine_file=str(target),
                freshness=freshness,
                challenge_id=challenge_id,
                remote_captured_at_utc=package.captured_at_utc,
                classification=classification,
                already_quarantined=already,
            )
        except Exception:
            session.rollback()
            if created and target is not None:
                target.unlink(missing_ok=True)
            raise
        finally:
            if should_close:
                session.close()

    def get_recovery_coverage(self, *, without_peer: str | None = None) -> RecoveryCoverageDTO:
        """Cobertura das próprias sequências: journal, quarentena íntegra e lacunas observadas.

        Fórmula: ``maior_conhecida = max(contador, journal, sequências registradas em guardas
        auditadas (mesmo com a cópia danificada), maior sequência própria declarada por pares em
        comparações autenticadas)``;
        ``lacunas = {base+1..maior_conhecida} - journal - quarentena_íntegra``. ``base`` é a numeração que
        este computador já tinha quando ligou a sincronização: esses lançamentos entraram no retrato inicial
        e não faltam (S-03, 24/12/2026: a Sede restaurada nunca mais gravava). Pacotes cujo arquivo
        sumiu ou mudou não contam. Não decide se a cobertura basta para retomar.

        O que um dispositivo revogado devolveu e não tinha entrado também não conta: a revogação apaga a chave,
        e a cópia não se abre mais (X-03, 27/12/2026: contava, e a base ficava em consulta para sempre). Os números
        próprios vistos nela continuam conhecidos, para não serem usados de novo. ``without_peer`` responde como
        ficaria se esse dispositivo fosse revogado.
        """
        self._require_sync_view_access()
        session, should_close = self._get_session()
        try:
            meta = session.get(SyncDatasetMetadataModel, 1)
            generation_id = meta.current_generation_id if meta else None
            if not generation_id:
                raise SyncCausalError("Nenhuma geração de sincronização disponível para recuperação.")
            local_id = config.sync.device_id
            counter = session.scalar(select(SyncSequenceCounterModel.last_sequence).where(
                SyncSequenceCounterModel.origin_device_id == local_id,
                SyncSequenceCounterModel.sync_generation_id == generation_id,
            ))
            numbering_here, counter = counter is not None, counter or 0
            baseline = _own_baseline(session, generation_id, local_id)
            journal = set(session.scalars(select(SyncEventModel.sequence).where(
                SyncEventModel.origin_device_id == local_id,
                SyncEventModel.sync_generation_id == generation_id,
                SyncEventModel.protocol_version == 1,
            )))
            guarded, unreadable = self._guarded_packages(session, generation_id, without_peer=without_peer)
            conditions = Counter(package.condition for package in guarded)
            readable = [package for package in guarded if package.condition == _GuardedPackage.OPENS]
            recovered = {slot for package in readable for slot in package.recovered}
            diverging = {slot for package in readable for slot in package.divergent}
            quarantined = {seq for origin, seq in recovered if origin == local_id}
            divergent = {seq for origin, seq in diverging if origin == local_id}
            other_quarantined = {slot for slot in recovered if slot[0] != local_id}
            other_divergent = {slot for slot in diverging if slot[0] != local_id}
            # Vistas em guarda auditada, mesmo se a cópia sumiu depois.
            sighted = {seq for package in guarded for origin, seq in package.slots if origin == local_id}
            declared = [
                details["remote_highest_local_origin_sequence"]
                for _, details in self._audit_details(session, RECOVERY_COMPARISON_ENTITY)
                if details is not None and details.get("generation_id") == generation_id
                and type(details.get("remote_highest_local_origin_sequence")) is int
            ]
            quarantined -= journal
            other_quarantined -= set(_known_events(session, generation_id))
            # S-21 (24/12/2026): posição que o administrador deixou de fora e que não existe aqui (os pares
            # discordaram dela) é divergência, e não cópia por aplicar; senão a recuperação não tinha saída.
            left_out = _left_out_slots(self._audit_details(session, RECOVERY_APPLY_ENTITY), generation_id)
            own_left_out = {seq for origin, seq in left_out if origin == local_id} & quarantined
            divergent |= own_left_out
            quarantined -= own_left_out
            other_divergent |= other_quarantined & left_out
            other_quarantined -= left_out
            highest = max([counter, *journal, *sighted, *declared], default=0)
            return RecoveryCoverageDTO(
                generation_id=generation_id,
                local_device_id=local_id,
                local_counter=counter,
                journal_sequences_count=len(journal),
                highest_known_sequence=highest,
                quarantined_sequences=tuple(sorted(quarantined)),
                missing_sequences=tuple(
                    seq for seq in range(baseline + 1, highest + 1)
                    if seq not in journal and seq not in quarantined and seq not in own_left_out
                ),
                divergent_sequences=tuple(sorted(divergent)),
                quarantine_packages=len(guarded),
                damaged_quarantine_packages=conditions[_GuardedPackage.DAMAGED],
                legacy_quarantine_packages=conditions[_GuardedPackage.LEGACY],
                revoked_quarantine_packages=conditions[_GuardedPackage.LOST],
                numbering_here=numbering_here,
                unreadable_records=unreadable,
                other_quarantined=tuple(sorted(other_quarantined)),
                other_divergent=tuple(sorted(other_divergent)),
            )
        finally:
            if should_close:
                session.close()

    def _guarded_packages(
        self, session: Session, generation_id: str, *, without_peer: str | None = None,
    ) -> tuple[list[_GuardedPackage], int]:
        """Cópias guardadas nesta geração, na ordem da guarda, e quantos registros não se conseguiu ler.

        ``without_peer`` responde como ficaria se esse dispositivo já estivesse revogado.
        """
        local_id = config.sync.device_id
        no_key = _revoked_peers(session) | ({without_peer} if without_peer else set())
        found: dict[str, _GuardedPackage] = {}
        unreadable = 0
        for _, details in self._audit_details(session, RECOVERY_QUARANTINE_ENTITY):
            if details is None or not isinstance(details.get("generation_id"), str):
                unreadable += 1
                continue
            if details["generation_id"] != generation_id:
                continue
            digest, peer_id = details.get("package_sha256"), details.get("peer_device_id")
            own = [expand_ranges(details.get(key)) for key in ("recovered_ranges", "divergent_ranges")]
            others = [expand_slots(details.get(key)) for key in ("other_recovered", "other_divergent")]
            if not _is_sha256(digest) or not isinstance(peer_id, str) or None in own or None in others:
                unreadable += 1
                continue
            if digest in found:
                continue
            path = recovery_quarantine_dir() / f"{digest}.coopera-data"
            condition = _GuardedPackage.LOST
            if peer_id not in no_key:
                try:
                    intact = path.is_file() and _file_sha256(path) == digest
                except ValidationError:
                    intact = False
                condition = _GuardedPackage.OPENS if intact else _GuardedPackage.DAMAGED
                if intact and _is_legacy_copy(path):
                    condition = _GuardedPackage.LEGACY
            recovered, divergent = (
                frozenset({(local_id, seq) for seq in mine} | set(theirs)) for mine, theirs in zip(own, others, strict=True))
            found[digest] = _GuardedPackage(digest, peer_id, path, condition, recovered, divergent)
        applications = self._audit_details(session, RECOVERY_APPLY_ENTITY)
        left_out = _left_out_slots(applications, generation_id)
        applied = {digest for _, details in applications if details for digest in details.get("packages_sha256") or ()}
        for package in [item for item in found.values() if item.condition == _GuardedPackage.DAMAGED]:
            again = {
                slot for item in found.values()
                if item.peer_id == package.peer_id and item.condition == _GuardedPackage.OPENS for slot in item.slots
            }
            entered = package.digest in applied and not package.divergent and not package.slots & left_out
            if entered or package.slots <= again:
                found[package.digest] = replace(package, condition=_GuardedPackage.REPLACED)
        return list(found.values()), unreadable

    def apply_recovery_quarantine(self, *, exclude_divergent: bool = False) -> RecoveryApplyResultDTO:
        """Aplica, tudo ou nada e em ordem causal, os eventos guardados em quarentena íntegra.

        ``exclude_divergent`` (decisão do responsável pelo produto em 4/12/2026, "Nova geração"): o
        administrador decide manter a versão desta base. As versões divergentes (posição que aqui
        tem outro lançamento, ou que pares devolveram com versões diferentes entre si) ficam de fora,
        com o que se apoia nelas (``dependents_of``), e continuam guardadas como evidência; as posições
        excluídas vão para a auditoria e saem na planilha do recomeço. O resto continua tudo ou nada. É o
        primeiro passo para recomeçar numa nova geração (``rotate_generation_after_divergence``).

        Pré-condições (falha fechada, nada é gravado): permissão de gestão do dispositivo; base em
        ``RECOVERY_INCOMPLETE``; nenhuma cópia danificada ou registro ilegível; nenhuma divergência,
        a menos que o administrador tenha decidido manter a versão desta base (``exclude_divergent``,
        acima). Sem essa decisão humana, qualquer divergência recusa a aplicação inteira. Cada
        pacote é reaberto com autenticação do par e conferência do SHA-256 antes e depois da
        leitura; o conjunto reaberto precisa coincidir com o que a cobertura registrou. Regras de
        aplicação em ``recovery_apply``. A geração continua bloqueada.
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        from coopera.infrastructure.sync.recovery_transport import RecoveryEvidenceTransport

        coverage = self.get_recovery_coverage()
        session, should_close = self._get_session()
        try:
            meta = session.get(SyncDatasetMetadataModel, 1)
            generation = session.get(SyncGenerationModel, meta.current_generation_id) if meta else None
            if generation is None or generation.status != SyncGenerationStatus.RECOVERY_INCOMPLETE.value:
                raise SyncCausalError(
                    "A aplicação da quarentena só é permitida com a base em recuperação coordenada."
                )
            problems = quarantine_problems(coverage.damaged_quarantine_packages, coverage.unreadable_records)
            if problems:
                raise ValidationError("Quarentena com " + "; ".join(problems) + ". Nada foi aplicado.")
            divergent = len(coverage.divergent_sequences) + len(coverage.other_divergent)
            if divergent and not exclude_divergent:
                raise SyncCausalError(divergence_refusal(divergent))
            local_id = config.sync.device_id
            expected_slots = {(local_id, seq) for seq in coverage.quarantined_sequences}
            expected_slots |= set(coverage.other_quarantined)
            generation_id = generation.generation_id
            if not expected_slots and not exclude_divergent:
                counter = session.scalar(select(SyncSequenceCounterModel.last_sequence).where(
                    SyncSequenceCounterModel.sync_generation_id == generation_id,
                    SyncSequenceCounterModel.origin_device_id == local_id,
                )) or 0
                return RecoveryApplyResultDTO(
                    generation_id=generation_id, generation_status=generation.status,
                    applied_own_sequences=(), applied_other=(), packages_used=0,
                    counter_before=counter, counter_after=counter, nothing_to_apply=True,
                )

            LocalSyncMutationCoordinator(session).acquire_begin_immediate()
            transport = RecoveryEvidenceTransport(session, self._keystore)
            known = _known_events(session, generation_id)
            recovered: dict[tuple[str, int], SyncEventV1] = {}
            excluded: set[tuple[str, int]] = set()
            disputed: set[tuple[str, int]] = set()  # não há nenhuma das versões aqui, e os pares discordam
            left_out: list[SyncEventV1] = []
            digests: list[str] = []
            for guarded in self._guarded_packages(session, generation_id)[0]:
                digest, peer_id, stored = guarded.digest, guarded.peer_id, guarded.path
                if guarded.condition == _GuardedPackage.DAMAGED:
                    raise ValidationError("Cópia guardada danificada durante a aplicação. Nada foi aplicado.")
                if guarded.condition != _GuardedPackage.OPENS:
                    continue
                package = transport.import_events(peer_id, stored)
                if _file_sha256(stored) != digest:
                    raise ValidationError("Cópia guardada alterada durante a leitura. Nada foi aplicado.")
                digests.append(digest)
                for event in package.events:
                    slot = (event.origin_device_id, event.sequence)
                    local = known.get(slot)
                    if slot in excluded or slot in disputed:
                        left_out.append(event)
                        continue
                    if local is not None:
                        if local != (event.event_id, event.event_fingerprint):
                            if exclude_divergent:
                                excluded.add(slot)
                                left_out.append(event)
                                continue
                            raise SyncCausalError(
                                f"Divergência em {slot[0]}:{slot[1]} encontrada ao reabrir a quarentena. "
                                "Nada foi aplicado."
                            )
                        continue
                    previous = recovered.get(slot)
                    if previous is not None and previous.event_fingerprint != event.event_fingerprint:
                        disputed.add(slot)
                        left_out += [recovered.pop(slot), event]
                        continue
                    recovered[slot] = event
            if disputed and not exclude_divergent:
                first = min(disputed)
                raise SyncPeersDisagreeError(
                    f"Pares devolveram versões diferentes de {first[0]}:{first[1]}. Nada foi aplicado.",
                    count=len(disputed),
                )
            excluded |= disputed
            if left_out:
                # S-21 (24/12/2026): o que se apoia numa versão deixada de fora sai junto, para a mesma planilha.
                for slot in dependents_of(
                    left_out, recovered, known_slots=known, **known_state(session, generation_id),
                ):
                    del recovered[slot]
                    excluded.add(slot)
            if set(recovered) != expected_slots - excluded:
                raise SyncCausalError(
                    "A quarentena reaberta não coincide com o que foi registrado na guarda. Nada foi aplicado."
                )

            now = datetime.now(UTC)
            applier = RecoveryQuarantineApplier(
                session, generation_id=generation_id, local_device_id=local_id,
                operator=SessionContext.get_current_username(), operator_id=SessionContext.get_current_user_id(),
                now=now,
            )
            own, other, before, after = applier.apply(list(recovered.values()))
            result = RecoveryApplyResultDTO(
                generation_id=generation_id, generation_status=generation.status,
                applied_own_sequences=tuple(own), applied_other=tuple(other), packages_used=len(digests),
                counter_before=before, counter_after=after, nothing_to_apply=False,
                excluded_slots=tuple(sorted(excluded)), waiting_slots=tuple(applier.waiting),
                refused=tuple(applier.refused),
            )
            self._audit(session, RECOVERY_APPLY_ENTITY, str(uuid.uuid4()), apply_summary_details(result, digests))
            session.commit()
            return result
        except Exception:
            session.rollback()
            raise
        finally:
            if should_close:
                session.close()

    def rotate_generation_after_divergence(
        self, *, reason: str, report_path: Path | str | None = None,
    ) -> GenerationRotationResultDTO:
        """Recomeça a sincronização numa geração nova (só administrador).

        Regra decidida pelo responsável pelo produto em 4/12/2026 ("Nova geração"): a versão desta
        base prevalece; as versões divergentes recebidas continuam guardadas e são listadas numa
        planilha para relançamento manual; a geração atual é fechada e uma nova começa com a
        numeração do zero; as outras estações aderem de novo, com código.

        Só com a base em recuperação e num destes casos (``restart_overrides``):

        * há divergência, entre elas as posições que o administrador já deixou de fora ao aplicar
          (``apply_recovery_quarantine(exclude_divergent=True)``);
        * faltam lançamentos próprios que nenhuma estação tem mais para devolver (X-03, 27/12/2026);
        * a cópia veio de outro computador (X-01, 27/12/2026). A numeração era do outro, e a deste começa do zero.
          Se o antigo voltar a ligar, os pacotes dele são de uma geração encerrada e ninguém os aceita. As chaves
          do canal ficaram nele, e por isso os pares não têm como confirmar antes: o que um posto tiver a mais sai
          na planilha da readesão dele. O fechamento da geração leva a identidade antiga e a nova, para o posto
          reconhecer a Sede no computador novo.

        Nos dois primeiros casos o resto continua exigido: em especial, cada par confirmou depois da última
        aplicação e não tem lançamentos que faltem aqui, porque ao aderir de novo a estação começa
        vazia. A numeração própria precisa estar coerente. Exige motivo escrito. ``report_path`` só é dispensado se
        nada ficou de fora. Banco, planilha e auditoria ``SyncGenerationRotation`` são gravados juntos; qualquer
        falha desfaz tudo.
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        from coopera.infrastructure.sync.recovery_transport import RecoveryEvidenceTransport

        clean_reason = (reason or "").strip()
        if not 10 <= len(clean_reason) <= 1000:
            raise ValidationError("Descreva o motivo do recomeço em nova geração (de 10 a 1000 caracteres).")
        session, should_close = self._get_session()
        written_by_us: Path | None = None
        try:
            LocalSyncMutationCoordinator(session).acquire_begin_immediate()
            readiness = self.get_recovery_readiness()
            if not readiness.recovery_pending:
                self._raise_if_rotation_already_done(session)
                raise SyncCausalError("Não há sincronização bloqueada por restauração. Nada foi alterado.")
            codes = {blocker.code for blocker in readiness.blockers}
            solved = restart_overrides(readiness)
            new_computer = NEW_COMPUTER in codes
            if new_computer and not solved:
                hub = session.get(SyncPeerModel, readiness.main_station_id)
                raise SyncCausalError(
                    f"Esta estação é um posto de «{hub.device_name}». Num computador novo, o posto adere de novo a ela: "
                    "peça lá um pacote de adesão para este computador e use “Readesão com troca dos dados”. "
                    "Nada foi alterado."
                )
            if not solved:
                raise SyncCausalError(
                    "Não há divergência nem lançamento perdido. Use “Liberar sincronização”; recomeçar em nova "
                    "geração é só para esses casos. Nada foi alterado."
                )
            generation = session.get(SyncGenerationModel, readiness.generation_id)
            generation_id = generation.generation_id
            excluded = _left_out_slots(self._audit_details(session, RECOVERY_APPLY_ENTITY), generation_id)
            local_id = config.sync.device_id
            remaining = codes - solved
            if remaining:
                raise SyncRecoveryBlockedError(
                    f"Antes de recomeçar, resolva os outros impedimentos ({', '.join(sorted(remaining))}). "
                    "Se houver eventos guardados, aplique-os deixando de fora as versões divergentes e peça "
                    "nova confirmação aos dispositivos. Nada foi alterado.",
                    operation="rotate",
                    blockers=tuple(
                        (blocker.code, blocker.peer_device_id, blocker.count)
                        for blocker in readiness.blockers if blocker.code in remaining
                    ),
                )
            counter = session.scalar(select(SyncSequenceCounterModel.last_sequence).where(
                SyncSequenceCounterModel.sync_generation_id == generation_id,
                SyncSequenceCounterModel.origin_device_id == local_id,
            ))
            journal_max = session.scalar(select(func.max(SyncEventModel.sequence)).where(
                SyncEventModel.sync_generation_id == generation_id, SyncEventModel.origin_device_id == local_id,
                SyncEventModel.protocol_version == 1,
            )) or _own_baseline(session, generation_id, local_id)
            own_state = session.scalar(select(SyncOriginStateModel).where(
                SyncOriginStateModel.sync_generation_id == generation_id,
                SyncOriginStateModel.origin_device_id == local_id,
            ))
            if not new_computer and (counter is None or own_state is None or counter != journal_max
                                     or own_state.last_applied_contiguous_sequence != counter):
                raise SyncCausalError(
                    "A numeração deste computador está inconsistente. Nada foi alterado. "
                    "Procure o responsável técnico."
                )

            # Versões descartadas: as guardadas cuja posição aqui tem outro lançamento ou foi excluída.
            known = _known_events(session, generation_id)
            previous_ids = sorted(own_identities(session, local_id) - {local_id}) if new_computer else []
            transport = RecoveryEvidenceTransport(session, self._keystore)
            discarded: list[DiscardedVersion] = []
            unopened: set[str] = set()
            seen: set[tuple[str, str]] = set()
            for guarded in self._guarded_packages(session, generation_id)[0]:
                digest, peer_id, stored = guarded.digest, guarded.peer_id, guarded.path
                if new_computer or guarded.condition == _GuardedPackage.LOST:
                    unopened.add(digest)  # sem a chave do canal, a cópia guardada não se abre
                    continue
                if guarded.condition == _GuardedPackage.DAMAGED:
                    raise ValidationError("Cópia guardada danificada. Nada foi alterado.")
                if guarded.condition != _GuardedPackage.OPENS:
                    continue  # C-09 (Inc 181): fora da cobertura e da aplicação, como no Inc 170
                for event in transport.import_events(peer_id, stored).events:
                    slot = (event.origin_device_id, event.sequence)
                    local = known.get(slot)
                    differs = local is not None and local != (event.event_id, event.event_fingerprint)
                    if (differs or slot in excluded) and (peer_id, event.event_id) not in seen:
                        seen.add((peer_id, event.event_id))
                        discarded.append(DiscardedVersion(returned_by=peer_id, event=event))
            # O recebido que ainda esperava uma decisão não está na base e não passa para a geração nova.
            listed = {version.event.event_id for version in discarded}
            for row in session.scalars(select(SyncInboxEventModel).where(
                SyncInboxEventModel.sync_generation_id == generation_id,
                SyncInboxEventModel.status.in_(WAITING_STATUSES),
            )):
                if row.event_id not in listed:
                    discarded.append(DiscardedVersion(returned_by=row.origin_device_id, event=_inbox_to_event_v1(row)))
            peer_divergences = tuple(sorted(
                (blocker.peer_device_id or "", blocker.count) for blocker in readiness.blockers
                if blocker.code == PEER_DIVERGENCE
            ))
            # Uma planilha idêntica já existente (deixada por um recomeço interrompido) é reaproveitada;
            # nesse caso ela não é apagada se esta tentativa também falhar.
            written = None
            if report_path is not None:
                preexisting = Path(report_path).exists()
                written = write_discarded_report(Path(report_path), discarded, NameBook(session, local_id))
                written_by_us = None if preexisting else written
            elif discarded:
                raise ValidationError("Escolha onde salvar a planilha do que fica de fora. Nada foi alterado.")

            now = datetime.now(UTC)
            rotation_id = str(uuid.uuid4())
            try:
                previous_metadata = json.loads(generation.recovery_metadata_json or "null")
            except ValueError:
                previous_metadata = generation.recovery_metadata_json
            new, entities, peers = rotate_generation(
                session, old=generation, local_device_id=local_id, rotation_id=rotation_id, now=now,
                metadata={"reason": RESTARTED_ON_NEW_COMPUTER if new_computer else "ROTATED_AFTER_DIVERGENCE",
                          "rotation_id": rotation_id, "rotated_at_utc": now.isoformat(),
                          "previous_recovery_metadata": previous_metadata,
                          **({"device_id": local_id, "previous_device_ids": previous_ids} if new_computer else {})},
            )
            lost_own = () if new_computer else readiness.coverage.missing_sequences
            discarded_slots = tuple(sorted({(v.event.origin_device_id, v.event.sequence) for v in discarded}))
            result = GenerationRotationResultDTO(
                rotation_id=rotation_id, previous_generation_id=generation_id,
                new_generation_id=new.generation_id, new_generation_number=new.generation_number,
                discarded_versions=len(discarded), discarded_slots=discarded_slots,
                peer_divergences=peer_divergences, peers_to_rejoin=tuple(peers),
                report_path=str(written) if written else None, entities_in_baseline=entities,
                new_computer=new_computer, lost_sequences=lost_own,
            )
            self._audit(session, GENERATION_ROTATION_ENTITY, rotation_id, {
                "rotation_id": rotation_id, "reason": clean_reason,
                "previous_generation_id": generation_id, "new_generation_id": new.generation_id,
                "new_generation_number": new.generation_number, "baseline_state_hash": new.baseline_state_hash,
                "previous_local_counter": counter, "discarded_slots": slots_by_origin(discarded_slots),
                "discarded_versions": len(discarded), "peer_divergences": dict(peer_divergences),
                "peers_to_rejoin": list(peers), "divergence_codes": sorted(solved),
                "report_path": str(written) if written else None,
                "report_sha256": _file_sha256(written, limited=False) if written else None,
                "lost_own_ranges": sequence_ranges(lost_own), "previous_device_ids": previous_ids,
                "unopened_quarantine_packages": len(unopened),
            })
            session.commit()
            return result
        except Exception:
            session.rollback()
            if written_by_us is not None:
                written_by_us.unlink(missing_ok=True)
            raise
        finally:
            if should_close:
                session.close()

    def _raise_if_rotation_already_done(self, session: Session) -> None:
        """Recusa clara quando a geração atual nasceu de um recomeço (nova tentativa após queda)."""
        meta = session.get(SyncDatasetMetadataModel, 1)
        current = session.get(SyncGenerationModel, meta.current_generation_id) if meta else None
        if current is None:
            return
        for _, details in reversed(self._audit_details(session, GENERATION_ROTATION_ENTITY)):
            if details and details.get("new_generation_id") == current.generation_id:
                report = details.get("report_path")
                raise SyncOperationAlreadyDoneError(
                    f"O recomeço já foi feito em {current.activated_at_utc.isoformat()} (geração "
                    f"{current.generation_number}). Nada foi alterado.",
                    operation="rotate", done_at_utc=current.activated_at_utc,
                    report_path=report if isinstance(report, str) else None,
                )

    def _raise_if_join_already_done(self, session: Session, manifest: dict) -> None:
        """Recusa clara quando este mesmo pacote de adesão já foi aceito aqui (nova tentativa após queda)."""
        for row, details in reversed(self._audit_details(session, SPOKE_JOIN_ENTITY)):
            if (details and details.get("event") == "JOIN_PACKAGE_ACCEPTED"
                    and details.get("join_id") == manifest.get("join_id")):
                replaced = details.get("replaced_local_data") is True
                report, backup = details.get("report_path"), details.get("backup_path")
                raise SyncOperationAlreadyDoneError(
                    f"Este pacote de adesão já foi aceito em {row.timestamp.isoformat()}. Nada foi alterado.",
                    operation="rejoin" if replaced else "join", done_at_utc=row.timestamp,
                    report_path=report if isinstance(report, str) else None,
                    backup_path=backup if isinstance(backup, str) else None,
                    peer_device_id=manifest.get("hub_device_id"), peer_name=manifest.get("hub_device_name"),
                )

    def release_recovered_generation(
        self, *, confirmed_peer_ids: tuple[str, ...], no_peer_declaration: str | None = None,
    ) -> RecoveryReleaseResultDTO:
        """Libera a geração bloqueada pela restauração (``RECOVERY_INCOMPLETE`` -> ``ACTIVE``).

        Regra decidida pelo responsável pelo produto em 4/12/2026: só administrador e só com
        confirmação de cada par exigido emitida depois da última aplicação da quarentena (ver
        ``evaluate_recovery_readiness``). Com o bloqueio de escrita já adquirido, recalcula o
        relatório de prontidão e recusa (nada é gravado) se houver qualquer impedimento, se a lista
        confirmada pelo operador não for exatamente a de pares exigidos ou se a própria numeração
        estiver inconsistente (contador, journal, fronteira) ou abaixo da maior sequência própria
        conhecida. Grava a situação, os metadados (preservando os da restauração) e um registro auditado
        com os fatos usados, numa única transação. Já liberada, acerta na mesma transação o estoque das
        entregas conferidas em mais de uma estação, como mudança comum, numerada e auditada.

        Base sem nenhum par exigido (nunca pareou, ou todos foram revogados com registro): regra
        decidida pelo responsável pelo produto em 4/12/2026. O único impedimento que pode ser
        superado é ``NENHUM_PAR_EXIGIDO``, e só com ``no_peer_declaration``: declaração escrita do
        administrador (20 a 1000 caracteres) de que nenhum outro aparelho usou a base, gravada
        integralmente na auditoria. Todos os demais impedimentos e conferências continuam valendo;
        a declaração não ajusta contadores. Com pares exigidos, a declaração é recusada.
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        session, should_close = self._get_session()
        try:
            LocalSyncMutationCoordinator(session).acquire_begin_immediate()
            readiness = self.get_recovery_readiness()
            if not readiness.recovery_pending:
                raise SyncCausalError("Não há sincronização bloqueada por restauração para liberar.")
            declaration = (no_peer_declaration or "").strip() if no_peer_declaration is not None else None
            blocker_codes = {blocker.code for blocker in readiness.blockers}
            if declaration is not None and NEW_COMPUTER not in blocker_codes:
                if readiness.required_peers or NO_REQUIRED_PEERS not in blocker_codes:
                    raise SyncCausalError(
                        "Há dispositivos que precisam confirmar; a liberação por declaração só vale para base "
                        "sem nenhum dispositivo exigido. Nada foi alterado."
                    )
                if not 20 <= len(declaration) <= 1000:
                    raise ValidationError(
                        "Escreva a declaração de que nenhum outro aparelho usou esta base (de 20 a 1000 caracteres)."
                    )
                blocker_codes.discard(NO_REQUIRED_PEERS)
            if blocker_codes:
                codes = ", ".join(sorted(blocker_codes))
                raise SyncRecoveryBlockedError(
                    f"A liberação ainda tem impedimentos ({codes}). Use “O que falta para liberar?”. "
                    "Nada foi alterado.",
                    operation="release",
                    blockers=tuple(
                        (blocker.code, blocker.peer_device_id, blocker.count)
                        for blocker in readiness.blockers if blocker.code in blocker_codes
                    ),
                )
            confirmed = tuple(sorted(confirmed_peer_ids))
            if len(set(confirmed)) != len(confirmed) or set(confirmed) != set(readiness.required_peers):
                raise SyncCausalError(
                    "A lista de dispositivos confirmada não corresponde aos dispositivos exigidos agora "
                    f"({', '.join(readiness.required_peers)}). Revise e confirme de novo. Nada foi alterado."
                )
            coverage = readiness.coverage
            generation = session.get(SyncGenerationModel, readiness.generation_id)
            local_id = config.sync.device_id
            counter = session.scalar(select(SyncSequenceCounterModel.last_sequence).where(
                SyncSequenceCounterModel.sync_generation_id == generation.generation_id,
                SyncSequenceCounterModel.origin_device_id == local_id,
            ))
            journal_max = session.scalar(select(func.max(SyncEventModel.sequence)).where(
                SyncEventModel.sync_generation_id == generation.generation_id,
                SyncEventModel.origin_device_id == local_id,
                SyncEventModel.protocol_version == 1,
            )) or _own_baseline(session, generation.generation_id, local_id)
            own_state = session.scalar(select(SyncOriginStateModel).where(
                SyncOriginStateModel.sync_generation_id == generation.generation_id,
                SyncOriginStateModel.origin_device_id == local_id,
            ))
            if (counter is None or own_state is None or counter != journal_max
                    or own_state.custody_contiguous_sequence != counter
                    or own_state.last_applied_contiguous_sequence != counter
                    or coverage is None or counter < coverage.highest_known_sequence):
                raise SyncCausalError(
                    "A numeração deste computador está inconsistente ou abaixo do maior número já usado. "
                    "Liberar poderia repetir lançamentos. Nada foi alterado. Procure o responsável técnico."
                )
            now = datetime.now(UTC)
            release_id = str(uuid.uuid4())
            try:
                previous = json.loads(generation.recovery_metadata_json or "null")
            except ValueError:
                previous = generation.recovery_metadata_json
            generation.status = SyncGenerationStatus.ACTIVE.value
            generation.recovery_metadata_json = json.dumps({
                "reason": "RECOVERY_RELEASED",
                "released_at_utc": now.isoformat(),
                "release_id": release_id,
                "previous_recovery_metadata": previous,
            }, ensure_ascii=False)
            self._audit(session, RECOVERY_RELEASE_ENTITY, release_id, {
                "generation_id": generation.generation_id,
                "release_id": release_id,
                "restored_at_utc": readiness.restored_at_utc,
                "applied_at_utc": readiness.applied_at_utc,
                "confirmed_peers": list(confirmed),
                "dispensed_peers": list(readiness.dispensed_peers),
                "uninvolved_peers": list(readiness.uninvolved_peers),
                "local_counter": counter,
                "highest_known_sequence": coverage.highest_known_sequence,
                "quarantine_packages": coverage.quarantine_packages,
                "released_by_declaration": declaration is not None,
                "no_peer_declaration": declaration,
            })
            session.flush()
            align_receiving_stock(session)
            session.commit()
            return RecoveryReleaseResultDTO(
                generation_id=generation.generation_id, release_id=release_id, released_at_utc=now.isoformat(),
                generation_status=generation.status, confirmed_peers=confirmed,
                dispensed_peers=readiness.dispensed_peers, local_counter=counter,
                released_by_declaration=declaration is not None,
            )
        except Exception:
            session.rollback()
            raise
        finally:
            if should_close:
                session.close()

    def get_recovery_readiness(self) -> RecoveryReadinessDTO:
        """Relatório somente leitura: o que ainda impede liberar a geração bloqueada.

        Coleta os fatos (pares, pareamentos, revogações auditadas, comparações comprovadas cujo
        pedido foi emitido depois da restauração, cobertura) e aplica
        ``evaluate_recovery_readiness``. Não altera nada e não libera a geração.
        """
        self._require_sync_view_access()
        coverage = self.get_recovery_coverage()
        session, should_close = self._get_session()
        try:
            meta = session.get(SyncDatasetMetadataModel, 1)
            generation = session.get(SyncGenerationModel, meta.current_generation_id) if meta else None
            if generation is None:
                raise SyncCausalError("Nenhuma geração de sincronização disponível para recuperação.")
            generation_id = generation.generation_id
            unreadable = 0
            audited_revocations: set[str] = set()
            for entity in ("DeviceIdentity", PEER_REVOCATION_ENTITY):
                for _, details in self._audit_details(session, entity):
                    revoked_ids = details.get("revoked_pairing_ids") if details else None
                    if isinstance(revoked_ids, list):
                        audited_revocations.update(item for item in revoked_ids if isinstance(item, str))
            challenges: dict[str, datetime] = {}
            requested_at: dict[str, datetime] = {}  # último pedido emitido a cada estação
            for row, details in self._audit_details(session, RECOVERY_CHALLENGE_ENTITY):
                if details is None or not isinstance(details.get("challenge_id"), str):
                    unreadable += 1
                elif details.get("generation_id") == generation_id and row.timestamp is not None:
                    challenges[details["challenge_id"]] = _aware_utc(row.timestamp)
                    if isinstance(details.get("peer_device_id"), str):
                        requested_at[details["peer_device_id"]] = _aware_utc(row.timestamp)
            confirmations: dict[str, PeerConfirmationFacts] = {}
            for row, details in self._audit_details(session, RECOVERY_COMPARISON_ENTITY):
                observation = _observation(row, details)
                if observation is None or row.timestamp is None:
                    unreadable += 1
                    continue
                if (details["generation_id"] != generation_id or observation.freshness != FRESHNESS_PROVEN
                        or observation.challenge_id not in challenges):
                    continue
                other_slots = expand_slots(details.get("only_remote_other_origins"))
                confirmations[observation.peer_device_id] = PeerConfirmationFacts(
                    recorded_at_utc=_aware_utc(row.timestamp),
                    challenge_issued_at_utc=challenges[observation.challenge_id],
                    divergent_count=observation.divergent_count,
                    only_remote_other_slots=frozenset(other_slots) if other_slots is not None else None,
                    only_remote_own_count=max(observation.only_remote_count - len(other_slots or ()), 0),
                )  # registros em ordem cronológica: fica a última comparação comprovada
            pairings: dict[str, list[SyncPairingModel]] = {}
            for pairing in session.scalars(
                select(SyncPairingModel).where(SyncPairingModel.sync_generation_id == generation_id)
            ):
                pairings.setdefault(pairing.peer_id, []).append(pairing)
            peers = []
            for peer in session.scalars(select(SyncPeerModel)):
                established = [
                    item for item in pairings.get(peer.peer_id, [])
                    if item.established_at_utc is not None or item.status == SyncPairingStatus.ACTIVE.value
                ]
                has_active = any(item.status == SyncPairingStatus.ACTIVE.value for item in established)
                revoked = bool(established) and (
                    peer.status == SyncPeerStatus.REVOKED.value
                    or all(item.status == SyncPairingStatus.REVOKED.value for item in established)
                )
                peers.append(PeerFacts(
                    peer_device_id=peer.peer_id,
                    device_name=peer.device_name,
                    peer_status=peer.status,
                    has_active_pairing=has_active,
                    ever_established=bool(established),
                    revoked=revoked,
                    revocation_audited=revoked and not has_active and all(
                        item.pairing_id in audited_revocations for item in established
                    ),
                    confirmation=confirmations.get(peer.peer_id),
                ))
            applied_times = [
                _aware_utc(row.timestamp) for row, details in self._audit_details(session, RECOVERY_APPLY_ENTITY)
                if details is not None and details.get("generation_id") == generation_id and row.timestamp is not None
            ]
            local_id = config.sync.device_id
            restored_at = _restored_at(generation.recovery_metadata_json)
            applied_at = max(applied_times, default=None)
            readiness = evaluate_recovery_readiness(
                applied_at_utc=applied_at,
                local_other_slots=frozenset(
                    slot for slot in _known_events(session, generation_id) if slot[0] != local_id
                ),
                generation_id=generation_id,
                generation_status=generation.status,
                restored_at_utc=restored_at,
                peers=tuple(peers),
                coverage=coverage,
                unreadable_records=unreadable,
                main_station_id=session.scalar(select(SyncPeerModel.peer_id).where(
                    SyncPeerModel.role == SyncPeerRole.HUB.value,
                    SyncPeerModel.status != SyncPeerStatus.REVOKED.value,
                ).limit(1)),
                undecided_received=session.scalar(select(func.count()).select_from(SyncInboxEventModel).where(
                    SyncInboxEventModel.sync_generation_id == generation_id,
                    SyncInboxEventModel.status.in_(WAITING_STATUSES),
                )),
                station_only_records=sum(station_local_counts(session).values()),
            )
            since = [moment for moment in (restored_at, applied_at) if moment is not None]
            answered = {peer_id: facts.challenge_issued_at_utc for peer_id, facts in confirmations.items()}
            return replace(readiness, waiting_peers=tuple(
                peer_id for peer_id in readiness.required_peers
                if (asked := requested_at.get(peer_id)) is not None
                and all(asked >= moment for moment in since)
                and (peer_id not in answered or asked > answered[peer_id])
            ))
        finally:
            if should_close:
                session.close()

    def get_consult_mode(self) -> ConsultModeDTO:
        """Se a base recusa novos lançamentos por ter vindo de uma cópia restaurada (qualquer perfil).

        Mesma condição da guarda (``require_operational_generation``). O próximo passo só é calculado
        para quem pode abrir a sincronização; se ele não puder ser lido, a faixa continua aparecendo.
        """
        SessionContext.get_current_user()
        session, should_close = self._get_session()
        try:
            meta = session.get(SyncDatasetMetadataModel, 1)
            generation = (
                session.get(SyncGenerationModel, meta.current_generation_id)
                if meta is not None and meta.current_generation_id else None
            )
            if generation is None or generation.status != SyncGenerationStatus.RECOVERY_INCOMPLETE.value:
                return ConsultModeDTO(active=False)
            restored_at = _restored_at(generation.recovery_metadata_json)
            names = formatting.distinct_labels(
                session.execute(select(SyncPeerModel.peer_id, SyncPeerModel.device_name)).all()
            )
        finally:
            if should_close:
                session.close()
        step = None
        if SessionContext.has_any_permission(Permission.SYNC_EXECUTE, Permission.SYNC_MANAGE_DEVICE):
            try:
                step = next_recovery_step(self.get_recovery_readiness(), names)
            except Exception as exc:  # a orientação nunca esconde o aviso de que a base está bloqueada
                logger.warning("Próximo passo da recuperação indisponível: %s", exc)
        return ConsultModeDTO(
            active=True, restored_at_utc=restored_at.isoformat() if restored_at else None, step=step
        )

    def get_overview(self) -> SyncOverviewDTO:
        """Retorna indicadores gerais de sincronização da geração ativa."""
        self._require_sync_view_access()
        session, should_close = self._get_session()
        try:
            meta = session.execute(
                select(SyncDatasetMetadataModel).where(SyncDatasetMetadataModel.id == 1)
            ).scalar_one_or_none()
            active_gen = meta.current_generation_id if meta else None
            generation = session.get(SyncGenerationModel, active_gen) if active_gen else None

            peers_count = session.execute(select(func.count()).select_from(SyncPeerModel)).scalar_one()

            open_conflicts = 0
            pending_inbox = 0
            if active_gen:
                open_conflicts = session.execute(
                    select(func.count())
                    .select_from(SyncConflictModel)
                    .where(
                        SyncConflictModel.sync_generation_id == active_gen,
                        SyncConflictModel.status == SyncConflictStatus.OPEN.value,
                    )
                ).scalar_one()
                pending_inbox = session.execute(
                    select(func.count())
                    .select_from(SyncInboxEventModel)
                    .where(
                        SyncInboxEventModel.sync_generation_id == active_gen,
                        SyncInboxEventModel.status.in_(
                            [
                                SyncInboxStatus.RECEIVED.value,
                                SyncInboxStatus.PENDING_DEPENDENCY.value,
                            ]
                        ),
                    )
                ).scalar_one()

            return SyncOverviewDTO(
                active_generation_id=active_gen,
                local_device_id=config.sync.device_id,
                peers_count=int(peers_count),
                open_conflicts_count=int(open_conflicts),
                pending_inbox_count=int(pending_inbox),
                recovery_required=bool(active_gen and (generation is None or generation.status != "ACTIVE")),
            )
        finally:
            if should_close:
                session.close()

    def list_peers(self) -> list[SyncPeerSummaryDTO]:
        """Lista dispositivos remotos cadastrados com seus checkpoints na geração ativa."""
        self._require_sync_view_access()
        session, should_close = self._get_session()
        try:
            meta = session.execute(
                select(SyncDatasetMetadataModel).where(SyncDatasetMetadataModel.id == 1)
            ).scalar_one_or_none()
            active_gen = meta.current_generation_id if meta else None

            peers = session.execute(
                select(SyncPeerModel).order_by(SyncPeerModel.device_name.asc())
            ).scalars().all()

            paired_ids: set[str] = set()
            if active_gen:
                paired_ids = set(session.scalars(
                    select(SyncPairingModel.peer_id).where(
                        SyncPairingModel.sync_generation_id == active_gen,
                        SyncPairingModel.status == SyncPairingStatus.ACTIVE.value,
                    )
                ))

            result: list[SyncPeerSummaryDTO] = []
            for p in peers:
                last_sent = 0
                last_ack = 0
                if active_gen:
                    cp = session.execute(
                        select(SyncPeerStreamCheckpointModel).where(
                            SyncPeerStreamCheckpointModel.peer_id == p.peer_id,
                            SyncPeerStreamCheckpointModel.sync_generation_id == active_gen,
                            SyncPeerStreamCheckpointModel.origin_device_id == config.sync.device_id,
                        )
                    ).scalar_one_or_none()
                    if cp is not None:
                        last_sent = cp.last_sent_sequence
                        last_ack = cp.last_acknowledged_custody_sequence

                result.append(
                    SyncPeerSummaryDTO(
                        peer_id=p.peer_id,
                        device_name=p.device_name,
                        role=p.role,
                        status=p.status,
                        last_sent_sequence=last_sent,
                        last_acknowledged_custody_sequence=last_ack,
                        has_active_pairing=p.peer_id in paired_ids,
                    )
                )
            return result
        finally:
            if should_close:
                session.close()

    def list_open_conflicts(self) -> list[SyncConflictDTO]:
        """Lista todos os conflitos em aberto (status = OPEN) formatados para exibição na UI."""
        self._require_sync_view_access()
        session, should_close = self._get_session()
        try:
            meta = session.execute(
                select(SyncDatasetMetadataModel).where(SyncDatasetMetadataModel.id == 1)
            ).scalar_one_or_none()
            if meta is None or not meta.current_generation_id:
                return []

            conflicts = SyncReconciliationService(session).list_open_conflicts()
            book = NameBook(session, config.sync.device_id)

            def cited(*payloads: str) -> dict[str, str]:
                """Nome de cada cadastro citado no registro, para a tela não mostrar o identificador (R39)."""
                pairs = {
                    (name, value) for raw in payloads for name, value in json.loads(raw).items()
                    if name in REFERENCE_FIELDS and value
                }
                return {str(value): text for name, value in pairs if (text := book.reference(name, value))}

            return [
                SyncConflictDTO(
                    conflict_id=c.conflict_id,
                    entity_type=c.entity_type,
                    entity_id=c.entity_id,
                    detected_at_utc=c.detected_at_utc,
                    local_version=c.predecessor_l_entity_version,
                    remote_version=c.predecessor_r_entity_version,
                    remote_origin_device_id=c.predecessor_r_origin_device_id,
                    local_payload_pretty=_pretty_json(c.predecessor_l_payload_json),
                    remote_payload_pretty=_pretty_json(c.predecessor_r_payload_json),
                    names=cited(c.predecessor_l_payload_json, c.predecessor_r_payload_json),
                )
                for c in conflicts
            ]
        finally:
            if should_close:
                session.close()

    def list_pending_dependency_events(self) -> list[SyncPendingEventDTO]:
        """Lista eventos em PENDING_DEPENDENCY na geração ativa para inspeção e descarte auditado."""
        self._require_sync_view_access()
        session, should_close = self._get_session()
        try:
            meta = session.execute(
                select(SyncDatasetMetadataModel).where(SyncDatasetMetadataModel.id == 1)
            ).scalar_one_or_none()
            active_gen = meta.current_generation_id if meta else None
            if not active_gen:
                return []

            rows = (
                session.execute(
                    select(SyncInboxEventModel)
                    .where(
                        SyncInboxEventModel.sync_generation_id == active_gen,
                        SyncInboxEventModel.status == SyncInboxStatus.PENDING_DEPENDENCY.value,
                    )
                    .order_by(
                        SyncInboxEventModel.origin_device_id.asc(),
                        SyncInboxEventModel.sequence.asc(),
                    )
                )
                .scalars()
                .all()
            )
            if not rows:
                return []
            rejected = (
                session.execute(
                    select(SyncInboxEventModel)
                    .where(
                        SyncInboxEventModel.sync_generation_id == active_gen,
                        SyncInboxEventModel.status == SyncInboxStatus.REJECTED.value,
                    )
                    .order_by(SyncInboxEventModel.received_at_utc.desc(), SyncInboxEventModel.sequence.desc())
                )
                .scalars()
                .all()
            )
            result = []
            for r in rows:
                waited = self._refused_record_waited_by(r, rejected)
                blocked = session.scalar(
                    select(func.count()).select_from(SyncInboxEventModel).where(
                        SyncInboxEventModel.sync_generation_id == active_gen,
                        SyncInboxEventModel.origin_device_id == r.origin_device_id,
                        SyncInboxEventModel.sequence > r.sequence,
                        SyncInboxEventModel.status == SyncInboxStatus.RECEIVED.value,
                    )
                ) or 0
                result.append(SyncPendingEventDTO(
                    event_id=r.event_id,
                    origin_device_id=r.origin_device_id,
                    sequence=r.sequence,
                    entity_type=r.entity_type,
                    entity_id=r.entity_id,
                    operation=r.operation,
                    received_at_utc=r.received_at_utc,
                    waiting_on_entity_type=waited.entity_type if waited else None,
                    waiting_on_entity_id=waited.entity_id if waited else None,
                    waiting_on_rejection_code=waited.rejection_code if waited else None,
                    waiting_on_rejection_reason=waited.rejection_reason if waited else None,
                    blocked_after_count=int(blocked),
                    needs_update=awaits_station_update(r.entity_type, r.rejection_code),
                ))
            return result
        finally:
            if should_close:
                session.close()

    @staticmethod
    def _refused_record_waited_by(
        pending: SyncInboxEventModel, rejected: list[SyncInboxEventModel]
    ) -> SyncInboxEventModel | None:
        """Lançamento recebido e recusado que a alteração pendente espera, se houver.

        Liga pelos identificadores que a alteração cita (por exemplo, ``sale_id`` do item de venda) ou
        pelo próprio registro (alteração ou exclusão de algo cuja criação foi recusada). Prefere recusa
        da mesma origem; entre as demais, a mais recente. Sem ligação, ``None``: o registro esperado
        ainda não chegou.
        """
        try:
            payload = json.loads(pending.payload_json or "{}")
        except ValueError:
            payload = {}
        cited = {value for value in payload.values() if isinstance(value, str)} if isinstance(payload, dict) else set()
        cited.add(pending.entity_id)
        candidates = [row for row in rejected if row.entity_id in cited and row.event_id != pending.event_id]
        same_origin = [row for row in candidates if row.origin_device_id == pending.origin_device_id]
        return (same_origin or candidates or [None])[0]

    def suggest_hub_device_name(self) -> str:
        """Nome desta estação para pré-preencher "Preparar adesão de estação".

        O do último pacote emitido; sem pacote anterior, o nome fantasia (ou a razão social) da
        cooperativa cadastrada (decisão D3, 5/12/2026). Sem cadastro salvo, vazio: o padrão
        "Minha Cooperativa" existe só em memória e não é um nome escolhido.

        Nome da cooperativa maior que o limite do nome da estação (128): para no último espaço que
        cabe, sem pontuação solta no fim (``fit_station_name``; decisão "Cortar no último espaço",
        6/12/2026). O operador pode editar antes de preparar o pacote.
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        session, should_close = self._get_session()
        try:
            for _row, details in reversed(self._audit_details(session, SPOKE_JOIN_ENTITY)):
                name = (details or {}).get("hub_device_name")
                if (details or {}).get("event") == "JOIN_PACKAGE_ISSUED" and isinstance(name, str) and name.strip():
                    return name.strip()
            cooperative = session.scalars(
                select(CooperativeModel).where(CooperativeModel.deleted_at.is_(None)).limit(1)
            ).first()
            if cooperative is None:
                return ""
            name = (cooperative.trade_name or "").strip() or (cooperative.legal_name or "").strip()
            return fit_station_name(name)
        finally:
            if should_close:
                session.close()

    def check_join_preparation(self, *, spoke_device_id: str) -> JoinPreparationCheckDTO:
        """Confere, só lendo, se a estação pode receber pacote de adesão (só administrador).

        Para a tela recusar ou perguntar logo depois da identidade, antes de pedir nomes e onde
        salvar. Não adquire o bloqueio de escrita nem grava nada; ``export_join_package`` confere
        tudo de novo na hora de gravar.
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        session, should_close = self._get_session()
        try:
            checked = SpokeJoinExporter(session, self._keystore).check(
                hub_device_id=config.sync.device_id, spoke_device_id=spoke_device_id,
            )
            return replace(checked, station_only=tuple(station_local_labels(session)))
        finally:
            if should_close:
                session.close()

    def export_join_package(
        self,
        *,
        spoke_device_id: str,
        spoke_device_name: str,
        output_path: Path | str,
        hub_device_name: str = "Estação principal",
        replace_unused_join: bool = False,
    ) -> JoinPackageIssuedDTO:
        """Prepara o pacote de adesão de uma estação nova e já registra o pareamento com ela.

        Só administrador. O resultado traz o código de uso único, que deve ser mostrado uma vez
        na tela e digitado na estação nova; o código não é gravado. Em qualquer falha, nada é
        gravado: banco, arquivo do pacote e chaves do canal são desfeitos juntos.

        ``replace_unused_join``: confirmação do operador para substituir o pacote anterior da
        estação quando o código dele se perdeu e nada foi trocado com ela (sem a confirmação, o
        serviço levanta ``SyncJoinReissueRequiredError``). A chave do pareamento substituído é
        apagada só depois de confirmar a transação, como na revogação.
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        session, should_close = self._get_session()
        exporter = SpokeJoinExporter(session, self._keystore)
        try:
            LocalSyncMutationCoordinator(session).acquire_begin_immediate()
            # Inc 218 (achado do Inc 208): as categorias financeiras padrão vão no pacote. Sem isso,
            # cada estação criava as suas com identificador próprio na primeira consulta, as da
            # estação nova eram recusadas na principal por nome repetido, e os lançamentos de caixa
            # delas ficavam aguardando para sempre. A adesão exige base vazia, então a estação nova
            # recebe estas e não cria outras. Se a principal ainda não as tinha, viram lançamentos
            # dela (numerados como qualquer outro) e vão no retrato da adesão.
            FinanceRepository(session=session).ensure_default_categories(
                session=session,
                user=SessionContext.get_current_username(),
                user_id=SessionContext.get_current_user_id(),
            )
            correct_contribution_cash(session)  # X-05: o retrato da base vai no pacote
            result = exporter.issue(
                hub_device_id=config.sync.device_id, hub_device_name=hub_device_name,
                spoke_device_id=spoke_device_id, spoke_device_name=spoke_device_name,
                output_path=Path(output_path),
                audit=lambda join_id, details: self._audit(session, SPOKE_JOIN_ENTITY, join_id, details),
                replace_unused_join=replace_unused_join,
            )
            session.commit()
        except Exception:
            session.rollback()
            exporter.discard_side_effects()
            raise
        finally:
            if should_close:
                session.close()
        if exporter.superseded_key_ref:
            try:
                self._keystore.delete_channel_keys(exporter.superseded_key_ref)
            except Exception:  # noqa: BLE001 - o pareamento já está encerrado; o transporte só usa o ativo
                logger.warning("Chave do pareamento substituído não apagada: %s", exporter.superseded_key_ref)
        return result

    def revoke_peer(
        self, *, peer_id: str, reason: str, report_path: Path | str | None = None,
    ) -> PeerRevocationResultDTO:
        """Revoga um dispositivo de forma irreversível e auditada (só administrador).

        Regra decidida pelo responsável pelo produto em 4/12/2026 ("Sim, com aviso"): vale com a
        sincronização ativa e também durante a recuperação coordenada, onde a revogação auditada
        dispensa o dispositivo da confirmação exigida para liberar; lançamentos que só ele tinha
        ficam perdidos (a tela avisa antes). Exige motivo escrito. Marca o dispositivo e todos os
        pareamentos estabelecidos dele como revogados, registra a auditoria
        ``SyncPeerRevocation`` (com os pareamentos, inclusive os já revogados sem registro, que
        passam a ter registro) e, depois de confirmada a transação, apaga as chaves do canal. O
        aparelho só volta aderindo com identidade nova.

        X-03 (27/12/2026): as cópias que ele devolveu na recuperação e ainda não entraram deixam de se abrir junto
        com a chave. Se alguma tem lançamento que só ela traz, ou outra versão de um lançamento daqui, recusa e diz
        quantos são: aplicar antes salva os primeiros. Com ``report_path``, grava todos numa planilha, para relançar
        à mão, e revoga; as posições vão para a auditoria, e a recuperação segue sem elas.
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        clean_reason = (reason or "").strip()
        if len(clean_reason) < 5 or len(clean_reason) > 500:
            raise ValidationError("Descreva o motivo da revogação (de 5 a 500 caracteres).")
        session, should_close = self._get_session()
        written: Path | None = None
        written_by_us: Path | None = None
        try:
            LocalSyncMutationCoordinator(session).acquire_begin_immediate()
            peer = session.get(SyncPeerModel, peer_id)
            if peer is None:
                raise ValidationError(f"Dispositivo {peer_id} não encontrado.")
            if peer.status == SyncPeerStatus.REVOKED.value:
                raise SyncCausalError(f"O dispositivo {peer.device_name} já está revogado.")
            meta = session.get(SyncDatasetMetadataModel, 1)
            generation = session.get(SyncGenerationModel, meta.current_generation_id) if meta else None
            during_recovery = bool(generation and generation.status == SyncGenerationStatus.RECOVERY_INCOMPLETE.value)
            lost, versions = self._guarded_only_by(peer_id) if during_recovery else ((), 0)
            if lost and report_path is None:
                raise SyncQuarantineNotAppliedError(
                    guarded_loss_text(peer.device_name, len(lost), versions) + " Nada foi alterado.",
                    count=len(lost), versions=versions,
                )
            if lost:
                preexisting = Path(report_path).exists()
                written = self._write_guarded_report(session, generation.generation_id, peer_id, set(lost), report_path)
                written_by_us = None if preexisting else written
            now = datetime.now(UTC)
            pairings = session.scalars(select(SyncPairingModel).where(SyncPairingModel.peer_id == peer_id)).all()
            already = sorted(item.pairing_id for item in pairings if item.status == SyncPairingStatus.REVOKED.value)
            changed, key_refs = [], []
            for item in pairings:
                if item.status != SyncPairingStatus.REVOKED.value:
                    item.status = SyncPairingStatus.REVOKED.value
                    item.closed_at_utc = now
                    changed.append(item.pairing_id)
                if item.channel_key_ref:
                    key_refs.append(item.channel_key_ref)
            device_name = peer.device_name
            peer.status = SyncPeerStatus.REVOKED.value
            peer.revoked_at_utc = now
            peer.revocation_reason = "REVOGACAO_ADMINISTRATIVA"
            peer.updated_at_utc = now
            checkpoints = session.scalars(select(SyncPeerStreamCheckpointModel).where(
                SyncPeerStreamCheckpointModel.peer_id == peer_id)).all()
            self._audit(session, PEER_REVOCATION_ENTITY, peer_id, {
                "peer_id": peer_id,
                "device_name": peer.device_name,
                "reason": clean_reason,
                "generation_id": generation.generation_id if generation else None,
                "generation_status": generation.status if generation else None,
                "during_recovery": during_recovery,
                "revoked_pairing_ids": sorted([*changed, *already]),
                "previously_revoked_pairing_ids": already,
                "discarded_quarantine": slots_by_origin(lost),
                "report_path": str(written) if written else None,
                "report_sha256": _file_sha256(written, limited=False) if written else None,
                "unacknowledged_deliveries": [
                    {"origin_device_id": cp.origin_device_id, "last_sent": cp.last_sent_sequence,
                     "last_acknowledged": cp.last_acknowledged_custody_sequence}
                    for cp in checkpoints if cp.last_sent_sequence > cp.last_acknowledged_custody_sequence
                ],
            })
            session.commit()
        except Exception:
            session.rollback()
            if written_by_us is not None:
                written_by_us.unlink(missing_ok=True)
            raise
        finally:
            if should_close:
                session.close()
        keys_removed = True
        for key_ref in key_refs:
            try:
                self._keystore.delete_channel_keys(key_ref)
            except Exception:  # noqa: BLE001 - a revogação já vale; o transporte recusa o dispositivo
                keys_removed = False
        return PeerRevocationResultDTO(
            peer_id=peer_id, device_name=device_name, revoked_at_utc=now.isoformat(),
            revoked_pairings=len(changed) + len(already), during_recovery=during_recovery,
            keys_removed=keys_removed, discarded_events=len(lost), report_path=str(written) if written else None,
        )

    def _guarded_only_by(self, peer_id: str) -> tuple[tuple[tuple[str, int], ...], int]:
        """O que se perde sem a chave deste dispositivo, e quanto disso são versões que não entram ao aplicar.

        Entra só o que nenhum outro devolveu; de uma posição em divergência, a versão guardada por este pode ser
        a única, mesmo que outro também tenha devolvido a posição.
        """
        def waiting(coverage: RecoveryCoverageDTO) -> set[tuple[str, int]]:
            own = {(coverage.local_device_id, seq) for seq in coverage.quarantined_sequences}
            return own | set(coverage.other_quarantined)

        coverage = self.get_recovery_coverage()
        disputed = {(coverage.local_device_id, seq) for seq in coverage.divergent_sequences} | set(coverage.other_divergent)
        session, should_close = self._get_session()
        try:
            returned = {
                slot for package in self._guarded_packages(session, coverage.generation_id)[0]
                if package.peer_id == peer_id and package.condition == _GuardedPackage.OPENS for slot in package.slots
            }
        finally:
            if should_close:
                session.close()
        versions = disputed & returned
        only_here = waiting(coverage) - waiting(self.get_recovery_coverage(without_peer=peer_id))
        return tuple(sorted(only_here | versions)), len(versions)

    def _write_guarded_report(self, session: Session, generation_id: str, peer_id: str, slots: set[tuple[str, int]],
                              report_path: Path | str) -> Path:
        """Planilha do que este dispositivo devolveu nas posições ``slots``, enquanto a chave ainda existe."""
        from coopera.infrastructure.sync.recovery_transport import RecoveryEvidenceTransport

        transport = RecoveryEvidenceTransport(session, self._keystore)
        found = {
            event.event_id: DiscardedVersion(returned_by=peer_id, event=event)
            for package in self._guarded_packages(session, generation_id)[0]
            if package.peer_id == peer_id and package.condition == _GuardedPackage.OPENS
            for event in transport.import_events(peer_id, package.path).events
            if (event.origin_device_id, event.sequence) in slots
        }
        return write_discarded_report(Path(report_path), list(found.values()), NameBook(session, config.sync.device_id))

    def get_rejoin_identity(self) -> RejoinIdentityDTO:
        """Somente leitura: a identidade a informar à estação principal, e se ela precisa ou pode ser trocada."""
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        session, should_close = self._get_session()
        try:
            return self._rejoin_identity(session)
        finally:
            if should_close:
                session.close()

    @staticmethod
    def _rejoin_identity(session: Session) -> RejoinIdentityDTO:
        local_id = config.sync.device_id
        meta = session.get(SyncDatasetMetadataModel, 1)
        generation = session.get(SyncGenerationModel, meta.current_generation_id) if meta and meta.current_generation_id else None
        if generation is None or generation.status != SyncGenerationStatus.RECOVERY_INCOMPLETE.value:
            return RejoinIdentityDTO(local_id)

        numbered = session.scalar(select(func.count()).select_from(SyncSequenceCounterModel).where(
            SyncSequenceCounterModel.sync_generation_id == generation.generation_id,
            SyncSequenceCounterModel.origin_device_id == local_id))
        is_post = session.scalar(select(func.count()).select_from(SyncPeerModel).where(
            SyncPeerModel.role == SyncPeerRole.HUB.value, SyncPeerModel.status != SyncPeerStatus.REVOKED.value))
        renewable = bool(is_post) and not numbered
        return RejoinIdentityDTO(
            local_id, renewable=renewable,
            already_used=renewable and identity_took_part(session, generation.generation_id, local_id),
        )

    def renew_rejoin_identity(self) -> str:
        """Dá uma identidade nova a este computador, para o posto aderir de novo (só administrador).

        27/12/2026: o posto que volta a um computador que já participou, ou restaura outra vez a mesma cópia, usaria
        de novo números que a estação principal já recebeu com aquela identidade. Ela recusa, e com razão. Só vale
        com a base restaurada e sem numeração própria: fora disso, trocar a identidade é que quebraria a numeração.
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        session, should_close = self._get_session()
        try:
            LocalSyncMutationCoordinator(session).acquire_begin_immediate()
            current = self._rejoin_identity(session)
            if not current.renewable:
                raise SyncCausalError(
                    "A identidade deste computador só pode ser trocada no posto que voltou de uma cópia de segurança "
                    "feita em outro computador. Nada foi alterado."
                )
            new_id = renew_device_id()
            self._audit(session, "DeviceIdentity", new_id, {
                "event": "IDENTITY_RENEWED_FOR_REJOIN", "previous_device_id": current.device_id, "device_id": new_id,
            })
            session.commit()
            return new_id
        except Exception:
            session.rollback()
            raise
        finally:
            if should_close:
                session.close()

    def join_needs_data_replacement(self) -> bool:
        """Somente leitura: esta estação já participa de sincronização ou tem dados de negócio.

        Nesse caso a adesão só pode ser a readesão com troca dos dados (``replace_local_data``).
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)  # A-N09 (Inc 186)
        session, should_close = self._get_session()
        try:
            return bool(session.scalar(select(func.count()).select_from(SyncDatasetMetadataModel))) or (
                has_any_local_business_records(session))
        finally:
            if should_close:
                session.close()

    def preview_rejoin(self, *, package_path: Path | str, join_code: str) -> RejoinPreviewDTO:
        """Somente leitura: confere pacote, código e se a readesão com troca dos dados vale aqui.

        Mesmas conferências de ``import_join_package(replace_local_data=True)`` antes do backup
        (autenticação, operação já feita, ``plan_rejoin``), sem gravar nada. A tela usa isto antes
        de pedir a pasta do backup e o nome da planilha.
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        local_id = config.sync.device_id
        manifest, payload = read_join_package(package_path)
        _keys, payload = SpokeJoinImporter.open_package(manifest, payload, join_code, local_id)
        session, should_close = self._get_session()
        try:
            self._raise_if_join_already_done(session, manifest)
            raise_if_station_local_data(session, action="entrar ou readerir na sincronização")
            plan = SpokeJoinImporter(session, self._keystore).plan_rejoin(
                manifest=manifest, payload=payload, local_device_id=local_id,
            )
            return RejoinPreviewDTO(
                hub_device_id=manifest["hub_device_id"], hub_device_name=manifest["hub_device_name"],
                local_only_events=len(plan.local_only), local_entities=plan.local_entities,
                new_computer=plan.new_computer, replaced_hub=bool(plan.replaced_hubs),
            )
        finally:
            session.rollback()
            if should_close:
                session.close()

    def import_join_package(
        self, *, package_path: Path | str, join_code: str, replace_local_data: bool = False,
        backup_dir: Path | str | None = None, report_path: Path | str | None = None,
    ) -> JoinAcceptedDTO:
        """Adere esta instalação à sincronização da estação principal, com o código de adesão.

        Só administrador. Autentica o pacote com a chave derivada do código e o destino (esta
        identidade) antes de gravar; depois adota linhagem, retrato, cabeças, fronteiras e o
        pareamento com a estação principal numa única transação. Sem ``replace_local_data``,
        recusa base que já tenha sincronização, pares ou dados de negócio.

        ``replace_local_data`` (decisão do responsável pelo produto em 4/12/2026, "Backup + planilha
        + trocar"): readesão da estação que ficou na geração encerrada pelo recomeço. Ordem:
        (1) confere, sem gravar, que a troca é permitida e lista o que só esta estação tem;
        (2) faz backup completo em ``backup_dir`` e confere o arquivo; (3) com a base travada,
        recusa se algo mudou desde o backup, grava a planilha ``report_path``, troca os dados e
        registra a auditoria com os SHA-256 do backup e da planilha. Se (3) falhar, nada é trocado
        e a planilha é apagada; o backup fica guardado.
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        local_id = config.sync.device_id
        if replace_local_data and (backup_dir is None or report_path is None):
            raise ValidationError("Escolha a pasta do backup e o nome da planilha antes da readesão.")
        manifest, payload = read_join_package(package_path)
        keys, payload = SpokeJoinImporter.open_package(manifest, payload, join_code, local_id)
        session, should_close = self._get_session()
        importer = SpokeJoinImporter(session, self._keystore)
        audit = lambda join_id, details: self._audit(session, SPOKE_JOIN_ENTITY, join_id, details)  # noqa: E731
        try:
            self._raise_if_join_already_done(session, manifest)
            raise_if_station_local_data(session, action="entrar ou readerir na sincronização")
            if replace_local_data:
                plan = importer.plan_rejoin(manifest=manifest, payload=payload, local_device_id=local_id)
                session.rollback()
                backup_path = self._backup_before_rejoin(session, Path(backup_dir))
            LocalSyncMutationCoordinator(session).acquire_begin_immediate()
            # S07 (Inc 158): confere de novo já com a base travada; um lançamento local gravado
            # entre a 1ª conferência e a trava (ou durante o backup) não passa.
            raise_if_station_local_data(session, action="entrar ou readerir na sincronização")
            if not replace_local_data:
                result = importer.accept(
                    manifest=manifest, payload=payload, keys=keys, local_device_id=local_id, audit=audit,
                )
            else:
                result = importer.accept_replacing(
                    manifest=manifest, payload=payload, keys=keys, local_device_id=local_id, plan=plan,
                    backup_path=backup_path, report_path=Path(report_path), audit=audit,
                )
            session.commit()
            return result
        except Exception:
            session.rollback()
            importer.discard_side_effects()
            raise
        finally:
            if should_close:
                session.close()

    @staticmethod
    def _backup_before_rejoin(session: Session, backup_dir: Path) -> Path:
        """Backup completo da base desta sessão, conferido antes de qualquer troca."""
        from coopera.application.backup_service import BackupService, verify_copy
        from coopera.infrastructure.repositories.cooperative_repo import CooperativeRepository

        db_path = session.get_bind().url.database
        # Hora local no nome do arquivo, como o operador vê no relógio (o conteúdo guarda UTC).
        stamp = datetime.now(formatting.local_timezone()).strftime("%Y%m%d_%H%M%S_%f")
        service = BackupService(
            audit_repo=AuditRepository(session=session), coop_repo=CooperativeRepository(session=session),
            db_path=db_path,
        )
        backup = service.create_backup(destination_dir=backup_dir, custom_filename=f"antes_da_readesao_{stamp}.coopera-backup")
        path = Path(backup.file_path)
        try:
            # S-04 (24/12/2026): a cópia protegida por frase-senha não é um ZIP e era dada como corrompida.
            if verify_copy(path, service.encryption)[0] is None:
                raise ValidationError("a chave da proteção não está neste computador")
        except Exception as exc:
            raise ValidationError(f"O backup feito antes da readesão não passou na conferência ({exc}). "
                                  "Nada foi trocado.") from exc
        return path

    def activate_local_generation(self) -> str:
        """Ativa a geração inicial v0.9 (G1) para este nó local.

        A ativação e o seu registro na trilha de auditoria (quem, quando e qual
        geração) são gravados na mesma transação.
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        session, should_close = self._get_session()
        try:
            return SyncActivationService(session).execute_initial_hub_activation(
                local_device_id=config.sync.device_id,
                audit=lambda generation_id, details: self._audit(
                    session, SYNC_ACTIVATION_ENTITY, generation_id, details
                ),
            )
        finally:
            if should_close:
                session.close()

    def count_pending_export_events(
        self,
        *,
        peer_id: str,
    ) -> int:
        """Conta o que falta enviar a um par: os lançamentos daqui e, na Sede, os das outras estações."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        session, should_close = self._get_session()
        try:
            exporter = SyncBatchExportService(session)
            count = sum(
                exporter.count_pending_events_for_peer(peer_id=peer_id, origin_device_id=origin)
                for origin in [None, *exporter.relayed_origins(peer_id)]
            )
            meta = session.get(SyncDatasetMetadataModel, 1)
            gen_id = meta.current_generation_id if meta else None
            pairing = session.execute(
                select(SyncPairingModel).where(
                    SyncPairingModel.peer_id == peer_id,
                    SyncPairingModel.sync_generation_id == gen_id,
                    SyncPairingModel.status == SyncPairingStatus.ACTIVE.value,
                )
            ).scalar_one_or_none()
            if pairing is None:
                raise SyncPairingNotActiveError(
                    f"Nenhum emparelhamento ACTIVE encontrado para peer '{peer_id}' na geração '{gen_id}'.",
                    peer_id=peer_id,
                )
            return count + count_outdated_cash(session)  # X-05: a exportação corrige e envia
        finally:
            if should_close:
                session.close()

    def export_peer_package(
        self,
        *,
        peer_id: str,
        output_path: Path | str,
    ) -> SyncPackageResultDTO:
        """Exporta o que falta enviar a um par, com o que a Sede recebeu das outras estações (R19)."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        session, should_close = self._get_session()
        try:
            LocalSyncMutationCoordinator(session).acquire_begin_immediate()
            correct_contribution_cash(session)  # X-05: a correção vai neste pacote
            # S-17 (24/12/2026): só conta como enviado depois que o arquivo existe.
            relay, remaining = SyncBatchExportService(session).export_relay_for_peer(
                peer_id=peer_id,
                limit=MAX_PACKAGE_EVENTS,
                commit=False,
            )
            dest = SyncPackageTransport(session, self._keystore).export_relay_package(
                relay=relay,
                peer_id=peer_id,
                output_path=output_path,
            )
            session.commit()
            return SyncPackageResultDTO(
                operation="EXPORT_BATCH",
                package_path=str(dest),
                events_count=relay.events_count,
                relayed_count=sum(b.events_count for b in relay.batches if b.origin_device_id != b.sender_device_id),
                remaining_count=remaining,
            )
        except Exception:
            session.rollback()
            raise
        finally:
            if should_close:
                session.close()

    @staticmethod
    def _check_batch_route(session: Session, batch: SyncBatchV1, *, peer_id: str, local_device_id: str) -> None:
        """O lote precisa vir do par autenticado; só a Sede traz lançamentos de outra estação."""
        if batch.sender_device_id != peer_id:
            raise SyncCausalError(
                f"Lote rejeitado: sender_device_id '{batch.sender_device_id}' diverge do peer autenticado '{peer_id}'."
            )
        if batch.origin_device_id == local_device_id:
            raise SyncCausalError(
                f"Lote rejeitado: origin_device_id '{batch.origin_device_id}' coincide com o dispositivo local."
            )
        if batch.origin_device_id != peer_id:
            peer_row = session.get(SyncPeerModel, peer_id)
            if peer_row is None or peer_row.role != SyncPeerRole.HUB.value:
                raise SyncCausalError(
                    f"Lote rejeitado: peer '{peer_id}' não tem papel HUB para retransmitir eventos da origem "
                    f"'{batch.origin_device_id}'."
                )

    @staticmethod
    def _resume_pending(
        session: Session, recon: SyncReconciliationService, *, max_passes: int = 10, exclude: str | None = None
    ) -> tuple[list[ReconciliationSummary], bool]:
        """Retoma as filas que esperavam; devolve o resultado e se alguma ficou para depois."""
        try:
            summaries = recon.reconcile_pending_origins(exclude_origin_device_id=exclude, max_passes=max_passes)
            return summaries, any(not s.resumed for s in summaries)
        except (SyncCausalError, DatabaseUnderMaintenanceError, OperationalError) as exc:
            if isinstance(exc, OperationalError):
                if not is_sqlite_contention(exc):
                    raise
                session.rollback()
            return [], True

    @staticmethod
    def _follow_hub(session: Session, recon: SyncReconciliationService, view: SyncHubViewV1 | None, *,
                    peer_id: str) -> int:
        """Segue as versões da Sede. O pacote já entrou: se não der agora, o próximo repete a lista."""
        try:
            return recon.follow_hub(view, peer_id=peer_id)
        except (SyncCausalError, DatabaseUnderMaintenanceError, OperationalError) as exc:
            if isinstance(exc, OperationalError) and not is_sqlite_contention(exc):
                raise
            session.rollback()
            logger.warning("As versões da Sede ficam para a próxima troca: %s", exc)
            return 0

    def import_peer_package(
        self,
        *,
        peer_id: str,
        package_path: Path | str,
        ack_output_path: Path | str | None = None,
    ) -> SyncPackageResultDTO:
        """Importa, custodia e reconcilia pacote .coopera-data, gerando ACK opcional."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        session, should_close = self._get_session()
        try:
            transport = SyncPackageTransport(session, self._keystore)
            relay = transport.import_relay_package(package_path=package_path, peer_id=peer_id)
            from coopera.application.sync.device_recovery_service import DeviceRecoveryService

            local_device_id = DeviceRecoveryService(session).resolve_validated_device_id()
            for batch in relay.batches:
                self._check_batch_route(session, batch, peer_id=peer_id, local_device_id=local_device_id)

            inbox = SyncInboxService(session)
            acks: list[SyncAckV1] = []
            refused: list[SyncCausalError] = []
            for batch in relay.batches:
                try:
                    acks.append(inbox.ingest_batch(
                        batch, not_applied=relay.not_applied, refused=relay.refused, joined=relay.joined,
                    ))
                except (SyncOriginSuspendedError, SyncEquivocationError) as exc:
                    refused.append(exc)  # a fila suspensa de uma estação não segura a das outras
            if not acks:
                raise refused[0]
            recon = SyncReconciliationService(session)
            summaries = [recon.reconcile_origin_stream(ack.origin_device_id) for ack in acks]

            # Publica o ACK do lote atual antes da retomada best-effort de origens pendentes alheias.
            # Como o lote já foi custodiado e reconciliado, uma falha ao gravar o arquivo de comprovante
            # é registrada separadamente em ack_error para não mascarar a importação concluída (Inc 197).
            saved_ack: str | None = None
            ack_error: str | None = None
            if ack_output_path is not None:
                try:
                    saved = transport.export_acks_package(
                        acks=tuple(acks), peer_id=peer_id, output_path=ack_output_path,
                        hub_view=hub_view_for(session, peer_id))
                    saved_ack = str(saved)
                except (OSError, ValidationError, SyncCausalError, RuntimeError) as exc:
                    logger.warning("Pacote importado, mas falha ao gravar o comprovante: %s", exc)
                    ack_error = str(exc)

            # Um registro mudado ora na Sede, ora num posto, precisa de uma passada por troca de mão.
            extra_summaries, pending_origins_deferred = self._resume_pending(
                session, recon, max_passes=max(10, relay.events_count),
                exclude=acks[0].origin_device_id if len(relay.batches) == 1 else None,
            )
            summaries += extra_summaries
            followed_hub = self._follow_hub(session, recon, relay.hub_view, peer_id=peer_id)
            total_applied = sum(s.applied_count for s in summaries)
            total_conflicts = sum(s.conflict_count for s in summaries)
            total_rejected = sum(s.rejected_count for s in summaries)

            return SyncPackageResultDTO(
                operation="IMPORT_BATCH",
                package_path=str(package_path),
                events_count=relay.events_count,
                applied_count=total_applied,
                conflict_count=total_conflicts,
                rejected_count=total_rejected,
                ack_path=saved_ack,
                ack_error=ack_error,
                pending_origins_deferred=pending_origins_deferred,
                refused_origins=len(refused),
                followed_hub=followed_hub,
                refused_at_hub=tuple(
                    (event.entity_type, describe_payload(event.payload)[0])
                    for batch in relay.batches for event in batch.events if event.event_id in relay.refused
                ),
            )
        finally:
            if should_close:
                session.close()

    def import_ack_package(
        self,
        *,
        peer_id: str,
        package_path: Path | str,
    ) -> SyncPackageResultDTO:
        """Importa recibo ACK autenticado (.coopera-data) e avança o checkpoint do peer."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        session, should_close = self._get_session()
        try:
            transport = SyncPackageTransport(session, self._keystore)
            acks, hub_view = transport.import_acks_package(package_path=package_path, peer_id=peer_id)
            inbox = SyncInboxService(session)
            confirmed = [inbox.apply_ack(ack, peer_id=peer_id) for ack in acks]
            from coopera.application.sync.device_recovery_service import DeviceRecoveryService

            local_device_id = DeviceRecoveryService(session).resolve_validated_device_id()
            own = next((cp for cp in confirmed if cp.origin_device_id == local_device_id), None)
            return SyncPackageResultDTO(
                operation="IMPORT_ACK",
                package_path=str(package_path),
                events_count=own.last_acknowledged_custody_sequence if own else 0,
                followed_hub=self._follow_hub(session, SyncReconciliationService(session), hub_view, peer_id=peer_id),
                remaining_count=self.count_pending_export_events(peer_id=peer_id),
            )
        finally:
            if should_close:
                session.close()

    def resolve_conflict(
        self,
        conflict_id: str,
        strategy: SyncResolutionStrategy,
    ) -> None:
        """Resolve um conflito em aberto (KEEP_LOCAL ou KEEP_REMOTE) com trilha de auditoria."""
        SessionContext.require_permission(Permission.SYNC_RESOLVE_CONFLICT)
        session, should_close = self._get_session()
        try:
            recon = SyncReconciliationService(session)
            conflict = recon.resolve_conflict(conflict_id=conflict_id, strategy=strategy)
            # O que esperava atrás do conflito entra já: a Sede só repassa a fila que ela terminou (R19).
            try:
                recon.reconcile_origin_stream(conflict.predecessor_r_origin_device_id)
            except (SyncCausalError, DatabaseUnderMaintenanceError, OperationalError) as exc:
                if isinstance(exc, OperationalError) and not is_sqlite_contention(exc):
                    raise
                logger.warning("Conflito resolvido; a fila da estação fica para a próxima troca: %s", exc)
                session.rollback()
                return
            self._resume_pending(session, recon)
        finally:
            if should_close:
                session.close()

    def retry_pending_events(self) -> list[ReconciliationSummary]:
        """Tenta aplicar de novo as pendências de todas as origens (Inc 213, revisão do PR #16).

        Usado depois de atualizar esta estação: até aqui, a fila só era reavaliada ao importar outro
        pacote, e uma origem sem lançamentos novos ficava parada.
        """
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        session, should_close = self._get_session()
        try:
            service = SyncReconciliationService(session)
            summaries = service.reconcile_pending_origins()
            # Inc 215: origem suspensa ou retirada não é reaplicada; diz o motivo em vez de calar.
            for origin_id in service.inactive_pending_origins():
                summaries.append(ReconciliationSummary(
                    origin_device_id=origin_id,
                    applied_count=0,
                    conflict_count=0,
                    last_applied_contiguous_sequence=0,
                    resumed=False,
                    resume_deferred_reason=SUSPENDED_ORIGIN_DEFERRED,
                ))
            return summaries
        finally:
            if should_close:
                session.close()

    def reject_pending_dependency_event(self, event_id: str, *, reason: str) -> ReconciliationSummary:
        """Descarta explicitamente e com auditoria um evento em PENDING_DEPENDENCY irrecuperável."""
        SessionContext.require_permission(Permission.SYNC_RESOLVE_CONFLICT)
        session, should_close = self._get_session()
        try:
            return SyncReconciliationService(session).reject_pending_dependency_event(
                event_id=event_id,
                reason=reason,
            )
        finally:
            if should_close:
                session.close()

    def reject_pending_waiting_on(self, refused_entity_id: str, *, reason: str) -> list[PendingDiscardDTO]:
        """Descarta, com um só motivo, todas as pendências que esperam um registro recebido e recusado.

        Decisão do responsável pelo produto ("Descartar todas de uma vez", 6/12/2026), que encerra a
        decisão em aberto desde o incremento 68 (descarte manual × liberação automática): continua manual, mas
        um pedido basta. Cada pendência passa pelo descarte de sempre (``reject_pending_dependency_event``:
        motivo, auditoria, retomada do recebimento). Depois de cada retomada a lista é lida de novo,
        porque o que estava atrás (o segundo item, o cancelamento) pode passar a esperar o mesmo registro.

        Só entra o que espera *esse* registro *recusado*: pendência de outro registro, ou de um que ainda
        não chegou, fica como está. Sem nenhuma, recusa sem mudar nada. Cada descarte é gravado à parte:
        se um falhar, os anteriores continuam descartados e auditados, e a falha sobe.
        """
        SessionContext.require_permission(Permission.SYNC_RESOLVE_CONFLICT)
        if not reason or not reason.strip():
            raise ValidationError("Motivo explícito obrigatório para descartar as pendências.")

        def waiting() -> list[SyncPendingEventDTO]:
            # Inc 214: a que espera a atualização desta estação fica de fora; o descarte dela é
            # recusado e interromperia o lote no meio, com parte já descartada.
            return [
                pend for pend in self.list_pending_dependency_events()
                if pend.waiting_on_entity_id == refused_entity_id and pend.waiting_on_rejection_code
                and not pend.needs_update
            ]

        current = waiting()
        if not current:
            raise ValidationError(
                "Nenhuma pendência espera um registro recusado com esse identificador. Nada foi descartado."
            )
        discarded: list[PendingDiscardDTO] = []
        seen: set[str] = set()
        while current:
            pend = current[0]
            if pend.event_id in seen:  # proteção: o descarte não mudou o estado
                raise SyncCausalError(f"A pendência {pend.event_id} continuou pendente depois do descarte.")
            seen.add(pend.event_id)
            summary = self.reject_pending_dependency_event(pend.event_id, reason=reason)
            discarded.append(PendingDiscardDTO(
                event_id=pend.event_id,
                origin_device_id=pend.origin_device_id,
                sequence=pend.sequence,
                entity_type=pend.entity_type,
                entity_id=pend.entity_id,
                operation=pend.operation,
                resumed=summary.resumed,
            ))
            current = waiting()
        return discarded
