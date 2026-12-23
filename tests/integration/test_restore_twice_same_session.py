# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Restaurar duas vezes sem fechar o programa, usando as telas entre uma e outra (22/12/2026)."""

from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import MemberCreateDTO
from coopera.application.session_context import SessionContext
from coopera.presentation.main_window import MainWindow

PASSWORD = "senha-segura-12345"
SCREENS = (
    "dashboard", "management", "members", "production", "receiving", "finance", "sales", "inventory", "costs",
    "economic", "reports", "audit", "users", "backup",
)


def test_second_restore_works_after_using_the_screens(test_engine, tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda *_a: None)
    SessionContext.clear()
    services = build_application_services()
    services.auth_service.bootstrap_first_admin(full_name="Chefe", username="chefe", password=PASSWORD)
    services.auth_service.login("chefe", PASSWORD)
    window = MainWindow(services=services)

    def visit_all():
        for key in SCREENS:
            window._on_navigate(key)
            app.processEvents()

    visit_all()
    backup = services.backup_service.create_backup(destination_dir=str(tmp_path)).file_path
    for round_number in (1, 2, 3):
        SessionContext.set_current_user(services.auth_service.login("chefe", PASSWORD))
        services.member_service.create_member(MemberCreateDTO(name=f"Pessoa {round_number}"))
        assert len(services.member_service.list_members()) == 1
        visit_all()
        assert services.restore_coordinator.restore_backup(backup).success, round_number
        services.auth_service.login("chefe", PASSWORD)
        assert services.member_service.list_members() == []  # a cópia era de antes do cadastro
        visit_all()
    window.close()
