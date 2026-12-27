# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Auditoria independente de 27/12/2026: aceite além do vendido, saldo por dia, preço em dobro e contribuição perdida.

X-06: o comprador nunca aceita mais do que comprou, mesmo com aceite desfeito.
X-07: a saída de hoje não usa a entrada de amanhã, e a contagem não cria o produto que ela traz.
X-08: a liberação e o estorno olham o saldo do próprio cooperado em cada dia.
X-09: duas correções da mesma entrega não viram duas dívidas.
X-10: a venda com baixa na hora recusa a origem e avisa que não gera contribuição.
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from coopera.application import dtos as d
from coopera.application.books_check_service import BooksCheckService
from coopera.application.bootstrap import build_application_services
from coopera.application.fixation_rules import PriceLimit
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    BuyerType,
    MovementType,
    RejectionDestination,
    SaleDeliveryType,
    UserRole,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    CustodyAuthorizationModel,
    InventoryMovementModel,
    PriceFixationModel,
    ReceivingModel,
    SaleDeliveryModel,
    SaleItemMemberOriginModel,
)
from coopera.infrastructure.repositories.receiving_repo import ReceivingRepository
from coopera.presentation.dialogs import sale_deliveries_dialog
from coopera.presentation.dialogs.physical_count_dialog import PhysicalCountDialog
from coopera.presentation.views import sales_view as sales_view_module
from coopera.presentation.views.custody_authorizations_panel import _LIMIT_REASONS

TODAY = date.today()
TOMORROW = TODAY + timedelta(days=1)


def ago(days: int) -> date:
    return TODAY - timedelta(days=days)


class Coop:
    """Cooperativa sintética com dois cooperados, um produto e um comprador."""

    def __init__(self):
        SessionContext.set_current_user(
            d.UserDTO(id=str(uuid4()), username="gestor", full_name="Gestor", role=UserRole.GESTOR))
        self.svcs = build_application_services()
        self.product = self.svcs.product_service.create_product(d.ProductCreateDTO(name="Mel", default_unit="kg"))
        self.ana, self.beto = (self._person(name) for name in ("Ana", "Beto"))
        self.buyer = self.svcs.buyer_service.create_buyer(d.BuyerCreateDTO("Feira", BuyerType.FEIRANTE))

    def _person(self, name: str) -> SimpleNamespace:
        member = self.svcs.member_service.create_member(d.MemberCreateDTO(name, community="Moju"))
        return SimpleNamespace(
            id=member.id, name=name, origin=self.svcs.receiving_service.create_origin(member.id, f"Lote {name}").id)

    def deliver(self, person, quantity, day=TODAY, previous=None):
        service = self.svcs.receiving_service
        row = service.submit_proposal(ReceivingProposalDTO(
            command_id=str(uuid4()), receipt_id=str(uuid4()), member_id=person.id, origin_id=person.origin,
            product_id=self.product.id, unit="kg", measurement_mode="DIRECT", occurred_on=day,
            measured_quantity=Decimal(quantity), notes="Entrega de ensaio", previous_receipt_id=previous))
        return service.confirm(ReceivingDecisionDTO(row.id, str(uuid4()), row.version, Decimal(quantity)))

    def reverse(self, receipt):
        return self.svcs.receiving_service.reverse(receipt.id, str(uuid4()), receipt.version, "Pesagem errada")

    def release(self, person, quantity, day=TODAY, receipt=None):
        return self.svcs.custody_authorization_service.authorize_release(d.CustodyAuthorizationCreateDTO(
            str(uuid4()), person.id, self.product.id, Decimal(quantity), day, "Termo",
            receiving_id=receipt.id if receipt else None))

    def move(self, quantity, day=TODAY, kind=MovementType.ENTRY_INVENTORY_ADJUSTMENT):
        return self.svcs.inventory_service.register_movement(d.InventoryMovementCreateDTO(
            product_id=self.product.id, movement_type=kind, quantity=Decimal(quantity), unit="kg", movement_date=day,
            notes="Ajuste de ensaio"))

    def sale_dto(self, quantity, day=TODAY):
        return d.SaleCreateDTO(
            self.buyer.id, day, [d.SaleItemCreateDTO(self.product.id, Decimal(quantity), "kg", Decimal(20))])

    def sell(self, quantity, day=TODAY, *, in_parts=False):
        return self.svcs.sale_service.create_sale(self.sale_dto(quantity, day), defer_stock_exit=in_parts)

    def hand_over(self, sale, quantity, accepted=None, kind=SaleDeliveryType.DELIVERY):
        return self.svcs.sale_delivery_service.record_event(d.SaleDeliveryCreateDTO(
            command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id, delivery_type=kind,
            quantity=Decimal(quantity), delivery_date=TODAY, accepted_quantity=accepted))

    def send_back(self, delivery, quantity):
        self.svcs.sale_delivery_service.register_rejection_destination(
            command_id=str(uuid4()), delivery_id=delivery.id, destination=RejectionDestination.RETURNED_TO_STOCK,
            quantity=Decimal(quantity), destination_date=TODAY)

    def accept(self, delivery, quantity):
        return self.svcs.sale_delivery_service.register_acceptance(delivery.id, Decimal(quantity))

    def undo(self, delivery):
        return self.svcs.sale_delivery_service.undo_acceptance(delivery.id, reason="Engano")

    def with_buyer(self, sale) -> Decimal:
        return self.svcs.sale_delivery_service.get_delivery_summary(sale.id)[0].net_delivered_quantity

    def own(self) -> Decimal:
        return self.svcs.inventory_service.get_product_balance(self.product.id).own_balance

    def count(self, quantity, day=TODAY):
        return self.svcs.inventory_service.apply_physical_count(
            command_id=str(uuid4()), count_date=day, reason="Conferência",
            items=[d.PhysicalCountItemDTO(self.product.id, Decimal(quantity))])

    def policy(self, rate="10"):
        self.svcs.contribution_service.create_policy(
            d.ContributionPolicyCreateDTO("Taxa", "ALL", Decimal(rate), ago(30)))

    def problems(self) -> list[str]:
        return [text for item in BooksCheckService().run().items for text in item.problems]


