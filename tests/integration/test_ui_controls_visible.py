# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Controles visíveis no estilo real do Windows 11 (Inc 148, avaliação de UX de 11/12/2026).

Achados da avaliação (itens 1 a 3 e mais um do mesmo tipo):
1. Botões sem estilo próprio (Recebimentos, Sincronização, Análise Gerencial, Estoque) apareciam sem
   moldura, como texto solto.
2. Em Relatórios, a opção de período marcada não mostrava a bolinha.
3. Em Relatórios, as datas apareciam cortadas.
4. Caixas de marcar (ex.: Cópias de Segurança) sem o quadrado; a desmarcada sumia.

Causa: a folha global do app passa os controles para o desenho por folha de estilos, e o estilo
"windows11" do Qt deixa de desenhar moldura e indicadores. A correção dá a eles regras próprias no
tema. Os testes desenham cada controle nos estilos "windows11" (o do Windows) e "Fusion".
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, QPoint  # noqa: E402
from PySide6.QtGui import QColor, QFontDatabase  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QCheckBox,
    QDateEdit,
    QHBoxLayout,
    QPushButton,
    QRadioButton,
    QStyle,
    QStyleFactory,
    QStyleOptionSpinBox,
    QWidget,
)

from coopera.presentation.styles.theme import get_application_stylesheet  # noqa: E402
from coopera.presentation.styles.tokens import LIGHT_THEME  # noqa: E402

C = LIGHT_THEME.colors
STYLES = [s for s in ("windows11", "Fusion") if s in QStyleFactory.keys()]
SEGOE_UI = Path("C:/Windows/Fonts/segoeui.ttf")  # fonte das tabelas e campos (tabular_family)


@pytest.fixture
def styled_app():
    app = QApplication.instance() or QApplication([])
    previous = app.styleSheet()
    app.setStyleSheet(get_application_stylesheet())
    try:
        yield app
    finally:
        app.setStyleSheet(previous)


def _near(color: QColor, hex_color: str, tol: int = 12) -> bool:
    ref = QColor(hex_color)
    return all(abs(a - b) <= tol for a, b in (
        (color.red(), ref.red()), (color.green(), ref.green()), (color.blue(), ref.blue())))


def _render(style_name: str, *controls: QWidget):
    """Põe os controles numa linha, com o estilo pedido, e devolve (janela, imagem)."""
    host = QWidget()
    host.resize(900, 90)
    row = QHBoxLayout(host)
    style = QStyleFactory.create(style_name)
    host._keep_style = style  # o estilo precisa viver enquanto a janela existir
    for control in controls:
        control.setStyle(style)
        row.addWidget(control)
    row.addStretch()
    host.show()
    QApplication.processEvents()
    return host, host.grab().toImage()


def _count(image, widget, origin: QPoint, w: int, h: int, hex_color: str, tol: int = 12) -> int:
    top_left = widget.mapTo(widget.window(), origin)
    total = 0
    for x in range(max(0, top_left.x()), min(image.width(), top_left.x() + w)):
        for y in range(max(0, top_left.y()), min(image.height(), top_left.y() + h)):
            if _near(image.pixelColor(x, y), hex_color, tol):
                total += 1
    return total


def _indicator(image, control, hex_color: str, tol: int = 12) -> int:
    """Pixels da cor pedida na área do indicador (os primeiros 24 px à esquerda do controle)."""
    return _count(image, control, QPoint(0, 0), 24, control.height(), hex_color, tol)


def _white_inside_the_box(image, control) -> int:
    """Pixels claros dentro do quadrado verde do indicador marcado (o sinal de marcado)."""
    origin = control.mapTo(control.window(), QPoint(0, 0))
    xs, ys = [], []
    for x in range(origin.x(), origin.x() + 24):
        for y in range(origin.y(), origin.y() + control.height()):
            if _near(image.pixelColor(x, y), C.brand_surface):
                xs.append(x)
                ys.append(y)
    if not xs:
        return 0
    return sum(
        1
        for x in range(min(xs) + 1, max(xs))
        for y in range(min(ys) + 1, max(ys))
        if _near(image.pixelColor(x, y), "#FFFFFF", tol=60)
    )


