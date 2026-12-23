# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Pedido de motivo ao corrigir ou anular um lançamento (C7, 22/12/2026)."""

from PySide6.QtWidgets import QInputDialog, QLineEdit, QWidget

REASON_PLACEHOLDER = "Ex.: digitei 900 em vez de 90"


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


def ask_reason(parent: QWidget, title: str, explanation: str, *, action: str) -> str | None:
    """Explica o que vai acontecer e pede o motivo. ``None`` quando a pessoa desiste."""
    dialog = QInputDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setLabelText(f"{explanation}\n\nMotivo:")
    # "Cancelar" ao lado de "anular" confunde: os botões dizem o que cada um faz.
    dialog.setOkButtonText(action)
    dialog.setCancelButtonText("Voltar")
    return dialog.textValue().strip() if dialog.exec() else None
