# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Varredura de código, rodada 8, etapa 3: login na auditoria, imagem no PDF e guarda de chaves."""

import os
import random
from uuid import uuid4

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from coopera.application.backup_encryption_service import BackupEncryptionService  # noqa: E402
from coopera.application.dtos import AuditLogFilterDTO, UserCreateDTO, UserDTO  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.application.sync.keystore import (  # noqa: E402
    FakeSecureChannelKeyStore,
    KeyStoreUnavailableError,
)
from coopera.domain.backup_exceptions import BackupKeyUnavailableError  # noqa: E402
from coopera.domain.exceptions import InvalidCredentialsError  # noqa: E402
from coopera.domain.value_objects import AuditAction, UserRole  # noqa: E402
from coopera.infrastructure.reports import pyside_pdf_renderer as pdf  # noqa: E402
from coopera.presentation.dialogs.backup_protection_dialog import (
    BackupProtectionDialog,  # noqa: E402
)


@pytest.fixture(autouse=True)
def qt_app():
    return QApplication.instance() or QApplication([])


def _reader():
    return UserDTO(id=str(uuid4()), username="cons", full_name="Consulta", role=UserRole.CONSULTA)


# ---------- login ----------
@pytest.mark.parametrize("typed", ["529.982.247-25", "52998224725", "Senha#Sintetica9", "ze"])
def test_failed_login_never_keeps_what_was_typed_for_an_unknown_name(auth_service, audit_service, typed):
    with pytest.raises(InvalidCredentialsError):
        auth_service.login(typed, "qualquer coisa")
    [log] = audit_service.query_logs(AuditLogFilterDTO(action=AuditAction.LOGIN_FAILED))
    kept = f"{log.user} {log.entity_id} {log.details_json}"
    assert typed.lower() not in kept.lower()
    assert log.user.endswith("***") and len(log.user) <= 5


def test_failed_login_of_a_real_operator_still_says_who(auth_service, user_service, audit_service):
    user_service.create_user(UserCreateDTO(
        username="maria", full_name="Maria", password="Frase#Sintetica1", role=UserRole.TECNICO, must_change_password=False
    ))
    with pytest.raises(InvalidCredentialsError):
        auth_service.login("Maria", "senha errada")
    assert audit_service.query_logs(AuditLogFilterDTO(action=AuditAction.LOGIN_FAILED))[0].user == "maria"


def test_old_records_hide_the_cpf_from_who_cannot_read_it(audit_service, tmp_path):
    """Registros gravados antes da correção continuam no banco; a tela, a busca e o filtro encobrem."""
    repo = audit_service.audit_repo
    for typed in ("529.982.247-25", "52998224725"):
        repo.log(action=AuditAction.LOGIN_FAILED, entity_name="Auth", entity_id=typed, user=typed, details={"username": typed})
    repo.session.commit()
    with SessionContext.scope_user(_reader()):
        logs = audit_service.query_logs(AuditLogFilterDTO())
        seen = str([(log.user, log.entity_id, log.details_json) for log in logs]) + str(audit_service.get_distinct_users())
        assert "529.982" not in seen and "52998224725" not in seen and "***.982.247-**" in seen
        # Buscar pelos algarismos encobertos não pode confirmar que eles estão lá.
        for guess in ("529", "24725", "52998224725"):
            assert audit_service.count_logs(AuditLogFilterDTO(user=guess)) == 0
            assert audit_service.query_logs(AuditLogFilterDTO(user=guess)) == []
        assert audit_service.count_logs(AuditLogFilterDTO(user="***.982.247-**")) == 2
    assert "52998224725" in audit_service.get_distinct_users()  # o Administrador continua vendo
    assert audit_service.count_logs(AuditLogFilterDTO(user="52998224725")) == 1


