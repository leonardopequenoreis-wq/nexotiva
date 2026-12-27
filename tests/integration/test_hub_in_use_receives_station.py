# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A Sede em uso recebe estação nova, e o que ela entregou não é entregue de novo (25/12/2026).

Estudo de 25/12/2026: a trava de 9/12 só protege quem entra. Preparar o pacote não muda a Sede, e a estação
nova fica igual à que já estava na rede. No caminho apareceram dois defeitos: a adesão preparada por um posto,
cujos lançamentos nunca chegavam à Sede, e a entrega repetida entre estações, que nenhuma conferência acusava.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from coopera.application.books_check_service import BooksCheckService
from coopera.application.contract_fulfillment_service import promised_by_product
from coopera.application.dtos import (
    BuyerCreateDTO,
    FinancialTitleCreateDTO,
    InventoryMovementCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleDeliveryCreateDTO,
    SaleItemCreateDTO,
    StockReservationCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.application.sync.activation_service import compute_canonical_dataset_state_hash
from coopera.application.sync.spoke_join import JoinPreparationCheckDTO
from coopera.config import config
from coopera.domain.exceptions import (
    DeliveredElsewhereError,
    PermissionDeniedError,
    SyncCausalError,
    ValidationError,
)
from coopera.domain.stock_notes import lost_in, lost_note
from coopera.domain.value_objects import (
    BuyerType,
    MovementType,
    RejectionDestination,
    SaleDeliveryType,
    TitleOriginType,
    TitleType,
    UserRole,
)
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.models import (
    AuditLogModel,
    FinancialTitleModel,
    SyncPairingModel,
)
from coopera.presentation.dialogs import sale_deliveries_dialog
from coopera.presentation.dialogs.sale_deliveries_dialog import (
    SaleDeliveriesDialog,
    SaleDeliveryEventDialog,
)
from tests.integration import test_spoke_rejoin as rejoin_tests
from tests.integration.test_blind_exam_stage1_r9 import (
    TODAY,
    _at,
    _event,
    _own,
    _received,
    _release,
    _undo,
)
from tests.integration.test_join_precheck import _screen
from tests.integration.test_spoke_join import NEW
from tests.integration.test_stage4_sync_r7 import Station
from tests.integration.test_sync_rejoin_button_hub import _peer, _view

stations = rejoin_tests.stations
quarantine_dir = rejoin_tests.quarantine_dir
DELIVERY, RETURN = SaleDeliveryType.DELIVERY, SaleDeliveryType.RETURN


@pytest.fixture
def network(db_session, tmp_path, monkeypatch):
    """A Sede com a sincronização ativa e duas instalações vazias, que ainda não entraram."""
    QApplication.instance() or QApplication([])
    hub = Station(config.sync.device_id, db_session, monkeypatch, tmp_path)
    engines, posts = [], []
    for name in ("estacao-posto-antigo-1", "estacao-posto-novo-01"):
        path = tmp_path / f"{name}.sqlite"
        source, target = sqlite3.connect(DatabaseManager.get_active_db_path()), sqlite3.connect(path)
        source.backup(target)
        source.close()
        target.close()
        engines.append(create_engine(f"sqlite:///{path.as_posix()}"))
        posts.append(Station(name, Session(engines[-1]), monkeypatch, tmp_path))
    hub.sync.activate_local_generation()
    hub.shared = hub.member("Maria")
    yield (hub, *posts)
    for post, engine in zip(posts, engines, strict=True):
        post.session.close()
        engine.dispose()


def _join(host: Station, guest: Station) -> None:
    with host.here():
        issued = host.sync.export_join_package(
            spoke_device_id=guest.id, spoke_device_name=guest.id[8:], hub_device_name="Sede",
            output_path=host.folder / f"{uuid4()}.coopera-join")
    with guest.here():
        guest.sync.import_join_package(package_path=issued.package_path, join_code=issued.join_code)


def _stock_and_sale(hub: Station, *lines: int, at_once: bool = False):
    """300 kg de cacau e uma venda com um item por quantidade, lançadas na Sede."""
    with _at(hub) as svcs:
        product = svcs.product_service.create_product(ProductCreateDTO(name="Cacau", default_unit="kg")).id
        buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Feira", buyer_type=BuyerType.FEIRANTE)).id
        svcs.inventory_service.register_movement(InventoryMovementCreateDTO(
            product_id=product, movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT, quantity=Decimal(300),
            unit="kg", notes="saldo inicial"))
        sale = svcs.sale_service.create_sale(SaleCreateDTO(buyer_id=buyer, sale_date=TODAY, items=[
            SaleItemCreateDTO(product_id=product, quantity=Decimal(kg), unit="kg", unit_price=Decimal(30 + n))
            for n, kg in enumerate(lines)
        ]), defer_stock_exit=not at_once)
    return product, buyer, sale


def _line(svcs, sale, number: int = 0):
    summary = {line.sale_item_id: line for line in svcs.sale_delivery_service.get_delivery_summary(sale.id)}
    return summary[sale.items[number].id]


def _both_books(*stations_: Station) -> list[tuple[str, ...]]:
    found = []
    for station in stations_:
        with _at(station):
            check = next(i for i in BooksCheckService().run().items if i.name == "Entregas de venda em mais de uma estação")
            found.append(check.problems)
    return found


# ------------------------------------------------------------------ a Sede em uso recebe estação nova
def _screens(station: Station, sale, member: str) -> dict:
    """O que as telas mostrariam nesta estação."""
    with _at(station) as svcs:
        return {
            "resumo": compute_canonical_dataset_state_hash(station.session)[0],
            "estoque": [asdict(p) for p in svcs.inventory_service.get_stock_position()],
            "custódia": [asdict(p) for p in svcs.receiving_service.custody_position()],
            "diferenças": svcs.receiving_service.custody_differences(),
            "entregas": [asdict(p) for p in svcs.sale_delivery_service.get_delivery_summary(sale.id)],
            "pendências": svcs.member_account_service.open_matters(member).lines,
            "títulos": len(svcs.title_service.list_titles()),
            "reservas": len(svcs.stock_reservation_service.list_reservations()),
        }


def test_a_hub_in_use_receives_a_station_equal_to_the_old_one(network):
    hub, old, new = network
    _join(hub, old)
    product, buyer, sale = _stock_and_sale(hub, 100)
    with _at(hub) as svcs:
        receipt = _received(svcs, hub.shared, product, 40)
        _release(svcs, hub.shared, product, 40)
        _event(svcs, sale, DELIVERY, 60, 60)
        svcs.stock_reservation_service.create_reservation(StockReservationCreateDTO(
            command_id=str(uuid4()), product_id=product, quantity=Decimal(50), buyer_id=buyer))
        svcs.title_service.create_title(FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE, issue_date=TODAY, first_due_date=TODAY + timedelta(days=10),
            total_amount=Decimal(500), origin_type=TitleOriginType.MANUAL, description="Frete"))
    hub.send(old)
    before = _screens(hub, sale, hub.shared)
    with hub.here():
        told = dict(hub.sync.check_join_preparation(spoke_device_id=new.id).station_only)
    assert told["Título Financeiro"] == 1 and told["Reserva de Estoque"] == 1 and len(told) == 4
    _join(hub, new)
    after = _screens(hub, sale, hub.shared)
    assert {k: v for k, v in after.items() if k != "resumo"} == {k: v for k, v in before.items() if k != "resumo"}

    hub.send(old)  # as categorias padrão, que nascem na primeira adesão ou consulta
    assert _screens(new, sale, hub.shared) == _screens(old, sale, hub.shared)
    for post in (old, new):
        with _at(post) as svcs, pytest.raises(ValidationError, match="revogue a liberação na estação"):
            _undo(svcs, receipt)
    new.member("Cooperada do posto novo")
    new.send(hub)
    hub.send(old)
    hub.send(new)
    assert len({compute_canonical_dataset_state_hash(s.session)[0] for s in (hub, old, new)}) == 1


