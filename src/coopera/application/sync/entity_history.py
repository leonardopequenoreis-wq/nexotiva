# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0
"""Histórico de um registro entre as estações: qual versão já inclui qual (R19).

Cada lançamento diz em que versão se baseou, e cada decisão de conflito diz quais dois lados juntou.
Seguindo essas ligações, sabe-se se uma versão já inclui a outra. Comparar só o número da versão e a
impressão do estado fazia uma decisão já tomada voltar como conflito novo, sem fim.

Na dúvida, é conflito: nenhuma mudança é descartada sem pergunta. Só dispensam a pergunta:

* a versão que já inclui a outra;
* as duas versões atuais com o mesmo conteúdo;
* a decisão da Sede sobre as mesmas mudanças que outra estação também decidiu.

Uma versão é identificada por ``(número, impressão do estado)``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

from coopera.application.sync.contracts import jcs_canonical_bytes
from coopera.domain.value_objects import SyncOperation

Revision = tuple[int, str]


class Relation(Enum):
    """Relação do lançamento recebido com a versão atual desta estação."""

    ADVANCES = "ADVANCES"  # inclui tudo o que há aqui: entra
    COVERED = "COVERED"  # o que ele traz já está aqui: nada a fazer
    CONCURRENT = "CONCURRENT"  # cada lado tem uma mudança que o outro não viu: conflito


@dataclass(frozen=True)
class _Node:
    parents: frozenset[Revision]
    content: bytes | None
    is_decision: bool
    origin: str | None
    from_snapshot: bool = False


def state_content(payload: Mapping[str, Any]) -> bytes:
    """Conteúdo do registro, sem o número da versão e a hora da alteração."""
    return jcs_canonical_bytes({k: v for k, v in payload.items() if k not in ("version", "updated_at")})


class EntityHistory:
    """Versões conhecidas de um registro, montadas com os lançamentos próprios e os recebidos.

    ``events``: linhas de ``sync_events`` e ``sync_inbox_events`` (ou eventos equivalentes) do registro.
    ``current``/``current_payload``: a versão atual daqui, que pode ter vindo de um retrato (adesão).
    """

    def __init__(self, events: Iterable[Any], *, hub_id: str | None, current: Revision,
                 current_payload: Mapping[str, Any]):
        self.hub_id = hub_id
        self.current = current
        self._nodes: dict[Revision, _Node] = {}
        events = list(events)
        for event in events:
            self._add(event)
        if current not in self._nodes:
            self._nodes[current] = _Node(frozenset(), state_content(current_payload), False, None, True)
        self._twins = self._recorded_twins(events)
        self._ancestors_cache: dict[Revision, frozenset[Revision]] = {}
        self._included_cache: dict[Revision, frozenset[Revision]] = {}

    @staticmethod
    def revision(event: Any) -> Revision:
        return (event.new_version, event.new_state_hash)

    def _add(self, event: Any) -> None:
        parents: set[Revision] = set()
        if event.base_state_hash is not None:
            parents.add((event.base_version, event.base_state_hash))
        if event.resolution_metadata_json:
            for side in json.loads(event.resolution_metadata_json)["resolved_predecessors"]:
                parents.add((side["entity_version"], side["state_hash"]))
        payload = getattr(event, "payload_json", None)
        payload = json.loads(payload) if payload is not None else event.payload
        operation = getattr(event.operation, "value", event.operation)
        revision, origin = self.revision(event), event.origin_device_id
        same = self._nodes.get(revision)
        if same is not None:
            # Duas estações que escolhem o mesmo lado chegam ao mesmo estado, cada uma vinda do seu histórico.
            parents |= same.parents
            origin = self.hub_id if self.hub_id in (origin, same.origin) else min(origin, same.origin)
        self._nodes[revision] = _Node(
            frozenset(parents), state_content(payload), operation == SyncOperation.RESOLUTION_UPDATE.value, origin,
        )

    def knows(self, revision: Revision) -> bool:
        return revision in self._nodes

    def follows_the_snapshot(self, received: Revision) -> bool:
        """S-21 (24/12/2026): se a versão daqui é a da adesão, sem mudança depois, e a recebida vem de uma desconhecida.

        O posto que entra na rede recebe o retrato da Sede sem o histórico: não sabe quais versões iguais ela já
        tinha juntado. Como a Sede só repassa o que aceitou depois do retrato, a mudança já o inclui.
        """
        return self._nodes[self.current].from_snapshot and not all(map(self.knows, self._ancestors(received)))

    def _ancestors(self, revision: Revision) -> frozenset[Revision]:
        """A própria versão e todas as anteriores a ela."""
        cached = self._ancestors_cache.get(revision)
        if cached is None:
            cached = self._ancestors_cache[revision] = self._walk(revision)
        return cached

    def _walk(self, revision: Revision) -> frozenset[Revision]:
        seen, stack = {revision}, [revision]
        while stack:
            node = self._nodes.get(stack.pop())
            for parent in node.parents if node else ():
                if parent not in seen:
                    seen.add(parent)
                    stack.append(parent)
        return frozenset(seen)

    def _recorded_twins(self, events: list[Any]) -> dict[Revision, set[Revision]]:
        """Versões iguais que esta estação já juntou: a linha recebida guarda com qual foi.

        Igualdade com uma versão antiga não vale: os dois lados podem ter passado pelo mesmo valor e
        seguido para valores diferentes.
        """
        by_id = {event.event_id: self.revision(event) for event in events}
        twins: dict[Revision, set[Revision]] = {}
        for event in events:
            one, other = self.revision(event), by_id.get(getattr(event, "resolution_event_id", None))
            if other is None or one == other or self._nodes[one].content != self._nodes[other].content:
                continue
            if one not in self._walk(other) and other not in self._walk(one):
                twins.setdefault(one, set()).add(other)
                twins.setdefault(other, set()).add(one)
        return twins

    def _edits(self, revision: Revision) -> frozenset[Revision]:
        """As mudanças de verdade no histórico da versão. Versão desconhecida conta como mudança."""
        return frozenset(
            item for item in self._ancestors(revision)
            if (node := self._nodes.get(item)) is None or not node.is_decision
        )

    def _overruled(self, revision: Revision) -> set[Revision]:
        """Decisões de outra estação que esta decisão dispensa.

        A da Sede dispensa as que não viram nenhuma mudança além das que ela viu. Fora isso, só a que
        chegou ao mesmo conteúdo a partir das mesmas mudanças. Nunca a que foi tomada depois de ver esta.
        """
        mine = self._nodes[revision]
        if not mine.is_decision:
            return set()
        edits = self._edits(revision)
        return {
            other for other, node in self._nodes.items()
            if other != revision and node.is_decision and revision not in self._ancestors(other) and (
                (mine.origin == self.hub_id and node.origin != self.hub_id and self._edits(other) <= edits)
                or (node.content == mine.content and self._edits(other) == edits)
            )
        }

    def included(self, revision: Revision) -> frozenset[Revision]:
        """O que a versão já inclui: as anteriores, as iguais já juntadas e as decisões que ela dispensa."""
        cached = self._included_cache.get(revision)
        if cached is None:
            seen, stack = {revision}, [revision]
            while stack:
                item = stack.pop()
                node = self._nodes.get(item)
                if node is None:
                    continue
                for other in (node.parents | self._twins.get(item, set()) | self._overruled(item)) - seen:
                    seen.add(other)
                    stack.append(other)
            cached = self._included_cache[revision] = frozenset(seen)
        return cached

    def same_content(self, one: Revision, other: Revision) -> bool:
        left, right = self._nodes.get(one), self._nodes.get(other)
        return left is not None and right is not None and left.content == right.content

    def _wins(self, one: Revision, other: Revision) -> bool:
        """Desempate entre versões iguais, o mesmo em todas as estações: a da Sede, depois a maior."""
        hub_one, hub_other = (
            (node := self._nodes.get(side)) is not None and node.origin == self.hub_id for side in (one, other)
        )
        return hub_one if hub_one != hub_other else one > other

    def compare(self, received: Revision, current: Revision | None = None) -> Relation:
        """Relação de uma versão recebida com a atual (ou com ``current``)."""
        current = current or self.current
        if received == current:
            return Relation.COVERED
        if self.same_content(received, current):
            # O desempate usa só a linhagem, que é igual em todas as estações; as junções conhecidas não são.
            if received in self._ancestors(current):
                return Relation.COVERED
            wins = current in self._ancestors(received) or self._wins(received, current)
            return Relation.ADVANCES if wins else Relation.COVERED
        brings_nothing = received in self.included(current)
        includes_ours = current in self.included(received)
        if brings_nothing == includes_ours:
            if not brings_nothing:
                return Relation.CONCURRENT
            return Relation.ADVANCES if self._wins(received, current) else Relation.COVERED
        return Relation.ADVANCES if includes_ours else Relation.COVERED

    def replaces(self, later: Revision, earlier: Revision) -> bool:
        """Se decidir sobre ``later`` já decide também sobre ``earlier``."""
        return earlier in self.included(later) and (
            later not in self.included(earlier) or self._wins(later, earlier)
        )

    def skips(self, received: Revision, current: Revision | None = None) -> frozenset[Revision]:
        """Versões entre a atual e a recebida, sem as duas."""
        current = current or self.current
        return self._ancestors(received) - self._ancestors(current) - {received}
