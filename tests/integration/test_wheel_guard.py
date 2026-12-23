# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""M9: a roda do mouse não troca seletor, número nem data que não estão em uso."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QComboBox,
    QLineEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from coopera.presentation.app import create_app  # noqa: E402
from coopera.presentation.components.date_field import DateField  # noqa: E402
from coopera.presentation.components.wheel_guard import _WheelGuard  # noqa: E402


def _wheel(target: QWidget) -> None:
    """Ponteiro entra no campo e a roda gira, pelo mesmo caminho do mouse de verdade."""
    window = target.window()
    QTest.mouseMove(window, QPoint(1, 1))
    where = target.mapTo(window, target.rect().center())
    QTest.mouseMove(window.windowHandle(), where)
    QApplication.processEvents()
    QTest.wheelEvent(window.windowHandle(), QPointF(where), QPoint(0, -120))
    QApplication.processEvents()


@pytest.fixture
def form():
    create_app()
    area, body = QScrollArea(), QWidget()
    layout = QVBoxLayout(body)
    body.setMinimumHeight(2000)
    other, combo, spin, when = QLineEdit(), QComboBox(), QSpinBox(), DateField(QDate(2026, 12, 22))
    combo.addItems(["Insumos", "Embalagens", "Frete"])
    combo.setCurrentIndex(1)
    spin.setValue(5)
    for field in (other, combo, spin, when):
        layout.addWidget(field)
    area.setWidget(body)
    area.setWidgetResizable(True)
    area.resize(400, 300)
    area.show()
    area.activateWindow()
    QApplication.processEvents()
    layout.addStretch()
    other.setFocus()
    QApplication.processEvents()
    area.fields = (combo, spin, when)
    yield area
    area.close()


def _values(form):
    combo, spin, when = form.fields
    return combo.currentIndex(), spin.value(), when.date()


def test_wheel_over_a_field_without_focus_scrolls_the_page_and_changes_nothing(form):
    before = _values(form)
    for field in (*form.fields, form.fields[2].lineEdit()):
        form.verticalScrollBar().setValue(0)
        _wheel(field)
        assert form.verticalScrollBar().value() > 0
        assert _values(form) == before
        assert not field.hasFocus()


def test_without_the_guard_the_wheel_would_change_the_field(form):
    """Prova de que o teste reproduz o defeito: sem o filtro, a roda troca a categoria."""
    guard = QApplication.instance().findChild(_WheelGuard)
    QApplication.instance().removeEventFilter(guard)
    try:
        _wheel(form.fields[0])
        assert form.fields[0].currentIndex() == 2
    finally:
        QApplication.instance().installEventFilter(guard)


def test_wheel_no_longer_gives_the_focus_and_still_works_on_the_field_in_use(form):
    combo, spin, _when = form.fields
    for field in form.fields:
        form.verticalScrollBar().setValue(0)
        _wheel(field)
        assert field.focusPolicy() == Qt.FocusPolicy.StrongFocus
    form.verticalScrollBar().setValue(0)
    combo.setFocus()
    _wheel(combo)
    assert combo.currentIndex() == 2
    spin.setFocus()
    _wheel(spin)
    assert spin.value() == 4
