# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Etapa 5 (O3): cada aba lê o banco quando é aberta, e nunca mostra número velho como se fosse certo."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication, QTableWidget, QTabWidget, QVBoxLayout, QWidget

from coopera.presentation.components.lazy_tabs import LazyTabs
from coopera.presentation.components.screen_feedback import reads_screen
from coopera.presentation.components.status_banner import StatusBanner


class _Screen(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.read: list[str] = []
        self.broken: set[str] = set()
        self.tabs = QTabWidget()
        self.tables = {name: QTableWidget(0, 1) for name in ("a", "b", "c")}
        for name, table in self.tables.items():
            self.tabs.addTab(table, name)
        QVBoxLayout(self).addWidget(self.tabs)
        self._lazy = LazyTabs(self, self.tabs, {t: lambda n=n: self._load(n) for n, t in self.tables.items()})

    def _load(self, name: str) -> None:
        self.read.append(name)
        if name in self.broken:
            raise OSError("disk I/O error")
        self.tables[name].setRowCount(3)

    @reads_screen
    def change_filter(self) -> None:
        self._load("a")

    @reads_screen
    def refresh(self) -> None:
        self._lazy.refresh()

    def rows(self) -> list[int]:
        return [t.rowCount() for t in self.tables.values()]

    def notice(self) -> bool:
        return any(b.property("loadFailure") and not b.isHidden() for b in self.findChildren(StatusBanner))


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def screen(qapp):
    view = _Screen()
    yield view
    view.close()


def test_only_the_open_tab_is_read_and_each_one_once(screen):
    screen.tabs.setCurrentIndex(1)
    screen.tabs.setCurrentIndex(0)
    assert screen.read == []  # antes do primeiro refresh ninguém lê
    screen.refresh()
    assert screen.read == ["a"]
    screen.tabs.setCurrentIndex(1)
    screen.tabs.setCurrentIndex(0)
    screen.tabs.setCurrentIndex(1)
    assert screen.read == ["a", "b"]


def test_refresh_makes_every_tab_be_read_again(screen):
    screen.refresh()
    screen.tabs.setCurrentIndex(1)
    screen.refresh()
    assert screen.read == ["a", "b", "b"]
    screen.tabs.setCurrentIndex(0)
    assert screen.read == ["a", "b", "b", "a"]


def test_what_changed_is_read_now_if_open_or_when_opened(screen):
    screen.refresh()
    screen.tabs.setCurrentIndex(1)
    screen.read.clear()
    screen._lazy.outdate(screen.tables["a"], screen.tables["b"], None)
    assert screen.read == ["b"]
    screen.tabs.setCurrentIndex(0)
    assert screen.read == ["b", "a"]


def test_a_tab_that_cannot_be_read_warns_and_the_next_one_is_right(screen):
    screen.refresh()
    screen.broken = {"b"}
    screen.tabs.setCurrentIndex(1)
    assert screen.notice() and screen.rows() == [0, 0, 0]
    # A falha esvaziou a tela toda: voltar para a primeira aba não pode mostrá-la vazia como se fosse certo.
    screen.tabs.setCurrentIndex(0)
    assert not screen.notice() and screen.rows()[0] == 3
    screen.broken.clear()
    screen.tabs.setCurrentIndex(1)
    assert not screen.notice() and screen.rows()[1] == 3


def test_after_the_session_ends_changing_tab_reads_nothing(screen):
    screen.refresh()
    screen._lazy.forget()
    screen.read.clear()
    for index in (1, 2, 0):
        screen.tabs.setCurrentIndex(index)
    assert screen.read == []


def test_a_filter_that_failed_and_then_worked_does_not_leave_the_other_tabs_empty(screen):
    screen.refresh()
    screen.tabs.setCurrentIndex(1)
    screen.tabs.setCurrentIndex(0)
    screen.broken = {"a"}
    screen.change_filter()
    assert screen.notice() and screen.rows() == [0, 0, 0]
    screen.broken.clear()
    screen.change_filter()
    assert not screen.notice()
    screen.tabs.setCurrentIndex(1)
    assert screen.rows()[1] == 3
