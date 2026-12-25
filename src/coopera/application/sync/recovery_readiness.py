# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Avaliação somente leitura: a recuperação coordenada já reúne as condições para liberar?

Política de participantes (decidida pelo responsável do produto em 3/12/2026): todo par que
já teve pareamento estabelecido nesta geração é exigido. Um par só deixa de ser exigido por
revogação explícita registrada em ``audit_logs``. Pares que nunca estabeleceram pareamento
nesta geração não trocaram pacotes e não participam.

Esta camada **não** libera a geração, não ajusta contadores e não aplica a quarentena.
``ready`` verdadeiro significa apenas que nenhuma das condições verificáveis abaixo falhou;
não prova que nenhum dispositivo desconhecido tenha dados desta estação.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from coopera.application.sync.recovery_quarantine import RecoveryCoverageDTO

# Códigos estáveis dos impedimentos (a interface traduz em texto pt-BR).
NOT_IN_RECOVERY = "SEM_RECUPERACAO_PENDENTE"
RESTORE_TIME_UNKNOWN = "MOMENTO_DA_RESTAURACAO_DESCONHECIDO"
NO_REQUIRED_PEERS = "NENHUM_PAR_EXIGIDO"
PEER_REVOCATION_NOT_AUDITED = "REVOGACAO_SEM_REGISTRO"
PEER_WITHOUT_ACTIVE_PAIRING = "PAR_SEM_PAREAMENTO_ATIVO"
PEER_NOT_CONFIRMED = "PAR_SEM_CONFIRMACAO_POSTERIOR"
PEER_NOT_CONFIRMED_AFTER_APPLY = "PAR_SEM_CONFIRMACAO_APOS_APLICACAO"
PEER_DIVERGENCE = "PAR_COM_DIVERGENCIA"
PEER_CONFIRMATION_INCOMPLETE = "CONFIRMACAO_SEM_DADOS_SUFICIENTES"
PEER_HAS_OTHER_ORIGIN_EVENTS = "PAR_TEM_EVENTOS_DE_OUTROS_QUE_FALTAM"
MISSING_SEQUENCES = "LACUNAS_SEM_COPIA"
OWN_DIVERGENCES = "DIVERGENCIAS_NA_DEVOLUCAO"
OTHER_DIVERGENCES = "DIVERGENCIAS_EM_EVENTOS_DE_OUTROS"
DAMAGED_QUARANTINE = "QUARENTENA_DANIFICADA"
UNREADABLE_RECORDS = "REGISTROS_ILEGIVEIS"
QUARANTINE_NOT_APPLIED = "QUARENTENA_AINDA_NAO_APLICADA"


@dataclass(frozen=True)
class PeerConfirmationFacts:
    """Última comparação comprovada cujo pedido foi emitido depois da restauração."""

    recorded_at_utc: datetime
    challenge_issued_at_utc: datetime
    divergent_count: int
    # Posições (origem, sequência) de outros dispositivos que o par tinha e esta estação não.
    # None: registro anterior a este campo; exige nova confirmação.
    only_remote_other_slots: frozenset[tuple[str, int]] | None


@dataclass(frozen=True)
class PeerFacts:
    peer_device_id: str
    device_name: str
    peer_status: str
    has_active_pairing: bool
    ever_established: bool
    revoked: bool
    revocation_audited: bool
    confirmation: PeerConfirmationFacts | None


@dataclass(frozen=True)
class ReadinessBlockerDTO:
    code: str
    peer_device_id: str | None = None
    count: int = 0


@dataclass(frozen=True)
class RecoveryReadinessDTO:
    generation_id: str
    generation_status: str
    recovery_pending: bool
    ready: bool
    restored_at_utc: str | None
    required_peers: tuple[str, ...]
    dispensed_peers: tuple[str, ...]
    uninvolved_peers: tuple[str, ...]
    blockers: tuple[ReadinessBlockerDTO, ...]
    coverage: RecoveryCoverageDTO | None
    applied_at_utc: str | None = None
    # Estações com pedido emitido (depois da restauração e da última aplicação) ainda sem resposta comparada.
    waiting_peers: tuple[str, ...] = ()


@dataclass(frozen=True)
class RecoveryReleaseResultDTO:
    generation_id: str
    release_id: str
    released_at_utc: str
    generation_status: str
    confirmed_peers: tuple[str, ...]
    dispensed_peers: tuple[str, ...]
    local_counter: int
    released_by_declaration: bool = False


