# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 — telas (Inc 136): origem do produto (cooperado) nas entregas da venda da cooperativa."""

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
    ContributionPolicyCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    PriceFixationCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleDeliveryCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import BuyerType, MovementType, SaleDeliveryType, UserRole
from coopera.presentation.dialogs import sale_deliveries_dialog
from coopera.presentation.dialogs.sale_deliveries_dialog import (
    SaleDeliveriesDialog,
    SaleItemOriginsDialog,
)
from tests.integration.goods import released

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
    svcs.contribution_service.create_policy(ContributionPolicyCreateDTO(
        name="Política 2026", applicable_modality="COOP_LED", rate_percent=Q("7.50"),
        effective_from=date(2026, 1, 1),
    ))
    raimunda = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Raimunda"))
    jorge = svcs.member_service.create_member(MemberCreateDTO(name="Produtor Jorge"))
    product = svcs.product_service.create_product(ProductCreateDTO(name=f"Cacau {uuid4().hex[:5]}"))
    other_product = svcs.product_service.create_product(ProductCreateDTO(name=f"Açaí {uuid4().hex[:5]}"))
    svcs.inventory_service.register_movement(InventoryMovementCreateDTO(
        product_id=product.id, movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
        quantity=Q("500.000"), unit="kg", movement_date=TODAY - timedelta(days=3),
    ))

    def fix(member, prod, qty="200.000"):
        release = released(svcs, member.id, prod.id, qty, TODAY)
        return svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(
            command_id=str(uuid4()), member_id=member.id, product_id=prod.id, fixation_date=TODAY,
            fixed_quantity=Q(qty), unit_price=Q("9.00"), unit="kg", create_payable_title=False,
            custody_authorization_id=release.id,
        ))

    fx_raimunda = fix(raimunda, product)
    fix(raimunda, other_product)  # outro produto: não serve de prova
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Mercado", buyer_type=BuyerType.MERCADO))
    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(buyer_id=buyer.id, sale_date=TODAY, items=[
            SaleItemCreateDTO(product_id=product.id, quantity=Q("250.000"), unit="kg", unit_price=Q("10.00")),
        ]),
        defer_stock_exit=True,
    )
    return svcs, raimunda, jorge, fx_raimunda, sale


def _origins(svcs, sale) -> SaleItemOriginsDialog:
    return SaleItemOriginsDialog(
        svcs.automatic_contribution_service, svcs.sale_delivery_service, sale,
        member_service=svcs.member_service,
    )


def _deliver(svcs, sale, qty, accepted):
    svcs.sale_delivery_service.record_event(SaleDeliveryCreateDTO(
        command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id,
        delivery_type=SaleDeliveryType.DELIVERY, quantity=Q(qty), delivery_date=TODAY,
        accepted_quantity=Q(accepted),
    ))


def test_register_origin_with_member_proof_then_status(db_session, warnings):
    svcs, raimunda, _j, fx, sale = _world()
    dlg = _origins(svcs, sale)
    dlg.member_combo.setCurrentIndex(dlg.member_combo.findData(raimunda.id))
    # Só provas da Raimunda e do mesmo produto.
    proofs = [dlg.proof_combo.itemData(i) for i in range(dlg.proof_combo.count())]
    assert proofs == [("custody", fx.custody_authorization_id), ("fixation", fx.id)]
    assert dlg.proof_combo.itemText(1).endswith("sobram 200,0 kg de 200,0 kg")
    dlg.proof_combo.setCurrentIndex(1)
    dlg.qty_input.setText("200,000")
    dlg._on_register()
    assert dlg.created_origin is not None and warnings == []
    assert dlg.table.rowCount() == 1
    assert [dlg.table.item(0, c).text() for c in range(3)][:2] == ["Produtora Raimunda", "200,0 kg"]

    _deliver(svcs, sale, "250.000", "250.000")
    dlg.refresh()
    assert "Aceito e não devolvido: 250,0 kg" in dlg.status_label.text()
    assert "com origem identificada: 200,0 kg" in dlg.status_label.text()
    assert "sem origem identificada: 50,0 kg" in dlg.status_label.text()
    # Depois da primeira entrega, não se registra mais origem.
    assert not dlg.btn_register.isEnabled()
    assert "antes da primeira entrega" in dlg.hint_label.text()


