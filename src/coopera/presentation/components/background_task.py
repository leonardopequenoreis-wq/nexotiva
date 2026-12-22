# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Trabalho demorado fora da thread da tela, com aviso de andamento que não pode ser fechado."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, QThread
from PySide6.QtWidgets import QProgressDialog

from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext


class NonClosableProgressDialog(QProgressDialog):
    """Diálogo modal de progresso que bloqueia Esc e fechamento prematuro enquanto a tarefa roda."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.allow_close = False

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape and not self.allow_close:
            event.ignore()
            return
        super().keyPressEvent(event)

    def reject(self) -> None:
        if self.allow_close:
            super().reject()

    def closeEvent(self, event) -> None:
        if not self.allow_close:
            event.ignore()
            return
        super().closeEvent(event)


class ReportWorker(QThread):
    """Executa a geração de um relatório em nome do operador que a pediu e guarda o erro, se houver."""

    def __init__(self, action: Callable[[], object], user: UserDTO) -> None:
        super().__init__()
        self._action = action
        self._user = user
        self.error: Exception | None = None

    def run(self) -> None:
        # A sessão do operador vale por thread: sem isto o serviço recusaria a leitura.
        try:
            with SessionContext.scope_user(self._user):
                self._action()
        except Exception as exc:
            self.error = exc
