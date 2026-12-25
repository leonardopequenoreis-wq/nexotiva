# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Varredura de código, rodada 8, etapa 5: acabamento (achados de gravidade baixa)."""

import hashlib
import json
import logging
import os
import shutil
import sqlite3
from decimal import Decimal
from types import SimpleNamespace

import pytest
from alembic import command

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialogButtonBox,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
)

from coopera.application.auth_service import AuthService  # noqa: E402
from coopera.application.bootstrap import build_application_services  # noqa: E402
from coopera.application.dtos import AuditLogFilterDTO  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.infrastructure.database import migration_service  # noqa: E402
from coopera.infrastructure.security.password_hasher import PasswordHasher  # noqa: E402
from coopera.presentation.components import correction  # noqa: E402
from coopera.presentation.dialogs.audit_details_dialog import (
    format_audit_details_summary,  # noqa: E402
)
from coopera.presentation.dialogs.confirm_restore_dialog import ConfirmRestoreDialog  # noqa: E402
from coopera.presentation.dialogs.force_change_password_dialog import (
    ForceChangePasswordDialog,  # noqa: E402
)
from coopera.presentation.dialogs.login_dialog import LoginDialog  # noqa: E402
from coopera.presentation.views.sync_view import SyncView  # noqa: E402
from coopera.presentation.views.titles_panel import TitlesPanel  # noqa: E402

TYPED = "frase-sintetica-8"


@pytest.fixture(autouse=True)
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def notices(monkeypatch):
    shown = []
    for kind in ("warning", "critical", "information"):
        monkeypatch.setattr(QMessageBox, kind, lambda *args, **_kw: shown.append(args[-1]))
    return shown


def test_reading_the_revision_does_not_hold_the_file(tmp_path):
    """B-E07: num banco sem a tabela de versões, a conexão ficava aberta e o Windows não deixava mover."""
    path = tmp_path / "vazio.db"
    sqlite3.connect(path).close()
    path.write_bytes(b"isto nao e um banco" * 100)
    assert migration_service.get_current_schema_revision(db_url=f"sqlite:///{path}") is None
    path.rename(tmp_path / "movido.db")


def test_install_folder_may_have_a_percent_sign(tmp_path, monkeypatch):
    """B-E19."""
    folder = tmp_path / "Nexotiva 100%"
    folder.mkdir()
    monkeypatch.setattr(migration_service, "resolve_alembic_paths", lambda: (folder / "alembic.ini", folder))
    config = migration_service.get_alembic_config("sqlite:///x.db")
    assert config.get_main_option("script_location") == str(folder)


def test_migration_runs_from_a_folder_with_a_percent_sign(tmp_path, monkeypatch):
    """B-E19: a migração lê a seção inteira do ini, e a pasta dele também entrava sem cuidado."""
    ini, migrations = migration_service.resolve_alembic_paths()
    folder = tmp_path / "Nexotiva 100%"
    shutil.copytree(migrations, folder / "migrations", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ini, folder / "alembic.ini")
    monkeypatch.setattr(
        migration_service, "resolve_alembic_paths", lambda: (folder / "alembic.ini", folder / "migrations")
    )
    url = f"sqlite:///{(tmp_path / 'novo.db').as_posix()}"
    command.upgrade(migration_service.get_alembic_config(url), "head")
    assert migration_service.get_current_schema_revision(db_url=url) == migration_service.get_expected_schema_revision()


def test_highest_accepted_password_cost_works():
    """B-E08: o OpenSSL recusava o custo que o programa diz aceitar."""
    salt = bytes(range(16))
    digest = hashlib.scrypt(TYPED.encode(), salt=salt, n=2**17, r=8, p=1, dklen=32, maxmem=2**28)
    stored = f"scrypt$v=1$n={2**17}$r=8$p=1$dklen=32$salt={salt.hex()}$hash={digest.hex()}"
    assert PasswordHasher.verify_password(TYPED, stored)
    assert not PasswordHasher.verify_password("outra-frase-longa", stored)