def test_a_hub_with_titles_brings_a_station_back_after_the_restart(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch,  # noqa: F811
):
    db_session.add(FinancialTitleModel(
        id=str(uuid4()), title_type="PAYABLE", status="OPEN", issue_date=TODAY, due_date=TODAY,
        original_amount=Decimal(10), settled_amount=Decimal(0), origin_type="MANUAL", description="Conta da Sede"))
    db_session.commit()
    rejoin_tests._rotated(db_session, stations, monkeypatch, tmp_path)
    rejoin_tests._rejoin(stations, monkeypatch, rejoin_tests._issue(stations, tmp_path), tmp_path)
    assert (compute_canonical_dataset_state_hash(db_session)[0]
            == compute_canonical_dataset_state_hash(stations["p_session"])[0])
    assert db_session.scalar(select(FinancialTitleModel.description)) == "Conta da Sede"


@pytest.mark.parametrize("answer", [QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No])
def test_the_screen_says_what_the_other_station_will_not_see(monkeypatch, answer):
    checked = JoinPreparationCheckDTO(spoke_device_id=NEW, known_name=None, station_only=(("Título Financeiro", 2),))
    view, _service, _inputs, events = _screen(monkeypatch, checked=checked, answer=answer)
    view._prompt_required_text = lambda *_a, **_k: events.append("nome-ou-identidade") or NEW
    view._on_prepare_join()
    assert "• Título Financeiro: 2" in events[1][1] and "não vai vê-los" in events[1][1]
    assert ("nome-ou-identidade" in events[2:]) is (answer == QMessageBox.StandardButton.Yes)
    view.close()


