# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 155 — achado S03 da auditoria de segurança (11/12/2026): restauração de cópia não verificada.

Uma cópia de outro computador não tem assinatura verificável aqui e substitui a base inteira,
incluindo os operadores. Por isso:
- a inspeção conta operadores e administradores ativos na cópia e na base atual, e a confirmação
  os mostra lado a lado;
- restaurar uma cópia não verificada exige a senha do operador conectado, conferida no serviço
  (não só na tela). A cópia verificada neste computador segue como antes.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from coopera.application.dtos import RestoreAccountsDTO, UserCreateDTO  # noqa: E402
from coopera.application.restore_coordinator import RestoreCoordinator  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.domain.exceptions import InvalidCredentialsError  # noqa: E402
from coopera.domain.value_objects import UserRole  # noqa: E402

ADMIN_PASSWORD = "senha-admin-s03-12345"


@pytest.fixture
def real_admin(auth_service, user_service):
    """Administrador gravado na base (o padrão dos testes só existe na memória)."""
    auth_service.bootstrap_first_admin(full_name="Admin S03", username="admin.s03", password=ADMIN_PASSWORD)
    auth_service.login(username="admin.s03", password=ADMIN_PASSWORD)
    with SessionContext.system_scope():
        user_service.create_user(
            UserCreateDTO(
                username="operador.s03", full_name="Operador S03", password="senha-oper-s03-12345",
                role=UserRole.TECNICO,
            )
        )
    auth_service.login(username="admin.s03", password=ADMIN_PASSWORD)


@pytest.fixture
def unverified(monkeypatch):
    monkeypatch.setattr(RestoreCoordinator, "verify_backup_origin", staticmethod(lambda _m: False))


def _backup(backup_service, tmp_path) -> Path:
    return Path(backup_service.create_backup(destination_dir=tmp_path / "bkp").file_path)


def test_inspection_counts_accounts_in_the_copy_and_in_the_current_base(
    real_admin, backup_service, restore_coordinator, user_service, tmp_path
):
    path = _backup(backup_service, tmp_path)  # cópia: 1 administrador + 1 técnico
    with SessionContext.system_scope():
        user_service.create_user(
            UserCreateDTO(
                username="admin2.s03", full_name="Segundo Admin", password="senha-admin2-12345",
                role=UserRole.ADMINISTRADOR,
            )
        )
        retired = user_service.create_user(
            UserCreateDTO(
                username="admin3.s03", full_name="Admin Desligado", password="senha-admin3-12345",
                role=UserRole.ADMINISTRADOR,
            )
        )
        user_service.deactivate_user(retired.id)  # inativo não conta
    with closing(sqlite3.connect(restore_coordinator._active_db_path)) as conn:  # inativo sem exclusão (dado antigo)
        conn.execute("UPDATE users SET is_active = 0, deleted_at = NULL WHERE id = ?", (retired.id,))
        conn.commit()
    candidate = restore_coordinator.inspect_restore_candidate(path)
    assert candidate.accounts == RestoreAccountsDTO(
        backup_active_users=2, backup_active_admins=1, current_active_users=3, current_active_admins=2,
    )
    assert candidate.metadata["database"]["sha256"]
    assert len(candidate.archive_sha256) == 64


def test_unverified_restore_requires_the_operator_password(
    real_admin, unverified, backup_service, restore_coordinator, tmp_path
):
    path = _backup(backup_service, tmp_path)
    recovery = Path(restore_coordinator._active_db_path).parent / "recovery"
    before = sorted(recovery.glob("*")) if recovery.exists() else []

    for password in (None, "", "senha-errada-12345"):
        with pytest.raises(InvalidCredentialsError, match="senha"):
            restore_coordinator.restore_backup(path, allow_unverified_origin=True, operator_password=password)
    after = sorted(recovery.glob("*")) if recovery.exists() else []
    assert after == before, "a base foi mexida antes de conferir a senha"

    result = restore_coordinator.restore_backup(path, allow_unverified_origin=True, operator_password=ADMIN_PASSWORD)
    assert result.success is True


def test_verified_restore_does_not_ask_for_the_password(
    real_admin, monkeypatch, backup_service, restore_coordinator, tmp_path
):
    monkeypatch.setattr(RestoreCoordinator, "verify_backup_origin", staticmethod(lambda _m: True))
    path = _backup(backup_service, tmp_path)
    assert restore_coordinator.restore_backup(path).success is True


# --- Tela -----------------------------------------------------------------------------------------

ACCOUNTS = RestoreAccountsDTO(backup_active_users=2, backup_active_admins=1, current_active_users=5, current_active_admins=2)
METADATA = {"database": {"counts": {}}, "cooperative": {}, "app_version": "0.9.4", "schema_version": "020"}


def test_confirmation_shows_accounts_side_by_side():
    from coopera.presentation.dialogs.confirm_restore_dialog import ConfirmRestoreDialog

    _ = QApplication.instance() or QApplication([])
    dialog = ConfirmRestoreDialog(METADATA, "copia.coopera-backup", origin_verified=True, accounts=ACCOUNTS)
    try:
        text = dialog.lbl_accounts.text()
        assert "na cópia: 2 ativos, 1 administrador ·" in text
        assert text.endswith("na base atual: 5 ativos, 2 administradores")
        assert dialog.input_password is None  # cópia verificada: sem senha
    finally:
        dialog.close()


