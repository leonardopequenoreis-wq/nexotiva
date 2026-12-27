# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Etapa 2 do exame duplo-cego (24/12/2026): L-02, L-05, L-03/S-07, S-11 e S-15.

O estoque não sai antes de chegar, a contagem antiga não desconta de novo, a reserva é de quem reservou, o
preço usado numa venda não some e a unidade de um produto com contrato não muda.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from random import Random
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox
from sqlalchemy import update

from coopera.application.books_check_service import BooksCheckService
from coopera.application.dtos import (
    BuyerCreateDTO,
    CommercialContractCreateDTO,
    ContractItemCreateDTO,
    InventoryMovementCreateDTO,
    PhysicalCountItemDTO,
    PriceFixationCreateDTO,
    ProductionCostCreateDTO,
    ProductUpdateDTO,
    SaleCreateDTO,
    SaleDeliveryCreateDTO,
    SaleItemCreateDTO,
    StockReservationCreateDTO,
)
from coopera.domain.entities import InventoryMovement
from coopera.domain.exceptions import ValidationError
from coopera.domain.stock_notes import RETURN_NOTE
from coopera.domain.value_objects import (
    AllocationMethod,
    BuyerType,
    CostCategory,
    MovementType,
    PriceFixationStatus,
    RejectionDestination,
    SaleDeliveryType,
    SaleStatus,
    StockReservationStatus,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import PriceFixationModel
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.presentation.dialogs.sale_deliveries_dialog import SaleDeliveryEventDialog
from coopera.presentation.views import sales_view
from coopera.utils.formatting import format_quantity
from tests.integration.test_numbers_on_paper_r6 import _Coop

TODAY = date.today()
D = Decimal


def ago(days: int) -> date:
    return TODAY - timedelta(days=days)


class _Stock(_Coop):
    def move(self, product, kind, quantity, day=TODAY):
        return self.svcs.inventory_service.register_movement(InventoryMovementCreateDTO(
            product_id=product, movement_type=kind, quantity=D(quantity), unit="kg", movement_date=day,
            notes="Conferência",
        ))

    def arrive(self, product, quantity, day=TODAY):
        return self.move(product, MovementType.ENTRY_PRODUCTION, quantity, day)

    def lose(self, product, quantity, day=TODAY):
        return self.move(product, MovementType.EXIT_LOSS, quantity, day)

    def sell_on(self, product, quantity, day=TODAY, *, later=False, buyer=None):
        return self.svcs.sale_service.create_sale(
            SaleCreateDTO(buyer or self.buyer, day, [SaleItemCreateDTO(product, D(quantity), "kg", D("10"))]),
            defer_stock_exit=later,
        )

    def hand_over(self, sale, quantity, day=TODAY, reservation=None):
        return self.svcs.sale_delivery_service.record_event(SaleDeliveryCreateDTO(
            command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id,
            delivery_type=SaleDeliveryType.DELIVERY, quantity=D(quantity), delivery_date=day,
            reservation_id=reservation,
        ))

    def reserve(self, product, quantity, buyer=None):
        return self.svcs.stock_reservation_service.create_reservation(StockReservationCreateDTO(
            command_id=str(uuid4()), product_id=product, quantity=D(quantity), buyer_id=buyer,
            reference_type="CONTRATO",
        ))

    def count(self, product, counted, day=TODAY, command=None):
        return self.svcs.inventory_service.apply_physical_count(
            command_id=command or str(uuid4()), items=[PhysicalCountItemDTO(product, D(counted))],
            count_date=day, reason="Conferência",
        )

    def own(self, product, until=None):
        return self.svcs.inventory_service.own_balances_on(until or TODAY)[product]

    def other_buyer(self):
        return self.svcs.buyer_service.create_buyer(BuyerCreateDTO(f"Feira {uuid4().hex[:6]}", BuyerType.FEIRANTE)).id


@pytest.fixture
def coop(db_session):
    app = QApplication.instance() or QApplication([])
    yield _Stock()
    app.processEvents()


# ------------------------------------------------------------------ L-05: saída antes de o produto chegar
@pytest.mark.parametrize("way", ["venda", "perda", "ajuste", "entrega"])
def test_goods_do_not_leave_before_they_arrive(coop, way):
    product = coop.product("Cacau")
    coop.arrive(product, "100", ago(3))
    promised = coop.sell_on(product, "80", ago(10), later=True)
    before = {
        "venda": lambda day: coop.sell_on(product, "40", day),
        "perda": lambda day: coop.lose(product, "40", day),
        "ajuste": lambda day: coop.move(product, MovementType.EXIT_INVENTORY_ADJUSTMENT, "40", day),
        "entrega": lambda day: coop.hand_over(promised, "40", day),
    }[way]
    with pytest.raises(ValidationError, match="falta uma entrada"):
        before(ago(4))
    assert coop.own(product) == D("100.000")
    before(ago(3))  # no próprio dia da chegada cabe
    assert coop.own(product) == D("60.000")


def test_old_exit_must_fit_in_every_day_since(coop):
    """Chegaram 100, saíram 90, chegaram 100: hoje há 110, mas no meio só havia 10."""
    product = coop.product("Cacau")
    coop.arrive(product, "100", ago(9))
    coop.lose(product, "90", ago(6))
    coop.arrive(product, "100", ago(2))
    with pytest.raises(ValidationError, match="havia 10,0 kg"):
        coop.lose(product, "11", ago(8))
    coop.lose(product, "10", ago(8))
    assert (coop.own(product, ago(5)), coop.own(product)) == (0, D("100.000"))


def test_missing_entry_registered_first_lets_the_old_sale_in(coop):
    product = coop.product("Cacau")
    coop.arrive(product, "50")
    with pytest.raises(ValidationError, match="falta uma entrada"):
        coop.sell_on(product, "20", ago(5))
    coop.arrive(product, "20", ago(6))
    coop.sell_on(product, "20", ago(5))
    assert (coop.own(product, ago(5)), coop.own(product)) == (0, D("50.000"))


def test_release_does_not_leave_custody_before_the_delivery(coop):
    product = coop.product("Cacau")
    coop.deliver(product, "30", ago(2))
    with pytest.raises(ValidationError, match="em custódia"):
        coop.release(product, "30", ago(5))
    coop.release(product, "30", ago(2))
    with pytest.raises(ValidationError, match="liberação de custódia"):
        coop.sell_on(product, "30", ago(3))
    coop.sell_on(product, "30", ago(2))


def test_revocation_cannot_take_back_what_was_not_there(coop):
    product = coop.product("Cacau")
    coop.deliver(product, "30", ago(8))
    release = coop.release(product, "30", ago(8))
    coop.sell_on(product, "30", ago(6))
    coop.arrive(product, "30", ago(1))
    service = coop.svcs.custody_authorization_service
    with pytest.raises(ValidationError, match="havia 0,0 kg"):
        service.revoke_authorization(release.id, reason="Engano", revocation_date=ago(5))
    service.revoke_authorization(release.id, reason="Engano", revocation_date=ago(1))


@pytest.mark.parametrize("in_parts", [False, True])
def test_wrong_sale_of_yesterday_can_be_done_again(coop, in_parts):
    """Cancelar e relançar com a data certa: o que voltou nunca saiu, e nenhuma entrada falsa é pedida."""
    product = coop.product("Cacau")
    coop.arrive(product, "100", ago(10))

    def sell(quantity):
        sale = coop.sell_on(product, quantity, ago(3), later=in_parts)
        if in_parts:
            coop.hand_over(sale, "40", ago(3))
            coop.hand_over(sale, str(D(quantity) - 40), ago(1))
        return sale

    coop.svcs.sale_service.cancel_sale(sell("100").id)
    assert coop.own(product) == D("100.000")
    with pytest.raises(ValidationError, match="havia 0,0 kg"):
        coop.lose(product, "1", ago(11))
    sell("100")
    assert coop.own(product) == 0
    coop.arrive(product, "5")
    with pytest.raises(ValidationError, match="falta uma entrada"):  # a segunda venda continua valendo
        coop.lose(product, "1", ago(1))


def test_cancelled_sale_gives_back_only_what_it_took(coop):
    """Foram 60 e voltaram 60; os 40 perdidos no meio continuam fora."""
    product = coop.product("Cacau")
    coop.arrive(product, "100", ago(10))
    coop.arrive(product, "10")
    sale = coop.sell_on(product, "60", ago(6))
    coop.lose(product, "40", ago(4))
    coop.svcs.sale_service.cancel_sale(sale.id)
    with pytest.raises(ValidationError, match="havia 60,0 kg"):
        coop.lose(product, "61", ago(8))
    coop.lose(product, "60", ago(8))
    assert coop.own(product) == D("10.000")


def test_wrong_release_can_be_revoked_and_done_again(coop):
    product = coop.product("Cacau")
    coop.deliver(product, "30", ago(8))
    release = coop.release(product, "30", ago(5))
    coop.svcs.custody_authorization_service.revoke_authorization(release.id, reason="Documento errado")
    coop.release(product, "30", ago(5))
    coop.sell_on(product, "30", ago(4))
    assert coop.own(product) == 0


def test_delivery_that_backed_an_old_release_is_not_reversed(coop):
    product = coop.product("Cacau")
    first, _second = coop.deliver(product, "100", ago(10)), coop.deliver(product, "100", ago(2))
    release = coop.release(product, "100", ago(5))
    service = coop.svcs.receiving_service

    def reverse():
        return service.reverse(first.id, str(uuid4()), first.version, "Engano")

    with pytest.raises(ValidationError, match="já liberados para venda dependiam dela"):
        reverse()
    coop.svcs.custody_authorization_service.revoke_authorization(release.id, reason="Engano")
    reverse()
    coop.release(product, "100", ago(2))
    assert coop.own(product) == D("100.000")


@pytest.mark.parametrize("seed", range(4))
def test_lowest_balance_matches_a_ledger_without_what_was_undone(coop, seed):
    """Conta própria: o menor saldo é o do livro refeito só com o que continua valendo."""
    rng, product = Random(seed), coop.product("Cacau")  # noqa: S311
    coop.arrive(product, "500", ago(20))
    coop.deliver(product, "200", ago(20))
    valid, repo, backs = [(ago(20), D(500))], InventoryRepository(), 0
    for _ in range(30):
        day, kilos, kind = ago(rng.randint(0, 18)), D(rng.randint(1, 30)), rng.choice(["entra", "perde", "vende", "partes", "partes", "libera"])
        undo = rng.random() < 0.5
        try:
            if kind == "entra":
                coop.arrive(product, kilos, day)
            elif kind == "perde":
                coop.lose(product, kilos, day)
            elif kind == "libera":
                release = coop.release(product, kilos, day)
                if undo:
                    coop.svcs.custody_authorization_service.revoke_authorization(release.id, reason="Engano")
                    continue
            elif kind == "partes":
                moves, cancelled = _sale_with_ups_and_downs(coop, product, rng, undo)
                backs += cancelled and any(q > 0 for _, q in moves)
                valid += [] if cancelled else moves
                continue
            else:
                sale = coop.sell_on(product, kilos, day)
                if undo:
                    coop.svcs.sale_service.cancel_sale(sale.id)
                    continue
        except ValidationError:
            continue
        valid.append((day, kilos if kind in ("entra", "libera") else -kilos))
    for back in range(20):
        since = ago(back)
        expected = min(sum(q for d, q in valid if d <= since + timedelta(days=n)) for n in range(back + 1))
        lowest, _when = repo.lowest_balance_since(product, since, unit="kg", custody_regime="OWN")
        assert lowest == expected, (seed, back)
    assert backs  # houve venda cancelada depois de devolução ou recusa


def test_returned_sale_can_be_cancelled_and_delivered_again_on_the_same_day(coop):
    """O caminho que a mensagem do preço fixado indica: cancelar e registrar de novo, com as mesmas datas."""
    product = coop.product("Cacau")
    coop.arrive(product, "40", ago(9))
    moves, cancelled = _deliver_and_return(coop, product, "40", ago(5), back="10")
    assert cancelled and moves
    coop.hand_over(coop.sell_on(product, "40", ago(5), later=True), "40", ago(5))
    assert coop.own(product) == 0


def _event(coop, sale, item, kind, quantity, day, accepted=None):
    return coop.svcs.sale_delivery_service.record_event(SaleDeliveryCreateDTO(
        command_id=str(uuid4()), sale_id=sale.id, sale_item_id=item.id, delivery_type=kind, quantity=quantity,
        delivery_date=day, accepted_quantity=accepted,
    ))


def _cancel(coop, sale, deliveries):
    for delivery in deliveries:
        coop.svcs.sale_delivery_service.undo_acceptance(delivery.id, reason="Engano")
    coop.svcs.sale_service.cancel_sale(sale.id)


def _deliver_and_return(coop, product, quantity, day, back):
    sale = coop.sell_on(product, quantity, day, later=True)
    delivery = _event(coop, sale, sale.items[0], SaleDeliveryType.DELIVERY, D(quantity), day, D(quantity))
    _event(coop, sale, sale.items[0], SaleDeliveryType.RETURN, D(back), TODAY)
    _cancel(coop, sale, [delivery])
    return [(day, -D(quantity)), (TODAY, D(back))], True


def _sale_with_ups_and_downs(coop, product, rng, cancel):
    """O mesmo produto em dois itens, cada um com entregas, recusa que volta e devolução em dias sorteados."""
    sale = coop.svcs.sale_service.create_sale(
        SaleCreateDTO(coop.buyer, ago(18), [SaleItemCreateDTO(product, D(40), "kg", D(10)) for _ in range(2)]),
        defer_stock_exit=True,
    )
    moves, deliveries = [], []
    for item in sale.items:
        for _ in range(rng.randint(1, 2)):
            back, kilos = rng.randint(1, 18), D(rng.randint(4, 20))
            refused = D(rng.choice([0, 2]))
            delivery = _event(coop, sale, item, SaleDeliveryType.DELIVERY, kilos, ago(back), kilos - refused)
            deliveries.append(delivery)
            moves.append((ago(back), -kilos))
            later = ago(rng.randint(0, back))
            if refused:
                coop.svcs.sale_delivery_service.register_rejection_destination(
                    command_id=str(uuid4()), delivery_id=delivery.id, quantity=refused, destination_date=later,
                    destination=RejectionDestination.RETURNED_TO_STOCK,
                )
                moves.append((later, refused))
            if rng.random() < 0.5:
                _event(coop, sale, item, SaleDeliveryType.RETURN, D(1), later)
                moves.append((later, D(1)))
    if cancel:
        _cancel(coop, sale, deliveries)
    return moves, cancel


# ------------------------------------------------------------------ L-02: contagens fora de ordem
def test_same_shortage_counted_twice_is_discounted_once(coop):
    """Livro 100, duas contagens de 90: terminar em 80 seria descontar a mesma falta duas vezes."""
    product = coop.product("Cacau")
    coop.arrive(product, "100", ago(9))
    command = str(uuid4())
    coop.count(product, "90", ago(2), command)
    with pytest.raises(ValidationError, match="já tem uma contagem de"):
        coop.count(product, "90", ago(4))
    coop.count(product, "100", ago(4))  # sem diferença não muda nada
    coop.count(product, "90", ago(2), command)  # repetir o envio continua valendo
    assert coop.own(product) == D("90.000")
    coop.count(product, "88", ago(2))  # recontar no mesmo dia e contar depois também
    coop.count(product, "87")
    assert coop.own(product) == D("87.000")


def test_later_count_that_matched_also_protects_the_stock(coop):
    product, other = coop.product("Cacau"), coop.product("Açaí")
    for item in (product, other):
        coop.arrive(item, "100", ago(9))
    coop.count(product, "100", ago(1))  # bateu: não gera movimento
    with pytest.raises(ValidationError, match="já tem uma contagem de"):
        coop.count(product, "90", ago(4))
    coop.count(other, "90", ago(4))  # o outro produto não foi contado depois
    assert (coop.own(product), coop.own(other)) == (D("100.000"), D("90.000"))


def test_refused_count_changes_no_other_product(coop):
    product, other = coop.product("Cacau"), coop.product("Açaí")
    for item in (product, other):
        coop.arrive(item, "100", ago(9))
    coop.count(product, "90", ago(1))
    with pytest.raises(ValidationError, match="Cacau"):
        coop.svcs.inventory_service.apply_physical_count(
            command_id=str(uuid4()), count_date=ago(4), reason="Conferência",
            items=[PhysicalCountItemDTO(other, D(80)), PhysicalCountItemDTO(product, D(80))],
        )
    assert (coop.own(product), coop.own(other)) == (D("90.000"), D("100.000"))


def test_count_on_a_day_already_negative_creates_no_goods(coop):
    """Base antiga: a venda já está antes da entrada. Contar zero naquele dia somava produto que não existe."""
    product = coop.product("Cacau")
    coop.arrive(product, "50")
    coop.svcs.sale_service.create_sale(
        SaleCreateDTO(coop.buyer, ago(5), [SaleItemCreateDTO(product, D(20), "kg", D(10))]), allow_negative_stock=True,
    )
    with pytest.raises(ValidationError, match="estava negativo"):
        coop.count(product, "0", ago(3))
    assert coop.own(product) == D("30.000")
    coop.count(product, "30")


def test_old_count_is_refused_when_a_sale_of_that_day_was_cancelled(coop):
    """O livro daquele dia dizia 0 por uma venda que não valeu: contar 90 terminava em 190."""
    product = coop.product("Cacau")
    coop.arrive(product, "100", ago(10))
    coop.svcs.sale_service.cancel_sale(coop.sell_on(product, "100", ago(3)).id)
    with pytest.raises(ValidationError, match="foi desfeita uma saída"):
        coop.count(product, "90", ago(2))
    coop.count(product, "90")
    assert coop.own(product) == D("90.000")


@pytest.mark.parametrize("in_parts", [False, True])
def test_cancelling_after_a_count_asks_to_count_again(coop, in_parts):
    """Achado C do juiz: a contagem soma o que a venda errada tirou, e o cancelamento somaria de novo."""
    product, other = coop.product("Cacau"), coop.product("Mel")
    coop.arrive(product, "100", ago(9))
    coop.arrive(other, "30", ago(9))
    sale = coop.sell_on(product, "100", ago(5), later=in_parts)
    if in_parts:
        coop.hand_over(sale, "100", ago(5))
    assert coop.svcs.sale_service.recount_warnings(sale.id) == []
    coop.count(other, "30", ago(2))
    assert coop.svcs.sale_service.recount_warnings(sale.id) == []  # contou outro produto
    coop.count(product, "100", ago(2))
    (warning,) = coop.svcs.sale_service.recount_warnings(sale.id)
    assert "Cacau" in warning and f"{ago(2):%d/%m/%Y}" in warning and "100" in warning
    coop.svcs.sale_service.cancel_sale(sale.id)
    assert coop.own(product) == 200  # o cancelamento não é bloqueado
    coop.count(product, "100")  # o que o aviso pede
    assert coop.own(product) == 100


def test_count_that_matched_after_the_sale_also_warns(coop):
    """O livro bateu com o armazém sem o produto da venda; se ele não voltou, o saldo fica a mais."""
    product = coop.product("Cacau")
    coop.arrive(product, "100", ago(9))
    sale = coop.sell_on(product, "60", ago(5))
    coop.count(product, "40", ago(5))  # no mesmo dia, depois da saída
    assert len(coop.svcs.sale_service.recount_warnings(sale.id)) == 1


def test_no_warning_when_the_count_did_not_see_the_sale(coop):
    product = coop.product("Cacau")
    coop.arrive(product, "100", ago(9))
    coop.count(product, "100", ago(2))
    before = coop.sell_on(product, "30", ago(5))  # data antiga, lançada depois da contagem
    assert coop.svcs.sale_service.recount_warnings(before.id) == []
    today = coop.sell_on(product, "20")
    coop.count(product, "70", ago(1))  # não alcança a venda de hoje
    assert len(coop.svcs.sale_service.recount_warnings(before.id)) == 1
    assert coop.svcs.sale_service.recount_warnings(today.id) == []


def test_no_warning_when_the_goods_were_back_before_the_count(coop):
    """O que já tinha voltado não é somado de novo; o que foi entregue depois da contagem também não estava nela."""
    product = coop.product("Cacau")
    coop.arrive(product, "100", ago(9))
    sale = coop.sell_on(product, "40", ago(5), later=True)
    _event(coop, sale, sale.items[0], SaleDeliveryType.DELIVERY, D("40"), ago(5), D("40"))
    _event(coop, sale, sale.items[0], SaleDeliveryType.RETURN, D("40"), ago(4))
    coop.count(product, "100", ago(3))
    assert coop.svcs.sale_service.recount_warnings(sale.id) == []
    _event(coop, sale, sale.items[0], SaleDeliveryType.DELIVERY, D("40"), ago(1), D("40"))
    assert coop.svcs.sale_service.recount_warnings(sale.id) == []
    coop.count(product, "60")
    assert len(coop.svcs.sale_service.recount_warnings(sale.id)) == 1


@pytest.mark.parametrize("elsewhere", ["0", "10"])
def test_warning_announces_what_the_cancellation_gives_back(coop, elsewhere):
    """Entregues 40, devolvidos 5 aqui e, às vezes, 10 em outra estação, de onde só chega o movimento."""
    product = coop.product("Cacau")
    coop.arrive(product, "100", ago(9))
    sale = coop.sell_on(product, "50", ago(5), later=True)
    delivery = _event(coop, sale, sale.items[0], SaleDeliveryType.DELIVERY, D("40"), ago(5), D("40"))
    _event(coop, sale, sale.items[0], SaleDeliveryType.RETURN, D("5"), ago(4))
    if D(elsewhere):
        InventoryRepository().add_movement(InventoryMovement(
            product_id=product, movement_type=MovementType.ENTRY_SALE_REVERSAL, quantity=D(elsewhere), unit="kg",
            movement_date=ago(4), reference_type="SALE_RETURN", reference_id=str(uuid4()),
            notes=f"{RETURN_NOTE} {sale.id[:8]} (outra estação)",
        ))
    before = D("65") + D(elsewhere)
    coop.count(product, str(before), ago(2))
    (warning,) = coop.svcs.sale_service.recount_warnings(sale.id)
    _cancel(coop, sale, [delivery])
    gave_back = coop.own(product) - before
    assert gave_back == D("35") - D(elsewhere)
    assert format_quantity(gave_back, "kg") in warning


@pytest.mark.parametrize("counted", [False, True])
def test_cancel_screen_shows_the_warning_before_and_after(coop, monkeypatch, counted):
    product = coop.product("Cacau")
    coop.arrive(product, "100", ago(9))
    sale = coop.sell_on(product, "100", ago(5))
    if counted:
        coop.count(product, "100", ago(2))
    said = []

    def answer(*args, **_kwargs):
        said.append(args[2])
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", answer)
    monkeypatch.setattr(QMessageBox, "information", answer)
    monkeypatch.setattr(sales_view, "refresh_after_save", lambda *_a: None)
    view = SimpleNamespace(sale_service=coop.svcs.sale_service, refresh=lambda: None)
    sales_view.SalesView._cancel_sale(view, sale.id)
    assert coop.svcs.sale_service.get_sale(sale.id).status == SaleStatus.CANCELLED
    assert ["Contagem Física" in text and "Cacau" in text for text in said] == [counted, counted]


def test_old_count_shortage_must_fit_in_the_days_after(coop):
    product = coop.product("Cacau")
    coop.arrive(product, "100", ago(9))
    coop.lose(product, "95", ago(5))
    coop.arrive(product, "50", ago(1))
    with pytest.raises(ValidationError, match="maior que o saldo de"):
        coop.count(product, "90", ago(7))
    coop.count(product, "95", ago(7))
    assert coop.own(product) == D("50.000")


# ------------------------------------------------------------------ L-03 e S-07: reserva de outro comprador
def test_delivery_never_spends_the_reservation_of_another_buyer(coop):
    product, rival = coop.product("Cacau"), coop.other_buyer()
    coop.arrive(product, "60")
    theirs, ours, free = coop.reserve(product, "20", rival), coop.reserve(product, "20", coop.buyer), coop.reserve(product, "20")
    sale = coop.sell_on(product, "40", later=True)
    with pytest.raises(ValidationError, match="Esta reserva é de Feira"):
        coop.hand_over(sale, "20", reservation=theirs.id)
    coop.hand_over(sale, "20", reservation=ours.id)
    coop.hand_over(sale, "20", reservation=free.id)
    active = coop.svcs.stock_reservation_service.list_reservations(status=StockReservationStatus.ACTIVE)
    assert [row.id for row in active] == [theirs.id]


def test_delivery_screen_offers_only_what_fits_the_item(coop):
    cocoa, acai, rival = coop.product("Cacau"), coop.product("Açaí"), coop.other_buyer()
    for product in (cocoa, acai):
        coop.arrive(product, "60")
    coop.reserve(cocoa, "20", rival)
    ours, free, other = coop.reserve(cocoa, "20", coop.buyer), coop.reserve(cocoa, "20"), coop.reserve(acai, "5")
    sale = coop.svcs.sale_service.create_sale(
        SaleCreateDTO(coop.buyer, TODAY, [SaleItemCreateDTO(p, D(5), "kg", D(10)) for p in (cocoa, acai)]),
        defer_stock_exit=True,
    )
    dialog = SaleDeliveryEventDialog(
        coop.svcs.sale_delivery_service, sale, SaleDeliveryType.DELIVERY,
        coop.svcs.stock_reservation_service.list_reservations(status=StockReservationStatus.ACTIVE),
    )
    shown = {}
    for row in range(dialog.item_combo.count()):
        dialog.item_combo.setCurrentIndex(row)
        shown[dialog.item_combo.itemData(row).product_id] = {
            dialog.res_combo.itemData(i): dialog.res_combo.itemText(i) for i in range(1, dialog.res_combo.count())
        }
    assert (set(shown[cocoa]), set(shown[acai])) == ({ours.id, free.id}, {other.id})
    dialog.deleteLater()
    assert sale.buyer_name in shown[cocoa][ours.id] and "sem comprador" in shown[cocoa][free.id]


# ------------------------------------------------------------------ S-11: preço fixado usado numa venda
@pytest.fixture
def priced(coop):
    product = coop.product("Cacau")
    coop.deliver(product, "100")
    release = coop.release(product, "100")

    def fix(with_title):
        return coop.svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(
            command_id=str(uuid4()), member_id=coop.member, product_id=product, fixation_date=TODAY,
            fixed_quantity=D(50), unit_price=D(8), unit="kg", custody_authorization_id=release.id,
            create_payable_title=with_title,
        ))

    def use(fixation):
        sale = coop.sell_on(product, "40", later=True)
        return coop.svcs.automatic_contribution_service.register_sale_item_origin(
            command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=coop.member, quantity=D(40),
            price_fixation_id=fixation.id,
        )

    return coop, fix, use