def test_member_without_proof_cannot_register(db_session, warnings):
    svcs, _r, jorge, _fx, sale = _world()
    dlg = _origins(svcs, sale)
    dlg.member_combo.setCurrentIndex(dlg.member_combo.findData(jorge.id))
    assert dlg.proof_combo.count() == 0
    assert not dlg.btn_register.isEnabled()
    assert "não tem produto liberado disponível" in dlg.hint_label.text()


def test_origin_exceeding_item_is_warned(db_session, warnings):
    svcs, raimunda, _j, _fx, sale = _world()
    dlg = _origins(svcs, sale)
    dlg.member_combo.setCurrentIndex(dlg.member_combo.findData(raimunda.id))
    dlg.qty_input.setText("300,000")
    dlg._on_register()
    assert dlg.created_origin is None and any("excede" in w for w in warnings)


def test_deliveries_dialog_button_and_consulta(db_session, warnings):
    svcs, raimunda, _j, _fx, sale = _world()
    main = SaleDeliveriesDialog(svcs.sale_delivery_service, sale,
                                automatic_contribution_service=svcs.automatic_contribution_service,
                                member_service=svcs.member_service)
    assert not main.btn_origins.isHidden() and main.btn_origins.isEnabled()
    plain = SaleDeliveriesDialog(svcs.sale_delivery_service, sale)
    assert plain.btn_origins.isHidden()

    _login(UserRole.CONSULTA)
    ro = _origins(svcs, sale)
    ro.member_combo.setCurrentIndex(ro.member_combo.findData(raimunda.id))
    assert not ro.btn_register.isEnabled()
    assert ro.table.rowCount() == 0


def test_withdraw_origin_from_the_window(db_session, warnings, monkeypatch):
    svcs, raimunda, _j, _fx, sale = _world()
    dlg = _origins(svcs, sale)
    dlg.member_combo.setCurrentIndex(dlg.member_combo.findData(raimunda.id))
    dlg.qty_input.setText("200,000")
    dlg._on_register()
    # A liberação já foi toda informada: a tela não a oferece de novo.
    assert dlg.proof_combo.count() == 0 and "tudo já é origem de outra venda" in dlg.hint_label.text()
    assert not dlg.btn_withdraw.isEnabled()
    dlg.table.selectRow(0)
    assert dlg.btn_withdraw.isEnabled()

    asked: list[str] = []
    answers = iter([None, "Cooperado errado"])
    monkeypatch.setattr(
        sale_deliveries_dialog, "ask_reason", lambda parent, title, text, *, action: asked.append(text) or next(answers)
    )
    dlg.btn_withdraw.click()
    assert dlg.table.rowCount() == 1  # desistiu
    dlg.btn_withdraw.click()
    assert dlg.table.rowCount() == 0 and warnings == []
    assert "Produtora Raimunda: 200,0 kg" in asked[0] and "informar a origem certa" in asked[0]
    assert dlg.proof_combo.count() == 2


def test_withdraw_after_delivery_is_for_managers(db_session, warnings, monkeypatch):
    svcs, raimunda, _j, fx, sale = _world()
    svcs.automatic_contribution_service.register_sale_item_origin(
        command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=raimunda.id, quantity=Q("200"),
        custody_authorization_id=fx.custody_authorization_id,
    )
    _deliver(svcs, sale, "50.000", "50.000")
    _login(UserRole.FINANCEIRO)
    dlg = _origins(svcs, sale)
    dlg.table.selectRow(0)
    assert not dlg.btn_withdraw.isEnabled()
    _login(UserRole.GESTOR)
    dlg = _origins(svcs, sale)
    dlg.table.selectRow(0)
    asked: list[str] = []
    monkeypatch.setattr(
        sale_deliveries_dialog, "ask_reason", lambda parent, title, text, *, action: asked.append(text) or "Engano"
    )
    dlg.btn_withdraw.click()
    assert "não será possível informar outra origem" in asked[0]
    assert dlg.table.item(0, 1).text() == "50,0 kg"