@pytest.fixture
def coop(test_engine):
    QApplication.instance() or QApplication([])
    return Coop()


# --- X-06 -----------------------------------------------------------------------------------------


def _replaced(coop):
    """100 vendidos; de 100 entregues, 40 recusados; outros 40 entregues no lugar, ainda sem aceite."""
    coop.move("200")
    sale = coop.sell("100", in_parts=True)
    first = coop.hand_over(sale, "100", Decimal(60))
    return sale, first, coop.hand_over(sale, "40")


def test_the_buyer_never_accepts_more_than_was_sold(coop):
    sale, first, second = _replaced(coop)
    coop.undo(first)
    with pytest.raises(ValidationError, match=r"vendeu 100,0 kg.*já somam 40,0 kg.*até 60,0 kg"):
        coop.accept(first, "100")
    coop.accept(first, "60")
    coop.accept(second, "40")
    assert coop.with_buyer(sale) == 100
    assert coop.problems() == []


def test_the_other_order_also_closes_and_a_zero_is_always_accepted(coop):
    sale, first, second = _replaced(coop)
    coop.undo(first)
    with pytest.raises(ValidationError, match=r"já somam 100,0 kg.*até 0,0 kg"):
        coop.accept(second, "0.001")
    coop.accept(second, "0")  # o comprador ficou com a primeira inteira e devolveu a reposição
    coop.accept(first, "100")
    assert coop.with_buyer(sale) == 100
    assert coop.problems() == []


def test_a_zero_is_accepted_even_when_the_others_already_pass_what_was_sold(coop):
    coop.move("200")
    sale = coop.sell("100", in_parts=True)
    first = coop.hand_over(sale, "100", Decimal(60))
    coop.hand_over(sale, "40", Decimal(30))
    last = coop.hand_over(sale, "10")
    coop.undo(first)
    with pytest.raises(ValidationError, match=r"já somam 130,0 kg.*até 0,0 kg"):
        coop.accept(last, "10")
    coop.accept(last, "0")
    coop.accept(first, "70")
    assert coop.with_buyer(sale) == 100


