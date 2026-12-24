# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""S-21 do exame duplo-cego (24/12/2026): o posto que entra na rede depois de a Sede juntar versões iguais.

Ele recebe o retrato da Sede sem o histórico. Quando o outro posto mudava o registro de novo, a partir da versão
igual que só a Sede conhecia, o posto novo abria um conflito falso ou ficava esperando, com o dado velho.
"""

from __future__ import annotations

import os
import random
import sqlite3

import pytest
from PySide6.QtWidgets import QApplication
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from coopera.application.sync import management_service as management
from coopera.config import config
from coopera.infrastructure.database.connection import DatabaseManager
from tests.integration.test_stage4_sync_r7 import (
    KEEP_LOCAL,
    KEEP_REMOTE,
    Station,
    _dropped_without_asking,
    _exchange,
)

SEEDS = range(int(os.environ.get("LATE_FROM", "0")), int(os.environ.get("LATE_TO", "8")))


@pytest.fixture
def lab(db_session, tmp_path, monkeypatch):
    """Sede e posto A trabalhando; ``join(b)`` traz o posto B quando o teste quiser."""
    QApplication.instance() or QApplication([])
    hub = Station(config.sync.device_id, db_session, monkeypatch, tmp_path)
    engines, posts = [], []
    for name in ("estacao-posto-a-0001", "estacao-posto-b-0001"):
        path = tmp_path / f"{name}.sqlite"
        src, dst = sqlite3.connect(DatabaseManager.get_active_db_path()), sqlite3.connect(path)
        src.backup(dst)
        src.close()
        dst.close()
        engines.append(create_engine(f"sqlite:///{path.as_posix()}"))
        posts.append(Station(name, Session(engines[-1]), monkeypatch, tmp_path))
    hub.sync.activate_local_generation()
    hub.shared = hub.member("Maria")

    def join(post):
        issued = hub.sync.export_join_package(
            spoke_device_id=post.id, spoke_device_name=post.id[8:15], hub_device_name="Sede",
            output_path=tmp_path / f"{post.id}.coopera-join",
        )
        with post.here():
            post.sync.import_join_package(package_path=issued.package_path, join_code=issued.join_code)

    join(posts[0])
    yield hub, *posts, join
    for post, engine in zip(posts, engines, strict=True):
        post.session.close()
        engine.dispose()


@pytest.mark.parametrize("then", ["A", "Sede", "A e Sede"])
@pytest.mark.parametrize(("of_a", "of_hub"), [(1, 1), (2, 1), (1, 2), (3, 1), (2, 2)])
def test_the_new_station_follows_a_change_made_over_an_equal_version(lab, of_a, of_hub, then):
    hub, a, b, join = lab
    for station, steps in ((a, of_a), (hub, of_hub)):
        for step in range(steps):
            station.move(hub.shared, "100" if step == steps - 1 else f"{station.id[-6:]}{step}")
    a.send(hub)
    assert hub.conflicts() == 0
    join(b)
    if "A" in then:
        a.move(hub.shared, "120")
        a.send(hub)
    if "Sede" in then:
        hub.move(hub.shared, "130")
    received = hub.send(b)
    assert (received.conflict_count, received.rejected_count, b.conflicts(), b.waiting()) == (0, 0, 0, 0)
    assert b.people() == hub.people()


def test_what_the_new_station_changed_itself_is_still_asked(lab):
    hub, a, b, join = lab
    a.move(hub.shared, "100")
    hub.move(hub.shared, "100")
    a.send(hub)
    join(b)
    b.move(hub.shared, "de B")
    a.move(hub.shared, "120")
    a.send(hub)
    hub.send(b)
    assert b.conflicts() == 1 and b.people()["Maria"][0] == "de B"


@pytest.mark.parametrize("limit", [2000, 3])
@pytest.mark.parametrize("seed", SEEDS)
def test_random_exchanges_with_a_late_station_end_equal_and_drop_nothing(lab, monkeypatch, seed, limit):
    monkeypatch.setattr(management, "MAX_PACKAGE_EVENTS", limit)
    rng = random.Random(seed)  # noqa: S311 (sorteio repetível do teste)
    hub, a, b, join = lab

    def work(stations, routes, steps):
        for step in range(steps):
            station, action = rng.choice(stations), rng.random()
            if action < 0.5:
                station.move(hub.shared, rng.choice(["x", "y", f"passo {step}"]))
            elif action < 0.6:
                station.member(f"Pessoa {len(stations)} {step}")
            elif action < 0.9:
                sender, receiver = rng.choice(routes)
                path, _sent = sender.export(receiver)
                receiver.load(sender, path)
            elif station.conflicts():
                station.resolve(rng.choice([KEEP_LOCAL, KEEP_REMOTE]))

    routes = [(a, hub), (hub, a)]
    work([hub, a], routes, 12)
    while hub.conflicts():
        hub.resolve(rng.choice([KEEP_LOCAL, KEEP_REMOTE]))
    join(b)
    net, routes = (hub, a, b), [(a, hub), (b, hub), *routes, (hub, b)]
    work(net, routes, 24)
    _exchange(net, routes, lambda _s: rng.choice([KEEP_LOCAL, KEEP_REMOTE]), rounds=25)
    contents = [{name: community for name, (community, _version) in station.people().items()} for station in net]
    assert contents[0] == contents[1] == contents[2]
    assert _dropped_without_asking(net, hub.shared) == []
    hub.move(hub.shared, "fim")
    assert _exchange(net, routes, lambda _s: KEEP_LOCAL) == 0
    assert hub.people() == a.people() == b.people()
