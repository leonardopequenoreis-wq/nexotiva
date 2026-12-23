# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração e UI para Inventário Físico Guiado (F16) e Alertas Acionáveis do Dashboard (F31/F32)."""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    CustodyAuthorizationCreateDTO,
    FinancialTitleCreateDTO,
    MemberCreateDTO,
    PhysicalCountItemDTO,
    ProductCreateDTO,
    StockReservationCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import TitleOriginType, TitleType, UserRole
from coopera.presentation.dialogs.physical_count_dialog import PhysicalCountDialog
from coopera.presentation.main_window import MainWindow


def _ensure_qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _admin_user() -> UserDTO:
    return UserDTO(
        id=str(uuid4()),
        username="admin.f16",
        full_name="Administrador F16",
        role=UserRole.ADMINISTRADOR,
    )


def test_physical_count_f16_reconciliation_custody_isolation_and_reservations(db_session):
    """F16: Contagem física reconcilia OWN, preserva CUSTODY, respeita reservas e exige motivo em divergência."""
    SessionContext.set_current_user(_admin_user())
    svcs = build_application_services()

    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Maria"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Mel Silvestre", default_unit="kg")
    )
    origin = svcs.receiving_service.create_origin(member.id, "Apiário Central")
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
    # Libera 40 kg para OWN (60 kg ficam em CUSTODY) e reserva 30 kg de OWN
    svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=f"auth-{uuid4()}",
            member_id=member.id,
            product_id=product.id,
            quantity=Decimal("40.000"),
            authorization_date=date.today(),
            document_reference="Termo #20",
        )
    )
    svcs.stock_reservation_service.create_reservation(
        StockReservationCreateDTO(
            command_id=f"res-{uuid4()}",
            product_id=product.id,
            quantity=Decimal("30.000"),
        )
    )

    # 1. Contagem sem divergência -> 0 movimentos
    res0 = svcs.inventory_service.apply_physical_count(
        command_id=f"pc-zero-{uuid4()}",
        items=[PhysicalCountItemDTO(product_id=product.id, counted_quantity=Decimal("40.000"))],
    )
    assert res0.movements_created == 0
    assert res0.adjustments[0].variance == Decimal("0.000")

    # 2. Divergência sem motivo é rejeitada
    with pytest.raises(ValidationError, match="motivo"):
        svcs.inventory_service.apply_physical_count(
            command_id=f"pc-noreason-{uuid4()}",
            items=[PhysicalCountItemDTO(product_id=product.id, counted_quantity=Decimal("45.000"))],
            reason="",
        )

    # 3. Falta abaixo da reserva ativa (25 < 30) é rejeitada fail-closed
    with pytest.raises(ValidationError, match="reserva ativa"):
        svcs.inventory_service.apply_physical_count(
            command_id=f"pc-below-res-{uuid4()}",
            items=[PhysicalCountItemDTO(product_id=product.id, counted_quantity=Decimal("25.000"))],
            reason="Quebra identificada",
        )

    # 4. Sobra de +10 kg (40 -> 50) com motivo e idempotência por command_id; CUSTODY permanece 60 kg
    cmd_plus = f"pc-plus-{uuid4()}"
    res_plus = svcs.inventory_service.apply_physical_count(
        command_id=cmd_plus,
        items=[PhysicalCountItemDTO(product_id=product.id, counted_quantity=Decimal("50.000"))],
        reason="Sobra conferida na balança do galpão",
    )
    assert res_plus.movements_created == 1
    assert res_plus.adjustments[0].variance == Decimal("10.000")

    # Reenvio idempotente não duplica
    res_dup = svcs.inventory_service.apply_physical_count(
        command_id=cmd_plus,
        items=[PhysicalCountItemDTO(product_id=product.id, counted_quantity=Decimal("50.000"))],
        reason="Sobra conferida na balança do galpão",
    )
    assert res_dup.movements_created == 1

    bal = svcs.inventory_service.get_product_balance(product.id)
    assert bal.own_balance == Decimal("50.000")
    assert bal.custody_balance == Decimal("60.000")
    assert bal.balance == Decimal("110.000")