def test_a_refusal_that_came_back_leaves_room_for_the_replacement(coop):
    sale, first, second = _replaced(coop)
    coop.send_back(first, "40")
    coop.undo(first)
    coop.accept(second, "40")  # os 40 devolvidos já não estão com o comprador
    coop.accept(first, "60")
    assert coop.with_buyer(sale) == 100


def test_what_was_returned_can_be_delivered_and_accepted_again(coop):
    coop.move("200")
    sale = coop.sell("100")  # baixa na hora: já está tudo com o comprador
    coop.hand_over(sale, "20", kind=SaleDeliveryType.RETURN)
    again = coop.hand_over(sale, "20")
    coop.accept(again, "20")
    assert coop.with_buyer(sale) == 100
    assert coop.problems() == []


def test_the_books_show_an_acceptance_undone_and_never_redone(coop):
    sale, first, _second = _replaced(coop)
    assert coop.problems() == []
    coop.undo(first)
    (text,) = coop.problems()
    assert sale.id[:8] in text and "vendidos 100,0 kg" in text and "140,0 kg com o comprador" in text


def test_the_books_show_what_the_old_version_accepted_in_excess(coop):
    sale = coop.move("200") and coop.sell("100")
    coop.hand_over(sale, "20", kind=SaleDeliveryType.RETURN)
    again = coop.hand_over(sale, "20", Decimal(20))
    assert coop.problems() == []
    with get_session_factory()() as s:
        row = s.get(SaleDeliveryModel, again.id)
        row.quantity = row.accepted_quantity = Decimal("20.001")
        s.commit()
    assert any("100,001 kg com o comprador" in text for text in coop.problems())


# --- X-07 -----------------------------------------------------------------------------------------


def test_goods_dated_tomorrow_are_not_sold_today(coop):
    coop.move("100", TOMORROW)
    with pytest.raises(ValidationError, match="entrada com data posterior"):
        coop.sell("100")
    coop.move("30")
    coop.sell("30")
    with pytest.raises(ValidationError, match="há 0,0 kg"):
        coop.sell("0.001")
    coop.sell("100", TOMORROW)
    assert coop.own() == 0


def test_every_way_out_of_today_follows_the_same_rule(coop):
    coop.move("100", TOMORROW)
    sale = coop.sell("50", in_parts=True)
    with pytest.raises(ValidationError, match="entrada com data posterior"):
        coop.hand_over(sale, "50")
    with pytest.raises(ValidationError, match="entrada com data posterior"):
        coop.move("50", kind=MovementType.EXIT_INVENTORY_ADJUSTMENT)


def test_an_exit_dated_tomorrow_also_takes_from_what_can_leave_today(coop):
    coop.move("100")
    coop.sell("70", TOMORROW)
    coop.sell("30")
    with pytest.raises(ValidationError, match="insuficiente"):
        coop.sell("0.001")


def test_the_count_of_today_never_creates_what_arrives_tomorrow(coop):
    coop.move("100", TOMORROW)
    with pytest.raises(ValidationError, match=f"{TOMORROW:%d/%m/%Y}"):
        coop.count("100")
    assert coop.own() == 100
    assert coop.count("0").movements_created == 0  # bate com o livro de hoje: nada a acertar
    assert coop.count("98", TOMORROW).movements_created == 1
    assert coop.own() == 98