@pytest.mark.parametrize("with_title", [True, False])
def test_price_used_by_a_sale_is_not_cancelled(priced, with_title):
    coop, fix, use = priced
    fixation = fix(with_title)
    origin = use(fixation)

    def cancel():
        if with_title:
            return coop.svcs.title_service.cancel_title(fixation.payable_title_id, reason="Preço errado")
        return coop.svcs.price_fixation_service.cancel_fixation(fixation.id, "Preço errado")

    with pytest.raises(ValidationError, match="Retirar Origem"):
        cancel()
    assert _status(coop, fixation) == PriceFixationStatus.CONFIRMED.value
    coop.svcs.automatic_contribution_service.withdraw_sale_item_origin(origin.id, reason="Preço errado")
    cancel()
    assert _status(coop, fixation) == PriceFixationStatus.CANCELLED.value


def test_price_of_a_returned_sale_shows_a_way_out_that_works(priced):
    coop, fix, use = priced
    fixation = fix(False)
    origin = use(fixation)
    sale = coop.svcs.sale_service.get_sale(coop.svcs.sale_service.list_sales()[0].id)
    service = coop.svcs.sale_delivery_service
    delivery = coop.hand_over(sale, "40")
    service.register_acceptance(delivery.id, D(40))
    service.record_event(SaleDeliveryCreateDTO(
        command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id,
        delivery_type=SaleDeliveryType.RETURN, quantity=D(40), delivery_date=TODAY,
    ))
    with pytest.raises(ValidationError, match="já houve entrega, cancele a venda"):
        coop.svcs.price_fixation_service.cancel_fixation(fixation.id, "Preço errado")
    service.undo_acceptance(delivery.id, reason="Engano")
    with pytest.raises(ValidationError, match="cancele a venda"):
        coop.svcs.automatic_contribution_service.withdraw_sale_item_origin(origin.id, reason="Engano")
    coop.svcs.sale_service.cancel_sale(sale.id)
    coop.svcs.price_fixation_service.cancel_fixation(fixation.id, "Preço errado")
    assert _status(coop, fixation) == PriceFixationStatus.CANCELLED.value