@pytest.mark.parametrize("style_name", STYLES)
def test_plain_button_has_a_visible_frame(styled_app, style_name):
    plain = QPushButton("Registrar Recebimento")
    other = QPushButton("Outro")  # recebe o foco no lugar do botão medido
    host, image = _render(style_name, other, plain)
    try:
        other.setFocus()
        QApplication.processEvents()
        image = host.grab().toImage()
        middle = plain.height() // 2
        edge = _count(image, plain, QPoint(0, middle - 4), 2, 8, C.border_control)
        assert edge >= 6, f"{style_name}: botão sem moldura visível"
        inside = image.pixelColor(plain.mapTo(host, QPoint(plain.width() // 2, 3)))
        # fundo branco do cartão, distinto do cinza-claro da página (#F8FAFC): tolerância curta
        assert _near(inside, C.bg_card, tol=3), f"{style_name}: fundo {inside.name()}"
    finally:
        host.close()


@pytest.mark.parametrize("style_name", STYLES)
def test_flat_button_stays_without_frame(styled_app, style_name):
    flat = QPushButton("Saiba mais")
    flat.setFlat(True)
    host, image = _render(style_name, QPushButton("Outro"), flat)
    try:
        middle = flat.height() // 2
        assert _count(image, flat, QPoint(0, middle - 4), 2, 8, C.border_control) == 0
    finally:
        host.close()


@pytest.mark.parametrize("style_name", STYLES)
def test_radio_buttons_show_which_option_is_chosen(styled_app, style_name):
    chosen = QRadioButton("Mês Atual")
    other = QRadioButton("Todo o Histórico")
    chosen.setChecked(True)
    host, image = _render(style_name, chosen, other)
    try:
        assert _indicator(image, chosen, C.brand_surface) >= 30, f"{style_name}: bolinha marcada invisível"
        assert _indicator(image, other, C.border_control, tol=20) >= 10, f"{style_name}: opção sem contorno"
        assert _indicator(image, other, C.brand_surface) == 0
    finally:
        host.close()


@pytest.mark.parametrize("style_name", STYLES)
def test_checkboxes_show_the_box_and_the_check(styled_app, style_name):
    on = QCheckBox("Compactar")
    off = QCheckBox("Verificar")
    on.setChecked(True)
    host, image = _render(style_name, on, off)
    try:
        assert _indicator(image, on, C.brand_surface) >= 60, f"{style_name}: caixa marcada sem preenchimento"
        assert _white_inside_the_box(image, on) >= 6, f"{style_name}: sem o sinal de marcado"
        assert _indicator(image, off, C.border_control, tol=20) >= 10, f"{style_name}: caixa desmarcada invisível"
        assert _indicator(image, off, C.brand_surface) == 0
    finally:
        host.close()


@pytest.mark.skipif(not SEGOE_UI.is_file(), reason="mede com a fonte real do Windows (Segoe UI)")
@pytest.mark.parametrize("style_name", STYLES)
def test_date_field_fits_the_whole_date(styled_app, style_name):
    """No menor tamanho que o campo aceita, a área do texto cabe a data inteira.

    Sem fonte real (modo sem tela) as letras viram quadrados e o corte não aparece; por isso o teste
    carrega a Segoe UI do Windows. Antes da correção, no estilo windows11: 63 px para 66 px de texto.
    """
    QFontDatabase.addApplicationFont(str(SEGOE_UI))
    field = QDateEdit()
    field.setCalendarPopup(True)
    field.setDisplayFormat("dd/MM/yyyy")
    field.setDate(QDate(2026, 11, 28))
    host, _ = _render(style_name, field)
    try:
        field.setFixedWidth(field.minimumSizeHint().width())
        QApplication.processEvents()
        option = QStyleOptionSpinBox()
        field.initStyleOption(option)
        text_area = field.style().subControlRect(
            QStyle.ComplexControl.CC_SpinBox, option, QStyle.SubControl.SC_SpinBoxEditField, field
        )
        text = field.lineEdit().fontMetrics().horizontalAdvance("28/11/2026")
        assert text_area.width() >= text + 6, f"{style_name}: {text_area.width()} px para {text} px de texto"
    finally:
        host.close()
