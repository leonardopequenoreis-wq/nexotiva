# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 — telas (Inc 133): vínculo de venda ao contrato e saldos por item na aba Contratos & Oferta."""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CommercialContractCreateDTO,
    ContractItemCreateDTO,
    InventoryMovementCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleDeliveryCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import BuyerType, MovementType, SaleDeliveryType, UserRole
from coopera.presentation.views.contracts_supply_panel import (
    ContractsSupplyPanel,
    LinkSaleItemDialog,
)
from coopera.utils.formatting import format_quantity

Q = Decimal
TODAY = date.today()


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
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a, **k: seen.append(text))

    def _fail(parent, title, text, *a, **k):
        raise AssertionError(f"Erro inesperado: {title} — {text}")

    monkeypatch.setattr(QMessageBox, "critical", _fail)
    return seen


def _world():
    _qapp()
    _login()
    svcs = build_application_services()
    product = svcs.product_service.create_product(ProductCreateDTO(name=f"Cacau {uuid4().hex[:5]}"))
    other_product = svcs.product_service.create_product(ProductCreateDTO(name=f"Cupuaçu {uuid4().hex[:5]}"))
    svcs.inventory_service.register_movement(InventoryMovementCreateDTO(
        product_id=product.id, movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
        quantity=Q("1000.000"), unit="kg", movement_date=TODAY - timedelta(days=2),
    ))
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Escola PNAE", buyer_type=BuyerType.INSTITUCIONAL))
    other_buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Feira", buyer_type=BuyerType.MERCADO))
    contract = svcs.contract_supply_service.create_contract(CommercialContractCreateDTO(
        buyer_id=buyer.id, title="Chamada PNAE", start_date=TODAY - timedelta(days=1),
        items=[ContractItemCreateDTO(product_id=product.id, committed_quantity=Q("1000.000"), unit="kg")],
    ))
    return svcs, product, other_product, buyer, other_buyer, contract


def _sale(svcs, buyer, product, qty="200.000"):
    return svcs.sale_service.create_sale(
        SaleCreateDTO(buyer_id=buyer.id, sale_date=TODAY, items=[
            SaleItemCreateDTO(product_id=product.id, quantity=Q(qty), unit="kg", unit_price=Q("10.00")),
        ]),
        defer_stock_exit=True,
    )


def _panel(svcs) -> ContractsSupplyPanel:
    p = ContractsSupplyPanel(
        svcs.contract_supply_service, svcs.buyer_service, svcs.product_service, svcs.member_service,
        contract_fulfillment_service=svcs.contract_fulfillment_service, sale_service=svcs.sale_service,
    )
    p.refresh()
    p.table_contracts.selectRow(0)
    return p


def _row(panel, row=0) -> list[str]:
    t = panel.table_items
    return [t.item(row, c).text() for c in range(t.columnCount())]


def kg(v: str) -> str:
    return format_quantity(Q(v), "kg")


def test_items_table_shows_contract_balances(db_session, warnings):
    svcs, *_ = _world()
    panel = _panel(svcs)
    headers = [panel.table_items.horizontalHeaderItem(c).text() for c in range(panel.table_items.columnCount())]
    assert headers == ["Produto", "Contratado", "Cumprido", "Comprometido", "A cumprir", "Disponível",
                       "Recusado sem destino"]
    assert panel.table_items.rowCount() == 1
    assert _row(panel)[1:] == [kg("1000"), kg("0"), kg("0"), kg("1000"), kg("1000"), kg("0")]


def test_link_sale_then_accepted_delivery_updates_balances(db_session, warnings):
    svcs, product, other_product, buyer, other_buyer, contract = _world()
    sale = _sale(svcs, buyer, product)
    _sale(svcs, other_buyer, product)          # outro comprador: não aparece
    _sale(svcs, buyer, other_product)          # outro produto: não aparece

    panel = _panel(svcs)
    panel.table_items.selectRow(0)
    assert panel.btn_link_sale.isEnabled()

    dlg = LinkSaleItemDialog(svcs.contract_fulfillment_service, svcs.sale_service,
                             panel.selected_contract_item(), contract.buyer_id)
    assert dlg.sale_combo.count() == 1
    assert sale.items[0].id == dlg.sale_combo.currentData()
    dlg._on_save()
    assert dlg.created_link is not None

    panel.refresh()
    panel.table_contracts.selectRow(0)
    assert _row(panel)[1:] == [kg("1000"), kg("0"), kg("200"), kg("1000"), kg("800"), kg("0")]

    # O item já vinculado não volta a ser oferecido.
    again = LinkSaleItemDialog(svcs.contract_fulfillment_service, svcs.sale_service,
                               panel.selected_contract_item(), contract.buyer_id)
    assert again.sale_combo.count() == 0 and not again.btn_save.isEnabled()

    svcs.sale_delivery_service.record_event(SaleDeliveryCreateDTO(
        command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id,
        delivery_type=SaleDeliveryType.DELIVERY, quantity=Q("200.000"), delivery_date=TODAY,
        accepted_quantity=Q("180.000"),
    ))
    panel.refresh()
    panel.table_contracts.selectRow(0)
    # Cumprido 180; comprometido 20 (200 − 180); a cumprir 820; disponível 800; 20 recusados sem destino.
    assert _row(panel)[1:] == [kg("1000"), kg("180"), kg("20"), kg("820"), kg("800"), kg("20")]
    assert warnings == []


def test_link_refusal_is_shown_as_warning(db_session, warnings):
    svcs, product, _op, buyer, _ob, contract = _world()
    sale = _sale(svcs, buyer, product, qty="1200.000")  # maior que o disponível
    panel = _panel(svcs)
    panel.table_items.selectRow(0)
    dlg = LinkSaleItemDialog(svcs.contract_fulfillment_service, svcs.sale_service,
                             panel.selected_contract_item(), contract.buyer_id)
    assert dlg.sale_combo.currentData() == sale.items[0].id
    dlg._on_save()
    assert dlg.created_link is None and warnings


def test_manual_contract_delivery_limited_to_available_when_linked(db_session, warnings):
    svcs, product, _op, buyer, _ob, contract = _world()
    sale = _sale(svcs, buyer, product)
    item = contract.items[0]
    svcs.contract_fulfillment_service.link_sale_item(
        command_id=str(uuid4()), contract_item_id=item.id, sale_item_id=sale.items[0].id,
    )
    # 200 kg comprometidos com a venda vinculada: o manual só cabe no disponível (800 kg).
    with pytest.raises(ValidationError, match="comprometid"):
        svcs.contract_supply_service.record_item_delivery(item.id, Q("801.000"))
    updated = svcs.contract_supply_service.record_item_delivery(item.id, Q("800.000"))
    assert updated.items[0].delivered_quantity == Q("800.000")


def test_manual_contract_delivery_still_works_without_link(db_session, warnings):
    svcs, *_rest, contract = _world()
    updated = svcs.contract_supply_service.record_item_delivery(contract.items[0].id, Q("10.000"))
    assert updated.items[0].delivered_quantity == Q("10.000")


def test_link_button_follows_selection_and_permission(db_session, warnings):
    svcs, *_ = _world()
    panel = _panel(svcs)
    panel.table_items.clearSelection()
    panel._update_buttons()
    assert not panel.btn_link_sale.isEnabled()  # nenhum item selecionado
    panel.table_items.selectRow(0)
    assert panel.btn_link_sale.isEnabled()

    _login(UserRole.CONSULTA)
    ro = _panel(svcs)
    ro.table_items.selectRow(0)
    assert ro.table_items.rowCount() == 1  # vê os saldos
    assert not ro.btn_link_sale.isEnabled()
