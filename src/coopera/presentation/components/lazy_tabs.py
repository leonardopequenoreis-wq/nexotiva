# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Abas que só leem o banco quando são abertas."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtWidgets import QTabWidget, QWidget

from coopera.presentation.components.screen_feedback import load_screen


class LazyTabs:
    """Carrega a aba à vista e deixa as outras para quando a pessoa as abrir.

    ``view`` é a tela dona das abas: precisa ter ``refresh()`` e guardar este objeto em ``_lazy``. ``loaders`` diz como carregar cada aba;
    a que não estiver ali é carregada pela própria tela.
    """

    def __init__(self, view: QWidget, tabs: QTabWidget, loaders: dict[QWidget, Callable[[], Any]]) -> None:
        self._view = view
        self._tabs = tabs
        self._loaders = loaders
        self._outdated: set[QWidget] = set()
        self._failed = False
        tabs.currentChanged.connect(self._opened)

    def refresh(self, first: Callable[[], Any] | None = None) -> None:
        """Marca todas como desatualizadas e carrega ``first`` (o que é comum às abas) e a aba à vista."""
        self._failed = True  # só deixa de valer quando a leitura chega ao fim
        self._outdated = set(self._loaders)
        if first is not None:
            first()
        self._load_current()

    def outdate(self, *tabs: QWidget | None) -> None:
        """O conteúdo dessas abas mudou: recarrega já a que está à vista; as outras, ao abrir."""
        self._outdated.update(tab for tab in tabs if tab in self._loaders)
        self._opened()

    def emptied(self) -> None:
        """Uma leitura falhou e a tela inteira foi esvaziada: ao trocar de aba, tudo é lido de novo."""
        self._failed = True

    def forget(self) -> None:
        """Fim da sessão: nenhuma aba volta a ler o banco antes do próximo ``refresh``."""
        self._outdated.clear()
        self._failed = False

    def _opened(self, _index: int = 0) -> None:
        if self._failed:
            self._view.refresh()  # a falha esvaziou a tela inteira, e não só a aba que não leu
        elif self._tabs.currentWidget() in self._outdated:
            load_screen(self._view, self._load_current)

    def _load_current(self) -> None:
        current = self._tabs.currentWidget()
        if current in self._outdated:
            self._failed = True
            if self._loaders[current]() is False:
                return
            self._outdated.discard(current)
        self._failed = False
