# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A11 (Inc 124): todo campo, botão, caixa de marcar e tabela dos painéis das ondas tem nome acessível.

Estende a regra de test_etapa4_ui_regressions (E4-09) aos painéis das Trilhas A-C, incluindo
botões e tabelas, que leitores de tela anunciam pelo nome.
"""

from __future__ import annotations

import pytest
from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDoubleSpinBox,
    QHeaderView,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTextEdit,
)

from coopera.presentation.main_window import MainWindow

NAMED_TYPES = (
    QLineEdit, QComboBox, QDateEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox,
    QPushButton, QCheckBox, QAbstractItemView,
)


def _name(widget) -> str:
    name = widget.accessibleName().strip()
    if not name:
        iface = QAccessible.queryAccessibleInterface(widget)
        if iface is not None:
            name = (iface.text(QAccessible.Text.Name) or "").strip()
    return name


def _inside_combo(widget) -> bool:
    node = widget.parent()
    while node is not None:
        if isinstance(node, QComboBox):
            return True
        node = node.parent()
    return False


def _unnamed(panel) -> list[str]:
    missing, seen = [], set()
    for cls in NAMED_TYPES:
        for widget in panel.findChildren(cls):
            if id(widget) in seen:
                continue
            seen.add(id(widget))
            parent = widget.parent()
            if isinstance(widget, QLineEdit) and isinstance(parent, (QAbstractSpinBox, QComboBox)):
                continue  # editor interno: o nome é do controle pai
            if isinstance(widget, QHeaderView) or _inside_combo(widget):
                continue  # cabeçalho da tabela e lista suspensa do combo: anunciados pelo controle dono
            if widget.objectName().startswith("qt_"):
                continue  # partes internas do Qt (ex.: lista de sugestões)
            if not _name(widget):
                missing.append(f"{type(widget).__name__}(objectName={widget.objectName()!r})")
    return missing


@pytest.fixture
def window(test_engine):
    app = QApplication.instance() or QApplication([])
    widget = MainWindow()
    widget.resize(980, 620)
    widget.show()
    app.processEvents()
    yield widget
    widget.close()


@pytest.mark.parametrize(
    ("view_attr", "panel_attr"),
    [
        ("view_reports", "documents_panel"),
        ("view_finance", "bank_reconciliation_panel"),
        ("view_sales", "contracts_panel"),
        ("view_receiving", "logistics_panel"),
        ("view_receiving", "quality_panel"),
    ],
)
def test_every_control_in_ondas_panels_has_accessible_name(window, view_attr, panel_attr):
    panel = getattr(getattr(window, view_attr), panel_attr)
    assert panel is not None
    assert _unnamed(panel) == [], f"{panel_attr} sem nome acessível: {_unnamed(panel)}"
