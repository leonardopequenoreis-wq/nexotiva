# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de regressão do Incremento 111: correção dos 4 achados de QA/UX de v0.9.3-altb.110."""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from PySide6.QtWidgets import QApplication

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    CustodyAuthorizationCreateDTO,
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    StockReservationCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.config import config
from coopera.domain.value_objects import PaymentMethod, TitleOriginType, TitleType, UserRole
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
        username="admin.ux111",
        full_name="Administrador UX111",
        role=UserRole.ADMINISTRADOR,
    )


def test_ux111_all_four_qa_findings_fixed(db_session):
    """Valida os 4 achados de QA/UX de v0.9.3-altb.110."""
    app = _ensure_qapp()
    admin = _admin_user()
    SessionContext.set_current_user(admin)
    svcs = build_application_services()

    # Achado 3: versão 0.9.3 ou posterior (o número exato é cobrado em test_qa_findings_2026_12_25)
    assert tuple(int(part) for part in config.version.split(".")) >= (0, 9, 3)

    member = svcs.member_service.create_member(MemberCreateDTO(name="Maria QA"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Cacau Fino", default_unit="kg")
    )
    origin = svcs.receiving_service.create_origin(member.id, "Lote QA")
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
    svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=f"auth-{uuid4()}",
            member_id=member.id,
            product_id=product.id,
            quantity=Decimal("60.000"),
            authorization_date=date.today(),
            document_reference="Termo QA",
        )
    )
    svcs.stock_reservation_service.create_reservation(
        StockReservationCreateDTO(
            command_id=f"res-{uuid4()}",
            product_id=product.id,
            quantity=Decimal("15.000"),
            expires_on=date.today() + timedelta(days=2),
        )
    )

    # Achado 2: baixa de título MEMBER_SETTLEMENT usa categoria de Repasse a Cooperados
    t_pay = svcs.title_service.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE,
            issue_date=date.today() - timedelta(days=5),
            first_due_date=date.today() - timedelta(days=1),
            total_amount=Decimal("500.00"),
            origin_type=TitleOriginType.MEMBER_SETTLEMENT,
            description="Acerto Cacau QA",
            member_id=member.id,
        )
    )[0]
    svcs.title_service.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=t_pay.id,
            command_id=f"set-{uuid4()}",
            settlement_date=date.today(),
            amount=Decimal("200.00"),
            payment_method=PaymentMethod.PIX,
        )
    )
    txs = svcs.finance_service.list_transactions()
    assert len(txs) == 1
    assert "repasse" in (txs[0].category_name or "").casefold() or "cooperad" in (txs[0].category_name or "").casefold()

    window = MainWindow(services=svcs)
    window.resize(980, 620)
    window.set_authenticated_operator(admin)
    window.show()
    app.processEvents()

    # Achado 4: singular "1 cooperado cadastrado" + compactação de alertas <= 3 linhas
    assert "1 cooperado cadastrado" in window.view_dashboard.card_members.sub_label.text()
    assert len(window.view_dashboard.alerts_label.text().splitlines()) <= 3

    # Achado 1: Posição de Saldos exibe Próprio (Livre) e Custódia separados
    window.sidebar.buttons["inventory"].click()
    app.processEvents()
    tbl = window.view_inventory.table_balances
    assert tbl.columnCount() == 7
    assert "60,0 kg" in tbl.item(0, 5).text()
    assert "45,0 kg livre" in tbl.item(0, 5).text()
    assert "40,0 kg" in tbl.item(0, 6).text()

    window.close()
