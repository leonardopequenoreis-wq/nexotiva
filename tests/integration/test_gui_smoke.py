# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Teste de fumaça da interface gráfica PySide6 em modo headless."""

import os
import sys

from PySide6.QtWidgets import QApplication

# Configura modo offscreen para testes automatizados sem monitor físico
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from coopera.presentation.main_window import MainWindow
from coopera.presentation.styles.theme import get_application_stylesheet


def test_main_window_instantiation_and_views(test_engine, request):
    """Garante que a aplicação gráfica, janela principal e todas as telas montam sem falhas."""

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)

    # O tema vale para o programa inteiro: devolvê-lo evita mudar as medidas dos testes seguintes.
    previous = app.styleSheet()
    request.addfinalizer(lambda: app.setStyleSheet(previous))
    app.setStyleSheet(get_application_stylesheet())

    window = MainWindow()
    assert window is not None
    # v0.1–v0.9: dashboard, members, production, finance, sales, inventory, costs, economic, reports, backup, audit, users, sync
    assert window.stack.count() == 16

    # Testa navegação programática para cada tela
    window._on_navigate("dashboard")
    assert window.stack.currentIndex() == 0

    window._on_navigate("members")
    assert window.stack.currentIndex() == 1

    window._on_navigate("production")
    assert window.stack.currentIndex() == 2

    window._on_navigate("finance")
    assert window.stack.currentIndex() == 3

    window._on_navigate("sales")
    assert window.stack.currentIndex() == 4

    window._on_navigate("inventory")
    assert window.stack.currentIndex() == 5

    window._on_navigate("costs")
    assert window.stack.currentIndex() == 6

    window._on_navigate("economic")
    assert window.stack.currentIndex() == 7

    window._on_navigate("reports")
    assert window.stack.currentIndex() == 8

    window._on_navigate("backup")
    assert window.stack.currentIndex() == 9

    window._on_navigate("audit")
    assert window.stack.currentIndex() == 10

    window._on_navigate("users")
    assert window.stack.currentIndex() == 11

    window._on_navigate("sync")
    assert window.stack.currentIndex() == 12

    # Retorna ao dashboard
    window._on_navigate("dashboard")
    assert window.stack.currentIndex() == 0

    window.close()
