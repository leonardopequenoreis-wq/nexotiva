# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Cópia de segurança cifrada, etapa 3: frase-senha, folha impressa e telas (22/12/2026)."""

from __future__ import annotations

import html
import os
from datetime import date
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtPrintSupport import QPrinter  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from coopera.application.backup_encryption_service import (  # noqa: E402
    ACTIVE_KEY_REF,
    BackupEncryptionService,
)
from coopera.application.dtos import UserDTO  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.domain.recovery_phrase import (  # noqa: E402
    PHRASE_WORDS,
    WORDS,
    describe_typing_problem,
    generate_recovery_phrase,
)
from coopera.domain.value_objects import UserRole  # noqa: E402
from coopera.infrastructure.backup.encrypted_file import (  # noqa: E402
    MIN_PHRASE_LENGTH,
    is_encrypted_backup,
    normalize_phrase,
)
from coopera.presentation.components import recovery_sheet  # noqa: E402
from coopera.presentation.dialogs import backup_protection_dialog as protection_module  # noqa: E402
from coopera.presentation.dialogs.backup_protection_dialog import (
    BackupProtectionDialog,  # noqa: E402
)
from coopera.presentation.dialogs.recovery_phrase_dialog import RecoveryPhraseDialog  # noqa: E402
from coopera.presentation.views import backup_view as view_module  # noqa: E402
from coopera.presentation.views.backup_view import BackupView  # noqa: E402
from tests.integration import test_backup_encryption_stage2 as stage2  # noqa: E402

computers = stage2.computers
real_admin = stage2.real_admin
encryption = stage2.encryption
protected_copy = stage2.protected_copy


@pytest.fixture(autouse=True)
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def messages(monkeypatch):
    """Registra os avisos simples em vez de abrir janelas."""
    seen: list[tuple[str, str]] = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda _p, title, text, *_a: seen.append((title, text)))
    return seen


@pytest.fixture
def choose(monkeypatch):
    """Escolhe pelo rótulo o botão das perguntas e guarda o texto mostrado."""
    asked: list[str] = []
    answers: list[str] = []

    def fake_exec(box):
        asked.append(f"{box.text()} {box.informativeText()}")
        wanted = answers.pop(0)
        button = next(b for b in box.buttons() if b.text() == wanted)
        monkeypatch.setattr(QMessageBox, "clickedButton", lambda _self: button)
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    return answers, asked


@pytest.fixture
def view(real_admin, encryption, backup_service, restore_coordinator, messages):
    screen = BackupView(backup_service, restore_coordinator)
    screen.refresh()
    return screen


def _walk_through(dialog: BackupProtectionDialog, typed: str | None = None) -> str:
    """Percorre os três passos como uma pessoa faria e devolve a frase sorteada."""
    dialog.chk_understood.setChecked(True)
    dialog.btn_next.click()
    phrase = dialog._pending.phrase
    dialog.chk_on_paper.setChecked(True)
    dialog.btn_next.click()
    dialog.input_phrase.setText(typed if typed is not None else phrase)
    dialog.btn_next.click()
    return phrase


# --- Frase-senha ----------------------------------------------------------------------------------

def test_word_list_is_easy_to_copy_from_paper():
    assert len(WORDS) == len(set(WORDS)) == 512  # 9 bits por palavra
    assert len({w[:4] for w in WORDS}) == 512  # as 4 primeiras letras já dizem qual é a palavra
    assert all(w.isascii() and w.islower() and w.isalpha() and 4 <= len(w) <= 8 for w in WORDS)
    assert all(normalize_phrase(w) == w for w in WORDS)


def test_generated_phrases_are_random_and_always_accepted():
    phrases = {generate_recovery_phrase() for _ in range(200)}
    assert len(phrases) == 200
    for phrase in phrases:
        assert len(set(phrase.split())) == len(phrase.split()) == PHRASE_WORDS == 7 and set(phrase.split()) <= set(WORDS)
        assert describe_typing_problem(phrase) is None
    assert len(" ".join([min(WORDS, key=len)] * PHRASE_WORDS)) >= MIN_PHRASE_LENGTH


