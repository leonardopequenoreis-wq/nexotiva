# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0
"""Histórico de um registro entre estações: qual versão já inclui qual (R19)."""

import json
from types import SimpleNamespace

import pytest

from coopera.application.sync.entity_history import EntityHistory, Relation

HUB, A, B = "sede", "a", "b"
ROOT = (1, "raiz")


def _edit(origin, revision, base, name):
    return SimpleNamespace(
        event_id=f"evento-{revision[1]}", origin_device_id=origin, operation="UPDATE", new_version=revision[0], new_state_hash=revision[1],
        base_version=base[0], base_state_hash=base[1], resolution_metadata_json=None, payload={"name": name},
    )


def _decision(origin, revision, sides, name):
    event = _edit(origin, revision, sides[0], name)
    event.operation = "RESOLUTION_UPDATE"
    event.resolution_metadata_json = json.dumps(
        {"resolved_predecessors": [{"entity_version": version, "state_hash": digest} for version, digest in sides]}
    )
    return event


def _history(events, current, hub=HUB):
    return EntityHistory(events, hub_id=hub, current=current, current_payload={"name": "atual"})


S1, A1, R, RA = (2, "s1"), (2, "a1"), (3, "r"), (3, "ra")
SIDES = [_edit(HUB, S1, ROOT, "sede"), _edit(A, A1, ROOT, "a")]


def test_two_edits_that_did_not_see_each_other_are_a_conflict():
    assert _history(SIDES, S1).compare(A1) is Relation.CONCURRENT
    assert _history(SIDES, A1).compare(S1) is Relation.CONCURRENT


def test_the_decision_includes_both_sides():
    events = [*SIDES, _decision(HUB, R, (S1, A1), "sede")]
    for side in (S1, A1, ROOT):
        assert _history(events, side).compare(R) is Relation.ADVANCES
        assert _history(events, R).compare(side) is Relation.COVERED


def test_between_two_decisions_on_the_same_edits_the_hub_wins_everywhere():
    events = [*SIDES, _decision(HUB, R, (S1, A1), "sede"), _decision(A, RA, (A1, S1), "a")]
    assert _history(events, RA).compare(R) is Relation.ADVANCES
    assert _history(events, R).compare(RA) is Relation.COVERED


def test_an_edit_the_hub_did_not_see_is_never_dropped():
    events = [*SIDES, _decision(HUB, R, (S1, A1), "sede"), _edit(A, (3, "a2"), A1, "a de novo")]
    assert _history(events, R).compare((3, "a2")) is Relation.CONCURRENT
    assert _history(events, (3, "a2")).compare(R) is Relation.CONCURRENT


def test_a_correction_made_after_the_decision_of_the_hub_is_a_new_question():
    """Sede decidiu 150 e o posto 100; o posto corrige a descrição: os 150 não caem em silêncio."""
    events = [*SIDES, _decision(HUB, R, (S1, A1), "150"), _decision(A, RA, (A1, S1), "100"), _edit(A, (4, "a4"), RA, "100b")]
    assert _history(events, R).compare((4, "a4")) is Relation.CONCURRENT
    assert _history(events, (4, "a4")).compare(R) is Relation.CONCURRENT


def test_the_same_choice_on_both_sides_is_not_asked_again():
    events = [*SIDES, _decision(HUB, R, (S1, A1), "a"), _decision(A, RA, (A1, S1), "a"), _edit(A, (4, "a4"), RA, "a2")]
    assert _history(events, R).compare((4, "a4")) is Relation.ADVANCES


def test_a_decision_made_after_seeing_the_one_of_the_hub_stands():
    """O posto viu a decisão da Sede e decidiu por cima: a Sede recebe, em vez de cada um ficar com a sua."""
    later = _decision(A, (4, "ra"), (R, A1), "a")
    events = [*SIDES, _decision(HUB, R, (S1, A1), "sede"), later]
    assert _history(events, R).compare((4, "ra")) is Relation.ADVANCES
    assert _history(events, (4, "ra")).compare(R) is Relation.COVERED


def test_the_same_state_reached_by_two_decisions_keeps_both_histories():
    b1 = _edit(B, (2, "b1"), ROOT, "b")
    chosen = (3, "igual")
    events = [*SIDES, b1, _decision(A, chosen, (S1, A1), "sede"), _decision(B, chosen, (S1, (2, "b1")), "sede")]
    for order in (events, events[::-1]):
        assert _history(order, chosen).compare(A1) is Relation.COVERED
        assert _history(order, chosen).compare((2, "b1")) is Relation.COVERED


def test_two_stations_deciding_differently_without_the_hub_is_a_question():
    events = [*SIDES, _decision(A, RA, (A1, S1), "a"), _decision(B, (3, "rb"), (S1, A1), "sede")]
    assert _history(events, RA).compare((3, "rb")) is Relation.CONCURRENT


def test_the_same_current_content_is_joined_without_asking():
    events = [_edit(A, A1, ROOT, "igual"), _edit(B, (2, "b1"), ROOT, "igual")]
    winner, loser = max(A1, (2, "b1")), min(A1, (2, "b1"))
    assert _history(events, loser).compare(winner) is Relation.ADVANCES
    assert _history(events, winner).compare(loser) is Relation.COVERED
    after = _edit(B, (3, "b2"), (2, "b1"), "depois")
    assert _history([*events, after], A1).compare((3, "b2")) is Relation.CONCURRENT
    events[1].resolution_event_id = events[0].event_id  # esta estação já juntou as duas
    assert _history([*events, after], A1).compare((3, "b2")) is Relation.ADVANCES


@pytest.mark.parametrize(("hub_path", "post_path"), [
    (("120", "100"), ("100", "120")), (("90", "100"), ("100", "120")), (("150", "100"), ("100", "120")),
])
def test_passing_by_the_same_value_is_not_an_agreement(hub_path, post_path):
    events = []
    for origin, path in ((HUB, hub_path), (A, post_path)):
        events += [_edit(origin, (2, f"{origin}1"), ROOT, path[0]), _edit(origin, (3, f"{origin}2"), (2, f"{origin}1"), path[1])]
    assert _history(events, (3, "sede2")).compare((3, "a2")) is Relation.CONCURRENT
    assert _history(events, (3, "a2")).compare((3, "sede2")) is Relation.CONCURRENT


def test_going_back_to_an_old_content_is_a_change():
    """``A`` mudou e voltou atrás: a versão antiga é anterior, e não igual por acaso."""
    events = [_edit(HUB, ROOT, (0, "nada"), "x"), _edit(A, A1, ROOT, "y"), _edit(A, (3, "volta"), A1, "x"), SIDES[0]]
    assert _history(events, S1).compare((3, "volta")) is Relation.CONCURRENT


def test_an_unknown_version_counts_as_a_change():
    history = _history([_edit(A, (6, "a6"), (5, "desconhecida"), "a")], (4, "s4"))
    assert history.compare((6, "a6")) is Relation.CONCURRENT
    assert not history.knows((5, "desconhecida")) and history.knows((4, "s4"))
