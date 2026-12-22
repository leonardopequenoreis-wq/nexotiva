# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Balões de ajuda legíveis em todas as telas (conferência no exe, A2/B6, 7/12/2026).

No exe, o balão da "Geração ativa" saía com texto escuro sobre fundo preto, numa linha só mais
larga que a janela. A causa não era daquele rótulo: o Qt pinta o balão com os estilos do próprio
widget e dos pais dele, e as telas usam estilos como ``background: transparent``, que deixam o
balão escuro. A varredura abaixo abre o balão de cada widget visível em cada tela e mede a imagem
de verdade: fundo da cor do cartão do tema, texto com contraste de pelo menos 4,5:1 e largura que
cabe na janela.
"""

from collections import Counter

import pytest
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem, QToolTip, QWidget

from coopera.application.sync.refusal_messages import GENERATION_HELP
from coopera.presentation.app import create_app
from coopera.presentation.components.readable_tooltip import as_wrapped_tooltip
from coopera.presentation.main_window import MainWindow
from coopera.presentation.styles.tokens import ACTIVE_THEME

MAX_TIP_WIDTH = 560  # cabe com folga na menor janela suportada (980 px)
SAMPLE = "Ajuda: Açaí do Barracão, 12,50 kg"


def _luminance(color: QColor) -> float:
    def channel(value: int) -> float:
        v = value / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(color.red()) + 0.7152 * channel(color.green()) + 0.0722 * channel(color.blue())


def _contrast(a: QColor, b: QColor) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _show_tip(widget: QWidget, text: str):
    """Abre o balão como o Qt faz ao parar o mouse e devolve (fundo, contraste do texto, largura)."""
    QToolTip.hideText()
    QToolTip.showText(widget.mapToGlobal(widget.rect().center()), text, widget)
    tips = []
    for _ in range(10):  # o primeiro balão da sessão demora um pouco mais a abrir
        QTest.qWait(30)
        tips = [t for t in QApplication.topLevelWidgets() if t.metaObject().className() == "QTipLabel" and t.isVisible()]
        if tips:
            break
    if not tips:
        return None
    tip = tips[0]
    image = tip.grab().toImage()
    counts = Counter(
        image.pixelColor(x, y).name() for x in range(image.width()) for y in range(image.height())
    )
    background = QColor(counts.most_common(1)[0][0])
    # Contraste do traço do texto: a cor de maior contraste no miolo do balão (sem a borda),
    # contando só cores com pelo menos 5 pixels. A cor mais frequente não serve: com fonte fina,
    # os tons suavizados da borda das letras são mais numerosos que o traço em si.
    inner = Counter(
        image.pixelColor(x, y).name()
        for x in range(2, image.width() - 2)
        for y in range(2, image.height() - 2)
    )
    strokes = [QColor(name) for name, count in inner.items() if count >= 5 and name != background.name()]
    best = max((_contrast(color, background) for color in strokes), default=1.0)
    QToolTip.hideText()
    return background.name(), best, tip.width()


@pytest.fixture
def window(test_engine):
    create_app()
    widget = MainWindow()
    widget.resize(980, 620)
    widget.show()
    QApplication.processEvents()
    yield widget
    QToolTip.hideText()
    widget.close()


def _visible_tooltip_owners(window):
    owners, seen = [], set()
    for index in range(window.stack.count()):
        window.stack.setCurrentIndex(index)
        QApplication.processEvents()
        for child in window.findChildren(QWidget):
            if child.toolTip() and child.isVisible() and id(child) not in seen:
                seen.add(id(child))
                owners.append((index, child))
    return owners


def test_every_tooltip_on_every_screen_is_readable(window):
    owners = _visible_tooltip_owners(window)
    assert len(owners) >= 50, len(owners)  # a varredura alcançou as telas
    card = QColor(ACTIVE_THEME.colors.bg_card).name()
    problems, measured = [], 0
    for index, child in owners:
        window.stack.setCurrentIndex(index)
        QApplication.processEvents()
        # A cor vem do widget, não do texto: mede com uma frase de amostra (um "-" sozinho tem
        # pixels de menos para medir) e mede a largura com o texto de verdade.
        colors = _show_tip(child, SAMPLE)
        sized = _show_tip(child, child.toolTip())
        if colors is None or sized is None:
            continue
        measured += 1
        background, contrast, _ = colors
        width = sized[2]
        if background != card or contrast < 4.5 or width > MAX_TIP_WIDTH:
            problems.append(f"{type(child).__name__} «{child.toolTip()[:30]}»: {background} {contrast:.1f}:1 {width}px")
    assert measured == len(owners), f"{measured} de {len(owners)} balões abriram"
    assert not problems, "\n".join(problems)


def test_generation_help_wraps_inside_the_window(window):
    view = window.view_sync
    window.stack.setCurrentWidget(view)
    QApplication.processEvents()
    assert view.lbl_generation.toolTip() == as_wrapped_tooltip(GENERATION_HELP)
    _background, contrast, width = _show_tip(view.lbl_generation, view.lbl_generation.toolTip())
    assert width <= MAX_TIP_WIDTH, width
    assert contrast >= 4.5


def test_table_cell_tooltip_is_readable(window):
    table = QTableWidget(1, 1)
    table.setStyleSheet("background: transparent; color: #0F172A;")
    item = QTableWidgetItem("Açaí")
    item.setToolTip("Ajuda da célula")
    table.setItem(0, 0, item)
    table.show()
    QApplication.processEvents()
    try:
        background, contrast, _ = _show_tip(table.viewport(), item.toolTip())
        assert background == QColor(ACTIVE_THEME.colors.bg_card).name()
        assert contrast >= 4.5
    finally:
        table.close()


def test_wrapped_tooltip_keeps_text_and_escapes_markup():
    text = "Use <Aplicar> & confira"
    wrapped = as_wrapped_tooltip(text)
    assert wrapped.startswith("<qt>") and wrapped.endswith("</qt>")
    assert "&lt;Aplicar&gt; &amp; confira" in wrapped
