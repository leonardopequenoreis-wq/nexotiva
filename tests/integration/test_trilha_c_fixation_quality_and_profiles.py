# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração da Trilha C: Fixação de Preço (F08), Qualidade (F13) e Perfil/Modelos (CND13/D04)."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    CooperativeFeatureProfileDTO,
    CustodyAuthorizationCreateDTO,
    MemberCreateDTO,
    PriceFixationCreateDTO,
    ProductCreateDTO,
    QualityInspectionCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import (
    PriceFixationStatus,
    QualityVerdict,
    TitleOriginType,
    TitleType,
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
        username="admin_trilha_c",
        full_name="Administrador Trilha C",
        role=UserRole.ADMINISTRADOR,
        is_active=True,
    )


def test_f08_price_fixation_partial_overfix_guard_idempotency_and_title_generation(db_session):
    """Valida fixação posterior parcial/total, bloqueio de excesso, idempotência e geração de título (F08)."""
    admin = _admin_user()
    SessionContext.set_current_user(admin)
    svcs = build_application_services()

    today = date.today()
    member = svcs.member_service.create_member(MemberCreateDTO(name="Carlos Fixação"))
    prod = svcs.product_service.create_product(ProductCreateDTO(name="Cacau Seco", default_unit="kg"))
    origin = svcs.receiving_service.create_origin(member.id, "Lote Fixação")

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
    auth = svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=f"auth-{uuid4()}",
            member_id=member.id,
            product_id=prod.id,
            quantity=Decimal("80.000"),
            authorization_date=today,
            document_reference="Termo Fixação 01",
        )
    )

    # Fixação parcial 1: 50 kg × R$ 30,00 = R$ 1.500,00 + título PAYABLE automático
    cmd1 = f"fix-{uuid4()}"
    fix1 = svcs.price_fixation_service.create_fixation(
        PriceFixationCreateDTO(
            command_id=cmd1,
            member_id=member.id,
            product_id=prod.id,
            custody_authorization_id=auth.id,
            fixation_date=today,
            fixed_quantity=Decimal("50.000"),
            unit_price=Decimal("30.00"),
            reference_document="Cotação Bolsa 09/12",
            create_payable_title=True,
        )
    )
    assert fix1.gross_amount == Decimal("1500.00")
    assert fix1.payable_title_id is not None

    # Reenvio idempotente com mesmo command_id não duplica
    fix1_dup = svcs.price_fixation_service.create_fixation(
        PriceFixationCreateDTO(
            command_id=cmd1,
            member_id=member.id,
            product_id=prod.id,
            custody_authorization_id=auth.id,
            fixation_date=today,
            fixed_quantity=Decimal("50.000"),
            unit_price=Decimal("30.00"),
            create_payable_title=True,
        )
    )
    assert fix1_dup.id == fix1.id

    titles = svcs.title_service.list_titles(title_type=TitleType.PAYABLE)
    assert len(titles) == 1
    assert titles[0].origin_type == TitleOriginType.MEMBER_SETTLEMENT
    assert titles[0].original_amount == Decimal("1500.00")

    # Bloqueia fixação excedente (restam 30 kg, tentar 35 kg falha)
    with pytest.raises(ValidationError):
        svcs.price_fixation_service.create_fixation(
            PriceFixationCreateDTO(
                command_id=f"fix-{uuid4()}",
                member_id=member.id,
                product_id=prod.id,
                custody_authorization_id=auth.id,
                fixation_date=today,
                fixed_quantity=Decimal("35.000"),
                unit_price=Decimal("31.00"),
            )
        )

    # Fixação parcial 2: 30 kg × R$ 32,00 = R$ 960,00
    fix2 = svcs.price_fixation_service.create_fixation(
        PriceFixationCreateDTO(
            command_id=f"fix-{uuid4()}",
            member_id=member.id,
            product_id=prod.id,
            custody_authorization_id=auth.id,
            fixation_date=today,
            fixed_quantity=Decimal("30.000"),
            unit_price=Decimal("32.00"),
            create_payable_title=False,
        )
    )
    assert fix2.gross_amount == Decimal("960.00")
    assert fix2.payable_title_id is None

    cancelled = svcs.price_fixation_service.cancel_fixation(fix2.id, "Correção de cotação")
    assert cancelled.status == PriceFixationStatus.CANCELLED.value


