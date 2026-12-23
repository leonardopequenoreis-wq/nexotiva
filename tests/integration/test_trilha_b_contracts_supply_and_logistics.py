# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração da Trilha B: Contratos & Oferta (CND08 / F23 / F29) e Pontos de Coleta / Logística (CND09 / F26)."""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CollectionPointCreateDTO,
    CollectionScheduleCreateDTO,
    CommercialContractCreateDTO,
    ContractItemCreateDTO,
    MemberCreateDTO,
    MemberSupplyCommitmentCreateDTO,
    ProductCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import (
    BuyerType,
    ContractStatus,
    LogisticsDirection,
    LogisticsScheduleStatus,
    UserRole,
)
from coopera.presentation.main_window import MainWindow

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _admin_user() -> UserDTO:
    return UserDTO(
        id=str(uuid4()),
        username="admin_trilha_b",
        full_name="Administrador Trilha B",
        role=UserRole.ADMINISTRADOR,
        is_active=True,
    )


def test_f23_f29_contracts_delivery_tracking_and_supply_overview(db_session):
    """Valida contrato PAA/PNAE, entrega parcial, bloqueio de excesso e balanço de oferta (F23/F29)."""
    admin = _admin_user()
    SessionContext.set_current_user(admin)
    svcs = build_application_services()

    today = date.today()
    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name="Prefeitura PNAE", buyer_type=BuyerType.INSTITUCIONAL)
    )
    prod = svcs.product_service.create_product(ProductCreateDTO(name="Cacau Fino", default_unit="kg"))
    member = svcs.member_service.create_member(MemberCreateDTO(name="Pedro Produtor"))

    contract = svcs.contract_supply_service.create_contract(
        CommercialContractCreateDTO(
            buyer_id=buyer.id,
            title="Chamada PNAE 2026",
            contract_code="PNAE-2026-01",
            start_date=today,
            end_date=today + timedelta(days=10),
            items=[
                ContractItemCreateDTO(
                    product_id=prod.id,
                    committed_quantity=Decimal("500.000"),
                    unit="kg",
                    agreed_unit_price=Decimal("32.50"),
                )
            ],
        )
    )
    assert contract.overall_fulfillment_pct == Decimal("0.00")
    item_id = contract.items[0].id

    # Entrega parcial 200 kg (40%)
    after_part = svcs.contract_supply_service.record_item_delivery(item_id, Decimal("200.000"))
    assert after_part.overall_fulfillment_pct == Decimal("40.00")
    assert after_part.items[0].remaining_quantity == Decimal("300.000")
    assert after_part.status == ContractStatus.ACTIVE.value

    # Bloqueio de entrega acima da meta
    with pytest.raises(ValidationError):
        svcs.contract_supply_service.record_item_delivery(item_id, Decimal("350.000"))

    # Oferta prevista de cooperado (180 kg) + recebimento aceito (150 kg)
    cm = svcs.contract_supply_service.create_member_commitment(
        MemberSupplyCommitmentCreateDTO(
            member_id=member.id,
            product_id=prod.id,
            expected_date=today + timedelta(days=5),
            expected_quantity=Decimal("180.000"),
            unit="kg",
            contract_id=contract.id,
        )
    )
    assert cm.contract_title == "Chamada PNAE 2026"

    origin = svcs.receiving_service.create_origin(member.id, "Lote Rio Claro")
    rid = str(uuid4())
    prop = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid,
            member_id=member.id,
            origin_id=origin.id,
            product_id=prod.id,
            unit="kg",
            occurred_on=today,
            measurement_mode="DIRECT",
            measured_quantity=Decimal("150.000"),
        )
    )
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid,
            command_id=str(uuid4()),
            expected_version=prop.version,
            accepted_quantity=Decimal("150.000"),
            reason="",
        )
    )

    overview = svcs.contract_supply_service.get_supply_overview(
        today - timedelta(days=1), today + timedelta(days=30)
    )
    assert len(overview) == 1
    bal = overview[0]
    assert bal.contracted_remaining == Decimal("300.000")
    assert bal.member_planned_supply == Decimal("30.000")  # 180 previstos − 150 já entregues
    assert bal.in_stock == Decimal("150.000")
    assert bal.supply_gap == Decimal("-120.000")  # 150 + 30 − 300

    # Alerta acionável no Dashboard para contrato vencendo em <= 15 dias
    alerts = svcs.dashboard_service.get_actionable_alerts(reference_date=today)
    c_alert = next((a for a in alerts if a.code == "UPCOMING_CONTRACT_DEADLINES"), None)
    assert c_alert is not None
    assert c_alert.target_view == "sales"
    assert c_alert.target_tab == 2

    # Conclui entrega restante -> contrato vira FULFILLED
    done = svcs.contract_supply_service.record_item_delivery(item_id, Decimal("300.000"))
    assert done.status == ContractStatus.FULFILLED.value
    assert done.overall_fulfillment_pct == Decimal("100.00")


