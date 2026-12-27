# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Aplicação controlada dos eventos guardados em quarentena numa base em recuperação coordenada.

Regras (decididas pelo responsável do produto em 4/12/2026, "Aprovado"):

* tudo ou nada: se algum evento recuperado não puder ser aplicado, nada é aplicado;
* o lançamento de outro dispositivo que repete um cadastro daqui, ou que fere uma regra dos dados, não é falta de
  ordem: nunca vai entrar. É recusado com registro na auditoria, como na troca comum, e o resto segue (X-02,
  27/12/2026: um CPF cadastrado nas duas estações prendia a base em consulta para sempre). O que se apoia nele
  fica à espera da decisão da pessoa. Os lançamentos próprios nunca são recusados: em caso de repetição, valem;
* ordem causal: cada origem segue a própria sequência a partir da fronteira local
  (próprios: ``contador + 1``; outros: ``última aplicada + 1``). Entre origens, aplica primeiro o
  evento cujo predecessor exato (versão e hash de estado da entidade) já está na base;
* nenhuma escolha entre versões: só avança quando o evento já inclui o estado atual. O lado que uma
  decisão recuperada já substituiu volta ao registro sem ser aplicado. Um conflito que ainda estava
  aberto volta como pendência, e a pessoa decide depois da liberação;
* conferência do resultado: o estado gravado precisa ter o hash declarado no evento;
* próprios voltam ao journal com a identidade original (``event_id``, impressão digital, data);
  contador e fronteira da própria origem passam a refletir o último próprio recuperado;
* de outros dispositivos entram na inbox como aplicados, avançando a fronteira da origem.

Esta camada **não** libera a geração e não decide divergências.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session

