# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Evidências de recuperação coordenada (formato V2): DTOs, validação estrita e comparação.

Uma evidência descreve *referências* de eventos (origem, sequência, identificador, impressão
digital e estado local), mais as fronteiras de contador e de marcas d'água por origem. Ela
nunca contém o conteúdo de negócio dos eventos.

Limites semânticos que esta camada **não** supera:

- Referência conhecida não é evento disponível: a evidência não transporta o evento.
- ``state == "RECEIVED"`` não é ``"APPLIED"``; apenas ``APPLIED`` indica aplicação local.
- Autenticidade do arquivo (HMAC do pareamento) não prova completude dos dados.
- Comparação sem divergência observada não autoriza retomar a sincronização.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from coopera.domain.exceptions import SyncCausalError, ValidationError
from coopera.domain.value_objects import SyncInboxStatus

RECOVERY_EVIDENCE_KIND = "RECOVERY_EVIDENCE_V2"
RECOVERY_EVIDENCE_FILENAME = "evidence.json"
RECOVERY_CHALLENGE_KIND = "RECOVERY_CHALLENGE_V1"
RECOVERY_CHALLENGE_FILENAME = "challenge.json"
# Situação de atualidade de uma evidência comparada.
FRESHNESS_PROVEN = "COMPROVADA"
FRESHNESS_UNSOLICITED = "NAO_SOLICITADA"
FRESHNESS_UNKNOWN_CHALLENGE = "PEDIDO_DESCONHECIDO"
# Validade de um pedido, decisão do responsável pelo produto em 7/12/2026:
# B8, "Vale até a geração mudar". O pedido não expira por data (relógios offline não são
# confiáveis), vale enquanto a geração for a mesma e aceita uma única resposta comprovada.
FRESHNESS_CHALLENGE_REUSED = "PEDIDO_JA_UTILIZADO"
JOURNAL_STATE = "JOURNAL"
EVIDENCE_STATES = frozenset({JOURNAL_STATE, *(status.value for status in SyncInboxStatus)})
CAPTURED_AT_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
# Idade de uma evidência, decisão do responsável pelo produto em 7/12/2026:
# B9, "Mostrar, sem recusar". A data de captura é declarada pelo par, autenticada e exibida,
# mas nunca recusada por antiguidade nem por estar no futuro: relógios offline não são
# confiáveis, um limite arbitrário poderia descartar a única cópia útil, e quem comprova
# atualidade é o pedido respondido (B8).
# Limites técnicos reversíveis: ~200 bytes por referência mantêm o arquivo abaixo do
# limite de 50 MiB do transporte e a memória proporcional ao tamanho declarado.
MAX_RECOVERY_EVIDENCE_EVENTS = 200_000
MAX_RECOVERY_EVIDENCE_ORIGINS = 1_000
MAX_DEVICE_ID_LENGTH = 64

_HEX64 = re.compile(r"[0-9a-f]{64}")
_EVENT_KEYS = frozenset({"origin_device_id", "sequence", "event_id", "fingerprint", "state"})
_FRONTIER_KEYS = frozenset({
    "origin_device_id", "counter_last_sequence", "highest_seen_sequence",
    "custody_contiguous_sequence", "last_applied_contiguous_sequence",
})
_ROOT_KEYS = frozenset({
    "dataset_id", "generation_id", "producer_device_id", "generation_status",
    "captured_at_utc", "challenge_nonce", "frontiers", "events",
})
_CHALLENGE_KEYS = frozenset({
    "challenge_id", "dataset_id", "generation_id", "requester_device_id",
    "responder_device_id", "nonce", "issued_at_utc",
})
_GENERATION_STATES = frozenset({"ACTIVE", "RECOVERY_INCOMPLETE"})


@dataclass(frozen=True)
class RecoveryEventEvidenceDTO:
    """Referência a um evento. ``state`` é ``JOURNAL`` (produzido aqui) ou o status da inbox."""

    origin_device_id: str
    sequence: int
    event_id: str
    fingerprint: str | None
    state: str


@dataclass(frozen=True)
class RecoveryOriginFrontierDTO:
    """Fronteiras locais de uma origem; ``None`` quando a estação não tem o registro."""

    origin_device_id: str
    counter_last_sequence: int | None
    highest_seen_sequence: int | None
    custody_contiguous_sequence: int | None
    last_applied_contiguous_sequence: int | None