def _status(coop, fixation):
    rows = coop.svcs.price_fixation_service.list_fixations(member_id=coop.member)
    return str(next(getattr(row.status, "value", row.status) for row in rows if row.id == fixation.id))


def test_books_check_points_out_a_sale_with_a_cancelled_price(priced):
    """A base que já ficou assim aparece em Conferir Números."""
    _coop, fix, use = priced
    fixation = fix(False)
    use(fixation)

    def problems():
        return BooksCheckService().run().problems

    assert problems() == 0
    with get_session_factory()() as session:
        session.execute(update(PriceFixationModel).where(PriceFixationModel.id == fixation.id).values(status="CANCELLED"))
        session.commit()
    assert "preço fixado que foi cancelado" in BooksCheckService().run().as_text()


# ------------------------------------------------------------------ S-15: unidade de produto já combinado
@pytest.mark.parametrize("use", ["contrato", "custo"])
def test_unit_stays_once_something_depends_on_it(coop, use):
    product = coop.product("Cacau")

    def change(unit):
        return coop.svcs.product_service.update_product(ProductUpdateDTO(id=product, name="Cacau", default_unit=unit))

    change("saca")
    change("kg")
    if use == "contrato":
        coop.svcs.contract_supply_service.create_contract(CommercialContractCreateDTO(
            buyer_id=coop.buyer, title="Merenda", start_date=TODAY, end_date=TODAY + timedelta(days=30),
            items=[ContractItemCreateDTO(product_id=product, committed_quantity=D(100), unit="kg")],
        ))
    else:
        coop.svcs.cost_service.create_cost(ProductionCostCreateDTO(
            category=next(iter(CostCategory)), allocation_method=next(iter(AllocationMethod)), description="Adubo", amount=D(50), cost_date=TODAY, product_id=product,
        ))
    assert coop.svcs.product_service.has_operational_history(product)
    with pytest.raises(ValidationError, match="contrato ou custo"):
        change("saca")
