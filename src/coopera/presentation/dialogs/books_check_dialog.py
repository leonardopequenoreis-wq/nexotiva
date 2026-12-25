# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Resultado da conferência dos números gravados (Auditoria → Conferir Números)."""

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QTextEdit, QVBoxLayout

from coopera.application.books_check_service import BooksCheckDTO
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_count


class BooksCheckDialog(QDialog):
    """Mostra cada conta refeita e o que não fechou. Não altera nada."""

    def __init__(self, result: BooksCheckDTO, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Conferência dos Números")
        body = QVBoxLayout()
        body.setSpacing(12)
        found = result.problems
        self.lbl_result = QLabel(
            "Tudo confere: cada total bate com os registros que o formam." if not found
            else "1 ponto para verificar." if found == 1
            else f"{format_count(found)} pontos para verificar."
        )
        self.lbl_result.setWordWrap(True)
        self.lbl_result.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.primary_dark};")
        body.addWidget(self.lbl_result)
        note = QLabel("O programa refez as contas a partir dos registros gravados. Nada foi alterado.")
        note.setWordWrap(True)
        body.addWidget(note)
        self.text = QTextEdit()
        self.text.setAccessibleName("Resultado da conferência dos números")
        self.text.setReadOnly(True)
        self.text.setTabChangesFocus(True)
        self.text.setPlainText(result.as_text())
        self.text.setMinimumHeight(240)
        body.addWidget(self.text)

        footer = QHBoxLayout()
        self.btn_copy = QPushButton("Copiar")
        self.btn_copy.setObjectName("secondaryBtn")
        self.btn_copy.setAutoDefault(False)
        self.btn_copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.text.toPlainText()))
        self.btn_close = QPushButton("Fechar")
        self.btn_close.setObjectName("primaryBtn")
        self.btn_close.setDefault(True)
        self.btn_close.clicked.connect(self.accept)
        footer.addWidget(self.btn_copy)
        footer.addStretch()
        footer.addWidget(self.btn_close)
        make_dialog_scrollable(self, body, footer, preferred_width=680, preferred_height=480)