def test_audit_says_how_many_items_it_left_out_and_writes_numbers_in_portuguese():
    """J-E17."""
    text = format_audit_details_summary(json.dumps({"itens": list("abcdefg"), "quantity": 500.25, "ano": 2026, "bytes": 1234567}), max_chars=500)
    assert "a, b, c, d, e e mais 2" in text
    assert "500,25" in text and "500.25" not in text and "2026" in text and "1.234.567" in text
    assert "e mais" not in format_audit_details_summary(json.dumps({"itens": list("abcde")}))
    assert format_audit_details_summary(json.dumps({"amount": 1234.5})).endswith("R$ 1.234,50")


@pytest.mark.parametrize("how", ["esc", "button", "close"])
def test_leaving_the_forced_password_change_is_recorded(db_session, audit_service, how):
    """J-E05: só o botão registrava a saída."""
    dialog = ForceChangePasswordDialog("admin", AuthService(), current_password=TYPED)
    dialog.show()
    dialog.input_new.setText("frase-nova-sintetica")
    before, operator = _logouts(audit_service), SessionContext.get_current_user()
    {"esc": lambda: QTest.keyClick(dialog, Qt.Key.Key_Escape), "button": dialog.btn_cancel.click, "close": dialog.close}[how]()
    assert not SessionContext.is_authenticated()
    assert dialog.result() == dialog.DialogCode.Rejected and dialog.input_new.text() == ""
    assert dialog._known_current_password is None
    SessionContext.set_current_user(operator)
    assert _logouts(audit_service) == before + 1
    dialog.deleteLater()


def _logouts(audit_service):
    return sum(log.action.value == "LOGOUT" for log in audit_service.query_logs(AuditLogFilterDTO()))


def test_unexpected_login_error_reaches_the_log_without_the_password(db_session, monkeypatch, notices, caplog):
    """J-E14."""
    service = AuthService()

    def broken(**_kwargs):
        raise OSError("disco fictício")

    monkeypatch.setattr(service, "login", broken)
    dialog = LoginDialog(service)
    dialog.input_username.setText("admin")
    dialog.input_password.setText(TYPED)
    with caplog.at_level(logging.ERROR):
        dialog._handle_login()
    assert "disco fictício" in caplog.text and TYPED not in caplog.text
    assert "Tente novamente" in notices[0]
    dialog.input_password.setText(TYPED)
    dialog.reject()
    assert dialog.input_password.text() == ""  # J-E13
    dialog.deleteLater()


def test_users_screen_forgets_the_passwords(db_session, monkeypatch, notices):
    """J-E13: a janela fechada continua na memória, com os campos preenchidos."""
    from coopera.presentation.dialogs.user_form_dialog import UserFormDialog
    from coopera.presentation.views import users_view

    services = build_application_services()
    view = users_view.UsersView(services.user_service)
    used = []

    def fill(dialog):
        used.append(dialog)
        dialog.input_full_name.setText("Pessoa Fictícia")
        dialog.input_username.setText("ficticia")
        dialog.combo_role.setCurrentIndex(1)
        for field in (dialog.input_password, dialog.input_confirm):
            field.setText(TYPED)
        dialog._handle_save()
        return dialog.result()

    monkeypatch.setattr(UserFormDialog, "exec", fill)
    view._create_user()
    assert "cadastrado com sucesso" in notices[-1], notices
    typed = [f.text() for f in used[0].findChildren(QLineEdit) if f.echoMode() != QLineEdit.EchoMode.Normal]
    assert len(typed) == 2 and not any(typed)
    assert used[0].result_create_dto is None
    view.deleteLater()


def test_reason_is_checked_before_the_form_closes(monkeypatch):
    """J-E16: com 2 letras a janela fechava, o serviço recusava e o texto se perdia."""
    assert correction.reason_is_missing(" ab ") and not correction.reason_is_missing("abc")
    states = []

    def type_reason(dialog):
        ok = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
        for text in ("", "ab", "  a  ", "abc"):
            dialog.setTextValue(text)
            states.append(ok.isEnabled())
        return 1

    monkeypatch.setattr(QInputDialog, "exec", type_reason)
    assert correction.ask_reason(None, "Anular", "Explicação", action="Anular") == "abc"
    assert states == [False, False, False, True]