from coopera.application.receiving_stock import movement_of_receiving
from coopera.application.sync.batch_export_service import inbox_to_event_v1
from coopera.application.sync.contracts import SyncEventV1, jcs_canonical_bytes
from coopera.application.sync.entity_history import Relation
from coopera.application.sync.hub_view import WAITING_STATUSES
from coopera.application.sync.readable_report import describe_payload
from coopera.application.sync.reconciliation_service import (
    ENTITY_MODEL_MAP,
    REFUSABLE_ERRORS,
    SyncReconciliationService,
    rejection_code_for,
    waits_for_another_record,
)
from coopera.application.sync.recovery_quarantine import sequence_ranges, slots_by_origin
from coopera.application.sync.snapshot_links import check_links_at_the_end
from coopera.domain.exceptions import (
    SyncCausalError,
    SyncNonCanonicalPayloadError,
    ValidationError,
)
from coopera.domain.value_objects import (
    AuditAction,
    RevisionKind,
    SyncInboxStatus,
    SyncOperation,
    SyncOriginStreamStatus,
    SyncStatus,
)
from coopera.infrastructure.database.models import (
    SyncEntityHeadModel,
    SyncEventModel,
    SyncInboxEventModel,
    SyncOriginStateModel,
    SyncSequenceCounterModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.utils.formatting import plural

_NOTHING_APPLIED = "Nada foi aplicado."


def stuck_refusal(count: int, slots: str) -> str:
    """Recusa de aplicar eventos recuperados fora da ordem causal; o texto concorda com ``count``."""
    what = plural(count, "evento recuperado não pode ser aplicado", "eventos recuperados não podem ser aplicados")
    return (
        f"{count} {what} em ordem causal: falta um lançamento anterior da mesma origem ou o estado da "
        f"entidade não é o esperado ({slots}). {_NOTHING_APPLIED}"
    )


class _CannotEnter(Exception):
    """Um lançamento recuperado fere os dados desta base; ``cause`` é o motivo."""

    def __init__(self, event: SyncEventV1, cause: Exception, blocker: tuple[str, int] | None = None):
        super().__init__(str(cause))
        self.event = event
        self.cause = cause
        self.blocker = blocker  # o lançamento desta aplicação sem o qual ele entraria


@dataclass(frozen=True)
class RecoveryRefusalDTO:
    """Lançamento de outro dispositivo que não entrou: repete um cadastro daqui ou fere uma regra dos dados."""

    origin_device_id: str
    sequence: int
    entity_type: str
    summary: str
    code: str

    @property
    def slot(self) -> tuple[str, int]:
        return self.origin_device_id, self.sequence


@dataclass(frozen=True)
class RecoveryApplyResultDTO:
    generation_id: str
    generation_status: str
    applied_own_sequences: tuple[int, ...]
    applied_other: tuple[tuple[str, int], ...]
    packages_used: int
    counter_before: int
    counter_after: int
    nothing_to_apply: bool
    # Posições deixadas de fora por decisão do administrador (versões divergentes e o que depende delas).
    excluded_slots: tuple[tuple[str, int], ...] = ()
    # Entre os de outros dispositivos, os guardados na fila à espera de uma decisão.
    waiting_slots: tuple[tuple[str, int], ...] = ()
    refused: tuple[RecoveryRefusalDTO, ...] = ()


def known_state(session: Session, generation_id: str) -> dict[str, set]:
    """Versões e registros que valem nesta base, para ``dependents_of``."""
    versions = set()
    for model, number, digest, extra in (
        (SyncEntityHeadModel, SyncEntityHeadModel.entity_version, SyncEntityHeadModel.state_hash, ()),
        (SyncEventModel, SyncEventModel.new_version, SyncEventModel.new_state_hash, ()),
        (SyncInboxEventModel, SyncInboxEventModel.new_version, SyncInboxEventModel.new_state_hash,
         (SyncInboxEventModel.status.not_in((*WAITING_STATUSES, SyncInboxStatus.REJECTED.value)),)),
    ):
        rows = session.execute(
            select(model.entity_id, number, digest).where(model.sync_generation_id == generation_id, *extra))
        versions |= {tuple(row) for row in rows}
    entities = set(session.scalars(
        select(SyncEntityHeadModel.entity_id).where(SyncEntityHeadModel.sync_generation_id == generation_id)))
    return {"known_versions": versions, "known_entities": entities}


def supports_of(events: Iterable[SyncEventV1], origin_device_id: str) -> set[tuple[str, int]]:
    """Posições em que os lançamentos desta origem se apoiam, direta ou indiretamente.

    A versão sobre a qual um deles foi feito, as que ele resolveu e a criação do registro que ele cita.
    """
    events = list(events)
    versions = {(item.entity_id, item.new_version, item.new_state_hash): item for item in events}
    created = {item.entity_id: item for item in events if item.operation is SyncOperation.CREATE}
    pending = [item for item in events if item.origin_device_id == origin_device_id]
    found: set[tuple[str, int]] = set()
    while pending:
        event = pending.pop()
        bases = [versions.get((event.entity_id, *base)) for base in bases_of(event)]
        cited = [created.get(value) for value in event.payload.values() if isinstance(value, str)]
        for item in (*bases, *cited):
            if item is not None and item is not event and (item.origin_device_id, item.sequence) not in found:
                found.add((item.origin_device_id, item.sequence))
                pending.append(item)
    return found


def bases_of(event: SyncEventV1) -> list[tuple[int, str | None]]:
    """Versões (número e resumo) sobre as quais o lançamento foi feito, com as que ele resolveu."""
    bases = [(event.base_version, event.base_state_hash)]
    if event.resolution_metadata_json:
        bases += [(side["entity_version"], side["state_hash"])
                  for side in json.loads(event.resolution_metadata_json)["resolved_predecessors"]]
    return bases


def dependents_of(
    left_out: Iterable[SyncEventV1], candidates: Mapping[tuple[str, int], SyncEventV1], *,
    known_slots: Collection[tuple[str, int]], known_versions: Collection[tuple[str, int, str]],
    known_entities: Collection[str],
) -> set[tuple[str, int]]:
    """Posições de ``candidates`` que não se sustentam sem as versões deixadas de fora (S-21, 24/12/2026).

    Sai junto, até não sobrar nenhum: o que a mesma origem lançou depois de um número que ficou vazio aqui; a
    mudança ou a decisão feita sobre uma versão deixada de fora; e o que cita um registro que só existia nela.
    O que falta por outro motivo não entra na lista: continua recusado, porque pode vir de outro dispositivo.
    """
    gone = list(left_out)
    remaining = dict(candidates)
    while True:
        kept_versions = {(e.entity_id, e.new_version, e.new_state_hash) for e in remaining.values()}
        versions = {(e.entity_id, e.new_version, e.new_state_hash) for e in gone} - kept_versions - set(known_versions)
        entities = {e.entity_id for e in gone} - {e.entity_id for e in remaining.values()
                                                 if e.operation is SyncOperation.CREATE} - set(known_entities)
        first_gap: dict[str, int] = {}
        for event in gone:
            if (event.origin_device_id, event.sequence) not in known_slots:
                first_gap[event.origin_device_id] = min(
                    event.sequence, first_gap.get(event.origin_device_id, event.sequence))

        def falls(event: SyncEventV1, gaps=first_gap, versions=versions, entities=entities) -> bool:
            return (
                event.sequence > gaps.get(event.origin_device_id, event.sequence)
                or any((event.entity_id, *base) in versions for base in bases_of(event))
                or any(isinstance(value, str) and value in entities for value in event.payload.values())
            )

        falling = {slot for slot, event in remaining.items() if falls(event)}
        if not falling:
            return set(candidates) - set(remaining)
        gone += [remaining.pop(slot) for slot in falling]


class RecoveryQuarantineApplier:
    """Aplica, dentro da transação do chamador, um conjunto de eventos recuperados."""

    def __init__(self, session: Session, *, generation_id: str, local_device_id: str,
                 operator: str, operator_id: str | None, now: datetime):
        self.session = session
        self.generation_id = generation_id
        self.local_device_id = local_device_id
        self.operator = operator
        self.operator_id = operator_id
        self.now = now
        self._reconciler = SyncReconciliationService(session)
        self.waiting: list[tuple[str, int]] = []
        self.refused: list[RecoveryRefusalDTO] = []

    def apply(self, events: list[SyncEventV1]) -> tuple[list[int], list[tuple[str, int]], int, int]:
        """Retorna (próprios aplicados, outros aplicados, contador antes, contador depois).

        A ordem é a da data, mas a data não diz o que valia aqui antes da perda: de dois cadastros repetidos, ficou
        o que chegou primeiro. Os lançamentos próprios dizem: eles entraram, e entrou também aquilo em que se
        apoiam. Se um desses não entra por causa de outro lançamento que passou na frente pela data, tudo é refeito
        com esse outro por último, e é ele que acaba recusado.
        """
        self._proven = {(self.local_device_id, event.sequence) for event in events
                        if event.origin_device_id == self.local_device_id} | supports_of(events, self.local_device_id)
        last: set[tuple[str, int]] = set()
        while True:
            self.waiting, self.refused = [], []
            try:
                with self.session.begin_nested():
                    return self._apply(events, last)
            except _CannotEnter as exc:
                if exc.blocker is None or exc.blocker in last:
                    raise self._invalid(exc.event, exc.cause) from exc.cause
                last.add(exc.blocker)

    def _apply(
        self, events: list[SyncEventV1], last: set[tuple[str, int]],
    ) -> tuple[list[int], list[tuple[str, int]], int, int]:
        counter = self._own_counter()
        counter_before = counter.last_sequence
        own_state = self._origin_state(self.local_device_id, create=False)
        journal_max = self.session.scalar(
            select(SyncEventModel.sequence)
            .where(SyncEventModel.sync_generation_id == self.generation_id,
                   SyncEventModel.origin_device_id == self.local_device_id,
                   SyncEventModel.protocol_version == 1)
            .order_by(SyncEventModel.sequence.desc()).limit(1)
        ) or (own_state.baseline_frontier_sequence if own_state else 0)  # nada lançado desde que ligou a sincronização
        if (own_state is None or journal_max != counter_before
                or own_state.last_applied_contiguous_sequence != counter_before
                or own_state.custody_contiguous_sequence != counter_before):
            raise SyncCausalError(
                "Estado local da própria numeração inconsistente (contador, journal e fronteira não "
                f"coincidem). {_NOTHING_APPLIED} Procure o responsável técnico."
            )

        self._order = events
        pending: dict[str, list[SyncEventV1]] = {}
        for event in sorted(events, key=lambda item: (item.origin_device_id, item.sequence)):
            pending.setdefault(event.origin_device_id, []).append(event)
        expected: dict[str, int] = {}
        states: dict[str, SyncOriginStateModel] = {}
        for origin in pending:
            if origin == self.local_device_id:
                expected[origin] = counter_before + 1
                continue
            state = self._origin_state(origin, create=True)
            if state.status != SyncOriginStreamStatus.ACTIVE.value:
                raise SyncCausalError(
                    f"A origem {origin} está suspensa ({state.status}). {_NOTHING_APPLIED}"
                )
            states[origin] = state
            expected[origin] = state.last_applied_contiguous_sequence + 1

        self._pending, self._hub_id = pending, self._reconciler._hub_device_id()
        held: dict[str, list[SyncEventV1]] = {}
        # A cópia restaurada já podia ter um lançamento desta origem à espera (um conflito aberto): os que
        # voltaram entram atrás dele, na mesma fila.
        behind = {
            origin for origin, state in states.items()
            if state.custody_contiguous_sequence > state.last_applied_contiguous_sequence
        }
        for origin in behind:
            expected[origin] = states[origin].custody_contiguous_sequence + 1
            held[origin] = pending.pop(origin)
        applied_own: list[int] = []
        applied_other: list[tuple[str, int]] = []
        progress = True
        while pending and progress:
            progress = False
            ready = sorted(
                (queue[0] for origin, queue in pending.items() if queue[0].sequence == expected[origin]),
                key=lambda item: (
                    (item.origin_device_id, item.sequence) in last,
                    item.created_at_utc, item.origin_device_id, item.sequence,
                ),
            )
            unfit: list[_CannotEnter] = []
            for event in ready:
                origin = event.origin_device_id
                try:
                    step = self._apply_one(event, counter, own_state, states.get(origin))
                except _CannotEnter as exc:
                    unfit.append(exc)  # o próprio também espera: outro ainda pode abrir caminho para ele
                    continue
                if step is None:  # conflito ainda não decidido: a fila desta origem espera a pessoa
                    held[origin] = pending.pop(origin)
                    progress = True
                    break
                if not step:
                    continue
                pending[origin].pop(0)
                if not pending[origin]:
                    del pending[origin]
                expected[origin] += 1
                if origin == self.local_device_id:
                    applied_own.append(event.sequence)
                else:
                    applied_other.append((origin, event.sequence))
                progress = True
                break  # recalcula os prontos para manter a ordem por data entre origens
            if unfit and not progress:
                # Só depois de nada mais andar: outro lançamento ainda podia abrir caminho para ele.
                refused = self._who_gives_way(unfit, last, applied_own, applied_other)
                origin = refused.event.origin_device_id
                self._refuse(refused, counter, states[origin])
                pending[origin].pop(0)
                if not pending[origin]:
                    del pending[origin]
                expected[origin] += 1
                progress = True

        for origin in self._queues_waiting_for(held, behind, pending):
            held[origin] = pending.pop(origin)
        if pending:
            stuck = [(origin, event.sequence) for origin, queue in pending.items() for event in queue]
            raise SyncCausalError(stuck_refusal(len(stuck), slots_by_origin(stuck)))
        # S-21 (24/12/2026): a fila que espera uma decisão também não pode ter número faltando no meio.
        gaps = [
            (origin, event.sequence) for origin, queue in held.items()
            for position, event in enumerate(queue) if event.sequence != expected[origin] + position
        ]
        if gaps:
            raise SyncCausalError(stuck_refusal(len(gaps), slots_by_origin(gaps)))
        for origin, queue in held.items():
            for position, event in enumerate(queue):
                self._record(event, counter, states[origin], (
                    SyncInboxStatus.RECEIVED if position or origin in behind else SyncInboxStatus.PENDING_DEPENDENCY
                ))
                applied_other.append((origin, event.sequence))
                self.waiting.append((origin, event.sequence))
            self.session.flush()
        return applied_own, applied_other, counter_before, counter.last_sequence

    def _who_gives_way(self, unfit: list[_CannotEnter], last: set[tuple[str, int]], own: list[int],
                       other: list[tuple[str, int]]) -> _CannotEnter:
        """Qual lançamento recusar quando nada mais anda; levanta o que exige refazer tudo ou parar.

        Primeiro, um comprovado com culpado ainda não adiado: refaz. Depois se recusa quem não tem comprovação, o que
        pode abrir caminho para os outros. Um próprio nunca é recusado: se só resta ele, a aplicação inteira para.
        """
        def slot(exc: _CannotEnter) -> tuple[str, int]:
            return exc.event.origin_device_id, exc.event.sequence

        for exc in unfit:
            if slot(exc) in self._proven:
                exc.blocker = self._blocker_of(exc.event, own, other)
                if exc.blocker is not None and exc.blocker not in last:
                    raise exc
        refusable = [exc for exc in unfit if exc.event.origin_device_id != self.local_device_id]
        if not refusable:
            raise unfit[0]
        return min(refusable, key=lambda exc: slot(exc) in self._proven)

    def _blocker_of(self, event: SyncEventV1, own: list[int], other: list[tuple[str, int]]) -> tuple[str, int] | None:
        """O lançamento já aplicado nesta vez sem o qual ``event`` entraria (busca por metades, desfazendo tudo).

        Só procura em registros do mesmo tipo: é onde um cadastro repetido impede o outro. Achado o registro, o
        culpado é o lançamento que o deixou no estado que impede, que pode ser uma mudança e não a criação.
        """
        entered = {(self.local_device_id, seq) for seq in own} | set(other)
        rivals = [item for item in self._order if (item.origin_device_id, item.sequence) in entered
                  and item.entity_type == event.entity_type and item.entity_id != event.entity_id]

        def put(item: SyncEventV1) -> None:
            self._reconciler._apply_payload_to_orm(
                entity_type=item.entity_type, entity_id=item.entity_id, payload=item.payload,
                device_id=item.origin_device_id, now=self.now,
                resolution=item.operation is SyncOperation.RESOLUTION_UPDATE, strict_steps=False,
            )
            self.session.flush()

        def enters_without(removed: list[SyncEventV1], earlier: SyncEventV1 | None = None) -> bool:
            """Sem os registros de ``removed``; ``earlier`` devolve um deles ao estado que esse lançamento deixou."""
            model = ENTITY_MODEL_MAP[event.entity_type]
            attempt = self.session.begin_nested()
            try:
                check_links_at_the_end(self.session)
                gone = {item.entity_id for item in removed} - ({earlier.entity_id} if earlier else set())
                self.session.execute(delete(model).where(model.id.in_(gone)))
                self.session.expire_all()
                if earlier is not None:
                    put(earlier)
                put(event)
                return True
            except REFUSABLE_ERRORS:
                return False
            finally:
                attempt.rollback()
                # Sem isto, o registro citado que ainda não chegou só seria notado no fim da transação.
                self.session.execute(text("PRAGMA defer_foreign_keys = OFF"))

        if not rivals or not enters_without(rivals):
            return None
        low, high = 0, len(rivals)  # sem os ``high`` primeiros ele entra; sem os ``low`` primeiros, não
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (low, middle) if enters_without(rivals[:middle]) else (middle, high)
        changes = sorted((item for item in rivals if item.entity_id == rivals[high - 1].entity_id),
                         key=lambda item: item.new_version)
        guilty = changes[0]
        for before, change in zip(reversed(changes[:-1]), reversed(changes[1:]), strict=True):
            if enters_without(rivals[:high], before):
                guilty = change
                break
        return guilty.origin_device_id, guilty.sequence

    def _queues_waiting_for(self, held: dict[str, list[SyncEventV1]], behind: set[str],
                            pending: dict[str, list[SyncEventV1]]) -> list[str]:
        """Filas de outros dispositivos paradas porque se apoiam num lançamento recusado ou à espera de decisão."""
        others = {
            (event.origin_device_id, event.sequence): event
            for origin, queue in pending.items() if origin != self.local_device_id for event in queue
        }
        if not others or not (held or self.refused):
            return []
        waiting = [event for queue in held.values() for event in queue]
        waiting += [inbox_to_event_v1(row) for row in self.session.scalars(select(SyncInboxEventModel).where(
            SyncInboxEventModel.sync_generation_id == self.generation_id,
            SyncInboxEventModel.origin_device_id.in_(behind),
            SyncInboxEventModel.status.in_(WAITING_STATUSES),
        ))]
        # O número do recusado não ficou vazio: o que a mesma origem lançou depois só espera se depender dele.
        slots = {item.slot for item in self.refused}
        refused = [inbox_to_event_v1(row) for row in self.session.scalars(select(SyncInboxEventModel).where(
            SyncInboxEventModel.sync_generation_id == self.generation_id,
            SyncInboxEventModel.status == SyncInboxStatus.REJECTED.value,
        ))]
        falling = dependents_of(
            [*waiting, *(event for event in refused if (event.origin_device_id, event.sequence) in slots)],
            others, known_slots=slots, **known_state(self.session, self.generation_id),
        )
        return [origin for origin, queue in pending.items() if (origin, queue[0].sequence) in falling]

    def _own_counter(self) -> SyncSequenceCounterModel:
        counter = self.session.scalars(select(SyncSequenceCounterModel).where(
            SyncSequenceCounterModel.sync_generation_id == self.generation_id,
            SyncSequenceCounterModel.origin_device_id == self.local_device_id,
        )).one_or_none()
        if counter is None:
            raise SyncCausalError(
                f"Este computador não tem numeração própria na sincronização atual. {_NOTHING_APPLIED}"
            )
        return counter

    def _origin_state(self, origin: str, *, create: bool) -> SyncOriginStateModel | None:
        state = self.session.scalars(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == self.generation_id,
            SyncOriginStateModel.origin_device_id == origin,
        )).one_or_none()
        if state is None and create:
            state = SyncOriginStateModel(
                sync_generation_id=self.generation_id, origin_device_id=origin,
                status=SyncOriginStreamStatus.ACTIVE.value, baseline_frontier_sequence=0,
                last_applied_contiguous_sequence=0, custody_contiguous_sequence=0,
                highest_seen_sequence=0, updated_at_utc=self.now,
            )
            self.session.add(state)
            self.session.flush()
        return state

    def _apply_one(self, event: SyncEventV1, counter: SyncSequenceCounterModel,
                   own_state: SyncOriginStateModel, other_state: SyncOriginStateModel | None) -> bool | None:
        """``True`` se o evento foi tratado, ``False`` se espera outro e ``None`` se abre um conflito."""
        head = self.session.scalars(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == self.generation_id,
            SyncEntityHeadModel.entity_type == event.entity_type,
            SyncEntityHeadModel.entity_id == event.entity_id,
        )).one_or_none()
        operation = event.operation.value
        if head is None and self._follows_delivery(event) and movement_of_receiving(
            self.session, event.payload["receiving_id"], str(event.payload.get("movement_type")),
        ) is not None:
            # Conferida em duas estações antes de 23/12/2026, com um identificador em cada uma.
            state = own_state if event.origin_device_id == self.local_device_id else other_state
            self._record(event, counter, state, SyncInboxStatus.SUPERSEDED, resolution_event_id=event.event_id)
            self._log(event, "sync_recovery_superseded")
            return True
        if operation == SyncOperation.CREATE.value:
            extends = head is None
        else:
            extends = (head is not None and head.entity_version == event.base_version
                       and head.state_hash == event.base_state_hash)
        own = event.origin_device_id == self.local_device_id
        state = own_state if own else other_state
        strict_steps = True
        joined: str | None = None
        if head is not None:
            decided = self._decide(event, head, extends)
            if isinstance(decided, str):
                self._record(event, counter, state, SyncInboxStatus.SUPERSEDED, resolution_event_id=decided)
                self._log(event, "sync_recovery_superseded")
                return True
            if decided is not True:
                return decided
            # Como na troca comum: passar por cima de uma mudança recusada aqui não dispensa a conferência do passo.
            strict_steps = extends or self._reconciler._skips_refused(
                event, self._reconciler._entity_history(head, self._hub_id, [event]))
            joined = None if extends else head.event_id  # só conta como junção se o conteúdo for igual
        elif not extends:
            return False
        model_cls = ENTITY_MODEL_MAP.get(event.entity_type)
        existing = self.session.get(model_cls, event.entity_id) if model_cls is not None else None
        previous_status = getattr(existing, "sync_status", None)
        try:
            with self.session.begin_nested():
                instance = self._reconciler._apply_payload_to_orm(
                    entity_type=event.entity_type, entity_id=event.entity_id, payload=event.payload,
                    device_id=event.origin_device_id, now=self.now,
                    resolution=operation == SyncOperation.RESOLUTION_UPDATE.value,
                    strict_steps=strict_steps,
                )
                # Lançamento próprio recuperado volta como era antes da perda: registro criado aqui
                # continua local (a estação segue dona dele, podendo cancelar ou estornar); um
                # registro que já existia mantém a marcação. ``SYNCED`` fica para o que veio de fora.
                # Marcação técnica fora do estado: UPDATE direto que preserva ``updated_at`` (o
                # ``onupdate`` mudaria o estado conferido pelo hash do evento).
                if own and model_cls is not None and hasattr(instance, "sync_status"):
                    table = model_cls.__table__
                    self.session.execute(
                        update(table).where(table.c.id == event.entity_id).values(
                            sync_status=previous_status or SyncStatus.LOCAL_ONLY.value,
                            updated_at=table.c.updated_at,
                        )
                    )
                    self.session.expire(instance)  # a conferência do hash relê o que foi gravado
                self.session.flush()
                stored = self._reconciler._current_entity_canonical_payload_json(event.entity_type, event.entity_id)
                if hashlib.sha256(stored.encode("utf-8")).hexdigest() != event.new_state_hash:
                    raise SyncNonCanonicalPayloadError(
                        f"O estado resultante do evento {event.origin_device_id}:{event.sequence} não confere "
                        "com o hash declarado."
                    )
        except REFUSABLE_ERRORS as exc:
            if waits_for_another_record(exc):
                return False  # depende de outra entidade ainda não aplicada
            raise _CannotEnter(event, exc) from exc

        if head is None:
            head = SyncEntityHeadModel(
                sync_generation_id=self.generation_id, entity_type=event.entity_type,
                entity_id=event.entity_id,
            )
            self.session.add(head)
        head.revision_kind = RevisionKind.EVENT.value
        head.origin_device_id = event.origin_device_id
        head.event_id = event.event_id
        head.sequence = event.sequence
        head.entity_version = event.new_version
        head.state_hash = event.new_state_hash
        head.updated_at_utc = self.now

        self._record(event, counter, state, SyncInboxStatus.APPLIED, resolution_event_id=joined)
        self._log(event, "sync_recovery_apply")
        return True

    def _decide(self, event: SyncEventV1, head: SyncEntityHeadModel, extends: bool) -> bool | str | None:
        """``True`` aplica; texto é o evento que já o substituiu; ``None`` é conflito; ``False`` espera."""
        rest = [
            item for queue in self._pending.values() for item in queue
            if (item.entity_type, item.entity_id) == (event.entity_type, event.entity_id)
        ]
        own = event.origin_device_id == self.local_device_id
        if extends and len(rest) == 1:
            return True
        history = self._reconciler._entity_history(head, self._hub_id, rest)
        mine = history.revision(event)
        relation = Relation.ADVANCES if extends else history.compare(mine)
        if self._follows_delivery(event):
            # Consequência da entrega: vale a da Sede, sem pergunta (ver ``receiving_stock``).
            if relation is Relation.COVERED or (
                relation is Relation.CONCURRENT and event.origin_device_id != self._hub_id
            ):
                return head.event_id or event.event_id
            return True
        if relation is Relation.COVERED:
            return head.event_id or event.event_id
        # Outra mudança feita aqui, ainda por recuperar, que este evento de fora não viu.
        rivals = [] if own else [
            history.revision(item) for item in rest
            if item.origin_device_id == self.local_device_id
            and history.compare(history.revision(item), mine) is Relation.CONCURRENT
        ]
        if relation is Relation.ADVANCES and not rivals:
            return True
        for later in sorted(rest, key=lambda item: (-item.new_version, item.event_id)):
            revision = history.revision(later)
            if later is not event and mine in history.included(revision) and (
                history.compare(revision) is not Relation.CONCURRENT
                and all(rival in history.included(revision) for rival in rivals)
            ):
                return later.event_id
        return False if own else None

    @staticmethod
    def _follows_delivery(event: SyncEventV1) -> bool:
        return event.entity_type == "InventoryMovement" and isinstance(event.payload.get("receiving_id"), str)

    def _refuse(self, refusal: _CannotEnter, counter: SyncSequenceCounterModel, state: SyncOriginStateModel) -> None:
        """Mesmo registro da troca comum: fica no recebido como recusado, com o motivo, e a fila anda."""
        event, reason = refusal.event, str(refusal.cause)[:1000]
        code = rejection_code_for(refusal.cause)
        self._record(event, counter, state, SyncInboxStatus.REJECTED, rejection=(code, reason))
        AuditRepository(self.session).log(
            action=AuditAction.UPDATE, entity_name="SyncInboxEvent", entity_id=event.event_id,
            user=self.operator, user_id=self.operator_id,
            details={
                "source": "sync_recovery_rejected", "event_id": event.event_id,
                "origin_device_id": event.origin_device_id, "sequence": event.sequence,
                "entity_type": event.entity_type, "entity_id": event.entity_id,
                "rejection_code": code, "rejection_reason": reason,
            },
            session=self.session,
        )
        self.session.flush()
        self.refused.append(RecoveryRefusalDTO(
            origin_device_id=event.origin_device_id, sequence=event.sequence, entity_type=event.entity_type,
            summary=describe_payload(event.payload)[0], code=code,
        ))

    def _record(self, event: SyncEventV1, counter: SyncSequenceCounterModel, state: SyncOriginStateModel,
                status: SyncInboxStatus, *, resolution_event_id: str | None = None,
                rejection: tuple[str, str] = (None, None)) -> None:
        """Devolve o evento ao registro com a identidade original e avança a numeração da origem.

        ``resolution_event_id``: o evento que o substituiu ou com que foi juntado. O lançamento próprio não
        tem onde guardar isso; fica na linha recebida do outro lado.
        """
        common = {
            "event_id": event.event_id, "protocol_version": event.protocol_version,
            "sync_generation_id": event.sync_generation_id, "origin_device_id": event.origin_device_id,
            "sequence": event.sequence, "entity_type": event.entity_type, "entity_id": event.entity_id,
            "operation": event.operation.value, "base_version": event.base_version, "new_version": event.new_version,
            "base_state_hash": event.base_state_hash, "new_state_hash": event.new_state_hash,
            "payload_json": jcs_canonical_bytes(event.payload).decode("utf-8"),
            "event_fingerprint": event.event_fingerprint,
            "resolution_metadata_json": event.resolution_metadata_json,
        }
        if event.origin_device_id == self.local_device_id:
            self.session.add(SyncEventModel(**common, created_at_utc=event.created_at_utc))
            if resolution_event_id is not None:
                self.session.execute(update(SyncInboxEventModel).where(
                    SyncInboxEventModel.event_id == resolution_event_id,
                    SyncInboxEventModel.resolution_event_id.is_(None),
                ).values(resolution_event_id=event.event_id))
            counter.last_sequence = event.sequence
            counter.updated_at_utc = self.now
        else:
            self.session.add(SyncInboxEventModel(
                **common, inbox_event_id=str(uuid.uuid4()), event_created_at_utc=event.created_at_utc,
                status=status.value, received_at_utc=self.now, resolution_event_id=resolution_event_id,
                applied_at_utc=self.now if status is SyncInboxStatus.APPLIED else None,
                rejection_code=rejection[0], rejection_reason=rejection[1],
            ))
        if status in (SyncInboxStatus.APPLIED, SyncInboxStatus.SUPERSEDED, SyncInboxStatus.REJECTED):
            state.last_applied_contiguous_sequence = event.sequence
        state.custody_contiguous_sequence = max(state.custody_contiguous_sequence, event.sequence)
        state.highest_seen_sequence = max(state.highest_seen_sequence, event.sequence)
        state.updated_at_utc = self.now

    def _log(self, event: SyncEventV1, source: str) -> None:
        operation = event.operation.value
        AuditRepository(self.session).log(
            action=(AuditAction.CREATE if operation == SyncOperation.CREATE.value
                    else AuditAction.DELETE if operation == SyncOperation.DELETE.value
                    else AuditAction.UPDATE),
            entity_name=event.entity_type, entity_id=event.entity_id,
            user=self.operator, user_id=self.operator_id,
            details={
                "source": source, "event_id": event.event_id,
                "origin_device_id": event.origin_device_id, "sequence": event.sequence,
                "operation": operation,
            },
            session=self.session,
        )
        self.session.flush()

    @staticmethod
    def _invalid(event: SyncEventV1, exc: Exception) -> ValidationError:
        if isinstance(exc, SyncNonCanonicalPayloadError):
            return ValidationError(f"{exc} {_NOTHING_APPLIED}")
        return ValidationError(
            f"O evento recuperado {event.origin_device_id}:{event.sequence} viola regras de dados "
            f"({type(exc).__name__}). {_NOTHING_APPLIED}"
        )


def summary_details(result: RecoveryApplyResultDTO, digests: list[str]) -> dict:
    """Registro de auditoria sem conteúdo de negócio."""
    return {
        "generation_id": result.generation_id,
        "generation_status": result.generation_status,
        "packages_sha256": sorted(digests),
        "applied_own_ranges": sequence_ranges(result.applied_own_sequences),
        "applied_other": slots_by_origin(result.applied_other),
        "counter_before": result.counter_before,
        "counter_after": result.counter_after,
        "excluded_divergent": slots_by_origin(result.excluded_slots),
        "waiting_other": slots_by_origin(result.waiting_slots),
        "refused_other": slots_by_origin(item.slot for item in result.refused),
    }
