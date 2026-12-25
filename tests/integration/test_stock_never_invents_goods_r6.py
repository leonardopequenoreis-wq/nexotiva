# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O estoque não cria nem perde mercadoria (investigação de números, 22/12/2026)."""

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtCore import QDate
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from coopera.application.dtos import (
    InventoryMovementCreateDTO,
    PhysicalCountItemDTO,
    PriceFixationCreateDTO,
    ProductionCostCreateDTO,
    ProductionRecordCreateDTO,
    SaleCreateDTO,
    SaleDeliveryCreateDTO,
    SaleItemCreateDTO,
)
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    AllocationMethod,
    CostCategory,
    CustodyAuthorizationStatus,
    MovementType,
    RejectionDestination,
    SaleDeliveryType,
    SaleStatus,
)
from tests.integration.test_numbers_on_paper_r6 import _Coop

D = Decimal
TODAY = date.today()


@pytest.fixture
def coop(db_session):
    app = QApplication.instance() or QApplication([])
    yield _Coop()
    app.processEvents()


@pytest.fixture
def goods(coop):
    """Produto com 100 kg à venda."""
    product = coop.product("Cacau")
    coop.deliver(product, "100")
    coop.release(product, "100")
    return product


def _own(coop, product):
    return coop.svcs.inventory_service.get_product_balance(product).own_balance


def _event(coop, sale, kind, quantity, accepted=None):
    return coop.svcs.sale_delivery_service.record_event(
        SaleDeliveryCreateDTO(
            command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id, delivery_type=kind,
            quantity=D(quantity), delivery_date=TODAY, accepted_quantity=None if accepted is None else D(accepted),
        )
    )


def _destine(coop, delivery, quantity, where=RejectionDestination.RETURNED_TO_STOCK):
    return coop.svcs.sale_delivery_service.register_rejection_destination(
        command_id=str(uuid4()), delivery_id=delivery.id, destination=where, quantity=D(quantity),
        destination_date=TODAY,
    )


# --- E1: cancelar venda que já teve devolução ----------------------------------------------------
@pytest.mark.parametrize("returned", ["40", "100"])
def test_cancelling_after_a_return_brings_back_only_what_is_missing(coop, goods, returned):
    sale = coop.sell(goods, "100", "5")
    _event(coop, sale, SaleDeliveryType.RETURN, returned)
    assert _own(coop, goods) == D(returned)
    coop.svcs.sale_service.cancel_sale(sale.id)
    assert _own(coop, goods) == D("100.000")  # antes: 140 e 200
    row = next(p for p in coop.svcs.inventory_service.get_stock_position() if p.product_id == goods)
    assert row.total_entries - row.total_exits == row.balance == D("100.000")


def test_cancelling_after_refusals_counts_each_kilo_once(coop, goods):
    sale = coop.sell(goods, "100", "5")
    _event(coop, sale, SaleDeliveryType.RETURN, "40")
    again = _event(coop, sale, SaleDeliveryType.DELIVERY, "40", accepted="10")
    with pytest.raises(ValidationError, match="recusada sem destino"):
        coop.svcs.sale_service.cancel_sale(sale.id)
    assert coop.svcs.sale_service.get_sale(sale.id).status == SaleStatus.CONFIRMED
    _destine(coop, again, "20")
    _destine(coop, again, "10", RejectionDestination.LOSS_OR_DISCARD)
    coop.svcs.sale_service.cancel_sale(sale.id)
    assert _own(coop, goods) == D("90.000")  # os 10 kg descartados não voltam


def test_cancelling_with_the_same_product_in_two_lines(coop, goods):
    sale = coop.svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=coop.buyer, sale_date=TODAY,
            items=[SaleItemCreateDTO(product_id=goods, quantity=D(q), unit_price=D(5), unit="kg") for q in (30, 70)],
        )
    )
    coop.svcs.sale_delivery_service.record_event(
        SaleDeliveryCreateDTO(
            command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id,
            delivery_type=SaleDeliveryType.RETURN, quantity=D(30), delivery_date=TODAY,
        )
    )
    coop.svcs.sale_service.cancel_sale(sale.id)
    assert _own(coop, goods) == D("100.000")


# --- E2: devolução e recusa da mesma mercadoria --------------------------------------------------
def test_return_waits_for_the_acceptance_of_a_delivery(coop, goods):
    sale = coop.sell(goods, "100", "5")
    _event(coop, sale, SaleDeliveryType.RETURN, "40")
    delivery = _event(coop, sale, SaleDeliveryType.DELIVERY, "40")
    with pytest.raises(ValidationError, match="Registre primeiro o aceite"):
        _event(coop, sale, SaleDeliveryType.RETURN, "40")
    coop.svcs.sale_delivery_service.register_acceptance(delivery.id, D(0))
    _destine(coop, delivery, "40")
    assert _own(coop, goods) == D("40.000")  # antes: 80
    summary = coop.svcs.sale_delivery_service.get_delivery_summary(sale.id)[0]
    assert (summary.net_delivered_quantity, summary.pending_quantity) == (D(60), D(40))


