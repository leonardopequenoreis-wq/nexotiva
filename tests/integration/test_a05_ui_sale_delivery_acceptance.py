# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 — telas (Inc 132): aceite do comprador e destino da recusa no diálogo de entregas da venda."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    InventoryMovementCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    BuyerType,
    MovementType,
    RejectionDestination,
    SaleDeliveryType,
    UserRole,
)
from coopera.presentation.dialogs.sale_deliveries_dialog import (
    DeliveryAcceptanceDialog,
    RejectionDestinationDialog,
    SaleDeliveriesDialog,
    SaleDeliveryEventDialog,
)

Q = Decimal


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _login(role=UserRole.ADMINISTRADOR) -> None:
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username=f"ui.{role.value.lower()}", full_name="Operador", role=role)
    )


@pytest.fixture
def warnings(monkeypatch):
    seen: list[str] = []

    def _warn(parent, title, text, *a, **k):
        seen.append(text)

    def _fail(parent, title, text, *a, **k):
        raise AssertionError(f"Erro inesperado: {title} — {text}")

    monkeypatch.setattr(QMessageBox, "warning", _warn)
    monkeypatch.setattr(QMessageBox, "critical", _fail)
    return seen


def _sale(svcs):
    product = svcs.product_service.create_product(ProductCreateDTO(name=f"Açaí {uuid4().hex[:5]}"))
    svcs.inventory_service.register_movement(InventoryMovementCreateDTO(
        product_id=product.id, movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
        quantity=Q("500.000"), unit="kg", movement_date=date.today(),
    ))
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Mercado Central", buyer_type=BuyerType.MERCADO))
    return svcs.sale_service.create_sale(
        SaleCreateDTO(buyer_id=buyer.id, sale_date=date.today(), items=[
            SaleItemCreateDTO(product_id=product.id, quantity=Q("200.000"), unit="kg", unit_price=Q("10.00")),
        ]),
        defer_stock_exit=True,
    )


def _deliver(svcs, sale, qty: str, accepted: str = "") -> SaleDeliveryEventDialog:
    dlg = SaleDeliveryEventDialog(svcs.sale_delivery_service, sale, SaleDeliveryType.DELIVERY)
    dlg.qty_input.setText(qty)
    dlg.accepted_input.setText(accepted)
    dlg._on_save()
    return dlg


def test_delivery_with_acceptance_shows_accepted_and_rejected(db_session, warnings):
    _qapp()
    _login()
    svcs = build_application_services()
    sale = _sale(svcs)

    ev = _deliver(svcs, sale, "200,000", "180,000")
    assert ev.created_event is not None
    assert ev.created_event.accepted_quantity == Q("180.000")
    assert not ev.accepted_input.isHidden()  # campo de aceite presente na entrega

    dlg = SaleDeliveriesDialog(svcs.sale_delivery_service, sale)
    headers = [dlg.summary_table.horizontalHeaderItem(c).text() for c in range(dlg.summary_table.columnCount())]
    assert headers[-1] == "Recusado"
    assert "180,0 kg" in dlg.summary_table.item(0, 2).text()  # entregue = aceito
    assert "20,0 kg" in dlg.summary_table.item(0, 6).text()  # recusado

    ev_headers = [dlg.events_table.horizontalHeaderItem(c).text() for c in range(dlg.events_table.columnCount())]
    assert ev_headers[-2:] == ["Aceito", "Recusa"]
    assert dlg.events_table.item(0, 5).text() == "180,0 kg"
    assert dlg.events_table.item(0, 6).text() == "20,0 kg — Aguardando destinação"
    assert warnings == []


def test_return_dialog_has_no_acceptance_field(db_session, warnings):
    _qapp()
    _login()
    svcs = build_application_services()
    sale = _sale(svcs)
    dlg = SaleDeliveryEventDialog(svcs.sale_delivery_service, sale, SaleDeliveryType.RETURN)
    assert dlg.accepted_input.isHidden()


