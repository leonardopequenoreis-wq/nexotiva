# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A primeira entrega avisa o que ficará sem contribuição por falta de origem (achado 8, 25/12/2026)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QMessageBox

from coopera.application import dtos as d
from coopera.domain.value_objects import BuyerType, SaleDeliveryType
from coopera.presentation.dialogs.sale_deliveries_dialog import (
    SaleDeliveriesDialog,
    SaleDeliveryEventDialog,
    SaleItemOriginsDialog,
)
from tests.integration.test_price_balance import DAY, World, w  # noqa: F401 (fixture)

EARLIER = date(2026, 12, 1)


def _policy(world, rate="5", since=DAY):
    world.svcs.contribution_service.create_policy(d.ContributionPolicyCreateDTO("Taxa", "ALL", Decimal(rate), since))


def _sale(world: World, *quantities: str):
    """Venda de mel com 40 kg liberados pela Raimunda."""
    world.deliver("50")
    world.authorization = world.release("40")
    buyer = world.svcs.buyer_service.create_buyer(d.BuyerCreateDTO("Feira", BuyerType.FEIRANTE))
    return world.svcs.sale_service.create_sale(d.SaleCreateDTO(
        buyer.id, DAY, [d.SaleItemCreateDTO(world.product.id, Decimal(q), "kg", Decimal(20)) for q in quantities],
    ), defer_stock_exit=True)


def _origin(world, item, quantity):
    world.svcs.automatic_contribution_service.register_sale_item_origin(
        command_id=str(uuid4()), sale_item_id=item.id, member_id=world.member.id, quantity=Decimal(quantity),
        custody_authorization_id=world.authorization.id)


def _deliver(world, sale, item, quantity, accepted=None):
    return world.svcs.sale_delivery_service.record_event(d.SaleDeliveryCreateDTO(
        command_id=str(uuid4()), sale_id=sale.id, sale_item_id=item.id, delivery_type=SaleDeliveryType.DELIVERY,
        quantity=Decimal(quantity), delivery_date=DAY, accepted_quantity=accepted))


def _missing(world, item, day=DAY):
    return world.svcs.automatic_contribution_service.missing_origin_on_first_delivery(item.id, day)


def test_only_the_first_delivery_with_a_rule_in_force_is_warned(w):  # noqa: F811
    sale = _sale(w, "20", "10")
    first, second = sale.items
    assert _missing(w, first) is None  # sem política nada deixa de ser apurado
    _policy(w, "0", EARLIER)
    assert _missing(w, first) is None  # isenta
    _policy(w)
    assert _missing(w, first, EARLIER) is None  # a política da data da entrega é a que vale
    assert (_missing(w, first).quantity, _missing(w, first).rate_percent) == (Decimal("20.000"), Decimal("5.00"))
    _origin(w, first, "12.5")
    assert _missing(w, first).quantity == Decimal("7.500")
    _origin(w, first, "7.5")
    assert _missing(w, first) is None and _missing(w, second).quantity == Decimal("10.000")
    _deliver(w, sale, second, "1")
    assert _missing(w, second) is None  # já não é a primeira: nada mais a informar


def _answer(monkeypatch, *buttons):
    said, queue = [], list(buttons)

    def answer(box):
        said.append(f"{box.text()} {box.informativeText()}")
        assert box.defaultButton().text() == "Informar a Origem" and box.escapeButton().text() == "Voltar"
        wanted = queue.pop(0)
        chosen = next(b for b in box.buttons() if b.text() == wanted)
        monkeypatch.setattr(box, "clickedButton", lambda: chosen)
        return 0

    monkeypatch.setattr(QMessageBox, "exec", answer)
    return said


@pytest.fixture(autouse=True)
def no_other_window(monkeypatch):
    """Um aviso inesperado reprova o teste em vez de ficar esperando um clique."""
    for kind in ("warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda _p, title, text, *_a: pytest.fail(f"{title}: {text}"))


def _form(world, sale, item_index=0, *, accepted=""):
    dialog = SaleDeliveryEventDialog(
        world.svcs.sale_delivery_service, sale, SaleDeliveryType.DELIVERY,
        automatic_contribution_service=world.svcs.automatic_contribution_service,
        member_service=world.svcs.member_service)
    dialog.item_combo.setCurrentIndex(item_index)
    dialog.qty_input.setText("8")
    dialog.accepted_input.setText(accepted)
    dialog.date_edit.setDate(QDate(DAY.year, DAY.month, DAY.day))
    return dialog


@pytest.mark.parametrize("accepted", ["", "8"])
def test_going_back_saves_nothing_and_keeps_what_was_typed(w, monkeypatch, accepted):  # noqa: F811
    """O aviso aparece mesmo quando o aceite ainda não veio."""
    sale = _sale(w, "20")
    _policy(w)
    _origin(w, sale.items[0], "12.5")
    said = _answer(monkeypatch, "Voltar")
    dialog = _form(w, sale, accepted=accepted)
    dialog._on_save()
    (text,) = said
    assert "7,5 kg dos 20,0 kg" in text and "5,00%" in text and "primeira entrega" in text and "Mel" in text
    assert w.svcs.sale_delivery_service.list_deliveries(sale.id) == []
    assert dialog.qty_input.text() == "8" and dialog.created_event is None and dialog.result() == 0
    dialog.close()


def test_the_origin_can_be_filled_without_losing_the_delivery(w, monkeypatch):  # noqa: F811
    sale = _sale(w, "10", "20")
    _policy(w)
    said = _answer(monkeypatch, "Informar a Origem")

    def fill(origins):
        assert origins.item_combo.currentData().id == sale.items[1].id  # abre no item que está sendo entregue
        _origin(w, sale.items[1], "20")
        return 1

    monkeypatch.setattr(SaleItemOriginsDialog, "exec", fill)
    dialog = _form(w, sale, 1, accepted="8")
    dialog._on_save()
    assert dialog.created_event is None and dialog.qty_input.text() == "8"
    dialog._on_save()  # com a origem completa não pergunta de novo
    assert len(said) == 1 and dialog.created_event is not None
    (due,) = w.svcs.contribution_service.list_assessments()
    assert (due.member_id, due.base_amount) == (w.member.id, Decimal("160.00"))
    dialog.close()


def test_delivering_anyway_is_allowed(w, monkeypatch):  # noqa: F811
    """Regra vigente: a origem não é obrigatória, porque o produto pode ser da cooperativa."""
    sale = _sale(w, "20")
    _policy(w)
    said = _answer(monkeypatch, "Entregar Sem Origem")
    dialog = _form(w, sale, accepted="8")
    dialog._on_save()
    assert "20,0 kg deste item não têm" in said[0] and dialog.created_event is not None
    assert w.svcs.contribution_service.list_assessments() == []
    dialog.close()


def test_the_sale_window_hands_the_check_to_the_delivery_form(w, monkeypatch):  # noqa: F811
    sale = _sale(w, "20")
    seen = []
    monkeypatch.setattr(SaleDeliveryEventDialog, "exec", lambda form: seen.append(form) or 0)
    window = SaleDeliveriesDialog(
        w.svcs.sale_delivery_service, replace(sale), automatic_contribution_service=w.svcs.automatic_contribution_service,
        member_service=w.svcs.member_service)
    window._open_event_dialog(SaleDeliveryType.DELIVERY)
    assert seen[0].automatic_contribution_service is not None and seen[0].member_service is not None
    window.close()
