# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração do CooperativeService e do diálogo headless CooperativeSettingsDialog."""

from __future__ import annotations

import os

import pytest
from PySide6.QtWidgets import QApplication
from sqlalchemy import select

from coopera.application.cooperative_service import CooperativeService, CooperativeUpdateDTO
from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError, UnauthenticatedError, ValidationError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import AuditLogModel
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.cooperative_repo import CooperativeRepository
from coopera.presentation.components.header import Header
from coopera.presentation.dialogs.cooperative_settings_dialog import CooperativeSettingsDialog


def _ensure_qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_cooperative_service_updates_validates_cnpj_uf_and_logs_audit(db_session):
    """Atualiza dados da cooperativa, formata CNPJ válido, rejeita inválidos e registra auditoria."""
    svc = CooperativeService(
        coop_repo=CooperativeRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    )

    initial = svc.get_current()
    assert initial.trade_name == "Minha Cooperativa"

    # Rejeita nome curto
    with pytest.raises(ValidationError, match="ao menos 2 caracteres"):
        svc.update_cooperative(CooperativeUpdateDTO(trade_name="A"))

    # Rejeita CNPJ inválido
    with pytest.raises(ValidationError, match="CNPJ inválido"):
        svc.update_cooperative(CooperativeUpdateDTO(trade_name="Cooperativa Sul", cnpj="11.111.111/0001-11"))

    # Rejeita UF inválida
    with pytest.raises(ValidationError, match="UF inválida"):
        svc.update_cooperative(CooperativeUpdateDTO(trade_name="Cooperativa Sul", state="XX"))

    # Atualização válida com CNPJ matematicamente válido (11.222.333/0001-81)
    updated = svc.update_cooperative(
        CooperativeUpdateDTO(
            trade_name="Cooperativa Vale Verde",
            legal_name="Cooperativa Agroextrativista Vale Verde Ltda.",
            cnpj="11222333000181",
            city="Santarém",
            state="pa",
            address="Av. Beira Rio, 100",
            phone="(93) 99999-0000",
            email="contato@valeverde.org.br",
            notes="Cooperativa de produtos florestais.",
        )
    )
    assert updated.trade_name == "Cooperativa Vale Verde"
    assert updated.cnpj == "11.222.333/0001-81"
    assert updated.city == "Santarém"
    assert updated.state == "PA"
    assert updated.location_label == "Santarém/PA"
    assert updated.version == initial.version + 1

    audit = db_session.execute(
        select(AuditLogModel).where(
            AuditLogModel.entity_name == "Cooperative",
            AuditLogModel.entity_id == updated.id,
        )
    ).scalar_one()
    assert audit is not None


def test_cooperative_service_enforces_admin_rbac(db_session):
    """Apenas ADMINISTRADOR (USER_MANAGE) pode alterar os dados institucionais da cooperativa."""
    svc = CooperativeService(
        coop_repo=CooperativeRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    )
    prev_user = SessionContext.get_current_user()
    try:
        SessionContext.clear()
        with pytest.raises(UnauthenticatedError):
            svc.update_cooperative(CooperativeUpdateDTO(trade_name="Teste"))

        gestor = UserDTO(id="u-g", username="gestor", full_name="Gestor", role=UserRole.GESTOR)
        SessionContext.set_current_user(gestor)
        with pytest.raises(PermissionDeniedError):
            svc.update_cooperative(CooperativeUpdateDTO(trade_name="Teste"))
    finally:
        SessionContext.set_current_user(prev_user)


def test_cooperative_settings_dialog_and_header_headless(db_session):
    """CooperativeSettingsDialog carrega, salva alterações e Header reflete nome, UF e RBAC."""
    _ensure_qapp()
    svc = CooperativeService(
        coop_repo=CooperativeRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    )

    dialog = CooperativeSettingsDialog(svc)
    assert dialog.input_trade_name.text() == "Minha Cooperativa"

    dialog.input_trade_name.setText("Cooperativa Serra Alta")
    dialog.input_legal_name.setText("Cooperativa Rural Serra Alta")
    dialog.input_cnpj.setText("11.222.333/0001-81")
    dialog.input_city.setText("Altamira")
    idx_pa = dialog.combo_state.findData("PA")
    assert idx_pa >= 0
    dialog.combo_state.setCurrentIndex(idx_pa)

    dialog.save_changes()
    saved = dialog.saved_cooperative
    assert saved.trade_name == "Cooperativa Serra Alta"
    assert saved.location_label == "Altamira/PA"

    header = Header()
    header.set_cooperative_info(saved.trade_name, saved.location_label, can_edit=True)
    assert header.coop_label.text() == "Cooperativa Serra Alta (Altamira/PA)"
    assert header.btn_coop_settings.isHidden() is False

    header.set_cooperative_info(saved.trade_name, saved.location_label, can_edit=False)
    assert header.btn_coop_settings.isHidden() is True