def test_late_acceptance_from_selected_delivery(db_session, warnings):
    _qapp()
    _login()
    svcs = build_application_services()
    sale = _sale(svcs)
    _deliver(svcs, sale, "120,000")

    dlg = SaleDeliveriesDialog(svcs.sale_delivery_service, sale)
    assert dlg.events_table.item(0, 5).text() == "Não registrado"
    assert not dlg.btn_acceptance.isEnabled()  # nada selecionado
    dlg.events_table.selectRow(0)
    assert dlg.btn_acceptance.isEnabled()
    assert not dlg.btn_destination.isEnabled()  # sem recusa

    acc = DeliveryAcceptanceDialog(svcs.sale_delivery_service, dlg.selected_event())
    acc.accepted_input.setText("100,000")
    acc._on_save()
    assert acc.updated_event is not None and acc.updated_event.accepted_quantity == Q("100.000")

    dlg.refresh()
    dlg.events_table.selectRow(0)
    assert dlg.events_table.item(0, 5).text() == "100,0 kg"
    assert not dlg.btn_acceptance.isEnabled()  # aceite já registrado
    assert dlg.btn_destination.isEnabled()  # 20 kg recusados aguardando destino

    # Aceite maior que o entregue: aviso do serviço, nada gravado.
    _deliver(svcs, sale, "10,000")
    dlg.refresh()
    late = next(e for e in dlg.events if e.accepted_quantity is None)
    bad = DeliveryAcceptanceDialog(svcs.sale_delivery_service, late)
    bad.accepted_input.setText("11,000")
    bad._on_save()
    assert bad.updated_event is None
    assert any("não pode ser maior" in w for w in warnings)


def test_rejection_destination_in_two_parts(db_session, warnings):
    _qapp()
    _login()
    svcs = build_application_services()
    sale = _sale(svcs)
    ev = _deliver(svcs, sale, "200,000", "180,000").created_event

    first = RejectionDestinationDialog(svcs.sale_delivery_service, ev)
    assert first.qty_input.text() == "20,000"  # sugere a recusa toda
    first.dest_combo.setCurrentIndex(first.dest_combo.findData(RejectionDestination.RETURNED_TO_STOCK))
    first.qty_input.setText("15,000")
    first._on_save()
    assert first.updated_event is not None

    second = RejectionDestinationDialog(svcs.sale_delivery_service, first.updated_event)
    second.dest_combo.setCurrentIndex(second.dest_combo.findData(RejectionDestination.LOSS_OR_DISCARD))
    second.qty_input.setText("6,000")  # só faltam 5
    second._on_save()
    assert second.updated_event is None and any("excede" in w for w in warnings)
    second.qty_input.setText("5,000")
    second._on_save()
    assert second.updated_event.rejection_destination == RejectionDestination.DESTINED

    dlg = SaleDeliveriesDialog(svcs.sale_delivery_service, sale)
    assert dlg.events_table.item(0, 6).text() == "20,0 kg — Destinação registrada"
    dlg.events_table.selectRow(0)
    assert not dlg.btn_destination.isEnabled()


def test_validation_warning_title_without_default_does_not_crash():
    """Regressão: 35 chamadas nas telas passam só o erro; antes isso quebrava com TypeError."""
    assert domain_error_title(ValidationError("x")) == "Atenção"
    assert domain_error_title(ValidationError("x"), "Erro de Validação") == "Erro de Validação"


def test_consulta_sees_but_cannot_register(db_session, warnings):
    _qapp()
    _login()
    svcs = build_application_services()
    sale = _sale(svcs)
    _deliver(svcs, sale, "50,000")
    _login(UserRole.CONSULTA)
    dlg = SaleDeliveriesDialog(svcs.sale_delivery_service, sale)
    dlg.events_table.selectRow(0)
    assert not dlg.btn_acceptance.isEnabled()
    assert not dlg.btn_destination.isEnabled()
