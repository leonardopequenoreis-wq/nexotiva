# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O saldo de uma entrega conferida em mais de uma estação (23/12/2026).

Regra: em toda estação, entrada em custódia = quantidade aceita na entrega, e saída por estorno = a
mesma quantidade quando a entrega está estornada. Antes, a decisão do conflito acertava a entrega, mas
cada base ficava com a movimentação que ela mesma tinha criado.
"""

from __future__ import annotations

import json
import random
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from coopera.application import receiving_service
from coopera.application.dtos import ProductCreateDTO
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.receiving_service import ReceivingService
from coopera.application.sync import management_service as management
from coopera.application.sync import reconciliation_service
from coopera.application.sync.local_mutation_coordinator import extract_entity_dict
from coopera.application.sync.reconciliation_service import SyncReconciliationService
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import SyncOperation
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.models import (
    AuditLogModel,
    InventoryMovementModel,
    ReceivingModel,
    SyncDatasetMetadataModel,
    SyncEntityHeadModel,
    SyncEventModel,
    SyncInboxEventModel,
)
from tests.integration.test_stage4_sync_r7 import (
    KEEP_LOCAL,
    KEEP_REMOTE,
    Station,
    _copy,
    _products,
    _restore_and_recover,
    net,  # noqa: F401 (fixture)
)
from tests.integration.test_sync_three_stations import _event, _ingest


@contextmanager
def _receivings(station: Station):
    """Serviço de entregas gravando na base desta estação."""
    factory = sessionmaker(
        bind=station.session.get_bind(), autoflush=False, autocommit=False, expire_on_commit=False)
    station.session.rollback()
    with station.here(), pytest.MonkeyPatch.context() as patch:
        patch.setattr(DatabaseManager, "_session_factory", factory)
        yield ReceivingService()
    station.session.expire_all()


def _deliveries(net, count: int = 1) -> list[str]:  # noqa: F811
    """Entregas de 10 kg a conferir, já conhecidas pelas três estações."""
    hub, a, b = net
    with hub.here():
        product = _products(hub).create_product(ProductCreateDTO(name="Cacau", code="C1", default_unit="kg")).id
    receipts = [str(uuid4()) for _ in range(count)]
    with _receivings(hub) as service:
        origin = service.create_origin(hub.shared, "Sítio").id
        for receipt in receipts:
            service.submit_proposal(ReceivingProposalDTO(
                str(uuid4()), receipt, hub.shared, origin, product, "kg", "DIRECT", date.today(),
                measured_quantity=Decimal(10),
            ))
    hub.send(a)
    hub.send(b)
    return receipts


def _check(station: Station, receipt: str, quantity: int) -> None:
    """Confere a entrega; 0 recusa."""
    with _receivings(station) as service:
        version = service.get(receipt).version
        service.confirm(ReceivingDecisionDTO(
            receipt, str(uuid4()), version, Decimal(quantity), "" if quantity == 10 else "umidade"))


def _reverse(station: Station, receipt: str) -> None:
    with _receivings(station) as service:
        service.reverse(receipt, str(uuid4()), service.get(receipt).version, "erro de lançamento")


def _picture(station: Station) -> dict[str, tuple]:
    """Por entrega: situação, quantidade aceita e as movimentações válidas dela."""
    station.session.expire_all()
    result = {}
    for row in station.session.scalars(select(ReceivingModel)):
        moves = station.session.execute(select(
            InventoryMovementModel.movement_type, InventoryMovementModel.quantity,
        ).where(InventoryMovementModel.receiving_id == row.id, InventoryMovementModel.deleted_at.is_(None)))
        result[row.id] = (row.status, row.accepted_quantity, tuple(sorted((kind, qty) for kind, qty in moves)))
    return result


def _expected(status: str, accepted: Decimal | None) -> tuple:
    if status in ("PENDING", "REJECTED") or not accepted:
        return ()
    entry = (("ENTRY_RECEIVING_CUSTODY", accepted),)
    return (*entry, ("EXIT_RECEIVING_REVERSAL", accepted)) if status == "REVERSED" else entry


def _decide(station: Station, choice) -> bool:
    """``False`` quando a escolha descartaria um estorno, que não se descarta."""
    try:
        station.resolve(choice)
    except ValidationError as exc:
        if "Preserve o estorno" not in str(exc):
            raise
        return False
    return True


def _settle(net, choose, rounds: int = 25) -> int:  # noqa: F811
    """Troca pacotes e decide até ninguém ter o que enviar."""
    hub, a, b = net
    asked = 0
    for _ in range(rounds):
        for sender, receiver in ((a, hub), (b, hub), (hub, a), (hub, b)):
            sender.send(receiver)
        decided = 0
        for station in net:
            while station.conflicts():
                choice = choose(station)
                if not _decide(station, choice):
                    assert _decide(station, KEEP_REMOTE if choice is KEEP_LOCAL else KEEP_LOCAL)
                decided += 1
        asked += decided
        if not decided and not any(hub.pending(post) + post.pending(hub) for post in (a, b)):
            return asked
    raise AssertionError("As estações não pararam de trocar lançamentos.")


def _assert_stock_follows_deliveries(net) -> None:  # noqa: F811
    pictures = [_picture(station) for station in net]
    for picture in pictures:
        for status, accepted, moves in picture.values():
            assert moves == _expected(status, accepted)
    assert pictures[0] == pictures[1] == pictures[2]
    for station in net:
        assert (station.conflicts(), station.waiting()) == (0, 0)
        with _receivings(station) as service:
            assert service.custody_differences() == []


CHOICES = {
    "sempre o daqui": lambda _hub: lambda _station: KEEP_LOCAL,
    "sempre o de fora": lambda _hub: lambda _station: KEEP_REMOTE,
    "a Sede manda": lambda hub: lambda station: KEEP_LOCAL if station is hub else KEEP_REMOTE,
    "o posto manda": lambda hub: lambda station: KEEP_REMOTE if station is hub else KEEP_LOCAL,
}


@pytest.mark.parametrize("choice", list(CHOICES))
@pytest.mark.parametrize(("at_hub", "at_post"), [(8, 10), (10, 8), (10, 10), (0, 10), (10, 0)])
def test_two_stations_check_the_same_delivery(net, at_hub, at_post, choice):  # noqa: F811
    hub, a, _b = net
    receipt, = _deliveries(net)
    _check(hub, receipt, at_hub)
    _check(a, receipt, at_post)
    _settle(net, CHOICES[choice](hub))
    _assert_stock_follows_deliveries(net)


@pytest.mark.parametrize("choice", list(CHOICES))
def test_two_posts_check_the_same_delivery(net, choice):  # noqa: F811
    hub, a, b = net
    receipt, = _deliveries(net)
    _check(a, receipt, 8)
    _check(b, receipt, 10)
    _settle(net, CHOICES[choice](hub))
    _assert_stock_follows_deliveries(net)


@pytest.mark.parametrize("choice", list(CHOICES))
@pytest.mark.parametrize("who", ["o posto", "a Sede", "os dois"])
def test_the_delivery_is_reversed_before_the_conflict_is_known(net, who, choice):  # noqa: F811
    hub, a, _b = net
    receipt, = _deliveries(net)
    _check(hub, receipt, 8)
    _check(a, receipt, 10)
    if who != "a Sede":
        _reverse(a, receipt)
    if who != "o posto":
        _reverse(hub, receipt)
    _settle(net, CHOICES[choice](hub))
    _assert_stock_follows_deliveries(net)
    assert _picture(hub)[receipt][0] == "REVERSED"


def test_the_post_reverses_after_its_own_decision(net):  # noqa: F811
    hub, a, _b = net
    receipt, = _deliveries(net)
    _check(hub, receipt, 8)
    _check(a, receipt, 10)
    (from_a, _), (from_hub, _) = a.export(hub), hub.export(a)
    hub.load(a, from_a)
    a.load(hub, from_hub)
    hub.resolve(KEEP_LOCAL)
    a.resolve(KEEP_LOCAL)
    _reverse(a, receipt)
    _settle(net, CHOICES["a Sede manda"](hub))
    _assert_stock_follows_deliveries(net)


def test_the_stock_is_right_as_soon_as_the_conflict_is_decided(net):  # noqa: F811
    hub, a, _b = net
    receipt, = _deliveries(net)
    _check(hub, receipt, 8)
    _check(a, receipt, 10)
    a.send(hub)
    hub.resolve(KEEP_REMOTE)
    status, accepted, moves = _picture(hub)[receipt]
    assert (accepted, moves) == (Decimal(10), _expected(status, accepted))


def test_the_reversal_arrives_with_the_check_it_depends_on(net):  # noqa: F811
    """O posto B confere, a Sede estorna, e A recebe as duas coisas no mesmo pacote."""
    hub, a, b = net
    receipt, = _deliveries(net)
    _check(b, receipt, 8)
    b.send(hub)
    _reverse(hub, receipt)
    hub.send(a)
    assert _picture(a) == _picture(hub)
    _settle(net, CHOICES["a Sede manda"](hub))
    _assert_stock_follows_deliveries(net)


def test_the_movement_is_not_shown_as_refused(net):  # noqa: F811
    hub, a, _b = net
    receipt, = _deliveries(net)
    _check(hub, receipt, 8)
    _check(a, receipt, 10)
    _settle(net, CHOICES["a Sede manda"](hub))
    assert not hub.session.scalars(select(SyncInboxEventModel).where(SyncInboxEventModel.status == "REJECTED")).all()


def _random_steps(net, rng: random.Random, receipts: list[str], steps: int) -> None:  # noqa: F811
    """Conferências, estornos, envios sem comprovante e decisões, em ordem sorteada."""
    hub, a, b = net
    for _step in range(steps):
        station, receipt, action = rng.choice(net), rng.choice(receipts), rng.random()
        if action < 0.6:
            status = _picture(station)[receipt][0]
            try:
                if status == "PENDING":
                    _check(station, receipt, rng.choice([0, 4, 8, 10]))
                elif status != "REJECTED":
                    _reverse(station, receipt)
            except ValidationError:
                pass  # conflito aberto ou entrega já estornada: a tela também recusa
        elif action < 0.9:
            sender, receiver = rng.choice([(a, hub), (b, hub), (hub, a), (hub, b)])
            path, _sent = sender.export(receiver)
            receiver.load(sender, path)
        elif station.conflicts():
            _decide(station, rng.choice([KEEP_LOCAL, KEEP_REMOTE]))


@pytest.mark.parametrize("limit", [2000, 3])
@pytest.mark.parametrize("seed", range(6))
def test_random_checks_end_with_the_right_stock(net, monkeypatch, seed, limit):  # noqa: F811
    monkeypatch.setattr(management, "MAX_PACKAGE_EVENTS", limit)
    rng = random.Random(seed)  # noqa: S311 (sorteio repetível do teste)
    receipts = _deliveries(net)
    receipts += _deliveries_more(net, 3)
    _settle(net, CHOICES["a Sede manda"](net[0]))
    _random_steps(net, rng, receipts, 30)
    _settle(net, lambda _station: rng.choice([KEEP_LOCAL, KEEP_REMOTE]))
    _assert_stock_follows_deliveries(net)


def _deliveries_more(net, count: int) -> list[str]:  # noqa: F811
    hub = net[0]
    model = hub.session.scalar(select(ReceivingModel))
    receipts = [str(uuid4()) for _ in range(count)]
    with _receivings(hub) as service:
        for receipt in receipts:
            service.submit_proposal(ReceivingProposalDTO(
                str(uuid4()), receipt, model.member_id, model.origin_id, model.product_id, "kg", "DIRECT",
                date.today(), measured_quantity=Decimal(10), notes=receipt,
            ))
    return receipts


@pytest.mark.parametrize("choice", ["a Sede manda", "o posto manda"])
def test_the_hub_restored_before_the_checks(net, monkeypatch, tmp_path, choice):  # noqa: F811
    hub, a, _b = net
    receipt, = _deliveries(net)
    monkeypatch.setattr(management, "recovery_quarantine_dir", lambda: tmp_path / "quarentena")
    database = DatabaseManager.get_active_db_path()
    _copy(database, tmp_path / "antes.sqlite")
    _check(hub, receipt, 8)
    _check(a, receipt, 10)
    _settle(net, CHOICES[choice](hub))
    before = _picture(hub)
    _restore_and_recover(net, tmp_path, database)
    assert _picture(hub) == before
    _settle(net, CHOICES[choice](hub))
    _assert_stock_follows_deliveries(net)


@pytest.mark.parametrize("seed", [2, 3, 32, 35])
def test_the_hub_restored_after_random_checks(net, monkeypatch, tmp_path, seed):  # noqa: F811
    rng = random.Random(100 + seed)  # noqa: S311 (sorteio repetível do teste)
    receipts = _deliveries(net)
    receipts += _deliveries_more(net, 2)
    choose = CHOICES["a Sede manda"](net[0])
    _settle(net, choose)
    monkeypatch.setattr(management, "recovery_quarantine_dir", lambda: tmp_path / "quarentena")
    database = DatabaseManager.get_active_db_path()
    _copy(database, tmp_path / "antes.sqlite")
    _random_steps(net, rng, receipts, 20)
    _settle(net, lambda _station: rng.choice([KEEP_LOCAL, KEEP_REMOTE]))
    before = _picture(net[0])
    _restore_and_recover(net, tmp_path, database)
    assert _picture(net[0]) == before
    _settle(net, choose)
    _assert_stock_follows_deliveries(net)


@pytest.mark.parametrize("choice", list(CHOICES))
@pytest.mark.parametrize(("at_hub", "at_post"), [(8, 10), (0, 10), (10, 0)])
def test_checks_made_by_the_previous_version(net, monkeypatch, at_hub, at_post, choice):  # noqa: F811
    """Antes, cada estação dava um identificador próprio à movimentação da mesma entrega."""
    hub, a, _b = net
    receipt, = _deliveries(net)
    with monkeypatch.context() as old:
        old.setattr(receiving_service, "receiving_movement_id", lambda *_args: str(uuid4()))
        _check(hub, receipt, at_hub)
        _check(a, receipt, at_post)
    _settle(net, CHOICES[choice](hub))
    _assert_stock_follows_deliveries(net)


def test_a_base_left_wrong_by_the_previous_version_is_fixed_by_the_next_exchange(net, monkeypatch):  # noqa: F811
    hub, a, _b = net
    receipt, = _deliveries(net)
    with monkeypatch.context() as old:
        old.setattr(receiving_service, "receiving_movement_id", lambda *_args: str(uuid4()))
        old.setattr(reconciliation_service, "align_receiving_stock", lambda *_args: None)
        _check(hub, receipt, 8)
        _check(a, receipt, 10)
        _settle(net, CHOICES["a Sede manda"](hub))
    assert _picture(a)[receipt][2] != _picture(hub)[receipt][2]
    a.send(hub)
    hub.send(a)
    _settle(net, CHOICES["a Sede manda"](hub))
    _assert_stock_follows_deliveries(net)


@pytest.mark.parametrize("old_at", ["na Sede", "no posto", "nos dois"])
def test_the_hub_restored_with_checks_made_by_the_previous_version(net, monkeypatch, tmp_path, old_at):  # noqa: F811
    hub, a, _b = net
    receipt, = _deliveries(net)
    monkeypatch.setattr(management, "recovery_quarantine_dir", lambda: tmp_path / "quarentena")
    database = DatabaseManager.get_active_db_path()
    _copy(database, tmp_path / "antes.sqlite")
    for station, quantity, place in ((hub, 8, "na Sede"), (a, 10, "no posto")):
        with monkeypatch.context() as old:
            if old_at in (place, "nos dois"):
                old.setattr(receiving_service, "receiving_movement_id", lambda *_args: str(uuid4()))
            _check(station, receipt, quantity)
    _settle(net, CHOICES["o posto manda"](hub))
    before = _picture(hub)
    _restore_and_recover(net, tmp_path, database)
    assert _picture(hub) == before
    _settle(net, CHOICES["a Sede manda"](hub))
    _assert_stock_follows_deliveries(net)


class _Forged:
    """Lançamentos com defeito, como se viessem do posto, entregues à Sede."""

    def __init__(self, hub: Station, post: Station):
        self.hub, self.post = hub, post
        self.generation = hub.session.get(SyncDatasetMetadataModel, 1).current_generation_id
        self.sequence = hub.session.scalar(select(func.max(SyncInboxEventModel.sequence)).where(
            SyncInboxEventModel.origin_device_id == post.id)) or 0

    def send(self, entity_type: str, raw: dict, *, base=None):
        """Devolve (situação do lançamento na Sede, versão que ele criaria)."""
        self.sequence += 1
        if base is None:
            head = self.hub.session.scalar(select(SyncEntityHeadModel).where(SyncEntityHeadModel.entity_id == raw["id"]))
            base = (head.entity_version, head.state_hash) if head else (0, None)
        event = _event(
            gen_id=self.generation, origin=self.post.id, sequence=self.sequence, entity_type=entity_type,
            operation=SyncOperation.UPDATE if base[0] else SyncOperation.CREATE,
            raw={**raw, "version": base[0] + 1, "updated_at": datetime.now(UTC)},
            base_version=base[0], base_state_hash=base[1],
        )
        with self.hub.here():
            _ingest(self.hub.session, self.generation, self.post.id, [event])
            SyncReconciliationService(self.hub.session).reconcile_origin_stream(self.post.id)
        self.hub.session.expire_all()
        row = self.hub.session.scalar(select(SyncInboxEventModel).where(SyncInboxEventModel.event_id == event.event_id))
        return row.status, (event.new_version, event.new_state_hash)

    def movement(self, receipt: str, **changes) -> dict:
        row, now = self.hub.session.get(ReceivingModel, receipt), datetime.now(UTC)
        return {
            "id": str(uuid4()), "product_id": row.product_id, "movement_type": "ENTRY_RECEIVING_CUSTODY",
            "quantity": Decimal("8.000"), "unit": "kg", "unit_cost": Decimal("0.00"), "total_cost": Decimal("0.00"),
            "reference_type": "RECEIVING", "reference_id": receipt, "notes": None, "movement_date": date.today(),
            "batch_or_lot": None, "responsible_user": "x", "custody_regime": "CUSTODY", "receiving_id": receipt,
            "version": 1, "deleted_at": None, "created_at": now, "updated_at": now, **changes,
        }


def test_a_version_on_top_of_a_refused_one_is_also_refused(net):  # noqa: F811
    """Conferência já feita não muda de quantidade; insistir com outra versão não a faz entrar."""
    hub, a, _b = net
    receipt, = _deliveries(net)
    _check(hub, receipt, 8)
    forged, raw = _Forged(hub, a), extract_entity_dict(hub.session.get(ReceivingModel, receipt))
    before = _picture(hub)
    status, version = forged.send("Receiving", {**raw, "accepted_quantity": Decimal("9.000")})
    assert status == "REJECTED"
    status, _version = forged.send(
        "Receiving", {**raw, "accepted_quantity": Decimal("10.000"), "status": "ACCEPTED"}, base=version)
    assert status == "REJECTED"
    assert _picture(hub) == before


def test_the_movement_follows_the_product_of_the_delivery(net):  # noqa: F811
    hub, a, _b = net
    receipt, = _deliveries(net)
    with hub.here():
        other = _products(hub).create_product(ProductCreateDTO(name="Açaí", code="C2", default_unit="kg")).id
    forged = _Forged(hub, a)
    forged.send("InventoryMovement", forged.movement(receipt, product_id=other, custody_regime="OWN"))
    _check(hub, receipt, 8)
    movement = hub.session.scalar(select(InventoryMovementModel).where(
        InventoryMovementModel.receiving_id == receipt, InventoryMovementModel.deleted_at.is_(None)))
    row = hub.session.get(ReceivingModel, receipt)
    assert (movement.product_id, movement.custody_regime, movement.quantity) == (
        row.product_id, "CUSTODY", Decimal("8.000"))


def test_a_common_movement_is_not_removed_nor_taken_by_a_delivery(net):  # noqa: F811
    hub, a, _b = net
    receipt, = _deliveries(net)
    forged = _Forged(hub, a)
    common = forged.movement(
        receipt, movement_type="ENTRY_PRODUCTION", custody_regime="OWN", receiving_id=None, reference_type=None,
        reference_id=None)
    assert forged.send("InventoryMovement", common)[0] == "APPLIED"
    assert forged.send("InventoryMovement", {**common, "deleted_at": datetime.now(UTC)})[0] == "REJECTED"
    taken = {**common, "receiving_id": receipt, "movement_type": "ENTRY_RECEIVING_CUSTODY"}
    assert forged.send("InventoryMovement", taken)[0] == "REJECTED"
    strange = forged.movement(receipt, movement_type="EXIT_SALE")
    assert forged.send("InventoryMovement", strange)[0] == "REJECTED"
    assert forged.send("InventoryMovement", forged.movement(receipt, receiving_id="abc"))[0] == "REJECTED"
    row = hub.session.get(InventoryMovementModel, common["id"])
    assert (row.deleted_at, row.receiving_id, row.quantity) == (None, None, Decimal("8.000"))


def test_the_removed_movement_travels_as_removed(net):  # noqa: F811
    """A exclusão vai no pacote: quem recebe não depende de refazer a conta."""
    hub, a, _b = net
    receipt, = _deliveries(net)
    _check(hub, receipt, 0)
    _check(a, receipt, 10)
    _settle(net, CHOICES["a Sede manda"](hub))
    removals = hub.session.scalars(select(SyncEventModel).where(
        SyncEventModel.entity_type == "InventoryMovement", SyncEventModel.operation == "DELETE")).all()
    assert removals
    assert all(json.loads(event.payload_json)["deleted_at"] for event in removals)


def test_the_correction_is_in_the_audit_trail(net):  # noqa: F811
    hub, a, _b = net
    receipt, = _deliveries(net)
    _check(hub, receipt, 8)
    _check(a, receipt, 10)
    a.send(hub)
    hub.resolve(KEEP_REMOTE)
    movement = hub.session.scalar(select(InventoryMovementModel).where(InventoryMovementModel.receiving_id == receipt))
    details = [
        json.loads(row.details_json or "{}")
        for row in hub.session.scalars(select(AuditLogModel).where(AuditLogModel.entity_id == movement.id))
    ]
    assert any(item.get("quantity_before") == "8.000" and item.get("quantity") == "10.000" for item in details)
