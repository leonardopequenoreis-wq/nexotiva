# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração UI/Qt (PySide6) para as telas desktop do Bloco I3.

Cobre:
- InventoryView: abas Custódia (autorização comercial §5.3) e Reservas (F14);
- SalesView + SaleDeliveriesDialog: entregas parciais e devoluções (F24);
- RBAC (CONSULTA em modo somente leitura).
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import BuyerType, SaleDeliveryType, UserRole
from coopera.presentation.dialogs.sale_deliveries_dialog import (
    SaleDeliveriesDialog,
    SaleDeliveryEventDialog,
)
from coopera.presentation.main_window import MainWindow
from coopera.presentation.views.custody_authorizations_panel import CustodyAuthorizationDialog
from coopera.presentation.views.stock_reservations_panel import StockReservationDialog
from tests.open_tabs import open_every_tab


def _ensure_qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _admin_user() -> UserDTO:
    return UserDTO(
        id=str(uuid4()),
        username="admin_ui_i3",
        full_name="Administrador I3",
        role=UserRole.ADMINISTRADOR,
    )


def _consulta_user() -> UserDTO:
    return UserDTO(
        id=str(uuid4()),
        username="consulta_ui_i3",
        full_name="Conselho Fiscal",
        role=UserRole.CONSULTA,
    )


def test_i3_desktop_ui_custody_reservations_and_deliveries(db_session, monkeypatch):
    """Fluxo desktop ponta a ponta do Bloco I3 em 980x620."""
    def _fail_msgbox(parent, title, text, *args, **kwargs):
        raise AssertionError(f"QMessageBox inesperado: {title} — {text}")

    monkeypatch.setattr(QMessageBox, "warning", _fail_msgbox)
    monkeypatch.setattr(QMessageBox, "critical", _fail_msgbox)

    app = _ensure_qapp()
    svcs = build_application_services()
    SessionContext.set_current_user(_admin_user())

    member = svcs.member_service.create_member(
        MemberCreateDTO(name="Ana Produtora", community="Comunidade Palmares")
    )
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Cacau Fino", default_unit="kg", category="Agrofloresta")
    )
    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name="Escola Estadual PNAE", buyer_type=BuyerType.INSTITUCIONAL)
    )
    origin = svcs.receiving_service.create_origin(member.id, "Lote Palmares")
    rid = str(uuid4())
    prop = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid,
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            occurred_on=date.today(),
            measurement_mode="DIRECT",
            measured_quantity=Decimal("100.000"),
        )
    )
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid,
            command_id=str(uuid4()),
            expected_version=prop.version,
            accepted_quantity=Decimal("100.000"),
            reason="",
        )
    )

    window = MainWindow(services=svcs)
    window.resize(980, 620)
    window.set_authenticated_operator(_admin_user())
    window.show()
    app.processEvents()

    # 1. Estoque -> Aba Custódia: autorizar 60 kg via CustodyAuthorizationDialog
    window.sidebar.buttons["inventory"].click()
    app.processEvents()
    assert window.view_inventory.tabs.count() == 4
    assert window.view_inventory.custody_panel is not None
    assert window.view_inventory.reservations_panel is not None

    auth_dlg = CustodyAuthorizationDialog(
        svcs.custody_authorization_service, [member], [product], parent=window
    )
    auth_dlg.member_combo.setCurrentIndex(1)
    auth_dlg.qty_input.setText("60,000")
    auth_dlg.doc_input.setText("Termo nº 11/2026")
    auth_dlg._on_save()
    assert auth_dlg.created_authorization is not None

    window.view_inventory.custody_panel.refresh()
    app.processEvents()
    assert window.view_inventory.custody_panel.table.rowCount() == 1
    assert "Ana Produtora" in window.view_inventory.custody_panel.table.item(0, 1).text()
    assert "Cacau Fino" in window.view_inventory.custody_panel.table.item(0, 2).text()

    # 2. Estoque -> Aba Reservas: reservar 40 kg via StockReservationDialog
    res_dlg = StockReservationDialog(
        svcs.stock_reservation_service, [product], [buyer], parent=window
    )
    res_dlg.qty_input.setText("40,000")
    idx_b = res_dlg.buyer_combo.findData(buyer.id)
    res_dlg.buyer_combo.setCurrentIndex(idx_b)
    res_dlg._on_save()
    assert res_dlg.created_reservation is not None

    window.view_inventory.reservations_panel.refresh()
    app.processEvents()
    assert window.view_inventory.reservations_panel.table.rowCount() == 1
    assert "Cacau Fino" in window.view_inventory.reservations_panel.table.item(0, 0).text()
    assert "Escola Estadual PNAE" in window.view_inventory.reservations_panel.table.item(0, 3).text()

    # 3. Vendas -> Contrato fracionado + SaleDeliveriesDialog (entrega + devolução)
    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[
                SaleItemCreateDTO(
                    product_id=product.id,
                    quantity=Decimal("40.000"),
                    unit="kg",
                    unit_price=Decimal("20.00"),
                )
            ],
        ),
        defer_stock_exit=True,
    )
    window.sidebar.buttons["sales"].click()
    app.processEvents()
    window.view_sales.table.selectRow(0)
    app.processEvents()
    assert window.view_sales.btn_deliveries.isVisible()
    assert window.view_sales.btn_deliveries.isEnabled()

    del_dlg = SaleDeliveriesDialog(
        svcs.sale_delivery_service,
        sale,
        reservation_service=svcs.stock_reservation_service,
        parent=window,
    )
    # Entrega de 25 kg consumindo a reserva criada
    ev_del = SaleDeliveryEventDialog(
        svcs.sale_delivery_service,
        sale,
        SaleDeliveryType.DELIVERY,
        active_reservations=[res_dlg.created_reservation],
        parent=del_dlg,
    )
    ev_del.qty_input.setText("25,000")
    ev_del.res_combo.setCurrentIndex(1)
    ev_del.doc_input.setText("Romaneio #01")
    ev_del._on_save()
    assert ev_del.created_event is not None

    # Devolução parcial de 5 kg, depois do aceite do comprador
    svcs.sale_delivery_service.register_acceptance(ev_del.created_event.id, "25,000")
    ev_ret = SaleDeliveryEventDialog(
        svcs.sale_delivery_service,
        sale,
        SaleDeliveryType.RETURN,
        parent=del_dlg,
    )
    ev_ret.qty_input.setText("5,000")
    ev_ret.doc_input.setText("Termo Devolução #01")
    ev_ret._on_save()
    assert ev_ret.created_event is not None

    del_dlg.refresh()
    app.processEvents()
    assert del_dlg.summary_table.rowCount() == 1
    assert "20,0 kg" in del_dlg.summary_table.item(0, 4).text()  # líquido
    assert "20,0 kg" in del_dlg.summary_table.item(0, 5).text()  # pendente
    assert del_dlg.events_table.rowCount() == 2

    # 4. RBAC CONSULTA -> somente leitura
    window.set_authenticated_operator(_consulta_user())
    app.processEvents()
    window.sidebar.buttons["inventory"].click()
    app.processEvents()
    open_every_tab(window.view_inventory)
    assert window.view_inventory.custody_panel.btn_new_auth.isEnabled() is False
    assert window.view_inventory.reservations_panel.btn_new_res.isEnabled() is False

    ro_dlg = SaleDeliveriesDialog(svcs.sale_delivery_service, sale, parent=window)
    assert ro_dlg.btn_delivery.isEnabled() is False
    assert ro_dlg.btn_return.isEnabled() is False

    ro_dlg.close()
    del_dlg.close()
    window.close()