# ------------------------------------------------------------------ só a principal prepara adesão
def test_a_post_does_not_prepare_a_join(network):
    hub, post, new = network
    _join(hub, post)
    pairings = select(func.count()).select_from(SyncPairingModel)
    before = post.session.scalar(pairings)
    with post.here():
        for call in (
            lambda: post.sync.check_join_preparation(spoke_device_id=new.id),
            lambda: post.sync.export_join_package(
                spoke_device_id=new.id, spoke_device_name="Novo", output_path=post.folder / "indevido.coopera-join"),
        ):
            with pytest.raises(SyncCausalError, match="sincroniza com «Sede»"):
                call()
    assert post.session.scalar(pairings) == before and not (post.folder / "indevido.coopera-join").exists()
    # A Sede se perdeu: o posto encerra o pareamento com ela e passa a preparar adesões.
    with post.here():
        post.sync.revoke_peer(peer_id=hub.id, reason="computador da Sede perdido")
    _join(post, new)
    assert "Maria" in new.people()


def test_the_button_sends_the_post_to_the_principal_station():
    QApplication.instance() or QApplication([])
    view = _view(generation="g", peers=[_peer("s", "Sede do Rio", "HUB")])
    assert not view.btn_prepare_join.isEnabled() and "«Sede do Rio»" in view.btn_prepare_join.toolTip()
    view.close()


# ------------------------------------------------------------------ a entrega da outra estação conta
def test_a_post_delivers_only_what_the_hub_did_not(network):
    hub, post, _new = network
    _join(hub, post)
    product, _buyer, sale = _stock_and_sale(hub, 100)
    with _at(hub) as svcs:
        _event(svcs, sale, DELIVERY, 60, 60)
    hub.send(post)
    with _at(post) as svcs:
        line = _line(svcs, sale)
        assert (line.pending_quantity, line.elsewhere_quantity, line.net_delivered_quantity) == (40, 60, 0)
        dialog = SaleDeliveriesDialog(svcs.sale_delivery_service, svcs.sale_service.get_sale(sale.id))
        assert dialog.elsewhere_note.text().startswith("Cacau: 60,0 kg desta venda saíram por outra estação")
        assert "Somando as linhas" not in dialog.elsewhere_note.text()
        dialog.close()
        with pytest.raises(ValidationError, match="Outra estação já entregou 60,0 kg"):
            _event(svcs, sale, DELIVERY, 41, 41)
        with pytest.raises(ValidationError, match="registre lá a devolução"):
            _event(svcs, sale, RETURN, 10)
        _event(svcs, sale, DELIVERY, 40, 40)
    post.send(hub)
    with _at(hub) as svcs:
        assert _line(svcs, sale).pending_quantity == 0 and _own(svcs, product) == 200
        with pytest.raises(ValidationError, match="excede o saldo pendente"):
            _event(svcs, sale, DELIVERY, 1, 1)
    assert _both_books(hub, post) == [(), ()]


