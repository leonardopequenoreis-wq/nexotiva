# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Sair da conta e escolher "Encerrar" no login termina o programa (25/12/2026).

A janela principal já estava escondida; fechá-la não bastava, e o processo ficava vivo e invisível.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.presentation.dialogs.login_dialog import LoginDialog
from coopera.presentation.main_window import MainWindow
from tests.integration import test_refused_commands_leave_no_trace as scenario

w = scenario.w
STILL_RUNNING = 99


@pytest.mark.parametrize("leave", ["_handle_logout", "_handle_session_locked", "_on_navigate"])
def test_giving_up_on_the_login_ends_the_program(w, monkeypatch, leave):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_a: None)
    window = MainWindow(services=w.s)
    window.auth_service.check_system_initialization_status = lambda: "READY"
    window.show()
    asked = []

    def give_up() -> None:
        (login,) = window.findChildren(LoginDialog)
        asked.append(login.isVisible())
        login.btn_exit.click()

    def start() -> None:
        QTimer.singleShot(200, give_up)
        if leave == "_on_navigate":
            scenario.SessionContext.clear()
            window._on_navigate("members")
        else:
            getattr(window, leave)()

    guard = QTimer()
    guard.setSingleShot(True)
    guard.timeout.connect(lambda: app.exit(STILL_RUNNING))
    guard.start(8000)
    QTimer.singleShot(0, start)
    try:
        assert app.exec() == 0 and asked == [True]
        assert not window.isVisible()
    finally:
        guard.stop()
        window.close()
