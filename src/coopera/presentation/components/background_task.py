# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Trabalho demorado fora da thread da tela, com aviso de andamento que não pode ser fechado."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QEventLoop, Qt, QThread
from PySide6.QtWidgets import QApplication, QProgressDialog, QWidget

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
    """Executa a tarefa em nome do operador que a pediu e guarda o resultado ou o erro."""

    def __init__(self, action: Callable[[], object], user: UserDTO) -> None:
        super().__init__()
        self._action = action
        self._user = user
        self.result: object = None
        self.error: Exception | None = None

    def run(self) -> None:
        # A sessão do operador vale por thread: sem isto o serviço recusaria a leitura.
        try:
            with SessionContext.scope_user(self._user):
                self.result = self._action()
        except Exception as exc:
            self.error = exc


def run_in_background(parent: QWidget, title: str, message: str, action: Callable[[], object]) -> Any:
    """Roda ``action`` fora da thread da tela, com aviso de andamento, e devolve o resultado ou repassa o erro.

    A chamada só retorna no fim, mas a janela continua respondendo: em tarefas longas o Windows
    mostrava "Não está respondendo" e a pessoa podia fechar o programa.
    """
    worker = ReportWorker(action, SessionContext.get_current_user())
    progress = NonClosableProgressDialog(message, None, 0, 0, parent)
    progress.setWindowTitle(title)
    progress.setWindowModality(Qt.WindowModality.WindowModal)
    progress.setCancelButton(None)
    progress.setMinimumDuration(0)
    waiting = QEventLoop()
    worker.finished.connect(waiting.quit)
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        progress.show()
        worker.start()
        if worker.isRunning() or worker.isFinished():
            waiting.exec()
        else:
            # O sistema não criou a thread (falta de memória, por exemplo). "finished" nunca viria, e este
            # aviso não tem botão de fechar: a tarefa roda aqui mesmo, com a janela parada até o fim.
            worker.run()
    finally:
        worker.wait()
        progress.allow_close = True
        progress.close()
        progress.deleteLater()
        QApplication.restoreOverrideCursor()
    if worker.error is not None:
        raise worker.error
    return worker.result
