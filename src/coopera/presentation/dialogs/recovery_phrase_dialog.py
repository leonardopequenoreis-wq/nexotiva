# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Pede a frase-senha da folha para abrir uma cópia protegida neste computador."""

from __future__ import annotations

import html
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from coopera.application.backup_encryption_service import BackupEncryptionService
from coopera.domain.backup_exceptions import WrongRecoveryPhraseError
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.dialogs.backup_protection_dialog import body_label, phrase_input
from coopera.presentation.styles.palette import palette


class RecoveryPhraseDialog(QDialog):
    """Tenta abrir a cópia com a frase digitada e só fecha quando ela serve.

    ``try_open`` recebe a frase. Só a frase errada mantém a janela aberta; qualquer outro problema da
    cópia sai em ``failure`` para a tela tratar como sempre tratou.
    """

    def __init__(
        self, sheet_code: str, file_name: str, try_open: Callable[[str], object], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._try_open = try_open
        self.opened: object | None = None
        self.failure: Exception | None = None
        self.phrase: str | None = None
        self.setWindowTitle("Cópia Protegida")
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(12)
        heading = QLabel("Esta cópia está protegida por frase-senha")
        heading.setWordWrap(True)
        heading.setStyleSheet(
            f"font-size: 16px; font-weight: bold; color: {palette.primary_dark}; background: transparent;"
        )
        layout.addWidget(heading)
        layout.addWidget(body_label(
            f"Arquivo: {html.escape(file_name)}<br><br>Pegue a folha de recuperação de código "
            f"<b>{html.escape(sheet_code)}</b> e digite as 7 palavras, na ordem."
        ))
        self.input_phrase = phrase_input("Frase-senha da folha de recuperação")
        self.input_phrase.textChanged.connect(self._on_typed)
        layout.addWidget(self.input_phrase)
        self.lbl_error = QLabel("")
        self.lbl_error.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setStyleSheet(
            f"font-size: 13px; font-weight: bold; color: {palette.expense_red}; background: transparent;"
        )
        self.lbl_error.setVisible(False)
        layout.addWidget(self.lbl_error)
        layout.addWidget(body_label(
            "Maiúsculas, acentos e espaços a mais não fazem diferença. Se a folha tiver outro código, "
            "procure a folha certa: a frase dela não abre esta cópia."
        ))
        layout.addStretch()

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        buttons.addWidget(self.btn_cancel)
        self.btn_open = QPushButton("Abrir Cópia")
        self.btn_open.setObjectName("primaryBtn")
        self.btn_open.setDefault(True)
        self.btn_open.clicked.connect(self._open)
        buttons.addWidget(self.btn_open)
        self.scroll_area = make_dialog_scrollable(
            self, layout, buttons, preferred_width=560, min_width=420, min_height=280,
        )
        self._on_typed()

    def _on_typed(self, *_args) -> None:
        self.lbl_error.setVisible(False)
        set_action_state(
            self.btn_open, bool(self.input_phrase.text().strip()), reason="Digite a frase-senha que está na folha."
        )

    def _show_error(self, text: str) -> None:
        self.lbl_error.setText(text)
        self.lbl_error.setVisible(True)
        self.input_phrase.setFocus()

    def _open(self) -> None:
        phrase = self.input_phrase.text()
        if not phrase.strip():
            return
        problem = BackupEncryptionService.typing_problem(phrase)
        if problem:
            self._show_error(problem)
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.opened = self._try_open(phrase)
        except WrongRecoveryPhraseError as exc:
            self._show_error(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - devolvido à tela, que mostra a mensagem certa
            self.failure = exc
            self.reject()
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.phrase = phrase
        self.accept()

    def done(self, result: int) -> None:
        """Ao fechar, a frase sai do campo."""
        self.input_phrase.clear()
        super().done(result)