def test_the_count_window_offers_the_date_the_message_asks_for(coop, monkeypatch):
    """Achado do juiz: a mensagem mandava usar amanhã, a janela não deixava, e ontem criava o produto."""
    coop.move("100", TOMORROW)
    window = PhysicalCountDialog(coop.svcs.inventory_service, coop.svcs.inventory_service.get_stock_position())
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _title, text, *_a: said.append(text))
    monkeypatch.setattr(PhysicalCountDialog, "_confirms", lambda *_a: True)
    assert window.table.item(0, 1).text() == "0,0"  # o saldo de hoje, sem o que tem data de amanhã
    window.reason_input.setText("Conferência")
    window._count_inputs[0].setText("98")
    for day in (TODAY, ago(1)):
        window.date_edit.setDate(QDate(day.year, day.month, day.day))
        window._on_apply()
        assert f"com a data de {TOMORROW:%d/%m/%Y}" in said.pop() and coop.own() == 100
    window.date_edit.setDate(QDate(TOMORROW.year, TOMORROW.month, TOMORROW.day))
    assert window.table.item(0, 1).text() == "100,0"
    window._on_apply()
    assert (said, coop.own()) == ([], 98)


def test_a_date_that_is_far_away_is_shown_and_does_not_send_to_an_impossible_count(coop):
    coop.move("100")
    with get_session_factory()() as s:  # o programa recusa esta data; viria de um relógio errado
        s.scalars(select(InventoryMovementModel)).one().movement_date = TODAY + timedelta(days=30)
        s.commit()
    with pytest.raises(ValidationError, match="movimentação de ajuste"):
        coop.count("95")
    (text,) = coop.problems()
    assert f"{TODAY + timedelta(days=30):%d/%m/%Y}, que ainda não chegou" in text


def test_the_count_window_stops_today_when_nothing_is_dated_later(coop):
    coop.move("100")
    window = PhysicalCountDialog(coop.svcs.inventory_service, coop.svcs.inventory_service.get_stock_position())
    assert window.date_edit.maximumDate() == QDate.currentDate()


def test_a_base_that_sold_before_the_entry_is_not_hidden_by_the_count(coop):
    """O estado que a 0.10.1 deixava: venda de hoje sobre a entrada de amanhã."""
    sale_day = coop.move("100")
    coop.sell("100")
    with get_session_factory()() as s:
        s.get(InventoryMovementModel, sale_day.id).movement_date = TOMORROW
        s.commit()
    assert any("negativo" in text and f"{TODAY:%d/%m/%Y}" in text for text in coop.problems())
    with pytest.raises(ValidationError, match="depois desta contagem"):
        coop.count("0")
    assert coop.own() == 0


def test_a_delivery_dated_tomorrow_is_released_with_its_own_date(coop):
    receipt = coop.deliver(coop.ana, "50", TOMORROW)
    for cited, reason in ((None, "Ana tinha 0,0 kg"), (receipt, "não pode ser anterior à data da entrega")):
        with pytest.raises(ValidationError, match=reason):
            coop.release(coop.ana, "10", TODAY, cited)
    coop.release(coop.ana, "10", TOMORROW)
    release = coop.release(coop.ana, "40", TOMORROW, receipt)
    coop.svcs.custody_authorization_service.revoke_authorization(release.id, reason="Engano")
    assert (coop.own(), coop.problems()) == (10, [])


# --- X-08 -----------------------------------------------------------------------------------------


def test_nobody_is_released_before_delivering_with_the_goods_of_another(coop):
    beto = coop.deliver(coop.beto, "100", ago(10))
    coop.deliver(coop.ana, "100", ago(2))
    with pytest.raises(ValidationError, match=rf"em {ago(5):%d/%m/%Y} Ana tinha 0,0 kg"):
        coop.release(coop.ana, "100", ago(5))
    coop.release(coop.ana, "100", ago(2))
    assert coop.reverse(beto).status.value == "REVERSED"


def test_an_old_release_leaves_room_for_the_ones_already_made_after_it(coop):
    coop.deliver(coop.beto, "500", ago(20))
    coop.deliver(coop.ana, "50", ago(10))
    coop.release(coop.ana, "30", ago(6))
    coop.deliver(coop.ana, "40", ago(3))
    with pytest.raises(ValidationError, match=rf"em {ago(6):%d/%m/%Y} Ana tinha 20,0 kg"):
        coop.release(coop.ana, "21", ago(8))
    coop.release(coop.ana, "20", ago(8))
    coop.release(coop.ana, "40", ago(3))


