# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Janelas soltas de um teste são destruídas pelo Qt ao fim dele (queda nativa, 20/12/2026).

Antes, telas e janelas deixadas pelos testes só morriam na coleta cíclica do Python, em ordem
arbitrária, e a memória corrompida derrubava o processo bem depois, na criação de uma tela de outro
teste. O ``conftest`` agora destrói essas janelas ao fim de cada teste. As peças internas do Qt
(aqui, uma lista solta como a do autocompletar) ficam com o dono delas.

Os dois testes rodam em ordem: o primeiro deixa as janelas vivas de propósito (referência forte no
módulo, que a coleta não alcança) e o segundo confere o que sobrou.
"""

from __future__ import annotations

import shiboken6
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QDialog, QListView, QWidget

_KEPT: dict[str, object] = {}


def test_leaves_windows_open_on_purpose():
    QApplication.instance() or QApplication([])
    _KEPT["host"] = QWidget()
    _KEPT["dialog"] = QDialog()
    _KEPT["popup"] = QListView()
    for widget in _KEPT.values():
        widget.show()
    assert all(shiboken6.isValid(w) for w in _KEPT.values())


def test_previous_windows_were_destroyed_but_qt_internals_kept():
    assert _KEPT, "o teste anterior precisa ter rodado antes"
    assert not shiboken6.isValid(_KEPT["host"])
    assert not shiboken6.isValid(_KEPT["dialog"])
    popup = _KEPT.pop("popup")
    assert shiboken6.isValid(popup)
    popup.hide()
    popup.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _KEPT.clear()