def test_the_limit_is_by_product_when_it_is_in_two_lines(network):
    hub, post, _new = network
    _join(hub, post)
    _product, _buyer, sale = _stock_and_sale(hub, 100, 50)
    with _at(hub) as svcs:
        _event(svcs, sale, DELIVERY, 60, 60)
        assert (_line(svcs, sale).pending_quantity, _line(svcs, sale, 1).pending_quantity) == (40, 50)
    hub.send(post)
    with _at(post) as svcs:
        assert (_line(svcs, sale).pending_quantity, _line(svcs, sale, 1).pending_quantity) == (90, 50)
        dialog = SaleDeliveriesDialog(svcs.sale_delivery_service, svcs.sale_service.get_sale(sale.id))
        assert "Somando as linhas deste produto, faltam entregar 90,0 kg" in dialog.elsewhere_note.text()
        dialog.close()
        _event(svcs, sale, DELIVERY, 90, 90)
        assert _line(svcs, sale, 1).pending_quantity == 0


def _refused(svcs, sale, quantity: int, destination: RejectionDestination) -> None:
    """Entrega recusada por inteiro, já com destino."""
    row = _event(svcs, sale, DELIVERY, quantity, 0)
    svcs.sale_delivery_service.register_rejection_destination(
        command_id=str(uuid4()), delivery_id=row.id, destination=destination,
        quantity=Decimal(quantity), destination_date=TODAY)


def test_what_came_back_to_the_stock_there_may_leave_from_here(network):
    hub, post, _new = network
    _join(hub, post)
    _product, _buyer, sale = _stock_and_sale(hub, 100)
    with _at(hub) as svcs:
        _refused(svcs, sale, 60, RejectionDestination.RETURNED_TO_STOCK)
    hub.send(post)
    with _at(post) as svcs:
        assert _line(svcs, sale).pending_quantity == 100


# ------------------------------------------------------------------ repor o que se perdeu
def test_a_manager_replaces_what_was_lost_by_a_station_that_is_gone(network):
    """A perda não chega aqui, e o posto que entregou não volta: sem esta saída, o comprador ficava sem 60 kg."""
    hub, post, new = network
    _join(hub, post)
    product, _buyer, sale = _stock_and_sale(hub, 100)
    hub.send(post)
    with _at(post) as svcs:
        _refused(svcs, sale, 60, RejectionDestination.LOSS_OR_DISCARD)
    post.send(hub)
    with hub.here():
        hub.sync.revoke_peer(peer_id=post.id, reason="computador do posto perdido")

    def deliver(svcs, quantity: int, why: str | None):
        return svcs.sale_delivery_service.record_event(SaleDeliveryCreateDTO(
            command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id, delivery_type=DELIVERY,
            delivery_date=TODAY, quantity=Decimal(quantity), accepted_quantity=Decimal(quantity),
            replacement_reason=why))

    with _at(hub) as svcs:
        with pytest.raises(DeliveredElsewhereError, match="um Gestor ou Administrador pode entregar com motivo"):
            deliver(svcs, 100, None)
        with pytest.raises(ValidationError, match="Informe o motivo"):
            deliver(svcs, 100, "  ")
        with pytest.raises(ValidationError, match="excede o saldo pendente"):
            deliver(svcs, 101, "perdido no caminho")  # nem com motivo sai mais do que foi vendido
        clerk = UserDTO(id="u-financeiro", username="financeiro", full_name="Financeiro", role=UserRole.FINANCEIRO)
        with SessionContext.scope_user(clerk), pytest.raises(PermissionDeniedError):
            deliver(svcs, 100, "perdido no caminho")
        row = deliver(svcs, 100, "perdido no caminho")
        assert (_line(svcs, sale).pending_quantity, _own(svcs, product)) == (0, 140)
    details = json.loads(hub.session.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_id == row.id)).one().details_json)
    assert (details["replacement_reason"], details["lost_elsewhere"]) == ("perdido no caminho", "60.000")
    _join(hub, new)
    with _at(new) as svcs:
        assert (_line(svcs, sale).pending_quantity, _line(svcs, sale).elsewhere_quantity) == (0, 100)
    assert _both_books(hub, new) == [(), ()]


