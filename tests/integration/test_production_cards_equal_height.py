# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Cartões da tela de Produção com a mesma altura (E1, 7/12/2026).

Com a tela vazia, o cartão "Volume Consolidado" quebra "Nenhuma produção registrada" em duas linhas.
Como os cartões tinham altura fixa pelo próprio conteúdo, ficavam 116, 116 e 114 px lado a lado. O
teste da Etapa 4 (``test_e4_01``) só via isso quando rodava sozinho; na suíte completa, testes
anteriores mudavam o estado e escondiam a diferença. Este arquivo roda o caso isolado.
"""

import pytest
from PySide6.QtWidgets import QApplication

from coopera.presentation.main_window import MainWindow
from coopera.presentation.styles.fonts import load_nexotiva_fonts
from coopera.presentation.styles.theme import get_application_stylesheet


@pytest.fixture
def window(test_engine):
    app = QApplication.instance() or QApplication([])
    load_nexotiva_fonts()
    app.setStyleSheet(get_application_stylesheet())
    widget = MainWindow()
    widget.resize(980, 620)
    widget.show()
    QApplication.processEvents()
    yield widget
    widget.close()


def _heights(window):
    view = window.view_production
    return [card.height() for card in (view.card_count, view.card_volume, view.card_value)]


@pytest.mark.parametrize("size", [(980, 620), (1456, 900)])
def test_empty_production_cards_share_one_height(window, size):
    window.resize(*size)
    window._on_navigate("production")
    QApplication.processEvents()
    heights = _heights(window)
    assert len(set(heights)) == 1, f"Alturas desiguais nos cartões de Produção: {heights}"
    assert heights[0] <= 150, heights  # não crescem tomando o lugar da tabela
    volume = window.view_production.card_volume.value_label
    assert volume.height() >= 2 * volume.fontMetrics().lineSpacing()  # as duas linhas continuam visíveis


def test_long_volume_text_keeps_cards_even(window):
    window._on_navigate("production")
    view = window.view_production
    view.card_volume.update_value("1.250,500 kg · 3.400 un · 12,000 sc")
    view.card_value.update_value("R$ 99.999.999,99")
    QApplication.processEvents()
    heights = _heights(window)
    assert len(set(heights)) == 1, f"Alturas desiguais nos cartões de Produção: {heights}"
