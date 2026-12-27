# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Devolução de eventos perdidos na restauração, guardados em quarentena (formato V2).

Depois de restaurar um backup antigo, a estação pode ter perdido eventos que só os pares ainda
guardam: os que ela mesma produziu e os de outros dispositivos que ela já tinha recebido. O par
devolve as cópias completas (``SyncEventV1``) de todas as origens que conhece — o próprio
journal e a própria inbox — num pacote autenticado. A estação valida cada evento, classifica
contra o que tem localmente (journal e inbox) e guarda o pacote **sem aplicar**.

O V1 (somente a origem do solicitante) nunca foi distribuído e foi substituído pelo V2.

Limites semânticos que esta camada **não** supera:

- Evento em quarentena não é evento aplicado: journal, contadores, inbox e dados de negócio
  permanecem como estão, e a geração continua bloqueada.
- Integridade (HMAC do pareamento e impressão digital de cada evento) não prova completude:
  um evento que nenhum par consultado guardou continua ausente.
- "Nenhuma lacuna observada" se refere apenas aos pares consultados.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from coopera.application.sync.contracts import SyncEventV1
from coopera.application.sync.recovery_evidence import (
    _HEX64,
    _canonical_uuid,
    _device_id,
    _valid_timestamp,
)
from coopera.domain.exceptions import ValidationError

RECOVERY_EVENTS_KIND = "RECOVERY_EVENTS_V2"
RECOVERY_EVENTS_FILENAME = "events.json"
# Limite técnico reversível: um evento completo ocupa ~1 KiB; 20 mil eventos ficam abaixo do
# limite de 50 MiB do transporte. Decisão do responsável pelo produto em 7/12/2026 (B10,
# "Devolver tudo"): o par devolve todo o histórico da geração e a base restaurada separa o que
# falta. Filtrar pelo que o solicitante declarou ter reduziria o volume, mas exigiria confiar
# na declaração de uma base que pode estar danificada.
MAX_RECOVERY_EVENTS = 20_000

EVENT_RECOVERED = "RECUPERADO"
EVENT_ALREADY_PRESENT = "JA_PRESENTE"
EVENT_DIVERGENT = "DIVERGENTE"

_ROOT_KEYS = frozenset({
    "dataset_id", "generation_id", "producer_device_id", "requester_device_id",
    "challenge_nonce", "captured_at_utc", "events",
})
_INT_FIELDS = ("protocol_version", "sequence", "base_version", "new_version")


@dataclass(frozen=True)
class RecoveryEventsPackageDTO:
    """Conteúdo de um pacote de devolução: eventos completos de qualquer origem da geração."""

    dataset_id: str
    generation_id: str
    producer_device_id: str
    requester_device_id: str
    captured_at_utc: str
    events: tuple[SyncEventV1, ...]
    challenge_nonce: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset_id": self.dataset_id,
            "generation_id": self.generation_id,
            "producer_device_id": self.producer_device_id,
            "requester_device_id": self.requester_device_id,
            "challenge_nonce": self.challenge_nonce,
            "captured_at_utc": self.captured_at_utc,
            "events": [event.to_dict() for event in self.events],
        }


@dataclass(frozen=True)
class QuarantineClassificationDTO:
    """Classificação contra o que a estação tem (sem conteúdo de negócio).

    Os campos ``*_sequences`` tratam da origem desta estação; ``other_*`` tratam das demais
    origens, como pares ``(origem, sequência)``.
    """

    recovered_sequences: tuple[int, ...]
    already_present_sequences: tuple[int, ...]
    divergent_sequences: tuple[int, ...]
    other_recovered: tuple[tuple[str, int], ...] = ()
    other_already_present_count: int = 0
    other_divergent: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class RecoveryQuarantineResultDTO:
    """Resultado da guarda em quarentena. Nada foi aplicado."""

    peer_device_id: str
    generation_id: str
    package_sha256: str
    quarantine_file: str
    freshness: str
    challenge_id: str | None
    remote_captured_at_utc: str
    classification: QuarantineClassificationDTO
    already_quarantined: bool = False