LONG = (
    "Quantidade de entrega (100,0 kg) excede o saldo pendente do item (40,0 kg). Outra estação já entregou 60,0 kg "
    "deste produto nesta venda. Se essa parte se perdeu e precisa ser reposta, um Gestor ou Administrador pode "
    "entregar com motivo.\n\nSe entregar assim, o produto sai do estoque de novo."
)


def test_the_window_that_asks_why_fits_a_small_screen(monkeypatch):
    """25/12/2026: a frase inteira ficava em uma linha, e a janela passava da borda numa tela de 1366 pixels."""
    seen = []

    def look(dialog):
        dialog.show()
        label = dialog.findChild(QLabel)
        seen.append((dialog.width(), label.height() >= label.sizeHint().height(), label.text()))
        dialog.close()
        return 0

    monkeypatch.setattr(QInputDialog, "exec", look)
    assert correction.ask_reason(None, "Repor o que se Perdeu", LONG, action="Registrar Entrega") is None
    width, whole, text = seen[0]
    assert width < 1366 and whole  # a fonte dos testes é bem mais larga que a do Windows
    assert text.split() == [*LONG.split(), "Motivo", "(pelo", "menos", "3", "letras):"]
    assert "motivo.\n\nSe entregar" in text  # os parágrafos continuam separados


@pytest.mark.parametrize("prompt", ["sync", "title"])
def test_other_windows_that_ask_for_text_break_the_line_too(monkeypatch, prompt):
    labels = []
    monkeypatch.setattr(QInputDialog, "getText", lambda _p, _t, label, **_k: labels.append(label) or ("", False))
    if prompt == "sync":
        assert SyncView._prompt_required_text(None, "Título", LONG, empty_message="Vazio") is None
    else:
        title = SimpleNamespace(id="t", description="Frete " * 40, original_amount=Decimal("80.00"))
        panel = SimpleNamespace(_get_selected_title=lambda: title, _party_of=lambda _title: "João da Silva (Vila Nova) " * 4)
        TitlesPanel.cancel_selected_title(panel)
        assert "R$ 80,00" in labels[0] and "João da Silva" in labels[0]
    assert max(map(len, labels[0].split("\n"))) <= 90


def test_header_shows_the_name_that_was_saved_even_if_the_modules_failed(db_session, monkeypatch, notices):
    """J-E09."""
    from coopera.presentation.dialogs.cooperative_settings_dialog import CooperativeSettingsDialog
    from coopera.presentation.main_window import MainWindow

    services = build_application_services()
    window = MainWindow(services=services)

    def broken(*_args, **_kwargs):
        raise OSError("falha fictícia")

    monkeypatch.setattr(services.cooperative_profile_service, "save_profile", broken)

    def save_and_leave(dialog):
        dialog.input_trade_name.setText("Cooperativa Nova Fictícia")
        dialog.chk_mod_docs.setChecked(not dialog.chk_mod_docs.isChecked())
        dialog._on_save()
        return dialog.DialogCode.Rejected

    monkeypatch.setattr(CooperativeSettingsDialog, "exec", save_and_leave)
    refreshed = []
    monkeypatch.setattr(window, "_refresh_header_cooperative_info", lambda: refreshed.append(True))
    window.open_cooperative_settings()
    assert "a escolha dos módulos não" in notices[0]
    assert refreshed == [True]
    window.deleteLater()


def test_restore_warning_keeps_its_line_break():
    """J-E20: a quebra de linha some num texto com formatação."""
    dialog = ConfirmRestoreDialog({}, "copia.coopera-backup")
    [warning] = [label.text() for label in dialog.findChildren(QLabel) if "ATENÇÃO" in label.text()]
    assert "<br>" in warning and "\n" not in warning
    dialog.deleteLater()


def test_money_in_the_audit_is_not_rounded_through_float():
    from coopera.presentation.dialogs.audit_details_dialog import _format_audit_value

    assert _format_audit_value("amount", 0.1 + 0.2) == "R$ 0,30"
    assert _format_audit_value("amount", str(Decimal("1000.10"))) == "R$ 1.000,10"
