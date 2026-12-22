# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A07 (Inc 121): perfil de módulos só com USER_MANAGE, e falha ao lê-lo fica registrada.

O botão de configurações da cooperativa só aparece com USER_MANAGE e o diálogo também grava os
dados da cooperativa com essa permissão; o serviço do perfil agora exige o mesmo.
"""

from __future__ import annotations

import logging
import os
from uuid import uuid4

import pytest

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import CooperativeFeatureProfileDTO, UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError
from coopera.domain.value_objects import UserRole


def _user(role: UserRole) -> UserDTO:
    return UserDTO(
        id=str(uuid4()),
        username=f"a07_{role.value.lower()}",
        full_name=f"Perfil {role.value}",
        role=role,
        is_active=True,
    )


@pytest.mark.parametrize("role", [UserRole.FINANCEIRO, UserRole.GESTOR, UserRole.TECNICO, UserRole.CONSULTA])
def test_only_user_manage_saves_the_module_profile(db_session, role):
    svcs = build_application_services()
    SessionContext.set_current_user(_user(role))
    with pytest.raises(PermissionDeniedError):
        svcs.cooperative_profile_service.save_profile(CooperativeFeatureProfileDTO(enable_logistics=False))
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR))
    assert svcs.cooperative_profile_service.get_profile().enable_logistics is True


def test_admin_saves_the_module_profile(db_session):
    svcs = build_application_services()
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR))
    saved = svcs.cooperative_profile_service.save_profile(CooperativeFeatureProfileDTO(enable_logistics=False))
    assert saved.enable_logistics is False


def test_failure_reading_the_profile_is_logged_and_keeps_tabs_visible(db_session, caplog):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from coopera.presentation.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    svcs = build_application_services()
    admin = _user(UserRole.ADMINISTRADOR)
    SessionContext.set_current_user(admin)
    window = MainWindow(services=svcs)
    window.set_authenticated_operator(admin)

    def _broken():
        raise RuntimeError("banco indisponível no teste")

    window.cooperative_profile_service.get_profile = _broken
    with caplog.at_level(logging.WARNING, logger="coopera.presentation.main_window"):
        window._apply_feature_profile()
    app.processEvents()

    messages = [r.getMessage() for r in caplog.records if r.name == "coopera.presentation.main_window"]
    assert any("perfil de módulos" in m for m in messages), messages
    assert any(r.exc_info for r in caplog.records if r.name == "coopera.presentation.main_window")
    tabs = window.view_receiving.tabs
    assert all(tabs.isTabVisible(i) for i in range(tabs.count()))
    window.close()