def test_cnd09_f26_collection_points_schedules_rbac_and_ui_980x620(db_session):
    """Valida pontos de coleta, programação logística, RBAC, alertas e UI 980x620 (CND09/F26)."""
    app = _ensure_qapp()
    admin = _admin_user()
    SessionContext.set_current_user(admin)
    svcs = build_application_services()

    today = date.today()
    rep = svcs.member_service.create_member(MemberCreateDTO(name="Raimundo Representante"))
    prod = svcs.product_service.create_product(ProductCreateDTO(name="Farinha d'Água", default_unit="kg"))

    pt = svcs.logistics_service.create_collection_point(
        CollectionPointCreateDTO(
            name="Porto Comunitário São José",
            community="Comunidade São José",
            responsible_member_id=rep.id,
            contact_info="Rádio canal 4",
        )
    )
    assert pt.responsible_display == "Raimundo Representante"

    sched_col = svcs.logistics_service.create_schedule(
        CollectionScheduleCreateDTO(
            collection_point_id=pt.id,
            scheduled_date=today + timedelta(days=2),
            planned_quantity=Decimal("250.000"),
            unit="kg",
            direction=LogisticsDirection.COLLECTION.value,
            product_id=prod.id,
            vehicle_or_transport="Barco 2t",
        )
    )
    sched_disp = svcs.logistics_service.create_schedule(
        CollectionScheduleCreateDTO(
            collection_point_id=pt.id,
            scheduled_date=today + timedelta(days=4),
            planned_quantity=Decimal("100.000"),
            unit="kg",
            direction=LogisticsDirection.DISPATCH.value,
            product_id=prod.id,
        )
    )

    alerts = svcs.dashboard_service.get_actionable_alerts(reference_date=today)
    l_alert = next((a for a in alerts if a.code == "UPCOMING_COLLECTIONS"), None)
    assert l_alert is not None
    assert l_alert.target_view == "receiving"
    assert l_alert.target_tab == 2
    assert l_alert.count == 2

    completed = svcs.logistics_service.complete_schedule(sched_col.id, Decimal("240.500"))
    assert completed.status == LogisticsScheduleStatus.COMPLETED.value
    assert completed.actual_quantity == Decimal("240.500")

    with pytest.raises(ValidationError):
        svcs.logistics_service.cancel_schedule(sched_disp.id, " ")
    cancelled = svcs.logistics_service.cancel_schedule(sched_disp.id, "Chuva forte no ramal")
    assert cancelled.status == LogisticsScheduleStatus.CANCELLED.value

    # RBAC: CONSULTA não pode criar ponto de coleta
    consulta = UserDTO(
        id=str(uuid4()),
        username="consulta_log",
        full_name="Consulta",
        role=UserRole.CONSULTA,
        is_active=True,
    )
    SessionContext.set_current_user(consulta)
    with pytest.raises(PermissionDeniedError):
        svcs.logistics_service.create_collection_point(
            CollectionPointCreateDTO(name="Tentativa", community="Sem Permissão")
        )

    # UI Desktop em 980x620
    SessionContext.set_current_user(admin)
    window = MainWindow(services=svcs)
    window.resize(980, 620)
    window.set_authenticated_operator(admin)
    window.show()
    app.processEvents()

    assert window.view_sales.tabs is not None
    assert window.view_sales.tabs.count() == 3
    assert window.view_sales.tabs.tabText(2) == "Contratos && Oferta"

    assert window.view_receiving.tabs.count() >= 3
    assert window.view_receiving.tabs.tabText(2) == "Coleta && Expedição"

    window._navigate_to_target("sales", 2)
    app.processEvents()
    assert window.view_sales.tabs.currentIndex() == 2

    window._navigate_to_target("receiving", 2)
    app.processEvents()
    assert window.view_receiving.tabs.currentIndex() == 2

    window.close()
