# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ponto 4 do juiz na etapa 5 (24/12/2026): uma estação terminava com outro valor, sem aviso.

Cada estação decide com o que já recebeu, e a ordem dos pacotes mudava a resposta. A Sede passa a informar a
versão que ficou valendo nos registros com mudanças paralelas, e o posto a segue quando ela já conhecia tudo
o que há aqui.
"""

from __future__ import annotations

import json
import random
import sqlite3
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from functools import partial
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from coopera.application import member_service
from coopera.application.dtos import (
    BuyerCreateDTO,
    InventoryMovementCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
)
from coopera.application.sync import management_service as management
from coopera.application.sync.contracts import SyncHubViewV1
from coopera.application.sync.entity_history import EntityHistory, Relation
from coopera.application.sync.hub_view import hub_view_for
from coopera.application.sync.reconciliation_service import SyncReconciliationService
from coopera.config import config
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import BuyerType, MovementType, PaymentMethod, PaymentStatus
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SyncEventModel,
    SyncInboxEventModel,
)
from coopera.presentation.app import build_application_services
from coopera.presentation.views.sync_view import SyncView
from tests.integration.test_receiving_stock_between_stations import (
    _assert_stock_follows_deliveries,
    _check,
    _deliveries,
    _picture,
    _reverse,
    _settle,
)
from tests.integration.test_stage4_sync_r7 import (  # noqa: F401
    KEEP_LOCAL,
    KEEP_REMOTE,
    Station,
    _copy,
    _dropped_without_asking,
    net,
)


def _value(station) -> str:
    return station.people()["Maria"][0]


def _followed(station) -> int:
    station.session.expire_all()
    return sum("sync_hub_version_followed" in str(details) for details in station.session.scalars(
        select(AuditLogModel.details_json).where(AuditLogModel.entity_name == "Member")))


@pytest.fixture
def apart(net, monkeypatch):  # noqa: F811
    """A Sede decidiu o conflito; o posto A recebeu a decisão, julgou-a incluída na dele e ficou com o próprio valor."""
    hub, a, b = net
    a.move(hub.shared, "de A")
    hub.move(hub.shared, "da Sede")
    a.send(hub)
    hub.resolve(KEEP_LOCAL)
    with monkeypatch.context() as patch:
        patch.setattr(EntityHistory, "compare", lambda *_a, **_k: Relation.COVERED)
        patch.setattr(SyncReconciliationService, "follow_hub", lambda *_a, **_k: 0)
        hub.send(a)
    assert (_value(hub), _value(a)) == ("da Sede", "de A") and not hub.pending(a) and not a.pending(hub)
    return hub, a, b


def test_the_next_package_from_the_hub_brings_the_station_back(apart):
    hub, a, _b = apart
    hub.member("Outra pessoa")
    assert hub.send(a).followed_hub == 1
    assert a.people() == hub.people() and _followed(a) == 1
    # Já igual: nada a seguir, nem linha nova na auditoria.
    assert hub.send(a).followed_hub == 0 and _followed(a) == 1
    # A mudança seguinte parte da versão da Sede e entra lá sem pergunta.
    a.move(hub.shared, "de A de novo")
    assert a.send(hub).conflict_count == 0 and _value(hub) == "de A de novo"


def test_the_receipt_of_the_hub_is_enough(apart):
    """Quando a última mudança é do posto, a Sede não tem pacote a mandar: a resposta vai no comprovante."""
    hub, a, _b = apart
    a.member("Outra pessoa")
    a.send(hub)
    assert a.people() == hub.people() and not hub.pending(a)


def test_a_package_without_news_also_brings_the_station_back(apart):
    hub, a, _b = apart
    path, sent = hub.export(a)
    assert sent.events_count == 0
    assert a.load(hub, path).followed_hub == 1 and _value(a) == _value(hub)


def test_a_change_the_hub_has_not_seen_is_never_replaced(apart):
    hub, a, _b = apart
    a.move(hub.shared, "novidade de A")
    hub.member("Outra pessoa")
    assert hub.send(a).followed_hub == 0 and _value(a) == "novidade de A"
    a.send(hub)
    while hub.conflicts():
        hub.resolve(KEEP_REMOTE)
    hub.send(a)
    assert _value(a) == _value(hub) == "novidade de A"


def test_an_old_package_does_not_bring_back_an_old_version(apart):
    """Pacote guardado e importado depois de um mais novo: a lista dele não traz o que já chegou."""
    hub, a, _b = apart
    old, _sent = hub.export(a)
    hub.move(hub.shared, "mais nova")
    hub.send(a)
    newest = _value(a)
    assert a.load(hub, old).followed_hub == 0 and _value(a) == newest == "mais nova"


def _back_in_time(station, copy, file) -> None:
    """O arquivo da base volta por fora do programa: os números seguintes se repetem."""
    station.session.rollback()
    station.session.expire_all()
    station.session.get_bind().dispose()
    _copy(copy, file)


def test_a_station_put_back_in_time_keeps_what_the_hub_never_saw(net, tmp_path):  # noqa: F811
    """O número já foi decidido na Sede, mas era outro lançamento."""
    hub, a, _b = net
    file = a.session.get_bind().url.database
    a.session.commit()
    _copy(file, tmp_path / "antes.sqlite")
    a.move(hub.shared, "de A")
    hub.move(hub.shared, "da Sede")
    a.send(hub)
    hub.resolve(KEEP_LOCAL)
    _back_in_time(a, tmp_path / "antes.sqlite", file)
    hub.send(a)
    a.move(hub.shared, "nova de A")
    hub.member("Outra pessoa")
    assert hub.send(a).followed_hub == 0 and _value(a) == "nova de A"


def test_the_receipt_of_a_hub_put_back_in_time_does_not_undo_its_own_change(apart, tmp_path):
    hub, a, _b = apart
    hub.send(a)
    file = DatabaseManager.get_active_db_path()
    hub.session.commit()
    _copy(file, tmp_path / "antes.sqlite")
    hub.move(hub.shared, "última da Sede")
    hub.send(a)
    assert _value(a) == "última da Sede"
    _back_in_time(hub, tmp_path / "antes.sqlite", file)
    hub.member("Outra pessoa")
    a.member("Mais uma")
    a.send(hub)
    assert _value(a) == "última da Sede"


def test_a_record_created_twice_is_also_listed(net, monkeypatch):  # noqa: F811
    hub, a, _b = net
    same_id = str(uuid4())
    for station, community in ((a, "de A"), (hub, "da Sede")):
        with monkeypatch.context() as patch:
            patch.setattr(member_service, "Member", partial(member_service.Member, id=same_id))
            assert station.member("Repetida", community) == same_id
    a.send(hub)
    hub.resolve(KEEP_LOCAL)
    with hub.here():
        assert f"Member:{same_id}" in hub_view_for(hub.session, a.id).records


def test_a_question_still_open_here_waits_for_the_person(net):  # noqa: F811
    hub, a, b = net
    for station, value in ((a, "de A"), (b, "de B"), (hub, "da Sede")):
        station.move(hub.shared, value)
    a.send(hub)
    hub.resolve(KEEP_LOCAL)
    hub.send(b)
    assert b.conflicts() == 1 and _value(b) == "de B"


def test_nothing_is_followed_while_a_change_waits_here(apart):
    """A Sede já decidiu tudo o que há aqui, mas um dos lançamentos ainda espera a pessoa nesta estação."""
    hub, a, _b = apart
    with hub.here():
        view = hub_view_for(hub.session, a.id)
    row = a.session.scalar(select(SyncInboxEventModel).where(
        SyncInboxEventModel.origin_device_id == hub.id, SyncInboxEventModel.entity_id == hub.shared,
    ).order_by(SyncInboxEventModel.sequence.desc()))
    decided = row.status
    for status, followed in (("RECEIVED", 0), ("PENDING_DEPENDENCY", 0), (decided, 1)):
        row.status = status
        a.session.commit()
        with a.here():
            assert SyncReconciliationService(a.session).follow_hub(view, peer_id=hub.id) == followed
    assert _value(a) == _value(hub)


def test_a_version_refused_here_is_not_followed_and_is_logged(apart, caplog):
    hub, a, _b = apart
    with hub.here():
        view = hub_view_for(hub.session, a.id)
    row = a.session.scalar(select(SyncInboxEventModel).where(
        SyncInboxEventModel.event_id == view.records[f"Member:{hub.shared}"][0]))
    row.status, row.rejection_code = "REJECTED", "DOMAIN_INVARIANT_VIOLATION"
    a.session.commit()
    with a.here(), caplog.at_level("WARNING"):
        assert SyncReconciliationService(a.session).follow_hub(view, peer_id=hub.id) == 0
    assert _value(a) == "de A" and "foi recusada aqui (DOMAIN_INVARIANT_VIOLATION)" in caplog.text


def test_what_the_hub_refused_from_the_station_is_not_erased_there(apart):
    hub, a, _b = apart
    row = hub.session.scalar(select(SyncInboxEventModel).where(
        SyncInboxEventModel.origin_device_id == a.id, SyncInboxEventModel.entity_id == hub.shared))
    row.status, row.rejection_code = "REJECTED", "DOMAIN_INVARIANT_VIOLATION"
    hub.session.commit()
    hub.member("Outra pessoa")
    assert hub.send(a).followed_hub == 0 and _value(a) == "de A"


def test_only_records_changed_in_parallel_are_listed(net):  # noqa: F811
    """Sem mudanças paralelas, o pacote continua no formato que toda versão lê."""
    hub, a, _b = net
    a.move(hub.shared, "de A")
    a.send(hub)
    hub.move(hub.shared, "da Sede")
    with hub.here():
        assert hub_view_for(hub.session, a.id) is None
    hub.send(a)
    a.move(hub.shared, "x")
    hub.move(hub.shared, "y")
    other = a.member("Sem disputa")
    a.send(hub)
    hub.resolve(KEEP_REMOTE)
    with hub.here():
        view = hub_view_for(hub.session, a.id)
        head = hub.session.scalar(select(SyncEventModel).where(
            SyncEventModel.entity_id == hub.shared).order_by(SyncEventModel.sequence.desc()))
        events = {event_id for model in (SyncEventModel, SyncInboxEventModel) for event_id in hub.session.scalars(
            select(model.event_id).where(model.entity_id == hub.shared))}
    assert list(view.records) == [f"Member:{hub.shared}"] and f"Member:{other}" not in view.records
    listed = view.records[f"Member:{hub.shared}"]
    assert listed[0] == head.event_id and set(listed) == events and len(listed) == len(events)


def test_a_station_never_tells_the_hub_what_to_keep(apart):
    hub, a, _b = apart
    with a.here():
        assert hub_view_for(a.session, hub.id) is None
    event = a.session.scalar(select(SyncEventModel).where(SyncEventModel.origin_device_id == a.id))
    with hub.here():
        known = {event_id for model in (SyncEventModel, SyncInboxEventModel) for event_id in hub.session.scalars(
            select(model.event_id).where(model.entity_id == hub.shared))}
        forged = SyncHubViewV1({f"Member:{hub.shared}": (event.event_id, *known)})
        assert SyncReconciliationService(hub.session).follow_hub(forged, peer_id=a.id) == 0
    assert _value(hub) == "da Sede"


@pytest.mark.parametrize("bad", [
    [], "x", {"m": []}, {"m": "e"}, {"m": [1]}, {"m": [""]}, {"m": [None]}, {"m": {"e": 1}},
])
def test_an_invalid_list_is_refused(bad):
    with pytest.raises(ValidationError, match="lista inválida"):
        SyncHubViewV1.from_dict(bad)


def test_the_list_survives_the_file():
    view = SyncHubViewV1({"Member:m": ("e", "f")})
    assert SyncHubViewV1.from_dict(json.loads(json.dumps(view.to_dict()))) == view
    assert SyncHubViewV1.from_dict(None) is None


def test_the_person_is_told():
    assert SyncView._followed_hub_note(0) == ""
    assert "1 registro passou a mostrar a versão que ficou valendo" in SyncView._followed_hub_note(1)
    assert "2 registros passaram a mostrar" in SyncView._followed_hub_note(2)


@contextmanager
def _services(station):
    """Os serviços do programa gravando na base desta estação."""
    factory = sessionmaker(
        bind=station.session.get_bind(), autoflush=False, autocommit=False, expire_on_commit=False)
    station.session.rollback()
    with station.here(), pytest.MonkeyPatch.context() as patch:
        patch.setattr(DatabaseManager, "_session_factory", factory)
        yield build_application_services()
    station.session.expire_all()


@contextmanager
def _keeping_its_own(monkeypatch):
    """Quem importa aqui dentro julga tudo o que chega como já incluído, e não segue a Sede."""
    with monkeypatch.context() as patch:
        patch.setattr(EntityHistory, "compare", lambda *_a, **_k: Relation.COVERED)
        patch.setattr(SyncReconciliationService, "follow_hub", lambda *_a, **_k: 0)
        yield


@pytest.mark.parametrize(("at_hub", "at_post"), [(8, 10), (10, 8), (0, 10), (10, 0)])
@pytest.mark.parametrize("reversed_at_hub", [False, True])
def test_the_stock_follows_the_delivery_that_is_in_force(net, monkeypatch, at_hub, at_post, reversed_at_hub):  # noqa: F811
    hub, a, _b = net
    [receipt] = _deliveries(net)
    _check(a, receipt, at_post)
    _check(hub, receipt, at_hub)
    a.send(hub)
    hub.resolve(KEEP_LOCAL)
    if reversed_at_hub and at_hub:
        _reverse(hub, receipt)
    with _keeping_its_own(monkeypatch):
        hub.send(a)
    assert _picture(a) != _picture(hub)
    hub.member("Outra pessoa")
    assert hub.send(a).followed_hub == 1
    _settle(net, lambda _station: KEEP_LOCAL)
    _assert_stock_follows_deliveries(net)


def test_payments_in_two_stations_never_change_the_sale(net):  # noqa: F811
    """As baixas formam um livro à parte: ficam as duas, a venda não muda, e não há versão a seguir."""
    hub, a, _b = net
    with _services(hub) as services:
        product = services.product_service.create_product(ProductCreateDTO(name="Cacau", default_unit="kg"))
        services.inventory_service.register_movement(InventoryMovementCreateDTO(
            product_id=product.id, movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT, quantity=Decimal(100),
            unit="kg",
        ))
        buyer = services.buyer_service.create_buyer(BuyerCreateDTO(name="Mercado", buyer_type=BuyerType.MERCADO))
        sale = services.sale_service.create_sale(SaleCreateDTO(
            buyer_id=buyer.id, sale_date=date.today(), payment_status=PaymentStatus.PENDING,
            items=[SaleItemCreateDTO(product_id=product.id, quantity=Decimal(10), unit="kg", unit_price=Decimal(5))],
        )).id
    hub.send(a)
    for station, amount in ((a, 50), (hub, 50)):
        with _services(station) as services:
            services.sale_service.register_sale_payment(
                sale, payment_method=PaymentMethod.PIX, received_amount=Decimal(amount))
    for sender, receiver in ((a, hub), (hub, a)):
        assert sender.send(receiver).conflict_count == 0
    with hub.here():
        assert hub_view_for(hub.session, a.id) is None

    def picture(station):
        with _services(station) as services:
            ledger = services.sale_service.get_payment_ledger(sale)
            current = services.sale_service.get_sale(sale)
        return (current.total_amount, current.payment_status, ledger.received_amount, ledger.overpaid_amount,
                sorted(entry.amount for entry in ledger.entries))

    assert picture(a) == picture(hub)
    assert picture(hub)[2:] == (Decimal("100.00"), Decimal("50.00"), [Decimal("50.00"), Decimal("50.00")])


@pytest.fixture
def four(db_session, tmp_path, monkeypatch):
    """Sede e postos A e C trabalhando; o posto B entra depois das primeiras mudanças."""
    QApplication.instance() or QApplication([])
    hub = Station(config.sync.device_id, db_session, monkeypatch, tmp_path)
    engines, posts = [], []
    for name in ("estacao-posto-a-0001", "estacao-posto-b-0001", "estacao-posto-c-0001"):
        path = tmp_path / f"{name}.sqlite"
        src, dst = sqlite3.connect(DatabaseManager.get_active_db_path()), sqlite3.connect(path)
        src.backup(dst)
        src.close()
        dst.close()
        engines.append(create_engine(f"sqlite:///{path.as_posix()}"))
        posts.append(Station(name, Session(engines[-1]), monkeypatch, tmp_path))
    hub.sync.activate_local_generation()
    hub.shared, hub.second = hub.member("Maria"), hub.member("Jose")

    def join(post):
        issued = hub.sync.export_join_package(
            spoke_device_id=post.id, spoke_device_name=post.id[8:15], hub_device_name="Sede",
            output_path=tmp_path / f"{post.id}.coopera-join",
        )
        with post.here():
            post.sync.import_join_package(package_path=issued.package_path, join_code=issued.join_code)

    for post in posts:
        join(post)
    yield hub, *posts
    for post, engine in zip(posts, engines, strict=True):
        post.session.close()
        engine.dispose()


# Sorteios em que uma estação terminava diferente antes desta correção.
@pytest.mark.parametrize(("seed", "limit", "silent"), [(103, 3, True), (108, 3, True), (110, 3, True), (105, 1, False)])
def test_four_stations_with_partial_packages_end_equal(four, monkeypatch, seed, limit, silent):
    monkeypatch.setattr(management, "MAX_PACKAGE_EVENTS", limit)
    rng = random.Random(seed)  # noqa: S311 (sorteio repetível do teste)
    hub, a, b, c = four
    records = [hub.shared, hub.second]

    def work(stations, routes, steps):
        for step in range(steps):
            station, action = rng.choice(stations), rng.random()
            if action < 0.5:
                station.move(rng.choice(records), rng.choice(["x", "y", f"p{step}"]))
            elif action < 0.55:
                station.member(f"P{station.id[-6]}{len(stations)}{step}")
            elif action < 0.9:
                sender, receiver = rng.choice(routes)
                path, _sent = sender.export(receiver)
                receiver.load(sender, path)
            elif station.conflicts():
                station.resolve(rng.choice([KEEP_LOCAL, KEEP_REMOTE]))

    early = [(a, hub), (c, hub), (hub, a), (hub, c)]
    work([hub, a, c], early, 18)
    work([hub, a, c] if silent else [hub, a, c, b], [*early, (hub, b), *([] if silent else [(b, hub)])], 30)
    stations = (hub, a, b, c)
    routes = [(a, hub), (c, hub), (b, hub), (hub, a), (hub, b), (hub, c)]
    for _round in range(60):
        for sender, receiver in routes:
            if sender.pending(receiver):
                sender.send(receiver)
            if silent and receiver is b:
                continue
            while receiver.conflicts():
                receiver.resolve(rng.choice([KEEP_LOCAL, KEEP_REMOTE]))
        if not any(s.pending(r) for s, r in routes) and not any(s.waiting() or s.conflicts() for s in stations):
            break
    else:
        raise AssertionError("as trocas não terminam")
    # Conteúdo e número da versão: a mesma em todas.
    assert hub.people() == a.people() == b.people() == c.people()
    assert [_dropped_without_asking(stations, record) for record in records] == [[], []]
