# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Cor da marca #0F7566 nas áreas verdes e destaque da seleção (Inc 147, pedidos de 11/12/2026).

Pedidos do responsável pelo produto:
- "As abas quando estão selecionadas não ficam em destaque, confunde com as que não estão, tanto na lateral
  quanto a parte superior."
- "A cor que mencionei não era para o destaque e sim para as áreas que estão em verde escuro."
- "Escolha uma cor de destaque que não mude tanto o tom dessa cor que eu escolhi."
- "Não ficou bom tente essa cor #0f7566" (no lugar de #56e3ce, nas áreas).
- Imagem de referência: "é só mesmo questão das cores e para deixar num perfil mais profissional" —
  menu claro, texto escuro, só o item ativo cheio na cor da marca; o leiaute não muda.

Botões principais e aba selecionada em #0F7566 com texto branco. O menu lateral é claro (#F6F8FA) com
texto cinza-escuro; o item ativo é cheio em #0F7566 com texto branco; sob o mouse, turquesa bem claro.
Os testes conferem os pixels desenhados com a folha de estilos do app.
"""

from __future__ import annotations

import colorsys
import os
import re
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTabWidget  # noqa: E402

from coopera.presentation.styles.theme import get_application_stylesheet  # noqa: E402
from coopera.presentation.styles.tokens import LIGHT_THEME, contrast_ratio  # noqa: E402

BRAND = "#0F7566"
SIDE_BG = "#F6F8FA"
SIDE_TEXT = "#334155"
SRC = Path(__file__).resolve().parents[2] / "src" / "coopera" / "presentation"


@pytest.fixture
def styled_app():
    app = QApplication.instance() or QApplication([])
    previous = app.styleSheet()
    app.setStyleSheet(get_application_stylesheet())
    try:
        yield app
    finally:
        app.setStyleSheet(previous)


def _near(color: QColor, hex_color: str, tol: int = 8) -> bool:
    ref = QColor(hex_color)
    return all(abs(a - b) <= tol for a, b in (
        (color.red(), ref.red()), (color.green(), ref.green()), (color.blue(), ref.blue())))


def _hue(hex_color: str) -> float:
    r, g, b = (int(hex_color.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return colorsys.rgb_to_hls(r, g, b)[0] * 360


def _count(image, origin: QPoint, width: int, height: int, hex_color: str, tol: int = 30) -> int:
    return sum(
        _near(image.pixelColor(origin.x() + x, origin.y() + y), hex_color, tol=tol)
        for x in range(width) for y in range(height)
    )


def _sidebar(styled_app, key: str):
    from coopera.presentation.components.sidebar import Sidebar

    sidebar = Sidebar()
    sidebar.resize(224, 900)
    sidebar.show()
    sidebar.activateWindow()
    sidebar.set_active(key)
    styled_app.processEvents()
    return sidebar


def _button_box(sidebar, button) -> tuple[QPoint, int, int]:
    origin = button.mapTo(sidebar, QPoint(0, 0))
    return origin, min(button.width(), sidebar.width() - origin.x()), button.height()


def _active_text_is_white(image, sidebar, button) -> bool:
    """Texto e ícone brancos (centenas de pixels) e nada do cinza-escuro dos itens comuns."""
    box = _button_box(sidebar, button)
    return _count(image, *box, "#FFFFFF", tol=20) >= 200 and _count(image, *box, SIDE_TEXT, tol=20) == 0


# --- cores ---


def test_brand_areas_use_the_chosen_color_and_stay_readable():
    c = LIGHT_THEME.colors
    assert c.brand_surface == BRAND and c.on_brand_surface == "#FFFFFF"
    assert contrast_ratio(c.on_brand_surface, c.brand_surface) >= 4.5  # 5,6:1 AA
    assert c.bg_sidebar == SIDE_BG and c.sidebar_text == SIDE_TEXT  # menu claro, como na referência
    assert contrast_ratio(c.sidebar_text, c.bg_sidebar) >= 7.0
    assert contrast_ratio("#FFFFFF", c.brand_surface_hover) >= 4.5  # o botão sob o mouse continua legível


def test_highlights_keep_the_same_hue_and_stand_out():
    c = LIGHT_THEME.colors
    for color in (c.sidebar_item_active, c.sidebar_item_hover, c.selected_accent, c.tab_hover_bg):
        assert abs(_hue(color) - _hue(BRAND)) <= 3, color  # mesmo tom da cor escolhida
    # Menu claro: item ativo cheio na cor da marca, com texto branco.
    assert c.sidebar_item_active == BRAND and c.sidebar_text_active == "#FFFFFF"
    assert contrast_ratio(c.sidebar_text_active, c.sidebar_item_active) >= 4.5  # 5,6:1 AA
    assert contrast_ratio(c.sidebar_item_active, c.bg_sidebar) >= 3.0
    assert contrast_ratio(c.sidebar_text, c.sidebar_item_hover) >= 7.0
    # Página branca: aba selecionada no próprio #0F7566, com texto branco.
    assert c.selected_accent == BRAND
    assert contrast_ratio(c.selected_text, c.selected_accent) >= 4.5
    assert contrast_ratio(c.selected_accent, c.bg_card) >= 3.0


def test_no_dark_green_area_is_left_on_screen():
    """Nenhuma tela pinta fundo com o verde-escuro institucional (fica só como cor de texto e ícone)."""
    dark = r"(primary|primary_hover|primary_dark|primary_green|primary_green_hover)"
    pattern = re.compile(r"background(-color)?:\s*\{[a-z_.]*\.?" + dark + r"\}")
    offenders = [
        f"{path.relative_to(SRC)}:{n}" for path in SRC.rglob("*.py")
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if pattern.search(line)
    ]
    assert offenders == []


# --- abas do topo ---


def _tab_background(tabs: QTabWidget, index: int) -> QColor:
    bar = tabs.tabBar()
    rect = bar.tabRect(index)
    return bar.grab().toImage().pixelColor(rect.left() + 8, rect.center().y())


def test_selected_tab_is_filled_and_the_others_are_not(styled_app):
    tabs = QTabWidget()
    for name in ("Fluxo de Caixa", "Títulos", "Contribuição"):
        tabs.addTab(QLabel(name), name)
    tabs.resize(600, 200)
    tabs.show()
    styled_app.processEvents()
    try:
        assert _near(_tab_background(tabs, 0), BRAND)
        assert not _near(_tab_background(tabs, 1), BRAND, tol=40)
        tabs.setCurrentIndex(1)
        styled_app.processEvents()
        assert _near(_tab_background(tabs, 1), BRAND)
        assert not _near(_tab_background(tabs, 0), BRAND, tol=40)
        assert not _near(_tab_background(tabs, 2), BRAND, tol=40)
    finally:
        tabs.close()


def test_tab_look_comes_from_one_place():
    """As telas não redefinem a aba por conta própria (era isso que apagava o destaque em cada uma)."""
    offenders = [
        str(path.relative_to(SRC)) for path in SRC.rglob("*.py")
        if path.name != "theme.py" and "QTabBar::tab" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []
    assert "QTabBar::tab:selected" in get_application_stylesheet()


# --- menu lateral ---


def test_sidebar_is_light_and_only_the_active_item_is_filled(styled_app):
    sidebar = _sidebar(styled_app, "finance")
    try:
        image = sidebar.grab().toImage()  # o fundo vem do menu, não do botão
        for key, button in sidebar.buttons.items():
            pixel = image.pixelColor(button.mapTo(sidebar, QPoint(8, 4)))  # margem interna, fora do texto
            if key == "finance":
                assert _near(pixel, BRAND), key
                assert _active_text_is_white(image, sidebar, button)
            else:
                assert _near(pixel, SIDE_BG), key
                assert _count(image, *_button_box(sidebar, button), SIDE_TEXT, tol=20) > 0, key  # texto escuro
    finally:
        sidebar.close()


def test_logo_is_the_regular_version_on_the_light_menu(styled_app):
    """A versão negativa traz letras brancas e um retângulo verde-escuro: sumiria/destoaria no menu claro."""
    sidebar = _sidebar(styled_app, "dashboard")
    try:
        assert sidebar.brand_logo.variant == "horizontal"
    finally:
        sidebar.close()


def test_active_item_keeps_its_highlight_while_it_has_the_focus(styled_app):
    """Depois do clique o item ativo fica com o foco; ele continua cheio e com texto branco."""
    sidebar = _sidebar(styled_app, "finance")
    button = sidebar.buttons["finance"]
    button.setFocus()
    styled_app.processEvents()
    try:
        assert button.hasFocus()
        image = sidebar.grab().toImage()
        assert _near(image.pixelColor(button.mapTo(sidebar, QPoint(8, 6))), BRAND)
        assert _active_text_is_white(image, sidebar, button)
    finally:
        sidebar.close()


# --- botões principais ---


def test_primary_button_uses_the_brand_color_with_white_text(styled_app):
    button = QPushButton("+ Novo Título")
    button.setObjectName("primaryBtn")
    button.resize(160, 40)
    button.show()
    styled_app.processEvents()
    try:
        image = button.grab().toImage()
        assert _near(image.pixelColor(6, button.height() // 2), BRAND)
        assert _count(image, QPoint(0, 0), button.width(), button.height(), "#FFFFFF") > 0
    finally:
        button.close()


def test_report_card_main_button_uses_the_brand_color_also_in_the_analytical_card(styled_app):
    """Relatórios: "Gerar Relatório PDF" era um fundo verde-escuro próprio da tela, fora do tema.

    Inc 222 (pedido de 20/12/2026): o botão do cartão analítico LGPD era azul e passou a verde, como os demais.
    """
    from coopera.presentation.views.reports_view import ReportsView

    for analytical, expected in ((False, BRAND), (True, BRAND)):
        card = ReportsView._create_report_card(
            None, "Demonstrativo", "Descrição", "reports", "Gerar Relatório PDF", lambda: None,
            is_analytical=analytical,
        )
        card.resize(420, 220)
        card.show()
        styled_app.processEvents()
        try:
            button = next(b for b in card.findChildren(QPushButton) if "Gerar Relatório PDF" in b.text())
            image = button.grab().toImage()
            assert _near(image.pixelColor(6, button.height() // 2), expected), analytical
            assert _count(image, QPoint(0, 0), button.width(), button.height(), "#FFFFFF") > 0
        finally:
            card.close()