def test_typing_help_points_to_the_word():
    phrase = "abelha abrigo adubo agenda agosto agulha ajuda"
    assert describe_typing_problem(phrase.replace("adubo", "aduba")).startswith("Confira a palavra 3:")
    assert "há 6" in describe_typing_problem(phrase.rsplit(" ", 1)[0])
    assert "há 8" in describe_typing_problem(phrase + " abelha")
    assert "há 0" in describe_typing_problem("")


# --- Folha impressa -------------------------------------------------------------------------------

def test_sheet_has_two_copies_with_everything_needed():
    phrase = generate_recovery_phrase()
    document = recovery_sheet.build_recovery_sheet(phrase, "3A7F-91C2", "Coop <b>&</b> Filhos", date(2026, 12, 22))
    text = document.toPlainText()
    assert text.count("3A7F-91C2") == 2 and text.count("Coop <b>&</b> Filhos") == 2  # nome aparece como texto
    assert text.count("22/12/2026") == 2 and "Via 1 de 2" in text and "Via 2 de 2" in text
    for word in phrase.split():
        assert text.count(word) >= 2


def test_sheet_prints_one_copy_per_page(tmp_path):
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(tmp_path / "folha.pdf"))
    document = recovery_sheet.build_recovery_sheet(
        " ".join(sorted(WORDS, key=len)[-PHRASE_WORDS:]), "3A7F-91C2",
        "Cooperativa Agroextrativista dos Produtores Familiares do Alto Rio Sintético " * 2, date(2026, 12, 22),
    )
    recovery_sheet.paint_recovery_sheet(document, printer)
    assert (tmp_path / "folha.pdf").read_bytes().startswith(b"%PDF-")
    assert document.pageCount() == 2


def test_printing_can_be_cancelled_and_the_queue_name_has_no_secret(monkeypatch):
    names = []

    def cancel(dialog):
        names.append(dialog.printer().docName())
        return 0

    monkeypatch.setattr(recovery_sheet.QPrintDialog, "exec", cancel)
    document = recovery_sheet.build_recovery_sheet("abelha abrigo", "3A7F-91C2", "Coop", date(2026, 12, 22))
    assert recovery_sheet.print_recovery_sheet(document) is False
    assert names == ["Folha de recuperação Nexotiva"]


# --- Assistente -----------------------------------------------------------------------------------

def test_wizard_only_advances_with_each_confirmation(real_admin, encryption):
    dialog = BackupProtectionDialog(encryption, "Coop Sintética")
    assert not dialog.btn_next.isEnabled() and "risco" in dialog.btn_next.toolTip()
    dialog.chk_understood.setChecked(True)
    dialog.btn_next.click()
    assert dialog.pages.currentIndex() == 1 and not dialog.btn_next.isEnabled()
    code = dialog._pending.sheet_code
    assert code in dialog.lbl_sheet_code.text()
    shown = [dialog._words_grid.itemAt(i).widget().text().split()[-1] for i in range(PHRASE_WORDS)]
    assert shown == dialog._pending.phrase.split()
    dialog.chk_on_paper.setChecked(True)
    dialog.btn_next.click()
    assert dialog.pages.currentIndex() == 2 and code in dialog.lbl_retype.text()
    assert not dialog.btn_next.isEnabled()
    dialog.btn_back.click()
    assert dialog.pages.currentIndex() == 1 and dialog._pending.sheet_code == code
    dialog.reject()
    assert encryption.get_status().is_enabled is False  # sair no meio não muda nada


def test_wizard_turns_protection_on_and_forgets_the_phrase(real_admin, encryption):
    dialog = BackupProtectionDialog(encryption, "Coop Sintética")
    phrase = _walk_through(dialog)
    assert dialog.result() == BackupProtectionDialog.DialogCode.Accepted
    assert encryption.get_status().sheet_code == dialog.sheet_code
    assert dialog._pending is None and dialog.input_phrase.text() == ""
    assert phrase.split()[0] not in dialog.phrase_box.accessibleName()