def test_a_replacement_that_came_back_does_not_hide_the_loss(network):
    """O posto perde 60 kg e a reposição volta inteira: a Sede sabe da perda e oferece os 100 kg, não menos nem mais."""
    hub, post, _new = network
    _join(hub, post)
    product, _buyer, sale = _stock_and_sale(hub, 100)
    hub.send(post)
    with _at(post) as svcs:
        _refused(svcs, sale, 60, RejectionDestination.LOSS_OR_DISCARD)
        _refused(svcs, sale, 100, RejectionDestination.RETURNED_TO_STOCK)
        _event(svcs, sale, DELIVERY, 30, 30)
    post.send(hub)
    with _at(hub) as svcs:
        assert (_line(svcs, sale).pending_quantity, _line(svcs, sale).elsewhere_quantity) == (70, 30)
        assert _own(svcs, product) == 210
    assert _both_books(hub, post) == [(), ()]


def test_a_loss_replaced_by_the_hub_is_not_replaced_again_by_the_post(network):
    """O posto não tinha sumido: ele vê que a Sede já repôs e não entrega os mesmos 60 kg."""
    hub, post, _new = network
    _join(hub, post)
    _product, _buyer, sale = _stock_and_sale(hub, 100)
    hub.send(post)
    with _at(post) as svcs:
        _refused(svcs, sale, 60, RejectionDestination.LOSS_OR_DISCARD)
    post.send(hub)
    with _at(hub) as svcs:
        svcs.sale_delivery_service.record_event(SaleDeliveryCreateDTO(
            command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id, delivery_type=DELIVERY,
            delivery_date=TODAY, quantity=Decimal(100), replacement_reason="perdido no caminho"))
    hub.send(post)
    with _at(post) as svcs:
        assert (_line(svcs, sale).pending_quantity, _line(svcs, sale).elsewhere_quantity) == (0, 100)
    assert _both_books(hub, post) == [(), ()]


def test_each_station_replaces_its_own_loss_without_a_manager(network):
    hub, post, _new = network
    _join(hub, post)
    product, _buyer, sale = _stock_and_sale(hub, 100)
    hub.send(post)
    for station in (hub, post):
        with _at(station) as svcs:
            _refused(svcs, sale, 50, RejectionDestination.LOSS_OR_DISCARD)
    post.send(hub)
    hub.send(post)
    for station, other in ((hub, post), (post, hub)):
        with _at(station) as svcs:
            assert _line(svcs, sale).pending_quantity == 50
            _event(svcs, sale, DELIVERY, 50, 50)
        station.send(other)
    for station in (hub, post):
        with _at(station) as svcs:
            assert (_line(svcs, sale).pending_quantity, _own(svcs, product)) == (0, 100)
    assert _both_books(hub, post) == [(), ()]


def test_the_form_asks_the_manager_why(network, monkeypatch):
    hub, post, _new = network
    _join(hub, post)
    _product, _buyer, sale = _stock_and_sale(hub, 100)
    with _at(hub) as svcs:
        _event(svcs, sale, DELIVERY, 60, 60)
    hub.send(post)
    asked, answers = [], [None, "a carga virou no rio"]
    monkeypatch.setattr(sale_deliveries_dialog, "ask_reason", lambda _p, _t, text, **_k: asked.append(text) or answers.pop(0))
    with _at(post) as svcs:
        form = SaleDeliveryEventDialog(
            svcs.sale_delivery_service, svcs.sale_service.get_sale(sale.id), DELIVERY)
        form.qty_input.setText("100")
        form._on_save()
        assert form.created_event is None and "sai do estoque de novo" in asked[0]
        form._on_save()
        assert form.created_event.quantity == 100 and len(asked) == 2
        form.close()


@pytest.mark.parametrize(("here", "elsewhere"), [("60.5", "0"), ("0", "7"), ("1", "1234.5"), ("0", "0")])
@pytest.mark.parametrize("text", ["Entrega em partes da venda 1234abcd (NF 1)", "Retorno da recusa 1234abcd"])
def test_the_written_loss_goes_and_comes_back(text, here, elsewhere):
    here, elsewhere = Decimal(here), Decimal(elsewhere)
    assert lost_in(text + lost_note(here, elsewhere, "kg"), "kg") == (here, elsewhere)