def test_acceptance_recorded_after_an_old_return_must_be_the_whole_delivery(coop, goods, db_session):
    from coopera.infrastructure.database.models import SaleDeliveryModel

    sale = coop.sell(goods, "100", "5")
    _event(coop, sale, SaleDeliveryType.RETURN, "40")
    delivery = _event(coop, sale, SaleDeliveryType.DELIVERY, "40", accepted="40")
    _event(coop, sale, SaleDeliveryType.RETURN, "15")
    row = db_session.get(SaleDeliveryModel, delivery.id)  # base antiga: devolução antes do aceite
    row.accepted_quantity = row.rejected_quantity = None
    db_session.commit()
    with pytest.raises(ValidationError, match="tudo o que ficou com o comprador"):
        coop.svcs.sale_delivery_service.register_acceptance(delivery.id, D(25))
    coop.svcs.sale_delivery_service.register_acceptance(delivery.id, D(40))
    assert _own(coop, goods) == D("15.000")


# --- E3: preço fixado e liberação revogada -------------------------------------------------------
def _fix(coop, product, release, quantity="10", *, title=True, receiving=None):
    return coop.svcs.price_fixation_service.create_fixation(
        PriceFixationCreateDTO(
            command_id=str(uuid4()), member_id=coop.member, product_id=product, fixation_date=TODAY,
            fixed_quantity=D(quantity), unit_price=D(5), custody_authorization_id=release.id if release else None,
            receiving_id=receiving, create_payable_title=title,
        )
    )


def test_same_goods_are_never_paid_twice(coop):
    product = coop.product("Mel")
    coop.deliver(product, "10")
    custody, titles = coop.svcs.custody_authorization_service, coop.svcs.title_service
    release = coop.release(product, "10")
    fixation = _fix(coop, product, release)
    with pytest.raises(ValidationError, match=r"R\$ 50,00 a pagar.*Cancele antes o título"):
        custody.revoke_authorization(release.id, reason="Desistiu")
    with pytest.raises(ValidationError, match="Cancele o título"):
        coop.svcs.price_fixation_service.cancel_fixation(fixation.id, "Preço errado")

    titles.cancel_title(fixation.payable_title_id, reason="Desistiu da venda")
    assert [f.status for f in coop.svcs.price_fixation_service.list_fixations()] == ["CANCELLED"]
    custody.revoke_authorization(release.id, reason="Desistiu")
    _fix(coop, product, coop.release(product, "10"))
    owed = sum(t.remaining_amount for t in titles.list_titles() if t.status.value == "OPEN")
    assert owed == D("50.00")  # antes: 100,00


def test_price_without_debt_ends_with_the_release(coop):
    product = coop.product("Mel")
    coop.deliver(product, "10")
    release = coop.release(product, "10")
    _fix(coop, product, release, title=False)
    revoked = coop.svcs.custody_authorization_service.revoke_authorization(release.id, reason="Desistiu")
    assert revoked.status == CustodyAuthorizationStatus.REVOKED
    assert [f.status for f in coop.svcs.price_fixation_service.list_fixations()] == ["CANCELLED"]


def test_price_cannot_cover_more_than_the_delivery(coop):
    product = coop.product("Mel")
    receipt = coop.deliver(product, "10")
    with pytest.raises(ValidationError, match="passa do que falta fixar"):
        _fix(coop, product, None, "1000", receiving=receipt.id)
    _fix(coop, product, None, "6", receiving=receipt.id)
    with pytest.raises(ValidationError, match="4,0 kg"):
        _fix(coop, product, None, "5", receiving=receipt.id)


# --- E4: contagem com data passada ---------------------------------------------------------------
@pytest.fixture
def counted(coop):
    """100 kg há 20 dias, venda de 30 há 5 dias: hoje há 70 kg."""
    product = coop.product("Castanha")
    stock = coop.svcs.inventory_service
    for kind, quantity, days in (
        (MovementType.ENTRY_INVENTORY_ADJUSTMENT, 100, 20), (MovementType.EXIT_LOSS, 30, 5),
    ):
        stock.register_movement(
            InventoryMovementCreateDTO(
                product_id=product, movement_type=kind, quantity=D(quantity), unit="kg",
                movement_date=TODAY - timedelta(days=days), notes="Preparo",
            )
        )
    return product


def _count(coop, product, quantity, day, command=None):
    return coop.svcs.inventory_service.apply_physical_count(
        command_id=command or str(uuid4()), items=[PhysicalCountItemDTO(product_id=product, counted_quantity=D(quantity))],
        count_date=day, reason="Conferência",
    )


