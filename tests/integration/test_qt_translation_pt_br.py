# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Botões padrão do Qt em português.

Achado da conferência no executável (4/12/2026): as janelas de confirmação
mostravam "Yes" e "No" (ex.: "Deseja realmente encerrar sua sessão no
sistema?"). O PySide6 traz a tradução ``qtbase_pt_BR.qm``, inclusive no
executável, mas o programa não a carregava.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QMessageBox

from coopera.presentation import i18n


@pytest.fixture
def app():
    application = QApplication.instance() or QApplication([])
    yield application
    i18n.remove_portuguese_translations(application)


def _texts(box: QMessageBox, *buttons) -> list[str]:
    return [box.button(b).text().replace("&", "") for b in buttons]


def test_without_translation_qt_says_yes_and_no(app):
    i18n.remove_portuguese_translations(app)
    box = QMessageBox(QMessageBox.Icon.Question, "t", "?",
                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    try:
        assert _texts(box, QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No) == ["Yes", "No"]
    finally:
        box.deleteLater()


def test_confirmation_buttons_are_in_portuguese(app):
    assert i18n.install_portuguese_translations(app) is True
    box = QMessageBox(QMessageBox.Icon.Question, "Confirmar Saída",
                      "Deseja realmente encerrar sua sessão no sistema?",
                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    try:
        assert _texts(box, QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No) == ["Sim", "Não"]
    finally:
        box.deleteLater()


def test_other_standard_buttons_are_in_portuguese(app):
    i18n.install_portuguese_translations(app)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok
        | QDialogButtonBox.StandardButton.Cancel
        | QDialogButtonBox.StandardButton.Save
        | QDialogButtonBox.StandardButton.Close
    )
    try:
        texts = {
            b: buttons.button(b).text().replace("&", "")
            for b in (
                QDialogButtonBox.StandardButton.Cancel,
                QDialogButtonBox.StandardButton.Save,
                QDialogButtonBox.StandardButton.Close,
            )
        }
        assert texts == {
            QDialogButtonBox.StandardButton.Cancel: "Cancelar",
            QDialogButtonBox.StandardButton.Save: "Salvar",
            QDialogButtonBox.StandardButton.Close: "Fechar",
        }
    finally:
        buttons.deleteLater()


def test_installing_twice_keeps_a_single_translator(app):
    assert i18n.install_portuguese_translations(app) is True
    first = i18n.installed_translator(app)
    assert i18n.install_portuguese_translations(app) is True
    assert i18n.installed_translator(app) is first


def test_falls_back_to_the_files_shipped_with_pyside6(app, monkeypatch, tmp_path):
    # No executável, o caminho informado pelo Qt pode não apontar para a pasta
    # empacotada; a pasta de traduções ao lado do pacote PySide6 é a reserva.
    monkeypatch.setattr(i18n, "_qt_translations_dir", lambda: tmp_path / "vazio")
    assert i18n.install_portuguese_translations(app) is True
    box = QMessageBox(QMessageBox.Icon.Question, "t", "?", QMessageBox.StandardButton.Yes)
    try:
        assert _texts(box, QMessageBox.StandardButton.Yes) == ["Sim"]
    finally:
        box.deleteLater()


def test_missing_translation_keeps_the_program_running(app, monkeypatch, tmp_path):
    monkeypatch.setattr(i18n, "_candidate_dirs", lambda: [tmp_path / "vazio"])
    assert i18n.install_portuguese_translations(app) is False
    assert i18n.installed_translator(app) is None


def test_desktop_startup_installs_the_translation():
    source = (Path(i18n.__file__).parent / "app.py").read_text(encoding="utf-8")
    assert "install_portuguese_translations(app)" in source