# ---------- PDF ----------
@pytest.mark.parametrize("anchor", [False, True])
@pytest.mark.parametrize("form", ["url", "barras", "invertidas"])
def test_pdf_never_carries_an_image_of_the_computer(tmp_path, form, anchor):
    """Olha o PDF pronto: a foto (ruído, que não comprime) aumentaria o arquivo em centenas de KB."""
    noise, photo = random.Random(1), tmp_path / "foto.png"  # noqa: S311 - ruído de imagem
    image = QImage(200, 200, QImage.Format.Format_RGB32)
    for x in range(200):
        for y in range(200):
            image.setPixelColor(x, y, QColor(*(noise.randrange(256) for _ in range(3))))
    assert image.save(str(photo))
    source = {"url": QUrl.fromLocalFile(str(photo)).toString(), "barras": photo.as_posix(), "invertidas": str(photo)}[form]
    mark = f"<a name='{pdf.KEEP_TOGETHER_ANCHOR}'></a>" if anchor else ""
    renderer = pdf.PySidePdfRenderer()
    with_photo = renderer.render_html_to_pdf(f"<p>{mark}Texto <img src='{source}'></p>", tmp_path / "com.pdf")
    without = renderer.render_html_to_pdf(f"<p>{mark}Texto</p>", tmp_path / "sem.pdf")
    assert with_photo.stat().st_size - without.stat().st_size < 5_000


def test_pdf_keeps_the_logo_and_works_without_a_screen(tmp_path, monkeypatch):
    renderer = pdf.PySidePdfRenderer()
    text = f"<p><!-- NEXOTIVA_LOGO --></p><p><a name='{pdf.KEEP_TOGETHER_ANCHOR}'></a>Assinatura</p>"
    with_logo = renderer.render_html_to_pdf(text, tmp_path / "logo.pdf")
    without = renderer.render_html_to_pdf(text.replace("<!-- NEXOTIVA_LOGO -->", ""), tmp_path / "sem.pdf")
    assert with_logo.stat().st_size > without.stat().st_size + 1_000
    monkeypatch.setattr(pdf.QApplication, "primaryScreen", staticmethod(lambda: None))
    assert renderer.render_html_to_pdf(text, tmp_path / "sem_tela.pdf").is_file()


# ---------- guarda de chaves do Windows ----------
class BrokenVault(FakeSecureChannelKeyStore):
    broken = True

    def store_channel_keys(self, *args, **kwargs):
        if self.broken:
            raise KeyStoreUnavailableError("Falha ao cifrar chave via Windows DPAPI (WinError 5).")
        return super().store_channel_keys(*args, **kwargs)


def test_vault_failure_is_shown_and_the_cursor_is_released(db_session, audit_repo):
    vault = BrokenVault()
    service = BackupEncryptionService(keystore=vault, audit_repo=audit_repo)
    dialog = BackupProtectionDialog(service, "Cooperativa Fictícia")
    try:
        dialog._draw_phrase()
        phrase = dialog._pending.phrase
        dialog.input_phrase.setText(phrase)
        dialog._finish()
        assert QApplication.overrideCursor() is None
        assert not dialog.lbl_error.isHidden() and "não foi alterada" in dialog.lbl_error.text()
        assert "WinError" not in dialog.lbl_error.text()
        assert not service.get_status().is_enabled
        vault.broken = False  # com o Windows de volta, o mesmo papel serve
        dialog._finish()
        assert service.get_status().is_enabled
    finally:
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        dialog.deleteLater()


def test_unexpected_failure_also_releases_the_cursor(db_session, audit_repo, monkeypatch):
    service = BackupEncryptionService(keystore=FakeSecureChannelKeyStore(), audit_repo=audit_repo)
    dialog = BackupProtectionDialog(service, "Cooperativa Fictícia")
    try:
        dialog._draw_phrase()
        dialog.input_phrase.setText(dialog._pending.phrase)
        monkeypatch.setattr(service, "confirm", lambda *_a: 1 / 0)
        dialog._finish()
        assert QApplication.overrideCursor() is None and not dialog.lbl_error.isHidden()
    finally:
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        dialog.deleteLater()


def test_turning_protection_off_explains_a_vault_failure(db_session, audit_repo, monkeypatch):
    vault = FakeSecureChannelKeyStore()
    service = BackupEncryptionService(keystore=vault, audit_repo=audit_repo)

    def refuse(_ref):
        raise KeyStoreUnavailableError("conta incompatível")

    monkeypatch.setattr(vault, "load_channel_keys", refuse)
    with pytest.raises(BackupKeyUnavailableError, match="não foi alterada"):
        service.disable()