def test_the_books_show_a_release_dated_before_the_delivery(coop):
    coop.deliver(coop.beto, "100", ago(10))
    coop.deliver(coop.ana, "100", ago(2))
    release = coop.release(coop.ana, "60", ago(2))
    assert coop.problems() == []
    with get_session_factory()() as s:  # o que a 0.10.1 deixava gravar
        s.get(CustodyAuthorizationModel, release.id).authorization_date = ago(5)
        s.commit()
    (text,) = coop.problems()
    assert "Ana, Mel" in text and f"{ago(5):%d/%m/%Y}" in text and "60,0 kg" in text


def test_reversal_never_leans_on_the_goods_of_another_in_a_past_day(coop):
    beto = coop.deliver(coop.beto, "100", ago(10))
    first = coop.deliver(coop.ana, "100", ago(10))
    coop.release(coop.ana, "60", ago(6))
    coop.deliver(coop.ana, "100", ago(3))
    with pytest.raises(ValidationError, match=rf"em {ago(6):%d/%m/%Y}, 60,0 kg"):
        coop.reverse(first)
    assert coop.reverse(beto).status.value == "REVERSED"


def test_reversal_of_a_later_delivery_ignores_the_days_before_it(coop):
    coop.deliver(coop.ana, "50", ago(10))
    coop.release(coop.ana, "50", ago(8))
    later = coop.deliver(coop.ana, "30", ago(3))
    assert coop.reverse(later).status.value == "REVERSED"


# --- X-09 -----------------------------------------------------------------------------------------


def _two_corrections(coop, *, extra="0"):
    """A entrega de 100 foi estornada e corrigida em duas estações: chegam as duas correções."""
    if extra != "0":
        coop.deliver(coop.ana, extra, ago(5))
    wrong = coop.reverse(coop.deliver(coop.ana, "90", ago(5)))
    here = coop.deliver(coop.ana, "100", ago(5), previous=wrong.id)
    with get_session_factory()() as s:
        row = s.get(ReceivingModel, here.id)
        copy = {column.name: getattr(row, column.name) for column in ReceivingModel.__table__.columns}
        copy |= {"id": str(uuid4()), "proposal_command_id": str(uuid4()), "decision_command_id": str(uuid4()),
                 "accepted_quantity": Decimal(98), "net_quantity": Decimal(98), "measured_quantity": Decimal(98)}
        s.add(ReceivingModel(**{key: value for key, value in copy.items() if key in ReceivingModel.__table__.columns}))
        s.commit()
    return here, copy["id"]


def _fix(coop, quantity, *, release=None, receipt=None):
    return coop.svcs.price_fixation_service.create_fixation(d.PriceFixationCreateDTO(
        command_id=str(uuid4()), member_id=coop.ana.id, product_id=coop.product.id, fixation_date=TODAY,
        fixed_quantity=Decimal(quantity), unit="kg", unit_price=Decimal(10), custody_authorization_id=release,
        receiving_id=receipt, create_payable_title=True))


def test_two_corrections_of_one_delivery_never_become_two_debts(coop):
    here, there = _two_corrections(coop)
    for receipt in (here.id, there):
        with pytest.raises(ValidationError, match=r"em conciliação.*estorne em Recebimentos"):
            _fix(coop, "1", receipt=receipt)
    assert coop.svcs.price_fixation_service.list_fixations() == []
    assert any("2 correções valendo ao mesmo tempo" in text for text in coop.problems())
    service = coop.svcs.receiving_service
    row = next(r for r in service.list_receipts() if r.id == there)
    with get_session_factory()() as s:  # a outra estação trouxe também a movimentação de estoque dela
        exits = s.get(ReceivingModel, there)
        exits.status = "REVERSED"
        s.commit()
    assert row.has_correction_conflict
    _fix(coop, "100", receipt=here.id)
    assert not any("correções" in text or "preço fixado, mas" in text for text in coop.problems())


