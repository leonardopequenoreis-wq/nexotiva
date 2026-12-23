# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""As abas só leem o banco quando são abertas: os testes também precisam abri-las."""

from __future__ import annotations


def open_every_tab(view) -> None:
    """Abre cada aba visível, como a pessoa faria, e volta para a que estava aberta."""
    current = view.tabs.currentIndex()
    for index in range(view.tabs.count()):
        if view.tabs.isTabVisible(index):
            view.tabs.setCurrentIndex(index)
    view.tabs.setCurrentIndex(current)
