# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Controle reutilizável 'Mostrar senha' para diálogos com senha (Inc 189 — J1-07)."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QCheckBox, QDialog, QLineEdit

from coopera.presentation.styles.palette import palette


class _HideOnCloseFilter(QObject):
    """Volta a esconder os campos de senha sempre que o diálogo fecha ou é ocultado."""

    def __init__(self, checkbox: QCheckBox, fields: tuple[QLineEdit, ...], parent: QObject) -> None:
        super().__init__(parent)
        self._checkbox = checkbox
        self._fields = fields

    def reset_visibility(self) -> None:
        self._checkbox.setChecked(False)
        for field in self._fields:
            field.setEchoMode(QLineEdit.EchoMode.Password)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() in (QEvent.Type.Close, QEvent.Type.Hide):
            self.reset_visibility()
        return False


def forget_passwords(dialog: QDialog) -> None:
    """Apaga o que foi digitado nos campos de senha: a janela fechada continua na memória (J-E13)."""
    for field in dialog.findChildren(QLineEdit):
        if field.echoMode() != QLineEdit.EchoMode.Normal:
            field.clear()


def create_show_password_checkbox(
    dialog: QDialog,
    fields: Sequence[QLineEdit],
    *,
    color: str | None = None,
) -> QCheckBox:
    """Cria checkbox 'Mostrar senha' desligado por padrão, sem persistir preferência."""
    field_tuple = tuple(fields)
    checkbox = QCheckBox("Mostrar senha", dialog)
    checkbox.setAccessibleName("Mostrar senha")
    checkbox.setChecked(False)
    checkbox.setStyleSheet(
        f"color: {color or palette.text_primary}; font-size: 12px; background: transparent;"
    )

    def _apply(checked: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        for field in field_tuple:
            field.setEchoMode(mode)

    checkbox.toggled.connect(_apply)
    _apply(False)

    reset_filter = _HideOnCloseFilter(checkbox, field_tuple, dialog)
    dialog.installEventFilter(reset_filter)
    dialog.finished.connect(lambda _code: reset_filter.reset_visibility())
    return checkbox