def test_a_release_does_not_price_the_delivery_under_review(coop):
    _here, there = _two_corrections(coop, extra="30")
    release = coop.release(coop.ana, "30")
    _fix(coop, "30", release=release.id)
    with get_session_factory()() as s:  # liberação antiga, de quando a entrega ainda não estava em conciliação
        s.get(CustodyAuthorizationModel, release.id).quantity = Decimal(80)
        s.commit()
    balance = coop.svcs.price_fixation_service.list_price_balances()[release.id]
    assert (balance.remaining, balance.limit) == (Decimal("0.000"), PriceLimit.UNDER_REVIEW)
    assert "conciliação" in _LIMIT_REASONS[balance.limit]
    with pytest.raises(ValidationError, match=r"Fora ela, faltam 0,0 kg"):
        _fix(coop, "1", release=release.id)
    assert there


def test_another_delivery_never_pays_for_the_one_under_review(coop):
    here, _there = _two_corrections(coop, extra="30")
    with pytest.raises(ValidationError, match="desta entrega: ela está em conciliação"):
        _fix(coop, "10", receipt=here.id)


def test_an_open_sync_conflict_also_waits_before_the_price(coop, monkeypatch):
    receipt = coop.deliver(coop.ana, "50", ago(5))
    monkeypatch.setattr(ReceivingRepository, "open_conflicts", lambda *_a: {receipt.id})
    with pytest.raises(ValidationError, match="conflito em Sincronização"):
        _fix(coop, "10", receipt=receipt.id)
    monkeypatch.undo()
    _fix(coop, "10", receipt=receipt.id)


def test_the_books_count_the_repeated_delivery_once(coop):
    here, _there = _two_corrections(coop)
    with get_session_factory()() as s:  # os dois preços que a 0.10.1 deixava fixar
        for quantity in ("100", "98"):
            s.add(PriceFixationModel(
                id=str(uuid4()), device_id="d", command_id=str(uuid4()), member_id=coop.ana.id,
                product_id=coop.product.id, receiving_id=here.id, fixation_date=TODAY, fixed_quantity=Decimal(quantity),
                unit="kg", unit_price=Decimal(10), gross_amount=Decimal(quantity) * 10, status="CONFIRMED"))
        s.commit()
    assert any("198,0 kg de Mel com preço fixado, mas só 100,0 kg entregues" in text for text in coop.problems())


# --- X-10 -----------------------------------------------------------------------------------------


def _origin(coop, sale, release, quantity):
    return coop.svcs.automatic_contribution_service.register_sale_item_origin(
        command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=coop.ana.id, quantity=Decimal(quantity),
        custody_authorization_id=release.id)


def _released(coop, quantity="100"):
    coop.deliver(coop.ana, quantity, ago(5))
    return coop.release(coop.ana, quantity, ago(5))


def test_a_sale_that_left_at_once_refuses_the_origin_and_says_how(coop):
    coop.policy()
    release = _released(coop)
    sale = coop.sell("40")
    assert coop.svcs.automatic_contribution_service.was_sold_at_once(sale.items[0].id)
    with pytest.raises(ValidationError, match="Entregar depois, em partes"):
        _origin(coop, sale, release, "40")
    in_parts = coop.sell("60", in_parts=True)
    assert not coop.svcs.automatic_contribution_service.was_sold_at_once(in_parts.items[0].id)
    _origin(coop, in_parts, release, "60")
    coop.hand_over(in_parts, "60", Decimal(60))
    (charged,) = coop.svcs.contribution_service.list_assessments()
    assert charged.computed_amount == Decimal("120.00")
    assert coop.problems() == []


def test_the_warning_appears_only_when_a_contribution_may_be_lost(coop):
    def skipped(quantity="10", day=TODAY):
        return coop.svcs.automatic_contribution_service.contribution_skipped_at_once(coop.sale_dto(quantity, day))

    release = _released(coop)
    assert skipped() is None  # sem política
    coop.policy()
    found = skipped()
    assert (found.products, found.rate_percent) == (("Mel",), Decimal("10.00"))
    assert skipped(day=ago(60)) is None  # a política ainda não valia
    assert skipped(day=ago(6)) is None  # a liberação é de depois desta venda
    assert skipped(day=ago(5)) == found
    sale = coop.sell("100", in_parts=True)
    _origin(coop, sale, release, "100")
    assert skipped() is None  # tudo o que foi liberado já é origem de outra venda