def test_f13_quality_inspection_cnd13_profile_d04_templates_and_ui_980x620(db_session):
    """Valida inspeção de qualidade (F13), modelos opt-in (D04), perfil de módulos (CND13) e UI 980x620."""
    app = _ensure_qapp()
    admin = _admin_user()
    SessionContext.set_current_user(admin)
    svcs = build_application_services()

    # D04: banco novo começa 100% vazio; modelo de catálogo só é aplicado por ação opt-in
    assert svcs.product_service.list_products(include_inactive=True) == []
    tpl_res = svcs.cooperative_profile_service.apply_catalog_template("HORTIFRUTI")
    assert tpl_res.created_count == 5
    assert tpl_res.skipped_existing == 0
    # Reaplicação idempotente
    tpl_dup = svcs.cooperative_profile_service.apply_catalog_template("HORTIFRUTI")
    assert tpl_dup.created_count == 0
    assert tpl_dup.skipped_existing == 5

    prods = svcs.product_service.list_products()
    # F13: inspeção de qualidade opcional + validação de faixa 0..100%
    with pytest.raises(ValidationError):
        svcs.quality_inspection_service.record_inspection(
            QualityInspectionCreateDTO(
                product_id=prods[0].id,
                inspection_date=date.today(),
                moisture_pct=Decimal("105.00"),
            )
        )

    insp = svcs.quality_inspection_service.record_inspection(
        QualityInspectionCreateDTO(
            product_id=prods[0].id,
            inspection_date=date.today(),
            lot_code="L-2026-09",
            grade_or_class="Tipo A",
            moisture_pct=Decimal("7.50"),
            impurity_pct=Decimal("1.20"),
            verdict=QualityVerdict.PENDING.value,
        )
    )
    approved = svcs.quality_inspection_service.update_verdict(insp.id, QualityVerdict.APPROVED)
    assert approved.verdict == QualityVerdict.APPROVED.value

    # CND13: perfil de módulos ativos + RBAC
    consulta = UserDTO(
        id=str(uuid4()),
        username="consulta_prof",
        full_name="Consulta",
        role=UserRole.CONSULTA,
        is_active=True,
    )
    SessionContext.set_current_user(consulta)
    with pytest.raises(PermissionDeniedError):
        svcs.cooperative_profile_service.save_profile(CooperativeFeatureProfileDTO(enable_logistics=False))

    SessionContext.set_current_user(admin)
    saved_prof = svcs.cooperative_profile_service.save_profile(
        CooperativeFeatureProfileDTO(
            cooperative_segment="HORTIFRUTI",
            enable_logistics=False,
            enable_quality_inspection=True,
        )
    )
    assert saved_prof.enable_logistics is False
    assert saved_prof.enable_quality_inspection is True

    # UI Desktop em 980x620
    window = MainWindow(services=svcs)
    window.resize(980, 620)
    window.set_authenticated_operator(admin)
    window._apply_feature_profile()
    window.show()
    app.processEvents()

    assert window.view_receiving.tabs.count() == 4
    assert window.view_receiving.tabs.tabText(3) == "Qualidade"
    assert window.view_receiving.tabs.isTabVisible(2) is False  # Coleta & Expedição ocultada pelo perfil
    assert window.view_receiving.tabs.isTabVisible(3) is True
    window._navigate_to_target("inventory", 2)
    app.processEvents()
    assert window.view_inventory.custody_panel is not None
    assert window.view_inventory.custody_panel.btn_fix_price.isVisible() is True

    window.close()