def evaluate_recovery_readiness(
    *,
    generation_id: str,
    generation_status: str,
    restored_at_utc: datetime | None,
    peers: tuple[PeerFacts, ...],
    coverage: RecoveryCoverageDTO,
    unreadable_records: int,
    local_other_slots: frozenset[tuple[str, int]] = frozenset(),
    applied_at_utc: datetime | None = None,
) -> RecoveryReadinessDTO:
    """Aplica a política de participantes e as condições de cobertura.

    Impedimentos por par exigido: sem pareamento ativo; sem comparação comprovada cujo pedido
    foi emitido depois da restauração; divergência; registro sem as posições de outras origens;
    posições de outras origens que o par tinha e que não estão aqui nem numa quarentena íntegra
    (``faltando = posições_do_par - local_other_slots - quarentena``, contando as divergentes guardadas,
    que têm impedimento próprio), porque a retomada não garante reenvio.
    Impedimentos gerais: momento da restauração desconhecido; nenhum par exigido (só pode ser
    superado na liberação por declaração escrita do administrador, regra decidida em 4/12/2026;
    ver ``release_recovered_generation``); lacunas sem
    cópia; divergências na devolução (próprias ou de outros); quarentena danificada; registros
    ilegíveis; quarentena ainda não aplicada (própria ou de outros).

    Depois de uma aplicação da quarentena (``applied_at_utc``), a confirmação de cada par exigido
    precisa responder a um pedido emitido depois dela (decisão do responsável pelo produto em
    4/12/2026): prova que, com a base já recomposta, o par não tem nada que falte aqui.
    """
    pending = generation_status == "RECOVERY_INCOMPLETE"
    required: list[str] = []
    dispensed: list[str] = []
    uninvolved: list[str] = []
    blockers: list[ReadinessBlockerDTO] = []
    if not pending:
        return RecoveryReadinessDTO(
            generation_id=generation_id, generation_status=generation_status, recovery_pending=False,
            ready=False, restored_at_utc=None, required_peers=(), dispensed_peers=(), uninvolved_peers=(),
            blockers=(ReadinessBlockerDTO(NOT_IN_RECOVERY),), coverage=coverage,
        )
    if restored_at_utc is None:
        blockers.append(ReadinessBlockerDTO(RESTORE_TIME_UNKNOWN))
    for peer in sorted(peers, key=lambda item: item.peer_device_id):
        if peer.revoked:
            if peer.revocation_audited:
                dispensed.append(peer.peer_device_id)
            else:
                blockers.append(ReadinessBlockerDTO(PEER_REVOCATION_NOT_AUDITED, peer.peer_device_id))
            continue
        if not peer.ever_established:
            uninvolved.append(peer.peer_device_id)
            continue
        required.append(peer.peer_device_id)
        if not peer.has_active_pairing:
            blockers.append(ReadinessBlockerDTO(PEER_WITHOUT_ACTIVE_PAIRING, peer.peer_device_id))
        confirmation = peer.confirmation
        if (confirmation is None or restored_at_utc is None
                or confirmation.challenge_issued_at_utc < restored_at_utc):
            blockers.append(ReadinessBlockerDTO(PEER_NOT_CONFIRMED, peer.peer_device_id))
            continue
        if applied_at_utc is not None and confirmation.challenge_issued_at_utc < applied_at_utc:
            blockers.append(ReadinessBlockerDTO(PEER_NOT_CONFIRMED_AFTER_APPLY, peer.peer_device_id))
            continue
        if confirmation.divergent_count:
            blockers.append(ReadinessBlockerDTO(PEER_DIVERGENCE, peer.peer_device_id, confirmation.divergent_count))
        if confirmation.only_remote_other_slots is None:
            blockers.append(ReadinessBlockerDTO(PEER_CONFIRMATION_INCOMPLETE, peer.peer_device_id))
        else:
            guarded = set(coverage.other_quarantined) | set(coverage.other_divergent)
            missing = confirmation.only_remote_other_slots - local_other_slots - guarded
            if missing:
                blockers.append(ReadinessBlockerDTO(PEER_HAS_OTHER_ORIGIN_EVENTS, peer.peer_device_id, len(missing)))
    if not required:
        blockers.append(ReadinessBlockerDTO(NO_REQUIRED_PEERS))
    for code, values in (
        (MISSING_SEQUENCES, coverage.missing_sequences),
        (OWN_DIVERGENCES, coverage.divergent_sequences),
        (OTHER_DIVERGENCES, coverage.other_divergent),
    ):
        if values:
            blockers.append(ReadinessBlockerDTO(code, count=len(values)))
    if coverage.damaged_quarantine_packages:
        blockers.append(ReadinessBlockerDTO(DAMAGED_QUARANTINE, count=coverage.damaged_quarantine_packages))
    total_unreadable = unreadable_records + coverage.unreadable_records
    if total_unreadable:
        blockers.append(ReadinessBlockerDTO(UNREADABLE_RECORDS, count=total_unreadable))
    pending_quarantine = len(coverage.quarantined_sequences) + len(coverage.other_quarantined)
    if pending_quarantine:
        blockers.append(ReadinessBlockerDTO(QUARANTINE_NOT_APPLIED, count=pending_quarantine))
    return RecoveryReadinessDTO(
        generation_id=generation_id,
        generation_status=generation_status,
        recovery_pending=True,
        ready=not blockers,
        restored_at_utc=restored_at_utc.isoformat() if restored_at_utc else None,
        required_peers=tuple(required),
        dispensed_peers=tuple(dispensed),
        uninvolved_peers=tuple(uninvolved),
        blockers=tuple(blockers),
        coverage=coverage,
        applied_at_utc=applied_at_utc.isoformat() if applied_at_utc else None,
    )
