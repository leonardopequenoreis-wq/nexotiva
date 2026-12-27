# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Saldo em custódia por cooperado, derivado das entregas aceitas e das liberações ativas.

Esta é a única conta do saldo por cooperado. Liberação, estorno, posição, lista e comprovante usam as
funções daqui, para nunca mostrarem números diferentes (rodada 6 de qualidade, 22/12/2026).

Fórmula, por cooperado, produto e unidade:
    saldo = soma(quantidade aceita das entregas válidas) - soma(liberações ativas)

Entregas recusadas, pendentes ou estornadas e liberações revogadas não entram.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

ZERO = Decimal("0.000")

CustodyKey = tuple[str, str, str]


def custody_key(member_id: str, product_id: str, unit: str) -> CustodyKey:
    return member_id, product_id, unit.strip().casefold()


@dataclass(frozen=True)
class CustodyLot:
    """Entrega aceita. ``suspended`` indica conciliação aberta: o saldo dela não pode ser usado."""

    id: str
    key: CustodyKey
    accepted: Decimal
    occurred_on: date
    suspended: bool = False


@dataclass(frozen=True)
class CustodyRelease:
    """Liberação ativa. ``lot_id`` só existe quando a autorização cita a entrega.

    ``released_on`` é o dia da saída da custódia; sem ele, a liberação vale desde sempre.
    """

    key: CustodyKey
    quantity: Decimal
    lot_id: str | None = None
    released_on: date | None = None


@dataclass(frozen=True)
class ReleaseElsewhere:
    """Liberação registrada em outra estação, refeita pelas movimentações de estoque dela.

    ``quantity`` é o que ainda está liberado. ``owners`` são os cooperados que usam o nome escrito nela: um só
    quando o nome identifica a pessoa, nenhum ou vários quando há dúvida.
    """

    id: str
    product_id: str
    unit: str
    quantity: Decimal
    released_on: date
    notes: str
    owners: frozenset[str]


@dataclass(frozen=True)
class CustodyAllocation:
    """``by_lot``: quanto foi liberado de cada entrega. ``uncovered``: liberado sem entrega que cubra."""

    by_lot: dict[str, Decimal]
    uncovered: dict[CustodyKey, Decimal]


def allocate_releases(lots: Iterable[CustodyLot], releases: Iterable[CustodyRelease]) -> CustodyAllocation:
    """Distribui as liberações entre as entregas do mesmo cooperado, produto e unidade.

    A liberação que cita uma entrega sai dela. As demais saem da entrega mais antiga para a mais nova.
    O que não couber (base antiga, entrega já estornada) fica em ``uncovered``, nunca some.

    DECISÃO PENDENTE: "a mais antiga sai primeiro" é só uma convenção de exibição por entrega, porque a
    tela de liberação não pergunta de qual entrega o produto sai. O saldo do cooperado não depende dela.
    """
    ordered = sorted(lots, key=lambda lot: (lot.occurred_on, lot.id))
    by_id = {lot.id: lot for lot in ordered}
    by_lot = dict.fromkeys(by_id, ZERO)
    pool: dict[CustodyKey, Decimal] = {}
    for release in releases:
        rest = release.quantity
        lot = by_id.get(release.lot_id or "")
        if lot is not None and lot.key == release.key:
            taken = min(rest, lot.accepted - by_lot[lot.id])
            by_lot[lot.id] += taken
            rest -= taken
        if rest > 0:
            pool[release.key] = pool.get(release.key, ZERO) + rest
    for lot in ordered:
        rest = pool.get(lot.key, ZERO)
        if rest > 0 and not lot.suspended:
            taken = min(rest, lot.accepted - by_lot[lot.id])
            by_lot[lot.id] += taken
            pool[lot.key] = rest - taken
    return CustodyAllocation(by_lot, {key: rest for key, rest in pool.items() if rest > 0})