@pytest.mark.parametrize(
    ("typed", "message"),
    [("abelha abrigo", "tem 7 palavras"), ("abelha " * 7, "não é igual"), ("xyz " * 7, "Confira a palavra 1")],
)
def test_wizard_keeps_open_when_the_retyped_phrase_is_wrong(real_admin, encryption, typed, message):
    dialog = BackupProtectionDialog(encryption, "Coop Sintética")
    _walk_through(dialog, typed)
    assert message in dialog.lbl_error.text() and not dialog.lbl_error.isHidden()
    assert encryption.get_status().is_enabled is False
    dialog.input_phrase.setText(dialog._pending.phrase.upper())
    assert dialog.lbl_error.isHidden()
    dialog.btn_next.click()
    assert encryption.get_status().is_enabled is True


def test_wizard_without_printer_tells_to_copy_by_hand(real_admin, encryption, messages, monkeypatch):
    monkeypatch.setattr(protection_module, "has_printer", lambda: False)
    monkeypatch.setattr(protection_module, "print_recovery_sheet", lambda *_a: pytest.fail("não devia imprimir"))
    dialog = BackupProtectionDialog(encryption, "Coop Sintética")
    dialog.chk_understood.setChecked(True)
    dialog.btn_next.click()
    dialog.btn_print.click()
    assert messages[-1][0] == "Nenhuma Impressora" and "à mão" in messages[-1][1]


# --- Tela de cópias -------------------------------------------------------------------------------

def test_bar_shows_the_situation_and_the_right_actions(view, encryption, tmp_path):
    assert "sem proteção" in view.protection_label.text() and view.btn_unprotect.isHidden()
    assert view.btn_protect.text() == "Proteger com Frase-senha..."
    code = encryption.enable(stage2.PHRASE, stage2.PHRASE).sheet_code
    view.refresh()
    assert code in view.protection_label.text() and not view.btn_unprotect.isHidden()
    assert view.btn_protect.text() == "Trocar Frase-senha..."
    for key in (tmp_path / "computadores" / "principal").iterdir():
        if ACTIVE_KEY_REF not in key.name:
            key.unlink()
    view.refresh()
    assert "não abriu" in view.protection_label.text() and view.btn_protect.isEnabled()


def test_broken_key_can_be_replaced_by_a_new_phrase(real_admin, encryption, tmp_path):
    encryption.enable(stage2.PHRASE, stage2.PHRASE)
    for key in (tmp_path / "computadores" / "principal").iterdir():
        key.write_bytes(b"lixo")
    status = encryption.enable(stage2.OTHER_PHRASE, stage2.OTHER_PHRASE)
    assert encryption.get_status() == status and status.is_enabled


def test_other_profiles_do_not_see_the_protection_bar(view):
    SessionContext.set_current_user(
        UserDTO(id="g", username="gestor", full_name="Gestor", role=UserRole.GESTOR, is_active=True)
    )
    view.refresh()
    assert view.protection_bar.isHidden() and not view.btn_protect.isEnabled()


def test_external_copy_without_protection_asks_first(view, choose, monkeypatch, tmp_path):
    answers, asked = choose
    started, opened = [], []
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_a: str(tmp_path))
    monkeypatch.setattr(view, "_start_backup_process", started.append)
    monkeypatch.setattr(view, "_open_protection_dialog", lambda: opened.append(True) or len(opened) == 2)

    answers.append("Cancelar")
    view._create_external_backup()
    assert not started and "pode ser lida por quem encontrar o pendrive" in asked[-1]
    answers.append("Proteger Antes...")  # desistiu dentro do assistente: não grava
    view._create_external_backup()
    assert not started and opened == [True]
    answers.append("Proteger Antes...")
    view._create_external_backup()
    answers.append("Gravar Sem Proteção")
    view._create_external_backup()
    assert started == [tmp_path, tmp_path]


def test_external_copy_with_protection_does_not_ask(view, encryption, choose, monkeypatch, tmp_path):
    encryption.enable(stage2.PHRASE, stage2.PHRASE)
    started = []
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_a: str(tmp_path))
    monkeypatch.setattr(view, "_start_backup_process", started.append)
    view._create_external_backup()
    assert started == [tmp_path] and choose[1] == []