@pytest.mark.parametrize("typed", ["", " · perdido na venda até aqui: 9,000 kg", "NF · perdido na venda até aqui: 9,000 kg"])
def test_what_a_person_types_is_not_a_written_loss(typed):
    assert lost_in(f"Entrega em partes da venda 1234abcd ({typed})", "kg") == (0, 0)


def test_a_return_made_there_is_not_made_again(network):
    hub, post, _new = network
    _join(hub, post)
    product, _buyer, sale = _stock_and_sale(hub, 100, at_once=True)
    with _at(hub) as svcs:
        _event(svcs, sale, RETURN, 30)
    hub.send(post)
    with _at(post) as svcs:
        line = _line(svcs, sale)
        assert (line.returnable_quantity, line.pending_quantity) == (70, 0)
        with pytest.raises(ValidationError, match="já registrou a devolução de 30,0 kg"):
            _event(svcs, sale, RETURN, 71)
        _event(svcs, sale, RETURN, 70)
        assert _own(svcs, product) == 300


def test_the_same_return_made_twice_is_reported_by_both(network):
    hub, post, _new = network
    _join(hub, post)
    _product, _buyer, sale = _stock_and_sale(hub, 100, at_once=True)
    hub.send(post)
    for station in (hub, post):
        with _at(station) as svcs:
            _event(svcs, sale, RETURN, 60)
    post.send(hub)
    hub.send(post)
    for problems in _both_books(hub, post):
        assert len(problems) == 1 and "voltaram 20,0 kg de Cacau a mais do que saíram" in problems[0]


def test_an_undone_acceptance_is_not_a_repeated_delivery(network):
    """Sem aceite, o que já voltou ao estoque não está com o comprador."""
    hub, post, _new = network
    _join(hub, post)
    _product, _buyer, sale = _stock_and_sale(hub, 100)
    with _at(hub) as svcs:
        row = _event(svcs, sale, DELIVERY, 50, 30)
        svcs.sale_delivery_service.register_rejection_destination(
            command_id=str(uuid4()), delivery_id=row.id, destination=RejectionDestination.RETURNED_TO_STOCK,
            quantity=Decimal(20), destination_date=TODAY)
    hub.send(post)
    with _at(post) as svcs:
        _event(svcs, sale, DELIVERY, 10, 10)
    post.send(hub)
    with _at(hub) as svcs:
        svcs.sale_delivery_service.undo_acceptance(row.id, reason="aceite lançado errado")
        _event(svcs, sale, DELIVERY, 60, 60)
    assert _both_books(hub) == [()]


def test_what_the_post_delivered_is_no_longer_promised(network):
    """O aviso ao vender e a tela Entregas dizem o mesmo."""
    hub, post, _new = network
    _join(hub, post)
    product, _buyer, sale = _stock_and_sale(hub, 100, 50)
    assert promised_by_product(hub.session) == {(product, "kg"): 150}
    hub.send(post)
    with _at(post) as svcs:
        for number, quantity in enumerate((100, 20)):
            svcs.sale_delivery_service.record_event(SaleDeliveryCreateDTO(
                command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[number].id,
                delivery_type=DELIVERY, delivery_date=TODAY, quantity=Decimal(quantity)))
    post.send(hub)
    assert promised_by_product(hub.session) == {(product, "kg"): 30}


def test_two_deliveries_before_the_sync_are_reported_by_both(network):
    """Sem sincronizar, nenhuma das duas sabe da outra. Depois, a conferência acusa nas duas."""
    hub, post, _new = network
    _join(hub, post)
    _product, _buyer, sale = _stock_and_sale(hub, 100)
    hub.send(post)
    with _at(hub) as svcs:
        _event(svcs, sale, DELIVERY, 60, 60)
    with _at(post) as svcs:
        _event(svcs, sale, DELIVERY, 100, 100)
    post.send(hub)
    hub.send(post)
    for problems in _both_books(hub, post):
        assert len(problems) == 1 and "saíram 160,0 kg de Cacau" in problems[0] and "vendidos 100,0 kg" in problems[0]
    with _at(post) as svcs:
        _event(svcs, sale, RETURN, 60)  # a entrega lançada a mais se desfaz onde foi feita
    post.send(hub)
    assert _both_books(hub, post) == [(), ()]