@dataclass(frozen=True)
class RecoveryCoverageDTO:
    """Cobertura das próprias sequências desta estação na geração atual.

    ``missing_sequences`` são sequências posteriores às do início da sincronização e até
    ``highest_known_sequence`` que não estão no journal nem numa quarentena íntegra. Lista vazia significa apenas que nenhuma lacuna foi observada
    a partir do que os pares consultados declararam ou devolveram; não prova completude.
    """

    generation_id: str
    local_device_id: str
    local_counter: int
    journal_sequences_count: int
    highest_known_sequence: int
    quarantined_sequences: tuple[int, ...]
    missing_sequences: tuple[int, ...]
    divergent_sequences: tuple[int, ...]
    quarantine_packages: int
    damaged_quarantine_packages: int
    unreadable_records: int
    other_quarantined: tuple[tuple[str, int], ...] = ()
    other_divergent: tuple[tuple[str, int], ...] = ()
    # N02 (Inc 170): cópias íntegras no formato antigo, sem criptografia; ficam fora da cobertura.
    legacy_quarantine_packages: int = 0
    # X-03 (27/12/2026): cópias devolvidas por um dispositivo depois revogado; sem a chave, não se abrem mais.
    revoked_quarantine_packages: int = 0
    # X-01 (27/12/2026): falso no computador que recebeu a cópia de outro e nunca numerou nada nesta sincronização.
    numbering_here: bool = True


def _invalid(reason: str) -> ValidationError:
    return ValidationError(f"Devolução de eventos inválida: {reason}.")


def parse_recovery_events(
    raw: Any,
    *,
    expected_dataset_id: str,
    expected_generation_id: str,
    expected_producer_device_id: str,
    local_device_id: str,
    max_events: int = MAX_RECOVERY_EVENTS,
) -> RecoveryEventsPackageDTO:
    """Valida estritamente o pacote antes de construir qualquer evento.

    Cada evento precisa reproduzir exatamente o próprio dicionário canônico (sem coerção de
    tipos), passar ``verify_integrity`` (hash de estado e impressão digital) e pertencer à
    geração atual. Origens podem ser quaisquer dispositivos; não pode haver duas cópias da
    mesma origem e sequência nem do mesmo identificador.
    """
    if not isinstance(raw, dict) or set(raw) != _ROOT_KEYS:
        raise _invalid("campos inesperados ou ausentes")
    if raw["dataset_id"] != expected_dataset_id or raw["generation_id"] != expected_generation_id:
        raise _invalid("conjunto de dados ou geração diferente")
    producer = raw["producer_device_id"]
    if not _device_id(producer) or producer != expected_producer_device_id or producer == local_device_id:
        raise _invalid("produtor diferente do dispositivo pareado")
    if raw["requester_device_id"] != local_device_id:
        raise _invalid("a devolução foi pedida por outra estação")
    nonce = raw["challenge_nonce"]
    if nonce is not None and (not isinstance(nonce, str) or not _HEX64.fullmatch(nonce)):
        raise _invalid("valor de pedido malformado")
    if not _valid_timestamp(raw["captured_at_utc"]):
        raise _invalid("data de captura malformada")
    items = raw["events"]
    if not isinstance(items, list):
        raise _invalid("lista de eventos ausente")
    if len(items) > max_events:
        raise _invalid(f"excede o limite de {max_events} eventos")
    events: list[SyncEventV1] = []
    slots: set[tuple[str, int]] = set()
    event_ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or any(type(item.get(key)) is not int for key in _INT_FIELDS):
            raise _invalid("evento malformado")
        try:
            event = SyncEventV1.from_dict(item)
            canonical = event.to_dict()
            event.verify_integrity()
        except (KeyError, TypeError, ValueError, ValidationError) as exc:
            raise _invalid("evento malformado ou com integridade violada") from exc
        if canonical != item or not _canonical_uuid(event.event_id) or not _HEX64.fullmatch(event.event_fingerprint):
            raise _invalid("evento fora da forma canônica")
        if event.sync_generation_id != expected_generation_id:
            raise _invalid("evento de outra geração")
        if not _device_id(event.origin_device_id):
            raise _invalid("origem malformada")
        slot = (event.origin_device_id, event.sequence)
        if slot in slots or event.event_id in event_ids:
            raise _invalid("evento repetido")
        slots.add(slot)
        event_ids.add(event.event_id)
        events.append(event)
    return RecoveryEventsPackageDTO(
        dataset_id=raw["dataset_id"],
        generation_id=raw["generation_id"],
        producer_device_id=producer,
        requester_device_id=raw["requester_device_id"],
        captured_at_utc=raw["captured_at_utc"],
        events=tuple(sorted(events, key=lambda e: (e.origin_device_id, e.sequence))),
        challenge_nonce=nonce,
    )