def test_dashboard_actionable_alerts_f31_f32_and_physical_count_dialog(db_session, monkeypatch):
    """F31/F32 + F16 UI: Alertas acionáveis com drill-down real na MainWindow + PhysicalCountDialog."""
    def _fail_msgbox(parent, title, text, *args, **kwargs):
        raise AssertionError(f"QMessageBox inesperado: {title} — {text}")

    monkeypatch.setattr(QMessageBox, "warning", _fail_msgbox)
    monkeypatch.setattr(QMessageBox, "critical", _fail_msgbox)

    app = _ensure_qapp()
    svcs = build_application_services()
    admin = _admin_user()
    SessionContext.set_current_user(admin)

    member = svcs.member_service.create_member(MemberCreateDTO(name="Cooperado Pedro"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Farinha Especial", default_unit="kg")
    )
    origin = svcs.receiving_service.create_origin(member.id, "Casa de Farinha")

    # 1. Recebimento aceito (gera saldo em custódia -> alerta CUSTODY_STOCK_AVAILABLE)
    rid_acc = str(uuid4())
    prop_acc = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid_acc,
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            occurred_on=date.today(),
            measurement_mode="DIRECT",
            measured_quantity=Decimal("80.000"),
        )
    )
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid_acc,
            command_id=str(uuid4()),
            expected_version=prop_acc.version,
            accepted_quantity=Decimal("80.000"),
            reason="",
        )
    )

    # 2. Recebimento pendente (gera alerta PENDING_RECEIVINGS)
    svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=str(uuid4()),
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            occurred_on=date.today(),
            measurement_mode="DIRECT",
            measured_quantity=Decimal("20.000"),
        )
    )

    # 3. Libera 30 kg e cria reserva vencendo em 3 dias (gera alerta EXPIRING_RESERVATIONS)
    svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=f"auth-{uuid4()}",
            member_id=member.id,
            product_id=product.id,
            quantity=Decimal("30.000"),
            authorization_date=date.today(),
            document_reference="Termo #21",
        )
    )
    svcs.stock_reservation_service.create_reservation(
        StockReservationCreateDTO(
            command_id=f"res-{uuid4()}",
            product_id=product.id,
            quantity=Decimal("10.000"),
            expires_on=date.today() + timedelta(days=3),
        )
    )

    # 4. Título vencido ontem (gera alerta OVERDUE_TITLES)
    svcs.title_service.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.RECEIVABLE,
            issue_date=date.today() - timedelta(days=10),
            first_due_date=date.today() - timedelta(days=1),
            total_amount=Decimal("150.00"),
            origin_type=TitleOriginType.MANUAL,
            description="Título vencido teste",
            member_id=member.id,
        )
    )

    alerts = svcs.dashboard_service.get_actionable_alerts()
    codes = {a.code for a in alerts}
    assert {
        "OVERDUE_TITLES",
        "PENDING_RECEIVINGS",
        "CUSTODY_STOCK_AVAILABLE",
        "EXPIRING_RESERVATIONS",
    }.issubset(codes)

    window = MainWindow(services=svcs)
    window.resize(980, 620)
    window.set_authenticated_operator(admin)
    window.show()
    app.processEvents()

    assert window.view_dashboard.alerts_box.isVisible()
    labels = [b.text() for b in window.view_dashboard._drilldown_buttons]
    assert "Abrir Títulos" in labels
    assert "Ver Custódia" in labels

    # Drill-down para Títulos (FinanceView aba 1)
    btn_titles = next(b for b in window.view_dashboard._drilldown_buttons if b.text() == "Abrir Títulos")
    btn_titles.click()
    app.processEvents()
    assert window.stack.currentWidget() is window.view_finance
    assert window.view_finance.tabs is not None
    assert window.view_finance.tabs.currentIndex() == 1

    # Drill-down para Custódia (InventoryView aba 2)
    window.sidebar.buttons["dashboard"].click()
    app.processEvents()
    btn_cust = next(b for b in window.view_dashboard._drilldown_buttons if b.text() == "Ver Custódia")
    btn_cust.click()
    app.processEvents()
    assert window.stack.currentWidget() is window.view_inventory
    assert window.view_inventory.tabs.currentIndex() == 2

    # Testa PhysicalCountDialog sobre o estoque atual (30 kg -> 35 kg)
    positions = svcs.inventory_service.get_stock_position()
    pc_dlg = PhysicalCountDialog(svcs.inventory_service, positions, parent=window)
    pc_dlg._count_inputs[0].setText("35,000")
    assert pc_dlg.table.item(0, 4).text() == "+5,000"
    pc_dlg.reason_input.setText("Conferência mensal")
    pc_dlg._confirms = lambda _items: True  # a pergunta tem teste próprio
    pc_dlg._on_apply()
    assert pc_dlg.result_dto is not None
    assert pc_dlg.result_dto.movements_created == 1
    assert svcs.inventory_service.get_product_balance(product.id).own_balance == Decimal("35.000")

    pc_dlg.close()
    window.close()
