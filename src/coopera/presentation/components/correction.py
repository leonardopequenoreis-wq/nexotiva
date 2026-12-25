# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Pedido de motivo ao corrigir ou anular um lançamento (C7, 22/12/2026)."""

import textwrap

from PySide6.QtWidgets import QDialogButtonBox, QInputDialog, QLineEdit, QWidget

from coopera.application.corrections import MIN_REASON_LENGTH

REASON_PLACEHOLDER = "Ex.: digitei 900 em vez de 90"


REASON_MISSING = f"Escreva o motivo da correção. Use pelo menos {MIN_REASON_LENGTH} letras."


def reason_is_missing(text: str) -> bool:
    """A mesma regra do serviço, conferida antes de fechar o formulário (J-E16)."""
    return len(text.strip()) < MIN_REASON_LENGTH


def reason_field() -> QLineEdit:
    """Campo "Motivo da correção", usado nos formulários abertos para corrigir."""
    field = QLineEdit()
    field.setAccessibleName("Motivo da correção")
    field.setPlaceholderText(REASON_PLACEHOLDER)
    field.setMaxLength(500)
    return field


def ask_annul_reason(parent: QWidget, title: str, summary: str) -> str | None:
    """Mostra o que será anulado e pede o motivo. ``None`` quando a pessoa desiste."""
    return ask_reason(
        parent,
        title,
        f"{summary}\n\nO que for anulado sai dos totais e dos relatórios, inclusive dos meses já entregues.\n"
        "O registro continua guardado, e a Auditoria mostra quem anulou.",
        action="Anular",
    )


def in_lines(text: str, width: int = 90) -> str:
    """Quebra o texto de uma janela que pede um valor, sem mexer nos parágrafos.

    A ``QInputDialog`` não quebra linha: ela cresce até caber a mais longa e passa da borda numa tela de 1366
    pixels (25/12/2026).
    """
    return "\n".join(textwrap.fill(line, width, break_on_hyphens=False) for line in text.split("\n"))


def ask_reason(parent: QWidget, title: str, explanation: str, *, action: str) -> str | None:
    """Explica o que vai acontecer e pede o motivo. ``None`` quando a pessoa desiste."""
    dialog = QInputDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setLabelText(f"{in_lines(explanation)}\n\nMotivo (pelo menos {MIN_REASON_LENGTH} letras):")
    # "Cancelar" ao lado de "anular" confunde: os botões dizem o que cada um faz.
    dialog.setOkButtonText(action)
    dialog.setCancelButtonText("Voltar")
    # O botão só acende com um motivo que o serviço aceita: antes a janela fechava e o texto se perdia.
    box = dialog.findChild(QDialogButtonBox)
    confirm = box.button(QDialogButtonBox.StandardButton.Ok) if box is not None else None
    if confirm is not None:
        confirm.setEnabled(False)
        dialog.textValueChanged.connect(lambda text: confirm.setEnabled(not reason_is_missing(text)))
    return dialog.textValue().strip() if dialog.exec() else None
