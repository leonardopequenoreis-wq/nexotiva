# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Etapa 4 da revisão de 23/12/2026: sincronização com mais de duas estações.

R19: a Sede repassa a uma estação o que recebeu das outras.
R20: a exportação avisa quando sobrou fila.
R34: resolver um conflito não tira da estação a venda que ela mesma registrou.
R39: as telas de sincronização não mostram nomes internos nem números crus.
"""

from __future__ import annotations

import json
import os
import random
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from coopera.application.dtos import (  # noqa: E402
    BuyerCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    MemberUpdateDTO,
    ProductCreateDTO,
    ProductUpdateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
)
from coopera.application.member_service import MemberService  # noqa: E402
from coopera.application.product_service import ProductService  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.application.sync import management_service as management  # noqa: E402
from coopera.application.sync import reconciliation_service as reconciliation  # noqa: E402
from coopera.application.sync.batch_export_service import SyncBatchExportService  # noqa: E402
from coopera.application.sync.entity_history import EntityHistory  # noqa: E402
from coopera.application.sync.keystore import FakeSecureChannelKeyStore  # noqa: E402
from coopera.application.sync.local_mutation_coordinator import extract_entity_dict  # noqa: E402
from coopera.application.sync.management_service import (  # noqa: E402
    SyncConflictDTO,
    SyncManagementService,
)
from coopera.application.sync.reconciliation_service import SyncReconciliationService  # noqa: E402
from coopera.config import config  # noqa: E402
from coopera.domain.exceptions import SyncCausalError, ValidationError  # noqa: E402
from coopera.domain.value_objects import (  # noqa: E402
    BuyerType,
    MovementType,
    SaleStatus,
    SyncOperation,
    SyncResolutionStrategy,
)
from coopera.infrastructure.database.connection import DatabaseManager  # noqa: E402
from coopera.infrastructure.database.models import (  # noqa: E402
    AuditLogModel,
    MemberModel,
    ProductModel,
    SaleModel,
    SyncDatasetMetadataModel,
    SyncEntityHeadModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncInboxEventModel,
    SyncOriginStateModel,
    SyncPeerStreamCheckpointModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository  # noqa: E402
from coopera.infrastructure.repositories.member_repo import MemberRepository  # noqa: E402
from coopera.infrastructure.repositories.product_repo import ProductRepository  # noqa: E402
from coopera.presentation.views import sync_view as screen  # noqa: E402

KEEP_LOCAL, KEEP_REMOTE = SyncResolutionStrategy.KEEP_LOCAL, SyncResolutionStrategy.KEEP_REMOTE


class Station:
    def __init__(self, device_id: str, session: Session, monkeypatch, folder):
        self.id, self.session, self._monkeypatch, self.folder = device_id, session, monkeypatch, folder
        self.sync = SyncManagementService(session, FakeSecureChannelKeyStore())
        self.members = MemberService(
            member_repo=MemberRepository(session=session), audit_repo=AuditRepository(session=session)
        )

    @contextmanager
    def here(self):
        with self._monkeypatch.context() as patch:
            patch.setattr(type(config.sync), "device_id", property(lambda _self: self.id))
            patch.setenv("COOPERA_DEVICE_ID", self.id)
            yield

    def member(self, name: str, community: str = "Vila") -> str:
        with self.here():
            return self.members.create_member(MemberCreateDTO(name=name, community=community)).id

    def move(self, member_id: str, community: str) -> None:
        with self.here():
            current = self.session.get(MemberModel, member_id)
            self.members.update_member(MemberUpdateDTO(id=member_id, name=current.name, community=community))

    def pending(self, other: Station) -> int:
        with self.here():
            return self.sync.count_pending_export_events(peer_id=other.id)

    def export(self, other: Station):
        with self.here():
            path = self.folder / f"{uuid4()}.coopera-data"
            return path, self.sync.export_peer_package(peer_id=other.id, output_path=path)

    def load(self, other: Station, path, ack=None):
        with self.here():
            return self.sync.import_peer_package(peer_id=other.id, package_path=path, ack_output_path=ack)

    def send(self, other: Station):
        """Envia, importa do outro lado e traz o comprovante de volta."""
        path, sent = self.export(other)
        ack = self.folder / f"{uuid4()}.coopera-data"
        received = other.load(self, path, ack)
        with self.here():
            self.sync.import_ack_package(peer_id=other.id, package_path=ack)
        assert received.events_count == sent.events_count
        return received

    def resolve(self, strategy: SyncResolutionStrategy) -> None:
        with self.here():
            conflict = self.sync.list_open_conflicts()[0]
            self.sync.resolve_conflict(conflict.conflict_id, strategy)

    def conflicts(self) -> int:
        with self.here():
            return len(self.sync.list_open_conflicts())

    def waiting(self) -> int:
        self.session.expire_all()
        return len(self.session.scalars(select(SyncInboxEventModel.event_id).where(
            SyncInboxEventModel.status.in_(("RECEIVED", "PENDING_DEPENDENCY", "CONFLICT"))
        )).all())

    def people(self) -> dict[str, tuple[str, int]]:
        self.session.expire_all()
        return {m.name: (m.community, m.version) for m in self.session.scalars(select(MemberModel))}


@pytest.fixture
def net(db_session, tmp_path, monkeypatch):
    """Sede com dois postos já aderidos; cada um na sua base."""
    QApplication.instance() or QApplication([])
    hub = Station(config.sync.device_id, db_session, monkeypatch, tmp_path)
    engines, posts = [], []
    for name in ("estacao-posto-a-0001", "estacao-posto-b-0001"):
        path = tmp_path / f"{name}.sqlite"
        src, dst = sqlite3.connect(DatabaseManager.get_active_db_path()), sqlite3.connect(path)
        src.backup(dst)
        src.close()
        dst.close()
        engine = create_engine(f"sqlite:///{path.as_posix()}")
        engines.append(engine)
        posts.append(Station(name, Session(engine), monkeypatch, tmp_path))
    hub.sync.activate_local_generation()
    hub.shared = hub.member("Maria")
    for post in posts:
        issued = hub.sync.export_join_package(
            spoke_device_id=post.id, spoke_device_name=post.id[8:15], hub_device_name="Sede",
            output_path=tmp_path / f"{post.id}.coopera-join",
        )
        with post.here():
            post.sync.import_join_package(package_path=issued.package_path, join_code=issued.join_code)
    yield (hub, *posts)
    for post, engine in zip(posts, engines, strict=True):
        post.session.close()
        engine.dispose()


# ------------------------------------------------------------------ R19: repasse
def test_the_hub_passes_on_what_it_received(net):
    hub, a, b = net
    a.member("Ana")
    a.send(hub)
    assert hub.pending(b) == 1 and hub.pending(a) == 0, "o que veio de A vai para B, e não volta para A"
    received = hub.send(b)
    assert (received.applied_count, received.conflict_count, received.rejected_count) == (1, 0, 0)
    assert b.people() == hub.people() == a.people()
    assert hub.pending(b) == 0, "o comprovante de B também confirma o que veio de A"
    b.member("Bia")
    b.send(hub)
    hub.send(a)
    assert a.people() == b.people() == hub.people() and len(a.people()) == 3


def test_a_change_made_at_the_hub_waits_for_the_change_it_was_based_on(net):
    """A muda, a Sede muda por cima, A muda de novo: B recebe tudo de uma vez e na ordem certa."""
    hub, a, b = net
    for turn in range(12):
        a.move(hub.shared, f"A{turn}")
        a.send(hub)
        hub.move(hub.shared, f"Sede{turn}")
        hub.send(a)
    received = hub.send(b)
    assert (received.applied_count, received.conflict_count) == (24, 0)
    assert b.people() == hub.people() == {"Maria": ("Sede11", 25)}
    assert b.waiting() == 0


@pytest.mark.parametrize("strategy", [KEEP_LOCAL, KEEP_REMOTE])
def test_the_losing_side_of_a_conflict_does_not_come_back_at_the_other_station(net, strategy):
    hub, a, b = net
    a.move(hub.shared, "de A")
    a.member("Ana")
    hub.move(hub.shared, "da Sede")
    a.send(hub)
    assert hub.conflicts() == 1
    assert hub.pending(b) == 1, "o que a Sede ainda não decidiu não é repassado"
    hub.send(b)
    hub.resolve(strategy)
    assert "Ana" in hub.people(), "o que esperava atrás do conflito entra logo depois da decisão"
    received = hub.send(b)
    assert (received.conflict_count, received.rejected_count) == (0, 0)
    assert b.people() == hub.people()
    assert b.people()["Maria"][0] == ("da Sede" if strategy is KEEP_LOCAL else "de A")
    assert (b.conflicts(), b.waiting()) == (0, 0)
    refused = b.session.scalars(select(SyncInboxEventModel).where(SyncInboxEventModel.status == "REJECTED")).all()
    assert [r.rejection_code for r in refused] == ["SUPERSEDED_AT_HUB"]
    a.member("Outra de A")
    a.send(hub)
    hub.send(b)
    assert "Outra de A" in b.people(), "a fila de A continua andando em B"


def test_what_the_other_station_changed_itself_is_still_a_conflict(net):
    hub, a, b = net
    a.move(hub.shared, "de A")
    a.send(hub)
    hub.move(hub.shared, "da Sede")
    b.move(hub.shared, "de B")
    received = hub.send(b)
    assert received.conflict_count == 1 and b.conflicts() == 1
    assert b.people()["Maria"][0] == "de B", "nada é trocado sem decisão"
    b.resolve(KEEP_REMOTE)
    if b.conflicts():
        b.resolve(KEEP_REMOTE)
    assert b.people()["Maria"][0] == "da Sede"
    assert (b.conflicts(), b.waiting()) == (0, 0)


def test_only_the_hub_can_pass_on(net):
    """Um posto não repassa: o que ele recebeu da Sede não volta para ela."""
    hub, a, b = net
    a.member("Ana")
    a.send(hub)
    hub.send(b)
    assert b.pending(hub) == 0
    path, _ = hub.export(b)
    with pytest.raises(SyncCausalError):
        a.load(hub, path)


def test_the_package_is_read_twice_without_repeating(net):
    hub, a, b = net
    a.member("Ana")
    a.send(hub)
    hub.member("Hugo")
    path, sent = hub.export(b)
    assert sent.events_count == 2
    assert b.load(hub, path).applied_count == 2
    again = b.load(hub, path)
    assert (again.applied_count, again.conflict_count, again.rejected_count) == (0, 0, 0)
    assert b.people() == hub.people()


def test_a_suspended_origin_does_not_hold_the_others(net):
    hub, a, b = net
    a.member("Ana")
    a.send(hub)
    hub.send(b)
    b.session.execute(SyncOriginStateModel.__table__.update().where(
        SyncOriginStateModel.origin_device_id == a.id).values(status="SUSPENDED", suspension_reason="EQUIVOCATION_DETECTED"))
    b.session.commit()
    a.member("Alice")
    a.send(hub)
    hub.member("Hugo")
    path, _ = hub.export(b)
    received = b.load(hub, path)
    assert received.refused_origins == 1
    assert "Hugo" in b.people() and "Alice" not in b.people()


# ------------------------------------------------------------------ R20: sobra de fila
def test_the_package_takes_more_than_five_hundred(net):
    hub, _a, b = net
    for number in range(510):
        hub.member(f"Cooperado {number:03d}")
    _path, sent = hub.export(b)
    assert (sent.events_count, sent.remaining_count) == (510, 0)


def _screen(station: Station, other: Station, monkeypatch) -> tuple[screen.SyncView, list[str]]:
    said: list[str] = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, staticmethod(lambda _p, _t, text, *_a: said.append(text)))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(
        lambda *_a, **_k: (str(station.folder / f"{uuid4()}.coopera-data"), "")))
    view = screen.SyncView(station.sync)
    view.refresh()
    view.combo_peers.setCurrentIndex(view.combo_peers.findData(other.id))
    return view, said


def test_the_screen_says_what_was_left_for_the_next_package(net, monkeypatch):
    hub, a, b = net
    monkeypatch.setattr(management, "MAX_PACKAGE_EVENTS", 3)
    for name in ("Ana", "Alice"):
        a.member(name)
    a.send(hub)
    for name in ("Hugo", "Helena", "Hilda"):
        hub.member(name)
    view, said = _screen(hub, b, monkeypatch)
    view._on_export_package()
    [text] = said
    assert "3 lançamentos incluídos" in text and "Faltam 2 lançamentos" in text and "comprovante" in text
    while hub.pending(b):
        before = hub.pending(b)
        hub.send(b)
        assert hub.pending(b) < before
    assert b.people() == hub.people()


def test_the_screen_tells_the_relayed_ones(net, monkeypatch):
    hub, a, b = net
    a.member("Ana")
    a.send(hub)
    view, said = _screen(hub, b, monkeypatch)
    view._on_export_package()
    assert "1 lançamento incluído" in said[0] and "1 veio de outra estação" in said[0]
    assert "Faltam" not in said[0]


# ------------------------------------------------------------------ as três bases terminam iguais
def _exchange(net, order, choose, rounds: int = 6) -> int:
    """Troca pacotes até ninguém ter o que enviar, esperar ou decidir; devolve quantas decisões houve."""
    hub, a, b = net
    total = 0
    for _ in range(rounds):
        for sender, receiver in order:
            sender.send(receiver)
            while receiver.conflicts():
                receiver.resolve(choose(receiver))
                total += 1
        pending = a.pending(hub) + b.pending(hub) + hub.pending(a) + hub.pending(b)
        if not pending and not any(s.waiting() or s.conflicts() for s in net):
            return total
    raise AssertionError("as trocas não terminam: um conflito decidido volta como novo")


def _orders(net):
    hub, a, b = net
    return {
        "um posto por vez": [(a, hub), (hub, a), (b, hub), (hub, b)],
        "a Sede primeiro junta": [(a, hub), (b, hub), (hub, a), (hub, b)],
        "a Sede primeiro manda": [(hub, a), (hub, b), (a, hub), (b, hub)],
    }


@pytest.mark.parametrize("choice", ["sempre o daqui", "sempre o de fora", "a Sede manda", "o posto manda"])
@pytest.mark.parametrize("order", ["um posto por vez", "a Sede primeiro junta", "a Sede primeiro manda"])
def test_the_three_databases_end_equal(net, order, choice):
    """A decisão de cada estação é real: ninguém é perguntado sem fim sobre o que já decidiu."""
    hub, a, b = net
    for number in range(2):
        for name, station in (("Sede", hub), ("A", a), ("B", b)):
            station.move(hub.shared, f"{name}{number}")
    a.member("Ana")
    pick = {
        "sempre o daqui": lambda _s: KEEP_LOCAL,
        "sempre o de fora": lambda _s: KEEP_REMOTE,
        "a Sede manda": lambda s: KEEP_LOCAL if s is hub else KEEP_REMOTE,
        "o posto manda": lambda s: KEEP_REMOTE if s is hub else KEEP_LOCAL,
    }[choice]
    decisions = _exchange(net, _orders(net)[order], pick)
    assert hub.people() == a.people() == b.people() and "Ana" in b.people()
    if order != "a Sede primeiro manda":
        assert decisions == 2, "uma pergunta por posto que mudou o registro, todas na Sede"


def _dropped_without_asking(net, member_id: str) -> list[str]:
    """Mudanças feitas por pessoas que a versão final não inclui nem julgou.

    Junta o que as três estações sabem: versões iguais podem ter sido juntadas em qualquer uma.
    """
    hub = net[0]
    head = hub.session.scalar(select(SyncEntityHeadModel).where(SyncEntityHeadModel.entity_id == member_id))
    edits, received = [], []
    for station in net:
        edits += station.session.scalars(select(SyncEventModel).where(
            SyncEventModel.entity_id == member_id, SyncEventModel.operation != "RESOLUTION_UPDATE"))
        received += station.session.scalars(select(SyncInboxEventModel).where(SyncInboxEventModel.entity_id == member_id))
    history = SyncReconciliationService(hub.session)._entity_history(head, hub.id, [*edits, *received])
    included = history.included(history.current)
    return [event.payload_json for event in edits if history.revision(event) not in included]


@pytest.mark.parametrize("limit", [2000, 3])
@pytest.mark.parametrize("seed", range(6))
def test_random_exchanges_end_equal_and_drop_nothing(net, monkeypatch, seed, limit):
    """Bases iguais não bastam: toda mudança que não ficou tem de ter passado por uma pessoa."""
    monkeypatch.setattr(management, "MAX_PACKAGE_EVENTS", limit)
    rng = random.Random(seed)  # noqa: S311 (sorteio repetível do teste)
    hub, a, b = net
    routes = [(a, hub), (b, hub), (hub, a), (hub, b)]
    for step in range(30):
        station = rng.choice(net)
        action = rng.random()
        if action < 0.45:
            station.move(hub.shared, rng.choice(["x", "y", f"passo {step}"]))  # valores que se repetem
        elif action < 0.55:
            station.member(f"Pessoa {step}")
        elif action < 0.9:
            sender, receiver = rng.choice(routes)
            path, _sent = sender.export(receiver)
            receiver.load(sender, path)  # comprovante perdido: o pacote seguinte repete estes lançamentos
        elif station.conflicts():
            station.resolve(rng.choice([KEEP_LOCAL, KEEP_REMOTE]))
    _exchange(net, routes, lambda _s: rng.choice([KEEP_LOCAL, KEEP_REMOTE]), rounds=25)
    contents = [{name: community for name, (community, _version) in station.people().items()} for station in net]
    assert contents[0] == contents[1] == contents[2]
    assert _dropped_without_asking(net, hub.shared) == []
    # O número da versão pode diferir entre conteúdos iguais; a mudança seguinte iguala tudo, sem pergunta.
    hub.move(hub.shared, "fim")
    assert _exchange(net, routes, lambda _s: KEEP_LOCAL) == 0
    assert hub.people() == a.people() == b.people()


@pytest.mark.parametrize("hub_path", [("120", "100"), ("90", "100"), ("150", "100"), ("100",)])
def test_passing_by_the_same_value_is_not_an_agreement(net, hub_path):
    """Os dois lados passaram por 100, mas um parou em 100 e o outro foi a 120: a pessoa decide."""
    hub, a, _b = net
    for value in ("100", "120"):
        a.move(hub.shared, value)
    for value in hub_path:
        hub.move(hub.shared, value)
    a.send(hub)
    assert hub.conflicts() == 1


def test_the_stations_know_which_equal_versions_the_hub_joined(net):
    """A e a Sede digitam 100; a Sede junta e A muda para 120: nenhuma outra estação é perguntada."""
    hub, a, b = net
    a.move(hub.shared, "100")
    hub.move(hub.shared, "100")
    a.send(hub)
    a.move(hub.shared, "120")
    a.send(hub)
    hub.send(b)
    hub.send(a)
    assert [station.conflicts() for station in net] == [0, 0, 0]
    assert {station.people()["Maria"][0] for station in net} == {"120"}


def test_the_receipt_of_what_the_other_station_already_had_is_accepted(net):
    """Sede restaurada: o posto já tinha lançamentos de outra estação que ela ainda não enviou de novo."""
    hub, a, b = net
    a.member("Ana")
    a.member("Bia")
    a.send(hub)
    hub.send(b)
    with hub.here():
        checkpoint = hub.session.scalar(select(SyncPeerStreamCheckpointModel).where(
            SyncPeerStreamCheckpointModel.peer_id == b.id, SyncPeerStreamCheckpointModel.origin_device_id == a.id,
        ))
        checkpoint.last_sent_sequence = checkpoint.last_acknowledged_custody_sequence = 0
        hub.session.commit()
    limit = management.MAX_PACKAGE_EVENTS
    management.MAX_PACKAGE_EVENTS = 1
    try:
        hub.send(b)
        hub.session.refresh(checkpoint)
        assert checkpoint.last_acknowledged_custody_sequence == checkpoint.last_sent_sequence == 1
    finally:
        management.MAX_PACKAGE_EVENTS = limit
    hub.send(b)
    hub.session.refresh(checkpoint)
    assert checkpoint.last_acknowledged_custody_sequence == 2


def test_a_correction_at_the_post_does_not_undo_the_decision_of_the_hub(net):
    hub, a, _b = net
    a.move(hub.shared, "de A")
    hub.move(hub.shared, "da Sede")
    a.send(hub)
    path, _sent = hub.export(a)
    hub.resolve(KEEP_LOCAL)
    a.load(hub, path)
    a.resolve(KEEP_LOCAL)
    with a.here():
        a.members.update_member(MemberUpdateDTO(id=hub.shared, name="Maria", community="de A", address="Rua 1"))
    a.send(hub)
    assert hub.conflicts() == 1 and hub.people()["Maria"][0] == "da Sede"


def test_the_decision_of_the_hub_ends_the_matter(net):
    """O posto decidiu antes de saber da decisão da Sede: vale a da Sede, sem nova pergunta."""
    hub, a, _b = net
    a.move(hub.shared, "de A")
    hub.move(hub.shared, "da Sede")
    a.send(hub)
    path, _sent = hub.export(a)  # sai antes de a Sede decidir
    hub.resolve(KEEP_LOCAL)
    a.load(hub, path)
    a.resolve(KEEP_LOCAL)
    a.send(hub)
    hub.send(a)
    assert (hub.conflicts(), a.conflicts()) == (0, 0)
    assert hub.people() == a.people() and hub.people()["Maria"][0] == "da Sede"


def test_the_decision_keeps_what_was_changed_after_the_conflict_opened(net):
    hub, a, _b = net
    a.move(hub.shared, "de A")
    hub.move(hub.shared, "da Sede")
    a.send(hub)
    hub.move(hub.shared, "da Sede, corrigido")
    hub.resolve(KEEP_LOCAL)
    assert hub.people()["Maria"][0] == "da Sede, corrigido"


def test_a_false_conflict_opened_by_the_previous_version_closes(net, monkeypatch):
    """A versão anterior mandava ao posto só a mudança da Sede, sem a de A em que ela se baseou."""
    hub, a, b = net
    a.move(hub.shared, "de A")
    a.send(hub)
    hub.move(hub.shared, "Sede por cima")
    with monkeypatch.context() as patch:
        patch.setattr(SyncBatchExportService, "relayed_origins", lambda *_args: [])
        patch.setattr(EntityHistory, "knows", lambda *_args: True)
        hub.send(b)
        assert b.conflicts() == 1
    hub.send(b)
    assert (b.conflicts(), b.waiting()) == (0, 0) and b.people() == hub.people()


def _products(station: Station) -> ProductService:
    return ProductService(ProductRepository(station.session), AuditRepository(station.session))


def _catalog(station: Station) -> set[tuple[str, str | None]]:
    station.session.expire_all()
    return set(station.session.execute(select(ProductModel.name, ProductModel.code)).tuples())


def test_a_refused_change_does_not_freeze_the_record(net):
    """O posto recusou uma mudança da Sede; a seguinte, já válida, entra, e a fila não para."""
    hub, _a, b = net
    with hub.here():
        cocoa = _products(hub).create_product(ProductCreateDTO(name="Cacau", code="C1", default_unit="kg")).id
    hub.send(b)
    with b.here():
        _products(b).create_product(ProductCreateDTO(name="Do posto", code="X9", default_unit="kg"))
    with hub.here():
        _products(hub).update_product(ProductUpdateDTO(id=cocoa, name="Cacau", code="X9"))
    hub.member("Hugo")
    received = hub.send(b)
    assert received.rejected_count == 1 and ("Cacau", "C1") in _catalog(b) and "Hugo" in b.people()
    with hub.here():
        _products(hub).update_product(ProductUpdateDTO(id=cocoa, name="Cacau fino", code="C2"))
    hub.member("Helena")
    hub.send(b)
    assert ("Cacau fino", "C2") in _catalog(b) and "Helena" in b.people() and b.waiting() == 0


def test_a_good_change_is_not_lost_with_the_refused_one_after_it(net):
    hub, a, _b = net
    with hub.here():
        cocoa = _products(hub).create_product(ProductCreateDTO(name="Cacau", code="C1", default_unit="kg")).id
    path, _sent = hub.export(a)
    a.load(hub, path)
    with hub.here():
        _products(hub).create_product(ProductCreateDTO(name="Outro", code="X9", default_unit="kg"))
        _products(hub).update_product(ProductUpdateDTO(id=cocoa, name="Cacau", code="C1", notes="conferido"))
    with a.here():  # o posto ainda não sabe que a Sede usa o código X9
        _products(a).update_product(ProductUpdateDTO(id=cocoa, name="Cacau nativo", code="C1"))
        _products(a).update_product(ProductUpdateDTO(id=cocoa, name="Cacau nativo", code="X9"))
    a.send(hub)
    hub.resolve(KEEP_REMOTE)
    assert ("Cacau nativo", "C1") in _catalog(hub)
    assert hub.conflicts() == 1
    with pytest.raises(ValidationError, match="outro registro já usa o mesmo código"):
        hub.resolve(KEEP_REMOTE)
    hub.resolve(KEEP_LOCAL)
    assert ("Cacau nativo", "C1") in _catalog(hub) and (hub.conflicts(), hub.waiting()) == (0, 0)


def test_the_conflict_says_when_the_other_side_deleted_the_record():
    kept, deleted = {"name": "Frete"}, {"name": "Frete", "deleted_at": "2026-12-23T10:00:00Z"}
    show = screen._format_conflict_side_ptbr
    assert "REGISTRO EXCLUÍDO neste lado" in show(json.dumps(kept), json.dumps(deleted), side="remote")
    assert "REGISTRO NÃO EXCLUÍDO neste lado" in show(json.dumps(kept), json.dumps(deleted), side="local")
    assert "EXCLUÍDO" not in show(json.dumps(kept), json.dumps(kept), side="local")


def test_the_screen_lists_what_the_hub_refused(net, monkeypatch):
    hub, a, b = net
    for station, name in ((hub, "Da Sede"), (a, "Do posto")):
        with station.here():
            _products(station).create_product(ProductCreateDTO(name=name, code="X9", default_unit="kg"))
    a.send(hub)
    path, _sent = hub.export(b)
    received = b.load(hub, path)
    assert received.refused_at_hub == (("Product", "Do posto"),)
    text = screen.SyncView._refused_at_hub_note(received.refused_at_hub)
    assert "1 lançamento de outras estações, que também não entrou aqui: Produto «Do posto»." in text
    assert "e mais 2" in screen.SyncView._refused_at_hub_note((("Sale", ""),) * 7)


# ------------------------------------------------------------------ restaurar a Sede depois de um conflito
@pytest.mark.parametrize("decided", ["decidido", "aberto"])
def test_the_hub_restored_before_a_conflict_goes_back_to_work(net, monkeypatch, tmp_path, decided):
    hub, a, b = net
    monkeypatch.setattr(management, "recovery_quarantine_dir", lambda: tmp_path / "quarentena")
    database = DatabaseManager.get_active_db_path()
    _copy(database, tmp_path / "antes.sqlite")
    a.move(hub.shared, "de A")
    hub.move(hub.shared, "da Sede")
    a.member("Ana")
    a.send(hub)
    if decided == "decidido":
        hub.resolve(KEEP_LOCAL)
    hub.send(b)
    if decided == "decidido":
        hub.send(a)
    _restore_and_recover(net, tmp_path, database)
    decisions = _exchange(net, _orders(net)["um posto por vez"], lambda _s: KEEP_LOCAL)
    assert decisions == (0 if decided == "decidido" else 1)
    assert hub.people() == a.people() == b.people()
    assert hub.people()["Maria"][0] == "da Sede" and "Ana" in b.people()


def _restore_and_recover(net, tmp_path, database) -> None:
    """Volta a Sede à cópia ``antes.sqlite``, busca nos postos o que faltou e libera."""
    hub, a, b = net
    _restore(hub, tmp_path / "antes.sqlite", database)
    for post in (a, b):
        _confirm(hub, post)
        challenge, answer = _paths(hub, 2)
        with hub.here():
            hub.sync.export_recovery_challenge(peer_id=post.id, output_path=challenge)
        with post.here():
            answer = post.sync.respond_recovery_events(peer_id=hub.id, challenge_path=challenge, output_path=answer)
        with hub.here():
            hub.sync.quarantine_recovery_events(peer_id=post.id, package_path=answer)
    with hub.here():
        hub.sync.apply_recovery_quarantine()
    for post in (a, b):
        _confirm(hub, post)
    with hub.here():
        hub.sync.release_recovered_generation(confirmed_peer_ids=tuple(sorted((a.id, b.id))))


@pytest.mark.parametrize("first", ["o posto", "a Sede"])
def test_the_restored_hub_still_knows_the_equal_versions(net, monkeypatch, tmp_path, first):
    """A junção de duas versões iguais volta com a restauração, e o comprovante do posto é aceito."""
    hub, a, b = net
    monkeypatch.setattr(management, "recovery_quarantine_dir", lambda: tmp_path / "quarentena")
    database = DatabaseManager.get_active_db_path()
    _copy(database, tmp_path / "antes.sqlite")
    for station in ((a, hub) if first == "o posto" else (hub, a)):
        station.move(hub.shared, "100")
    a.send(hub)
    a.move(hub.shared, "120")
    a.send(hub)
    hub.send(b)
    _restore_and_recover(net, tmp_path, database)
    assert (hub.people()["Maria"][0], hub.waiting(), hub.conflicts()) == ("120", 0, 0)
    assert _exchange(net, _orders(net)["um posto por vez"], lambda _s: KEEP_LOCAL) == 0
    assert {station.people()["Maria"][0] for station in net} == {"120"}


def _copy(source, target) -> None:
    with closing(sqlite3.connect(source)) as old, closing(sqlite3.connect(target)) as new:
        old.backup(new)


def _restore(hub: Station, copy, database) -> None:
    hub.session.rollback()
    hub.session.expire_all()
    hub.session.get_bind().dispose()
    _copy(copy, database)
    generation = hub.session.get(
        SyncGenerationModel, hub.session.get(SyncDatasetMetadataModel, 1).current_generation_id
    )
    generation.status = "RECOVERY_INCOMPLETE"
    generation.recovery_metadata_json = json.dumps(
        {"reason": "RESTORE_REQUIRES_RECOVERY", "restored_at_utc": datetime.now(UTC).isoformat()}
    )
    hub.session.commit()


def _paths(station: Station, count: int):
    return [station.folder / f"{uuid4()}.coopera-data" for _ in range(count)]


def _confirm(hub: Station, post: Station) -> None:
    challenge, answer = _paths(hub, 2)
    with hub.here():
        hub.sync.export_recovery_challenge(peer_id=post.id, output_path=challenge)
    with post.here():
        answer = post.sync.respond_recovery_challenge(peer_id=hub.id, challenge_path=challenge, output_path=answer)
    with hub.here():
        hub.sync.compare_recovery_package(peer_id=post.id, package_path=answer)


# ------------------------------------------------------------------ R34: dono da venda
def test_the_station_still_cancels_its_own_sale_after_a_conflict(db_session):
    from coopera.presentation.app import build_application_services
    from tests.integration.test_sync_three_stations import _event, _ingest

    svcs = build_application_services()
    gen = SyncManagementService(db_session, FakeSecureChannelKeyStore()).activate_local_generation()
    product = svcs.product_service.create_product(ProductCreateDTO(name="Cacau", default_unit="kg"))
    svcs.inventory_service.register_movement(InventoryMovementCreateDTO(
        product_id=product.id, movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT, quantity=Decimal(100), unit="kg",
    ))
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Mercado", buyer_type=BuyerType.MERCADO))
    sale = svcs.sale_service.create_sale(SaleCreateDTO(
        buyer_id=buyer.id, sale_date=date.today(),
        items=[SaleItemCreateDTO(product_id=product.id, quantity=Decimal(10), unit="kg", unit_price=Decimal(5))],
    ))
    head = db_session.scalar(select(SyncEntityHeadModel).where(SyncEntityHeadModel.entity_id == sale.id))
    raw = extract_entity_dict(db_session.get(SaleModel, sale.id))
    reconciliation = SyncReconciliationService(db_session)
    for origin in ("estacao-a", "estacao-b"):
        _ingest(db_session, gen, origin, [_event(
            gen_id=gen, origin=origin, sequence=1, entity_type="Sale", operation=SyncOperation.UPDATE,
            raw={**raw, "version": 2, "notes": f"visto por {origin}", "updated_at": datetime.now(UTC)}, base_version=1, base_state_hash=head.state_hash,
        )])
        reconciliation.reconcile_origin_stream(origin)
    [conflict] = reconciliation.list_open_conflicts()
    reconciliation.resolve_conflict(conflict.conflict_id, KEEP_LOCAL)
    # S-10 (24/12/2026): a trilha diz quem decidiu, e não "sistema".
    [decision] = db_session.scalars(select(AuditLogModel).where(AuditLogModel.entity_name == "SyncConflict"))
    operator = SessionContext.get_current_user()
    assert (decision.user, decision.user_id) == (operator.username, operator.id)
    db_session.expire_all()
    assert svcs.sale_service.cancel_sale(sale.id).status is SaleStatus.CANCELLED
    assert [p.balance for p in svcs.inventory_service.get_stock_position()] == [Decimal(100)]


@pytest.mark.parametrize("strategy", [KEEP_LOCAL, KEEP_REMOTE])
def test_the_station_keeps_working_after_it_resolves_a_conflict(net, strategy):
    """A resolução gasta um número da fila; sem avançar a marca, nada mais era gravado na estação."""
    hub, a, b = net
    a.move(hub.shared, "de A")
    hub.move(hub.shared, "da Sede")
    a.send(hub)
    hub.resolve(strategy)
    hub.member("Depois do conflito")
    hub.send(b)
    assert b.people() == hub.people() and "Depois do conflito" in b.people()


def test_a_station_already_stuck_by_an_old_resolution_works_again(net, monkeypatch):
    """Base em que a versão anterior já resolveu conflitos sem avançar a marca."""
    hub, a, _b = net
    a.move(hub.shared, "de A")
    hub.move(hub.shared, "da Sede")
    a.send(hub)
    with monkeypatch.context() as patch:
        patch.setattr(reconciliation, "include_resolutions_in_frontier", lambda *_args: None)
        hub.resolve(KEEP_LOCAL)
    hub.member("Depois do conflito")
    assert "Depois do conflito" in hub.people()


def test_the_owner_of_the_record_does_not_change_with_an_update(net):
    hub, a, _b = net
    ana = a.member("Ana")
    a.send(hub)
    hub.move(ana, "vista pela Sede")
    hub.send(a)
    owner = {station.id: station.session.get(MemberModel, ana).sync_status for station in (hub, a)}
    assert owner == {hub.id: "SYNCED", a.id: "LOCAL_ONLY"}


# ------------------------------------------------------------------ R39: nomes na tela
def test_every_synced_type_has_a_name_in_portuguese():
    from coopera.application.sync.bootstrap_service import SYNCABLE_ENTITY_MODELS
    from coopera.application.sync.projections import SYNCABLE_PROJECTIONS

    assert {name for name, _model in SYNCABLE_ENTITY_MODELS} <= set(screen.ENTITY_LABELS)
    shown = {field for fields in SYNCABLE_PROJECTIONS.values() for field in fields} - screen._TECHNICAL_PAYLOAD_KEYS
    assert sorted(shown - set(screen._CONFLICT_FIELD_LABELS)) == []


def test_the_conflict_shows_values_as_the_other_screens_do():
    local = {"id": "x", "net_quantity": "1234.500", "unit": "kg", "total_amount": "1234.5", "status": "ACCEPTED",
             "measurement_mode": "DIRECT", "occurred_on": "2026-12-05", "decision_by": None}
    remote = {**local, "net_quantity": "10.000", "status": "REVERSED"}
    text = screen._format_conflict_side_ptbr(json.dumps(local), json.dumps(remote), side="local", entity_type="Receiving")
    assert "1.234,5" in text and "1234.500" not in text
    assert "R$ 1.234,50" in text and "05/12/2026" in text
    for raw in ("ACCEPTED", "DIRECT", "net_quantity", "Net quantity", "Occurred on"):
        assert raw not in text, text


def test_the_name_of_an_unknown_station_is_not_a_code(net, monkeypatch):
    hub, a, b = net
    view, _said = _screen(b, hub, monkeypatch)
    conflict = SyncConflictDTO(
        conflict_id="c", entity_type="Receiving", entity_id="e" * 36, detected_at_utc=None, local_version=2,
        remote_version=3, remote_origin_device_id=a.id, local_payload_pretty="{}", remote_payload_pretty="{}",
    )
    monkeypatch.setattr(b.sync, "list_open_conflicts", lambda: [conflict])
    with b.here():
        view.refresh()
    row = [view.table_conflicts.item(0, column).text() for column in range(view.table_conflicts.columnCount())]
    assert row[0] == "Recebimento"
    assert not any(cell == "estacao-posto-a-0001" for cell in row) and "Outra estação" in row[4]