@dataclass(frozen=True)
class RecoveryEvidenceDTO:
    dataset_id: str
    generation_id: str
    producer_device_id: str
    generation_status: str
    captured_at_utc: str
    frontiers: tuple[RecoveryOriginFrontierDTO, ...]
    events: tuple[RecoveryEventEvidenceDTO, ...]
    challenge_nonce: str | None = None


@dataclass(frozen=True)
class RecoveryChallengeDTO:
    """Pedido de evidência. ``nonce`` é aleatório e só existe depois de emitido.

    Uma evidência autenticada que contém o ``nonce`` foi necessariamente produzida depois do
    pedido. Isso prova atualidade relativa ao pedido, não completude nem ausência de outros pares.
    """

    challenge_id: str
    dataset_id: str
    generation_id: str
    requester_device_id: str
    responder_device_id: str
    nonce: str
    issued_at_utc: str


@dataclass(frozen=True)
class RecoveryObservationDTO:
    """Comparação registrada em ``audit_logs`` (somente inclusão)."""

    peer_device_id: str
    recorded_at_utc: str
    operator: str
    package_sha256: str
    freshness: str
    challenge_id: str | None
    remote_captured_at_utc: str
    sequence_reuse_risk: bool
    matching_count: int
    only_local_count: int
    only_remote_count: int
    divergent_count: int
    state_difference_count: int


@dataclass(frozen=True)
class RecoveryPeerStatusDTO:
    """Situação de um par na geração atual; ``last_fresh_comparison`` None = sem confirmação."""

    peer_device_id: str
    device_name: str
    peer_status: str
    has_active_pairing: bool
    last_fresh_comparison: RecoveryObservationDTO | None
    comparisons_count: int


@dataclass(frozen=True)
class RecoveryInventoryDTO:
    """Pares da geração atual. Registros de comparação ilegíveis não são atribuídos a nenhum par."""

    generation_id: str
    peers: tuple[RecoveryPeerStatusDTO, ...]
    unreadable_records: int


@dataclass(frozen=True)
class RecoveryComparisonDTO:
    """Resultado diagnóstico. Nunca é autorização de retomada.

    ``local_origin_unknown_locally`` lista sequências da origem *deste* dispositivo que o
    outro lado conhece e esta base não. Reutilizá-las produziria eventos diferentes com a
    mesma combinação geração/origem/sequência.
    """

    matching_count: int
    only_local: tuple[tuple[str, int], ...]
    only_remote: tuple[tuple[str, int], ...]
    divergent: tuple[tuple[str, int], ...]
    state_differences: tuple[tuple[str, int, str, str], ...] = ()
    local_origin_unknown_locally: tuple[tuple[str, int], ...] = ()
    local_origin_counter: int = 0
    remote_highest_local_origin_sequence: int = 0
    local_device_id: str = ""
    remote_producer_device_id: str = ""
    remote_generation_status: str = ""
    remote_captured_at_utc: str = ""
    peer_device_id: str | None = None
    freshness: str = FRESHNESS_UNSOLICITED
    challenge_id: str | None = None
    package_sha256: str | None = None

    @property
    def sequence_reuse_risk(self) -> bool:
        local_divergent = any(origin == self.local_device_id for origin, _ in self.divergent)
        return bool(
            self.local_origin_unknown_locally
            or local_divergent
            or self.remote_highest_local_origin_sequence > self.local_origin_counter
        )


def _invalid(reason: str) -> ValidationError:
    return ValidationError(f"Evidência de recuperação inválida: {reason}.")


def _is_int(value: Any, *, minimum: int) -> bool:
    return type(value) is int and value >= minimum


