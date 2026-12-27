# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Campo de texto com limite que avisa quando algo não coube (A7, 26/12/2026)."""

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QLineEdit, QToolTip

from coopera.utils.text import MAX_DESCRIPTION_LENGTH


def _qt_length(text: str) -> int:
    """Tamanho como o Qt conta: um emoji vale 2."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def limit_text(field: QLineEdit, maximum: int = MAX_DESCRIPTION_LENGTH) -> None:
    """Limita o campo. O Qt corta em silêncio o texto colado; aqui a pessoa fica sabendo."""

    def warn() -> None:
        if _qt_length(field.text()) >= field.maxLength() - 1:  # -1: um emoji pode não caber no último lugar
            QToolTip.showText(
                field.mapToGlobal(QPoint(0, field.height())),
                f"Este campo aceita até {field.maxLength()} letras. O que passou disso não entrou. "
                "Use o campo Observações para o resto.",
                field,
            )

    field.setMaxLength(maximum)
    field.inputRejected.connect(warn)


def show_saved_text(field: QLineEdit, text: str) -> None:
    """Mostra um texto já gravado sem cortar, mesmo que ele seja de antes do limite."""
    field.setMaxLength(max(field.maxLength(), _qt_length(text)))
    field.setText(text)
