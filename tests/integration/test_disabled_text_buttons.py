# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Botão de texto desativado com aparência de desativado (incremento 54, 5/12/2026).

Na conferência do exe9, o botão "Readesão com troca dos dados" desativado na estação principal
tinha a mesma aparência dos botões ativos ao lado: só a dica ou o clique sem efeito mostravam o
estado. A folha de estilo global dá a todo widget a cor do texto principal (``QWidget { color }``),
o que cobria o cinza que o Qt usa para botão desativado. Os botões com estilo próprio (primário,
secundário, perigo) já tinham regra ``:disabled``; os botões de texto simples, não.
"""

from __future__ import annotations

from collections import Counter

import pytest
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QPushButton, QVBoxLayout, QWidget

from coopera.presentation.styles.theme import get_application_stylesheet
from coopera.presentation.styles.tokens import DARK_THEME, LIGHT_THEME

TEXT = "Readesão com troca dos dados"


def _app():
    return QApplication.instance() or QApplication([])


def _ink_distance(button: QPushButton) -> int:
    """Distância entre o fundo (cor mais comum) e o pixel de texto mais forte do botão desenhado."""
    image = button.grab().toImage()
    pixels = [image.pixelColor(x, y) for x in range(image.width()) for y in range(image.height())]
    background = Counter((c.red(), c.green(), c.blue()) for c in pixels).most_common(1)[0][0]

    def distance(color: QColor) -> int:
        return sum(abs(a - b) for a, b in zip((color.red(), color.green(), color.blue()), background, strict=True))

    return max(distance(c) for c in pixels)


def _pair(stylesheet: str, object_name: str | None = None):
    _app()
    host = QWidget()
    host.setStyleSheet(stylesheet)
    layout = QVBoxLayout(host)
    enabled, disabled = QPushButton(TEXT), QPushButton(TEXT)
    for button in (enabled, disabled):
        if object_name:
            button.setObjectName(object_name)
        layout.addWidget(button)
    disabled.setEnabled(False)
    host.resize(320, 120)
    host.ensurePolished()
    return host, enabled, disabled


@pytest.mark.parametrize("theme", [LIGHT_THEME, DARK_THEME], ids=["claro", "escuro"])
def test_disabled_text_button_looks_fainter(theme):
    host, enabled, disabled = _pair(get_application_stylesheet(theme))
    strong, faint = _ink_distance(enabled), _ink_distance(disabled)
    assert faint < strong * 0.8, (strong, faint)
    host.deleteLater()


def test_styled_buttons_keep_their_own_disabled_rule():
    sheet = get_application_stylesheet(LIGHT_THEME)
    for name in ("primaryBtn", "secondaryBtn", "dangerBtn"):
        assert f"QPushButton#{name}:disabled" in sheet
    host, enabled, disabled = _pair(sheet, "secondaryBtn")
    assert _ink_distance(disabled) < _ink_distance(enabled)
    host.deleteLater()


def test_rejoin_button_on_the_principal_station_looks_disabled():
    from tests.integration.test_sync_rejoin_button_hub import _view

    _app()
    view = _view(generation="g1", peers=[])  # estação principal: nenhum par com papel HUB
    view.btn_toggle_advanced.setChecked(True)  # adesão e readesão ficam em "Avançado" (Inc 151)
    view.setStyleSheet(get_application_stylesheet(LIGHT_THEME))
    view.resize(1200, 900)
    view.ensurePolished()
    assert not view.btn_rejoin.isEnabled() and view.btn_prepare_join.isEnabled()
    assert view.btn_prepare_join.objectName() == view.btn_rejoin.objectName() == ""
    assert _ink_distance(view.btn_rejoin) < _ink_distance(view.btn_prepare_join) * 0.8
    view.deleteLater()