def _device_id(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_DEVICE_ID_LENGTH and value.strip() == value


def _canonical_uuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def parse_recovery_evidence(
    raw: Any,
    *,
    expected_dataset_id: str,
    expected_generation_id: str,
    expected_producer_device_id: str,
    local_device_id: str,
    max_events: int = MAX_RECOVERY_EVIDENCE_EVENTS,
) -> RecoveryEvidenceDTO:
    """Valida estritamente o JSON autenticado antes de construir DTOs.

    O emissor declarado precisa ser exatamente o par autenticado pela chave do pareamento;
    contagens são verificadas antes de qualquer alocação proporcional ao conteúdo.
    """
    if not isinstance(raw, dict) or set(raw) != _ROOT_KEYS:
        raise _invalid("estrutura")
    if not isinstance(raw["events"], list) or not isinstance(raw["frontiers"], list):
        raise _invalid("estrutura")
    if len(raw["events"]) > max_events:
        raise _invalid(f"excede o limite de {max_events} referências")
    if len(raw["frontiers"]) > MAX_RECOVERY_EVIDENCE_ORIGINS:
        raise _invalid(f"excede o limite de {MAX_RECOVERY_EVIDENCE_ORIGINS} origens")
    if (raw["dataset_id"], raw["generation_id"]) != (expected_dataset_id, expected_generation_id):
        raise _invalid("dataset ou geração diferente desta base")
    if raw["producer_device_id"] != expected_producer_device_id or raw["producer_device_id"] == local_device_id:
        raise _invalid("emissor declarado não é o dispositivo pareado selecionado")
    if raw["generation_status"] not in _GENERATION_STATES:
        raise _invalid("estado de geração")
    captured = raw["captured_at_utc"]
    try:
        if not isinstance(captured, str) or datetime.strptime(captured, CAPTURED_AT_FORMAT).strftime(  # noqa: DTZ007 - só confere o formato
            CAPTURED_AT_FORMAT
        ) != captured:
            raise ValueError
    except ValueError as exc:
        raise _invalid("data de captura") from exc
    nonce = raw["challenge_nonce"]
    if nonce is not None and (not isinstance(nonce, str) or not _HEX64.fullmatch(nonce)):
        raise _invalid("pedido de evidência")

    frontiers: list[RecoveryOriginFrontierDTO] = []
    seen_origins: set[str] = set()
    for item in raw["frontiers"]:
        if not isinstance(item, dict) or set(item) != _FRONTIER_KEYS or not _device_id(item["origin_device_id"]):
            raise _invalid("fronteira")
        if item["origin_device_id"] in seen_origins:
            raise _invalid("fronteira duplicada")
        seen_origins.add(item["origin_device_id"])
        for key in _FRONTIER_KEYS - {"origin_device_id"}:
            if item[key] is not None and not _is_int(item[key], minimum=0):
                raise _invalid("fronteira")
        frontiers.append(RecoveryOriginFrontierDTO(**item))

    events: list[RecoveryEventEvidenceDTO] = []
    slots: set[tuple[str, int]] = set()
    event_ids: set[str] = set()
    for item in raw["events"]:
        if (
            not isinstance(item, dict) or set(item) != _EVENT_KEYS
            or not _device_id(item["origin_device_id"])
            or not _is_int(item["sequence"], minimum=1)
            or not _canonical_uuid(item["event_id"])
            or not isinstance(item["fingerprint"], str) or not _HEX64.fullmatch(item["fingerprint"])
            or item["state"] not in EVIDENCE_STATES
        ):
            raise _invalid("referência de evento")
        slot = (item["origin_device_id"], item["sequence"])
        if slot in slots or item["event_id"] in event_ids:
            raise _invalid("referência duplicada")
        slots.add(slot)
        event_ids.add(item["event_id"])
        events.append(RecoveryEventEvidenceDTO(**item))

    return RecoveryEvidenceDTO(
        dataset_id=raw["dataset_id"],
        generation_id=raw["generation_id"],
        producer_device_id=raw["producer_device_id"],
        generation_status=raw["generation_status"],
        captured_at_utc=captured,
        frontiers=tuple(frontiers),
        events=tuple(events),
        challenge_nonce=nonce,
    )


def _valid_timestamp(value: Any) -> bool:
    try:
        return isinstance(value, str) and datetime.strptime(value, CAPTURED_AT_FORMAT).strftime(  # noqa: DTZ007 - só confere o formato
            CAPTURED_AT_FORMAT
        ) == value
    except ValueError:
        return False


def parse_recovery_challenge(
    raw: Any,
    *,
    expected_dataset_id: str,
    expected_generation_id: str,
    expected_requester_device_id: str,
    local_device_id: str,
) -> RecoveryChallengeDTO:
    """Valida um pedido autenticado: precisa vir do par selecionado e ser dirigido a esta estação."""
    def invalid(reason: str) -> ValidationError:
        return ValidationError(f"Pedido de evidência inválido: {reason}.")

    if not isinstance(raw, dict) or set(raw) != _CHALLENGE_KEYS:
        raise invalid("estrutura")
    if (raw["dataset_id"], raw["generation_id"]) != (expected_dataset_id, expected_generation_id):
        raise invalid("dataset ou geração diferente desta base")
    if raw["requester_device_id"] != expected_requester_device_id or raw["requester_device_id"] == local_device_id:
        raise invalid("solicitante não é o dispositivo pareado selecionado")
    if raw["responder_device_id"] != local_device_id:
        raise invalid("o pedido foi dirigido a outro dispositivo")
    if not _canonical_uuid(raw["challenge_id"]) or not isinstance(raw["nonce"], str) or not _HEX64.fullmatch(raw["nonce"]):
        raise invalid("identificação do pedido")
    if not _valid_timestamp(raw["issued_at_utc"]):
        raise invalid("data do pedido")
    return RecoveryChallengeDTO(**raw)


def _index_events(events: tuple[RecoveryEventEvidenceDTO, ...]) -> dict[tuple[str, int], tuple[str, str, str]]:
    result: dict[tuple[str, int], tuple[str, str, str]] = {}
    for item in events:
        if (
            not isinstance(item, RecoveryEventEvidenceDTO)
            or not isinstance(item.origin_device_id, str) or not item.origin_device_id
            or type(item.sequence) is not int or item.sequence < 1
            or not isinstance(item.event_id, str) or not item.event_id
            or not isinstance(item.fingerprint, str) or not _HEX64.fullmatch(item.fingerprint)
            or item.state not in EVIDENCE_STATES
        ):
            raise SyncCausalError("Referência de evento inválida ou sem impressão verificável.")
        key = (item.origin_device_id, item.sequence)
        if key in result:
            raise SyncCausalError("Slot de evento duplicado na evidência.")
        result[key] = (item.event_id, item.fingerprint, item.state)
    return result


def _highest_known(evidence: RecoveryEvidenceDTO, origin: str, keys) -> int:
    values = [sequence for item_origin, sequence in keys if item_origin == origin]
    for frontier in evidence.frontiers:
        if not isinstance(frontier, RecoveryOriginFrontierDTO):
            raise SyncCausalError("Fronteira de evidência inválida.")
        if frontier.origin_device_id == origin:
            values.extend(
                value for value in (
                    frontier.counter_last_sequence, frontier.highest_seen_sequence,
                    frontier.custody_contiguous_sequence, frontier.last_applied_contiguous_sequence,
                )
                if type(value) is int
            )
    return max(values, default=0)


def compare_recovery_evidence(
    local: RecoveryEvidenceDTO, remote: RecoveryEvidenceDTO, *, local_device_id: str
) -> RecoveryComparisonDTO:
    """Compara identidades (event_id + impressão) por slot; estado é informado à parte."""
    if not isinstance(remote, RecoveryEvidenceDTO):
        raise SyncCausalError("Evidência de recuperação inválida.")
    if (remote.dataset_id, remote.generation_id) != (local.dataset_id, local.generation_id):
        raise SyncCausalError("Evidências de dataset ou geração diferentes não podem ser comparadas.")
    left, right = _index_events(local.events), _index_events(remote.events)
    common = left.keys() & right.keys()
    same_identity = {key for key in common if left[key][:2] == right[key][:2]}
    only_remote = tuple(sorted(right.keys() - left.keys()))
    return RecoveryComparisonDTO(
        matching_count=len(same_identity),
        only_local=tuple(sorted(left.keys() - right.keys())),
        only_remote=only_remote,
        divergent=tuple(sorted(common - same_identity)),
        state_differences=tuple(sorted(
            (key[0], key[1], left[key][2], right[key][2])
            for key in same_identity
            if JOURNAL_STATE not in (left[key][2], right[key][2]) and left[key][2] != right[key][2]
        )),
        local_origin_unknown_locally=tuple(key for key in only_remote if key[0] == local_device_id),
        local_origin_counter=_highest_known(local, local_device_id, left.keys()),
        remote_highest_local_origin_sequence=_highest_known(remote, local_device_id, right.keys()),
        local_device_id=local_device_id,
        remote_producer_device_id=str(remote.producer_device_id),
        remote_generation_status=str(remote.generation_status),
        remote_captured_at_utc=str(remote.captured_at_utc),
    )
