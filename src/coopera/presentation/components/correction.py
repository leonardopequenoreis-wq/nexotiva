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
    text, ok = QInputDialog.getText(
        parent,
        title,
        f"{summary}\n\nEle sai dos totais e dos relatórios, inclusive dos já entregues. O registro fica "
        "guardado na Auditoria.\n\nMotivo:",
    )
    return text.strip() if ok else None