def test_turning_protection_off_needs_confirmation(view, encryption, choose):
    encryption.enable(stage2.PHRASE, stage2.PHRASE)
    view.refresh()
    choose[0].append("Manter Ligada")
    view.btn_unprotect.click()
    assert encryption.get_status().is_enabled is True
    choose[0].append("Desligar Proteção")
    view.btn_unprotect.click()
    assert encryption.get_status().is_enabled is False and "sem proteção" in view.protection_label.text()


def test_full_path_from_the_wizard_to_another_computer(
    view, encryption, computers, backup_service, messages, monkeypatch, tmp_path
):
    """Liga pela tela, grava no pendrive e abre em outro computador digitando a folha."""
    paper = {}

    def person(dialog):
        paper["phrase"] = _walk_through(dialog)
        return dialog.result()

    monkeypatch.setattr(BackupProtectionDialog, "exec", person)
    view.btn_protect.click()
    code = encryption.get_status().sheet_code
    assert messages[-1][0] == "Cópias Protegidas" and code in messages[-1][1]
    copy = backup_service.create_backup(destination_dir=tmp_path / "pendrive")
    assert is_encrypted_backup(copy.file_path)
    assert code in view_module.format_backup_success_message(copy)

    computers.use("novo")
    tries = ["abelha " * 6, "abelha " * 7, paper["phrase"].upper()]
    errors = []

    def type_from_sheet(dialog):
        for typed in tries:
            dialog.input_phrase.setText(typed)
            dialog.btn_open.click()
            errors.append(dialog.lbl_error.text() if not dialog.lbl_error.isHidden() else "")
        return dialog.result()

    monkeypatch.setattr(RecoveryPhraseDialog, "exec", type_from_sheet)
    monkeypatch.setattr(view_module.ConfirmRestoreDialog, "exec", lambda d: (
        d.chk_allow_unverified.setChecked(True), d.input_password.setText(stage2.ADMIN_PASSWORD),
        view_module.ConfirmRestoreDialog.DialogCode.Accepted)[-1])
    view._prompt_and_restore(Path(copy.file_path))
    assert "tem 7 palavras" in errors[0] and "não abriu" in errors[1] and errors[2] == ""
    view.worker.wait(60_000)
    for _ in range(50):
        QApplication.processEvents()
        if messages[-1][0] == "Restauração Concluída":
            break
    assert messages[-1][0] == "Restauração Concluída" and code in messages[-1][1]
    with SessionContext.scope_user(UserDTO(id="a", username="admin.novo", full_name="Admin", role=UserRole.ADMINISTRADOR)):
        assert encryption.active_key().label == code  # o computador novo segue protegendo


def test_giving_up_or_damaged_copy_restores_nothing(
    protected_copy, view, computers, messages, monkeypatch
):
    computers.use("novo")
    monkeypatch.setattr(view, "_start_restore_process", lambda *_a, **_k: pytest.fail("não devia restaurar"))
    path = Path(protected_copy.file_path)
    monkeypatch.setattr(RecoveryPhraseDialog, "exec", lambda d: d.result())
    before = len(messages)
    view._prompt_and_restore(path)
    assert len(messages) == before

    raw = bytearray(path.read_bytes())
    raw[-1] ^= 1
    path.write_bytes(raw)
    monkeypatch.setattr(BackupEncryptionService, "typing_problem", staticmethod(lambda _p: None))  # frase da etapa 2

    def type_it(dialog):
        dialog.input_phrase.setText(stage2.PHRASE)
        dialog.btn_open.click()
        return dialog.result()

    monkeypatch.setattr(RecoveryPhraseDialog, "exec", type_it)
    view._prompt_and_restore(path)
    assert messages[-1][0] == "Cópia de Segurança Não Aceita" and "incompleta ou foi alterada" in messages[-1][1]


def test_file_name_is_shown_as_text(qt_app):
    dialog = RecoveryPhraseDialog("3A7F-91C2", "<img src=x>.coopera-backup", lambda _p: None)
    labels = " ".join(label.text() for label in dialog.findChildren(type(dialog.lbl_error)))
    assert html.escape("<img src=x>") in labels and "<img" not in labels
