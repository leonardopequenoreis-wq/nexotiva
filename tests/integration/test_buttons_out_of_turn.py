# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Botão acionado fora de hora não grava nada nem quebra a tela.

Um botão pode ser acionado sem permissão ou sem nada selecionado: a lista mudou por baixo, um atalho
disparou, o perfil da sessão acabou de trocar. Aqui todos os botões de todas as telas são habilitados
à força e clicados, em quatro situações. Nenhuma pode deixar linha nova no banco nem erro técnico.
"""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QThread  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QMessageBox,
    QPushButton,
    QTableWidget,
)

from coopera.application.dtos import UserDTO  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.domain.value_objects import UserRole  # noqa: E402
from coopera.presentation.main_window import MainWindow  # noqa: E402
from tests.integration import test_refused_commands_leave_no_trace as scenario  # noqa: E402

w = scenario.w
VIEWS = (
    "dashboard", "management", "planning", "members", "production", "receiving", "finance", "sales", "inventory",
    "costs", "economic", "reports", "sync", "backup", "audit", "users",
)
# Botões que têm efeito próprio sem pedir nada: gravam a cópia de segurança, iniciam a sincronização
# deste computador ou encerram a sessão.
# Com a janela "confirmada" à força, a conferência que ela faz antes de fechar não roda. Nestes três
# botões isso aparece: um regrava o cadastro com os mesmos dados, e dois recusam o formulário vazio.
WITHOUT_THE_WINDOW_CHECK = ("members / Editar", "production / + Registrar Colheita", "inventory / Fixar Preço")
OWN_EFFECT = ("backup", "criar na pasta", "sair", "encerrar", "sincroniza")
# Confirmar a restauração é um pedido de verdade: começa a tarefa em segundo plano.
STARTS_WHEN_CONFIRMED = ("backup / Restaurar",)
# Só lê: refaz as contas em segundo plano, e o serviço recusa quem não tem permissão.
ONLY_READS = "audit / Conferir Números Conferir os números gravados: iniciou ReportWorker"


@pytest.fixture
def answers(monkeypatch):
    """Toda janela é fechada na hora; ``answers`` diz como, e guarda o que foi mostrado."""
    state = {"dialog": QDialog.DialogCode.Rejected, "next": QDialog.DialogCode.Rejected, "shown": [], "errors": []}

    def close_dialog(dialog):
        state["shown"].append(type(dialog).__name__)
        # Uma confirmação por clique: há telas que reabrem a janela até a resposta servir.
        answer, state["next"] = state["next"], QDialog.DialogCode.Rejected
        return answer

    def note(_parent, title="", text="", *_args, **_kwargs):
        state["shown"].append(f"{title}: {text}")
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QDialog, "exec", close_dialog)
    monkeypatch.setattr(QMessageBox, "exec", close_dialog)
    for name in ("information", "warning", "critical", "question"):
        monkeypatch.setattr(QMessageBox, name, note)
    for name in ("getSaveFileName", "getOpenFileName"):
        monkeypatch.setattr(QFileDialog, name, lambda *_a, **_k: ("", ""))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_a, **_k: "")
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("", False))
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *_a, **_k: ("", False))
    monkeypatch.setattr(QInputDialog, "getItem", lambda *_a, **_k: ("", False))
    # Nenhuma tarefa em segundo plano roda no teste; só se anota qual começaria.
    monkeypatch.setattr(QThread, "start", lambda worker, *_a: state["errors"].append(f"iniciou {type(worker).__name__}"))
    monkeypatch.setattr(sys, "excepthook", lambda kind, exc, _tb: state["errors"].append(f"{kind.__name__}: {exc}"))
    return state


def _press_everything(window, state, *, select_rows: bool) -> list[str]:
    """Clica em cada botão de cada tela e devolve o que saiu errado."""
    problems = []
    before = scenario._counts()
    for view in VIEWS:
        window._on_navigate(view)
        screen = window.stack.currentWidget()
        for button in screen.findChildren(QPushButton):
            label = f"{button.text()} {button.accessibleName()}".strip()
            if any(word in label.lower() for word in OWN_EFFECT):
                continue
            for table in screen.findChildren(QTableWidget):
                table.clearSelection()
                table.setCurrentCell(-1, -1)
                if select_rows and table.rowCount():
                    table.selectRow(0)
            state["next"] = state["dialog"]
            button.setEnabled(True)
            button.click()
            QApplication.processEvents()
            while state["errors"]:
                problems.append(f"{view} / {label}: {state['errors'].pop()}")
            after = scenario._counts()
            if after != before:
                problems.append(f"{view} / {label}: gravou {[k for k in after if after[k] != before[k]]}")
                before = after
    return problems


@pytest.mark.parametrize(
    ("role", "select_rows", "result"),
    [
        (UserRole.CONSULTA, True, QDialog.DialogCode.Rejected),
        (UserRole.ADMINISTRADOR, False, QDialog.DialogCode.Rejected),
        (UserRole.ADMINISTRADOR, True, QDialog.DialogCode.Rejected),
        (UserRole.ADMINISTRADOR, True, QDialog.DialogCode.Accepted),
    ],
    ids=["sem permissão", "sem seleção", "janela cancelada", "janela confirmada sem dados"],
)
def test_no_button_writes_or_breaks_out_of_turn(w, answers, role, select_rows, result):
    QApplication.instance() or QApplication([])
    w.s.backup_service.create_backup()  # a tabela de cópias precisa de linha para ter o botão Restaurar
    window = MainWindow(services=w.s)
    for view in VIEWS:  # monta tudo como administrador; depois a sessão muda por baixo
        window._on_navigate(view)
    SessionContext.set_current_user(
        UserDTO(id=scenario.cmd(), username="u.teste", full_name="Usuário", role=role, is_active=True)
    )
    answers["dialog"] = result
    problems = _press_everything(window, answers, select_rows=select_rows)
    window.close()
    assert problems.count(ONLY_READS) == 1
    problems.remove(ONLY_READS)
    if result == QDialog.DialogCode.Accepted:
        assert any(p.startswith(STARTS_WHEN_CONFIRMED) and "iniciou RestoreWorker" in p for p in problems)
        problems = [p for p in problems if not p.startswith(WITHOUT_THE_WINDOW_CHECK + STARTS_WHEN_CONFIRMED)]
    assert problems == []


def test_register_delivery_button_opens_an_empty_form(w, answers):
    """O clique chegava com um ``bool`` no lugar da colheita e o formulário não abria."""
    QApplication.instance() or QApplication([])
    window = MainWindow(services=w.s)
    window._on_navigate("receiving")
    window.view_receiving.register.click()
    assert answers["errors"] == [] and answers["shown"] == ["_ProposalDialog"]
    window.close()