def test_count_is_compared_with_the_balance_of_its_own_day(coop, counted):
    past = TODAY - timedelta(days=10)
    assert _count(coop, counted, "100", past).movements_created == 0  # bateu naquele dia
    assert _own(coop, counted) == D("70.000")  # antes: 100
    assert _count(coop, counted, "98", past).adjustments[0].variance == D("-2.000")
    assert _own(coop, counted) == D("68.000")
    with pytest.raises(ValidationError, match="maior que o saldo de hoje"):
        _count(coop, counted, "20", past)
    assert _count(coop, counted, "68", TODAY).movements_created == 0
    with pytest.raises(ValidationError, match="não pode estar no futuro"):
        _count(coop, counted, "68", TODAY + timedelta(days=400))
    assert _own(coop, counted) == D("68.000")


def test_repeating_a_count_without_difference_changes_nothing(coop, counted):
    command = str(uuid4())
    _count(coop, counted, "70", TODAY, command)
    assert _count(coop, counted, "70", TODAY, command).movements_created == 0
    with pytest.raises(ValidationError, match="outros dados"):  # E8B-05: antes respondia "sucesso"
        _count(coop, counted, "100", TODAY, command)
    assert _own(coop, counted) == D("70.000")


def test_count_screen_shows_the_balance_of_the_chosen_day(coop, counted):
    from coopera.presentation.dialogs.physical_count_dialog import PhysicalCountDialog

    service = coop.svcs.inventory_service
    dialog = PhysicalCountDialog(service, service.get_stock_position())
    field = dialog._count_inputs[0]
    assert (dialog.table.item(0, 1).text(), field.text()) == ("70,0", "70,0")
    dialog.date_edit.setDate(QDate.currentDate().addDays(-10))
    assert (dialog.table.item(0, 1).text(), field.text()) == ("100,0", "100,0")
    field.setText("99")
    assert dialog.table.item(0, 4).text() == "-1,0"
    dialog.date_edit.setDate(QDate.currentDate())
    assert (field.text(), dialog.table.item(0, 4).text()) == ("99", "+29,0")  # o digitado não se perde


def test_a_typed_count_equal_to_the_balance_stays_when_the_day_changes(coop, counted):
    """O campo já vem com o saldo: digitar o mesmo número é contar, e a falta do outro dia não pode sumir."""
    from coopera.presentation.dialogs.physical_count_dialog import PhysicalCountDialog

    service = coop.svcs.inventory_service
    dialog = PhysicalCountDialog(service, service.get_stock_position())
    field = dialog._count_inputs[0]
    field.selectAll()
    QTest.keyClicks(field, "70,0")
    dialog.date_edit.setDate(QDate.currentDate().addDays(-10))
    assert (field.text(), dialog.table.item(0, 4).text()) == ("70,0", "-30,0")


# --- E13, E18, M6: o que não pode ser lançado ----------------------------------------------------
def test_release_and_records_refuse_impossible_dates(coop):
    product = coop.product("Açaí")
    delivery = coop.deliver(product, "50", TODAY - timedelta(days=3))
    later = TODAY + timedelta(days=60)
    from coopera.application.dtos import CustodyAuthorizationCreateDTO

    def release(day):
        return coop.svcs.custody_authorization_service.authorize_release(
            CustodyAuthorizationCreateDTO(
                member_id=coop.member, product_id=product, quantity=D(50), unit="kg", authorization_date=day,
                document_reference="Termo", command_id=str(uuid4()), receiving_id=delivery.id,
            )
        )

    with pytest.raises(ValidationError, match="anterior à data da entrega"):
        release(TODAY - timedelta(days=4))
    release(TODAY - timedelta(days=3))
    attempts = {
        "da colheita": lambda: coop.svcs.production_service.record_production(
            ProductionRecordCreateDTO(
                production_date=later, member_id=coop.member, product_id=product, quantity=D(1), unit="kg"
            )
        ),
        "do custo": lambda: coop.svcs.cost_service.create_cost(
            ProductionCostCreateDTO(
                product_id=product, cost_date=later, category=CostCategory.LABOR, description="Diária",
                amount=D(10), allocation_method=AllocationMethod.DIRECT,
            )
        ),
        "da venda": lambda: coop.svcs.sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=coop.buyer, sale_date=later,
                items=[SaleItemCreateDTO(product_id=product, quantity=D(1), unit_price=D(1), unit="kg")],
            )
        ),
    }
    for what, attempt in attempts.items():
        with pytest.raises(ValidationError, match=f"A data {what} não pode estar no futuro"):
            attempt()
    assert _own(coop, product) == D("50.000")


@pytest.mark.parametrize(
    "kind", [MovementType.ENTRY_CUSTODY_RELEASE, MovementType.EXIT_SALE, MovementType.ENTRY_SALE_REVERSAL]
)
def test_manual_entry_refuses_types_that_belong_to_an_operation(coop, goods, kind):
    with pytest.raises(ValidationError, match="nasce da própria operação"):
        coop.svcs.inventory_service.register_movement(
            InventoryMovementCreateDTO(product_id=goods, movement_type=kind, quantity=D(20), unit="kg")
        )
    assert _own(coop, goods) == D("100.000")
