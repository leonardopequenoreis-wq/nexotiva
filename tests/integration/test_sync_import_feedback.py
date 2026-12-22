# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regressões das mensagens e do estado após falha em uma importação."""

from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from coopera.application.session_context import AuthenticatedUserDTO, SessionContext
from coopera.application.sync.management_service import SyncOverviewDTO, SyncPeerSummaryDTO
from coopera.domain.backup_exceptions import DatabaseUnderMaintenanceError
from coopera.domain.exceptions import SyncCausalError, ValidationError
from coopera.domain.value_objects import UserRole
from coopera.presentation.main_window import MainWindow
from coopera.presentation.views.sync_view import SyncView


@pytest.mark.parametrize("action", ["import_peer_package", "import_ack_package"])
@pytest.mark.parametrize(
    ("error", "expected", "expected_kind"),
    [
        (ValidationError, "confira", "warning"),
        (SyncCausalError, "confira", "warning"),
        (DatabaseUnderMaintenanceError, "ocupado", "warning"),
        (OSError, "tente novamente", "critical"),
    ],
)
def test_failed_sync_import_shows_safe_message_and_refreshes(monkeypatch, action, error, expected, expected_kind):
    app = QApplication.instance() or QApplication([])
    service = Mock()
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 0)
    service.list_peers.return_value = [SyncPeerSummaryDTO(
        "remoto", "Dispositivo de ensaio", "REGISTERED", "PAIRED", 0, 0, has_active_pairing=True,
    )]
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    getattr(service, action).side_effect = error("Detalhe técnico do ensaio")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: ("fixture.coopera-data", ""))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: ("comprovante.coopera-data", ""))
    notifications = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: notifications.append(("warning", args[1], args[2])))
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: notifications.append(("critical", args[1], args[2])))
    view = SyncView(service)
    view.refresh()
    button = view.btn_import_pkg if action == "import_peer_package" else view.btn_import_ack
    assert button.isEnabled()

    button.click()
    app.processEvents()

    assert getattr(service, action).call_count == 1
    assert service.get_overview.call_count == 2
    assert len(notifications) == 1
    assert notifications[0][0] == expected_kind
    assert expected in notifications[0][2].lower()
    assert "Detalhe técnico" not in notifications[0][2]
    assert button.isEnabled()
    view.close()


def test_revoked_session_hides_main_window_before_reauthentication(test_engine, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    SessionContext.set_current_user(AuthenticatedUserDTO(
        id="revogado", username="operador", full_name="Operador de ensaio",
        role=UserRole.GESTOR, validate_session=lambda _user: False,
    ))
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append((args[1], window.isVisible())))
    authenticate = Mock(return_value=False)
    monkeypatch.setattr(window, "authenticate_and_initialize", authenticate)

    window._on_navigate("dashboard")
    app.processEvents()

    assert warnings == [("Sessão indisponível", False)]
    authenticate.assert_called_once_with()
    assert not window.isVisible()
    assert not SessionContext.is_authenticated()