def test_an_own_product_is_sold_without_any_warning(coop):
    coop.policy()
    coop.move("100")
    coop.deliver(coop.ana, "10")  # guardado, não liberado
    skipped = coop.svcs.automatic_contribution_service.contribution_skipped_at_once
    assert skipped(coop.sale_dto("10")) is None
    own = coop.sale_dto("10")
    coop.product = coop.svcs.product_service.create_product(d.ProductCreateDTO(name="Cacau", default_unit="kg"))
    _released(coop)
    assert skipped(own) is None  # o que há de cooperado é de outro produto


def test_the_books_show_the_origin_the_old_version_took_without_charging(coop):
    release = _released(coop)
    sale = coop.sell("40")
    with get_session_factory()() as s:
        s.add(SaleItemMemberOriginModel(
            id=str(uuid4()), device_id="d", command_id=str(uuid4()), sale_item_id=sale.items[0].id,
            member_id=coop.ana.id, custody_authorization_id=release.id, quantity=Decimal(40), unit="kg"))
        s.commit()
    assert coop.problems() == []  # sem política, a origem só diz de onde veio
    coop.policy()
    (text,) = coop.problems()
    assert "40,0 kg" in text and "não gerou contribuição" in text
    (row,) = coop.svcs.automatic_contribution_service.list_sale_item_origins(sale.items[0].id)
    coop.svcs.automatic_contribution_service.withdraw_sale_item_origin(row.id, reason="Venda sem contribuição")
    assert coop.problems() == []


def test_the_origin_window_explains_the_sale_that_left_at_once(coop):
    _released(coop)
    sale = coop.sell("40")
    window = sale_deliveries_dialog.SaleItemOriginsDialog(
        coop.svcs.automatic_contribution_service, coop.svcs.sale_delivery_service, sale,
        member_service=coop.svcs.member_service)
    assert not window.btn_register.isEnabled()
    assert "Entregar depois, em partes" in window.hint_label.text()


@pytest.mark.parametrize("answer", ["Yes", "No"])
@pytest.mark.parametrize("in_parts", [False, True])
def test_the_sale_window_asks_before_losing_the_contribution(coop, monkeypatch, answer, in_parts):
    coop.policy()
    _released(coop)
    view = sales_view_module.SalesView(
        coop.svcs.sale_service, coop.svcs.buyer_service, coop.svcs.product_service, None,
        member_service=coop.svcs.member_service, sale_delivery_service=coop.svcs.sale_delivery_service,
        automatic_contribution_service=coop.svcs.automatic_contribution_service)
    asked, opened = [], []
    turns = iter([QDialog.DialogCode.Accepted, QDialog.DialogCode.Rejected])

    class Window:
        def __init__(self, **_):
            opened.append(self)
            self.in_parts_check = SimpleNamespace(isChecked=lambda: in_parts)

        def exec(self):
            return next(turns)

        def get_create_dto(self):
            return coop.sale_dto("40")

    monkeypatch.setattr(sales_view_module, "SaleDialog", Window)
    monkeypatch.setattr(QMessageBox, "information", lambda *_a, **_k: None)
    monkeypatch.setattr(QMessageBox, "question", lambda _p, title, text, *_a, **_k: (
        asked.append((title, text)), getattr(QMessageBox.StandardButton, answer))[1])
    view._open_new_sale_dialog()
    assert len(opened) == 1  # a mesma janela volta, com tudo digitado
    assert len(coop.svcs.sale_service.list_sales()) == (1 if in_parts or answer == "Yes" else 0)
    assert [title for title, _ in asked] == ([] if in_parts else ["Venda sem contribuição"])
    if asked:
        assert "Mel" in asked[0][1] and "10,00%" in asked[0][1]
