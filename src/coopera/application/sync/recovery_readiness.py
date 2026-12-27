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
NEW_COMPUTER = "COMPUTADOR_NOVO"
_DIVERGENCES = frozenset({OWN_DIVERGENCES, OTHER_DIVERGENCES, PEER_DIVERGENCE})


@dataclass(frozen=True)
class PeerConfirmationFacts:
    """Última comparação comprovada cujo pedido foi emitido depois da restauração."""

    recorded_at_utc: datetime
    challenge_issued_at_utc: datetime
    divergent_count: int
    # Posições (origem, sequência) de outros dispositivos que o par tinha e esta estação não.
    # None: registro anterior a este campo; exige nova confirmação.
    only_remote_other_slots: frozenset[tuple[str, int]] | None
    # Lançamentos desta estação que o par tinha e ela não.
    only_remote_own_count: int = 0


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
    # Todas as estações exigidas já confirmaram, e nenhuma tem os lançamentos próprios que faltam.
    gaps_without_source: bool = False
    # A Sede desta estação, quando ela é um posto; ``None`` na própria Sede.
    main_station_id: str | None = None
    # Recebidos que ainda esperavam uma decisão: não estão nos dados e saem na planilha do recomeço.
    undecided_received: int = 0
    # Registros que ficam só nesta estação (títulos, custódia…): com eles, a readesão é recusada (A02).
    station_only_records: int = 0


def restart_overrides(readiness: RecoveryReadinessDTO) -> frozenset[str]:
    """Impedimentos que recomeçar em nova geração resolve; vazio quando recomeçar não é a saída.

    * divergência (decisão de 4/12/2026, "Nova geração");
    * lançamentos próprios que nenhuma estação tem mais para devolver (X-03, 27/12/2026): os números deles podem
      estar em uso em algum lugar, e só uma numeração nova garante que não se repitam;
    * computador novo (X-01, 27/12/2026): a numeração e as chaves eram do outro, então nada do que a liberação
      pede pode ser feito aqui. No posto a saída é aderir à Sede, que continua com os dados.
    """
    codes = {blocker.code for blocker in readiness.blockers}
    if NEW_COMPUTER in codes:
        return frozenset() if readiness.main_station_id else frozenset(codes)
    solved = codes & _DIVERGENCES
    if readiness.gaps_without_source:
        solved |= {MISSING_SEQUENCES}
    return frozenset(solved | (codes & {NO_REQUIRED_PEERS}) if solved else ())


def restart_leaves_something_out(readiness: RecoveryReadinessDTO) -> bool:
    """Se o recomeço tem o que listar na planilha: versões divergentes ou recebidos sem decisão."""
    return bool(readiness.undecided_received) or any(b.code in _DIVERGENCES for b in readiness.blockers)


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
    main_station_id: str | None = None,
    undecided_received: int = 0,
    station_only_records: int = 0,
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

    No computador que não tem numeração própria nesta sincronização (``coverage.numbering_here``), o único
    impedimento é esse: as chaves do canal também ficaram no outro, e nenhum par consegue confirmar aqui.
    """
    pending = generation_status == "RECOVERY_INCOMPLETE"
    required: list[str] = []
    dispensed: list[str] = []
    uninvolved: list[str] = []
    blockers: list[ReadinessBlockerDTO] = []
    answered = own_elsewhere = 0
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
        answered += 1
        own_elsewhere += confirmation.only_remote_own_count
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
    if not coverage.numbering_here:
        blockers = [ReadinessBlockerDTO(NEW_COMPUTER)]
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
        gaps_without_source=bool(coverage.missing_sequences) and answered == len(required) and not own_elsewhere,
        main_station_id=main_station_id,
        undecided_received=undecided_received,
        station_only_records=station_only_records,
    )
