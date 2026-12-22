# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regras puras do saldo em custódia por cooperado (``domain/custody.py``)."""

import random
from datetime import date, timedelta
from decimal import Decimal

from coopera.domain.custody import (
    CustodyLot,
    CustodyRelease,
    allocate_releases,
    custody_key,
    releasable,
    release_blocking_reversal,
)

ANA = custody_key("ana", "castanha", "kg")
BETO = custody_key("beto", "castanha", "kg")
DAY = date(2026, 12, 1)


def lot(name, quantity, key=ANA, day=0, suspended=False):
    return CustodyLot(name, key, Decimal(quantity), DAY + timedelta(days=day), suspended)


def release(quantity, key=ANA, lot_id=None):
    return CustodyRelease(key, Decimal(quantity), lot_id)


def test_key_ignores_case_and_spaces_of_the_unit_only():
    assert custody_key("ana", "castanha", " KG ") == ANA
    assert custody_key("ana", "castanha", "saca") != ANA


def test_oldest_lot_leaves_first_and_cited_lot_leaves_itself():
    lots = [lot("nova", "40", day=5), lot("velha", "30")]
    assert allocate_releases(lots, [release("35")]).by_lot == {"velha": Decimal(30), "nova": Decimal(5)}
    assert allocate_releases(lots, [release("35", lot_id="nova")]).by_lot == {"velha": 0, "nova": Decimal(35)}


def test_what_no_delivery_covers_is_reported_and_never_charged_to_someone_else():
    result = allocate_releases([lot("a", "10"), lot("b", "90", BETO)], [release("70")])
    assert result.by_lot == {"a": Decimal(10), "b": 0}
    assert result.uncovered == {ANA: Decimal(60)}


def test_releasable_uses_only_the_member_and_the_cited_delivery():
    lots = [lot("a", "10"), lot("b", "90", BETO), lot("c", "5", day=1)]
    assert releasable(lots, [], ANA) == 15
    assert releasable(lots, [], ANA, "a") == 10
    assert releasable(lots, [release("12")], ANA, "a") == 3  # o total do cooperado também limita
    assert releasable(lots, [release("4", lot_id="a")], ANA, "a") == 6
    assert releasable(lots, [], ANA, "b") == 0  # entrega de outra pessoa
    assert releasable(lots, [release("70")], ANA) == 0  # base antiga com liberação a mais


def test_suspended_delivery_cannot_be_released():
    lots = [lot("a", "10", suspended=True), lot("b", "5")]
    assert releasable(lots, [], ANA) == 5
    assert releasable(lots, [], ANA, "a") == 0


def test_reversal_is_blocked_only_by_what_depends_on_the_delivery():
    lots = [lot("a", "30"), lot("b", "50", day=1), lot("x", "500", BETO)]
    assert release_blocking_reversal(lots, [], "a") == 0
    assert release_blocking_reversal(lots, [release("50")], "a") == 0
    assert release_blocking_reversal(lots, [release("51")], "a") == 1
    assert release_blocking_reversal(lots, [release("5", lot_id="a")], "a") == 5
    assert release_blocking_reversal(lots, [release("80")], "x") == 0
    assert release_blocking_reversal(lots, [release("80")], "ausente") == 0


def test_a_duplicate_under_review_can_still_be_reversed():
    lots = [lot("a", "30", suspended=True), lot("b", "30", suspended=True)]
    assert release_blocking_reversal(lots, [release("30")], "b") == 0


def test_no_sequence_of_allowed_operations_makes_custody_negative():
    """Liberar, revogar e estornar em ordem aleatória: o saldo bate e nunca fica abaixo de zero."""
    rng = random.Random(20261222)  # noqa: S311 - sequência de teste repetível
    for _ in range(150):
        lots, releases = [], []
        for step in range(25):
            action = rng.choice(["entrega", "libera", "revoga", "estorna"])
            key = rng.choice([ANA, BETO])
            if action == "entrega":
                lots.append(lot(f"l{step}", rng.randint(1, 50), key, rng.randint(0, 9)))
            elif action == "libera":
                cited = rng.choice([None, *(item.id for item in lots if item.key == key)])
                quantity = Decimal(rng.randint(1, 60))
                if quantity <= releasable(lots, releases, key, cited):
                    releases.append(CustodyRelease(key, quantity, cited))
            elif action == "revoga" and releases:
                releases.pop(rng.randrange(len(releases)))
            elif action == "estorna" and lots:
                target = rng.choice(lots)
                if release_blocking_reversal(lots, releases, target.id) == 0:
                    lots.remove(target)
            result = allocate_releases(lots, releases)
            assert result.uncovered == {}
            for owner in (ANA, BETO):
                accepted = sum(item.accepted for item in lots if item.key == owner)
                assert releasable(lots, releases, owner) == accepted - sum(
                    item.quantity for item in releases if item.key == owner
                )