def classify_recovered_events(
    events: tuple[SyncEventV1, ...],
    known: dict[tuple[str, int], tuple[str, str]],
    *,
    local_device_id: str,
) -> QuarantineClassificationDTO:
    """Classifica cada evento devolvido contra o que a estação tem.

    ``known`` mapeia ``(origem, sequência) -> (event_id, impressão)`` a partir do journal e da
    inbox locais (qualquer situação: recebido, aplicado, recusado...).

    - ``RECUPERADO``: a posição e o identificador estão ausentes aqui;
    - ``JA_PRESENTE``: mesma posição com o mesmo identificador e impressão digital;
    - ``DIVERGENTE``: mesma posição com identidade diferente, ou identificador já usado em
      outra posição. Divergência exige decisão humana; nada é aplicado.
    """
    local_ids = {event_id: slot for slot, (event_id, _) in known.items()}
    own = {"recovered": [], "present": [], "divergent": []}
    other = {"recovered": [], "present": [], "divergent": []}
    for event in events:
        slot = (event.origin_device_id, event.sequence)
        local = known.get(slot)
        if local == (event.event_id, event.event_fingerprint):
            kind = "present"
        elif local is None and event.event_id not in local_ids:
            kind = "recovered"
        else:
            kind = "divergent"
        if event.origin_device_id == local_device_id:
            own[kind].append(event.sequence)
        else:
            other[kind].append(slot)
    return QuarantineClassificationDTO(
        recovered_sequences=tuple(sorted(own["recovered"])),
        already_present_sequences=tuple(sorted(own["present"])),
        divergent_sequences=tuple(sorted(own["divergent"])),
        other_recovered=tuple(sorted(other["recovered"])),
        other_already_present_count=len(other["present"]),
        other_divergent=tuple(sorted(other["divergent"])),
    )


def slots_by_origin(slots) -> dict[str, list[list[int]]]:
    """``{origem: intervalos}`` para registrar posições de várias origens na auditoria."""
    grouped: dict[str, list[int]] = {}
    for origin, sequence in slots:
        grouped.setdefault(origin, []).append(sequence)
    return {origin: sequence_ranges(values) for origin, values in sorted(grouped.items())}


def expand_slots(raw: Any) -> tuple[tuple[str, int], ...] | None:
    """Inverso de ``slots_by_origin``; ``None`` quando o registro está malformado."""
    if not isinstance(raw, dict):
        return None
    slots: list[tuple[str, int]] = []
    for origin, ranges in raw.items():
        values = expand_ranges(ranges)
        if not _device_id(origin) or values is None:
            return None
        slots.extend((origin, value) for value in values)
    return tuple(sorted(slots))


def sequence_ranges(sequences: tuple[int, ...] | list[int]) -> list[list[int]]:
    """Comprime sequências em intervalos fechados ``[[início, fim], ...]`` para auditoria."""
    ranges: list[list[int]] = []
    for value in sorted(set(sequences)):
        if ranges and value == ranges[-1][1] + 1:
            ranges[-1][1] = value
        else:
            ranges.append([value, value])
    return ranges


def expand_ranges(raw: Any) -> tuple[int, ...] | None:
    """Inverso de ``sequence_ranges``; ``None`` quando o registro está malformado."""
    if not isinstance(raw, list):
        return None
    values: list[int] = []
    for item in raw:
        if (not isinstance(item, list) or len(item) != 2 or any(type(v) is not int for v in item)
                or item[0] < 1 or item[1] < item[0] or item[1] - item[0] >= MAX_RECOVERY_EVENTS):
            return None
        values.extend(range(item[0], item[1] + 1))
    return tuple(values)