def test_details_table_keeps_room_when_the_dialog_is_capped():
    """A janela que abre é limitada a 2/3 da tela; a tabela não pode sumir espremida."""
    from PySide6.QtWidgets import QTableWidget

    from coopera.presentation.dialogs.confirm_restore_dialog import ConfirmRestoreDialog

    _ = QApplication.instance() or QApplication([])
    dialog = ConfirmRestoreDialog(METADATA, "copia.coopera-backup", origin_verified=False, accounts=ACCOUNTS)
    try:
        dialog.show()
        dialog.resize(dialog.width(), 380)  # tela baixa: o conteúdo precisa rolar, não espremer
        QApplication.processEvents()
        table = dialog.findChild(QTableWidget)
        row = table.verticalHeader().defaultSectionSize()
        assert table.height() >= table.horizontalHeader().height() + 4 * row, table.height()
        assert dialog.lbl_accounts.isVisible()
        # Nada sobreposto: cada bloco começa depois do anterior; o que não cabe rola.
        blocks = [table, dialog.lbl_accounts, dialog.chk_allow_unverified.parentWidget(), dialog.input_confirm]
        tops = [w.mapTo(dialog._content, w.rect().topLeft()).y() for w in blocks]
        bottoms = [w.mapTo(dialog._content, w.rect().bottomLeft()).y() for w in blocks]
        assert all(bottoms[i] < tops[i + 1] for i in range(len(blocks) - 1)), (tops, bottoms)
        assert dialog.content_scroll.verticalScrollBar().maximum() > 0
        assert dialog.btn_restore.isVisible()
    finally:
        dialog.close()


def test_unverified_confirmation_needs_the_password_before_enabling():
    from coopera.presentation.dialogs.confirm_restore_dialog import ConfirmRestoreDialog

    _ = QApplication.instance() or QApplication([])
    dialog = ConfirmRestoreDialog(METADATA, "copia.coopera-backup", origin_verified=False, accounts=ACCOUNTS)
    try:
        dialog.input_confirm.setText("RESTAURAR")
        dialog.chk_allow_unverified.setChecked(True)
        assert not dialog.btn_restore.isEnabled(), "habilitou sem a senha"
        dialog.input_password.setText("minha-senha")
        assert dialog.btn_restore.isEnabled()
        assert dialog.operator_password == "minha-senha"
        assert dialog.allow_unverified_origin is True
    finally:
        dialog.close()


def test_backup_view_passes_accounts_and_password_along(monkeypatch, restore_coordinator, backup_service, tmp_path):
    from coopera.application.restore_coordinator import RestoreCandidateDTO
    from coopera.presentation.views import backup_view as module

    _ = QApplication.instance() or QApplication([])
    seen = {}

    class FakeDialog:
        DialogCode = QDialog.DialogCode

        def __init__(
            self, metadata, file_name, parent=None, *, origin_verified=True, accounts=None, consult_mode=None
        ):
            seen["accounts"] = accounts
            self.allow_unverified_origin = True
            self.operator_password = "senha-digitada"

        def exec(self):
            return QDialog.DialogCode.Accepted

        def findChildren(self, _type):  # noqa: N802
            return []

    candidate = RestoreCandidateDTO(metadata={"database": {"sha256": "ab" * 32}}, archive_sha256="cd" * 32, accounts=ACCOUNTS)
    monkeypatch.setattr(module, "ConfirmRestoreDialog", FakeDialog)
    monkeypatch.setattr(restore_coordinator, "inspect_restore_candidate", lambda _p: candidate)
    monkeypatch.setattr(RestoreCoordinator, "verify_backup_origin", staticmethod(lambda _m: False))
    view = module.BackupView(backup_service=backup_service, restore_coordinator=restore_coordinator)
    monkeypatch.setattr(view, "_start_restore_process", lambda path, **kw: seen.update(kw))
    try:
        view._prompt_and_restore(tmp_path / "x.coopera-backup")
    finally:
        view.close()
    assert seen["accounts"] == ACCOUNTS
    assert seen["operator_password"] == "senha-digitada"
    assert seen["allow_unverified_origin"] is True
    assert seen["expected_archive_sha256"] == "cd" * 32


def test_restore_worker_forwards_the_password():
    from coopera.application.dtos import UserDTO
    from coopera.presentation.views.backup_view import RestoreWorker

    seen = {}

    class FakeCoordinator:
        def restore_backup(self, path, **kwargs):
            seen.update(kwargs)
            return "ok"

    user = UserDTO(id="u1", username="adm", full_name="Adm", role=UserRole.ADMINISTRADOR, is_active=True)
    worker = RestoreWorker(
        FakeCoordinator(), Path("x.coopera-backup"), user=user,
        allow_unverified_origin=True, operator_password="senha-digitada",
    )
    worker.run()  # síncrono, sem iniciar a thread
    assert seen["operator_password"] == "senha-digitada"
    assert seen["allow_unverified_origin"] is True