def releasable(
    lots: Iterable[CustodyLot],
    releases: Iterable[CustodyRelease],
    key: CustodyKey,
    lot_id: str | None = None,
) -> Decimal:
    """Quanto ainda pode ser liberado em nome do cooperado e, se citada, daquela entrega.

    Fórmula: min(saldo do cooperado, aceito na entrega citada - liberações que citam essa entrega).
    """
    lots, releases = list(lots), list(releases)
    released = allocate_releases(lots, releases).by_lot
    free = sum((lot.accepted - released[lot.id] for lot in lots if lot.key == key and not lot.suspended), ZERO)
    if lot_id is None:
        return free
    lot = next((item for item in lots if item.id == lot_id and item.key == key and not item.suspended), None)
    if lot is None:
        return ZERO
    tied = sum((release.quantity for release in releases if release.lot_id == lot_id), ZERO)
    return max(ZERO, min(free, lot.accepted - tied))


def _up_to(
    day: date, lots: Iterable[CustodyLot], releases: Iterable[CustodyRelease]
) -> tuple[list[CustodyLot], list[CustodyRelease]]:
    """O que já tinha acontecido no fim do dia."""
    return (
        [lot for lot in lots if lot.occurred_on <= day],
        [release for release in releases if release.released_on is None or release.released_on <= day],
    )


def _days_from(day: date, releases: Iterable[CustodyRelease], key: CustodyKey) -> list[date]:
    """``day`` e cada dia seguinte em que houve liberação: só nela o saldo do cooperado diminui."""
    changes = {release.released_on for release in releases if release.released_on is not None and release.key == key}
    return sorted({day} | {change for change in changes if change > day})


def releasable_since(
    lots: Iterable[CustodyLot],
    releases: Iterable[CustodyRelease],
    key: CustodyKey,
    day: date,
) -> tuple[Decimal, date]:
    """Quanto pode sair com a data ``day``, e o primeiro dia que impõe esse limite (X-08, 27/12/2026).

    Uma saída antiga diminui o saldo de todos os dias seguintes. Fórmula: menor ``releasable`` de fim de dia, de
    ``day`` em diante, contando só o que já tinha sido entregue e liberado em cada dia. O limite da entrega citada
    não entra: ele não depende do dia, e ``releasable`` já o confere.
    """
    lots, releases = list(lots), list(releases)
    return min(
        ((releasable(*_up_to(when, lots, releases), key), when) for when in _days_from(day, releases, key)),
    )


def reversal_blocked_since(
    lots: Iterable[CustodyLot], releases: Iterable[CustodyRelease], lot_id: str
) -> tuple[Decimal, date] | None:
    """O primeiro dia em que estornar a entrega deixaria uma liberação do cooperado sem produto, e quanto (X-08)."""
    lots, releases = list(lots), list(releases)
    lot = next((item for item in lots if item.id == lot_id), None)
    if lot is None:
        return None
    for when in _days_from(lot.occurred_on, releases, lot.key):
        blocked = release_blocking_reversal(*_up_to(when, lots, releases), lot_id)
        if blocked > 0:
            return blocked, when
    return None


def release_blocking_reversal(
    lots: Iterable[CustodyLot], releases: Iterable[CustodyRelease], lot_id: str
) -> Decimal:
    """Quanto precisa ser revogado antes de estornar a entrega; zero quando o estorno é possível.

    Bloqueiam as liberações que citam a entrega e a parte das demais que ficaria sem entrega que a
    cubra. Fórmula: max(liberado citando a entrega, descoberto sem a entrega - descoberto hoje).
    A conciliação aberta de outra entrega não conta aqui: o produto dela continua no armazém.
    """
    everything = [CustodyLot(lot.id, lot.key, lot.accepted, lot.occurred_on) for lot in lots]
    releases = list(releases)
    lot = next((item for item in everything if item.id == lot_id), None)
    if lot is None:
        return ZERO
    others = [item for item in everything if item.id != lot_id]
    now = allocate_releases(everything, releases).uncovered.get(lot.key, ZERO)
    after = allocate_releases(others, releases).uncovered.get(lot.key, ZERO)
    tied = sum((release.quantity for release in releases if release.lot_id == lot_id), ZERO)
    return max(tied, after - now)
