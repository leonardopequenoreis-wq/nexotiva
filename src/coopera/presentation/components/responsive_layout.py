# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Componentes reutilizáveis para adaptação responsiva de janelas e diálogos a telas menores (Inc 200 / V-01)."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QLayout,
    QScrollArea,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from coopera.presentation.styles.tokens import ACTIVE_THEME

# Margem lógica reservada para barra de título e bordas da janela do Windows.
WINDOW_FRAME_WIDTH_ALLOWANCE = 16
WINDOW_FRAME_HEIGHT_ALLOWANCE = 40


def get_available_screen_rect(widget: QWidget | None = None) -> QRect:
    """Retorna a área útil disponível da tela (descontando a barra de tarefas do Windows)."""
    screen = None
    if widget is not None:
        screen = widget.screen()
        if screen is None and widget.parentWidget() is not None:
            screen = widget.parentWidget().screen()
    if screen is None:
        screen = QGuiApplication.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        if QGuiApplication.platformName() == "offscreen" and avail.width() <= 800:
            return QRect(0, 0, 1280, 720)
        if avail.width() > 0 and avail.height() > 0:
            return avail
    return QRect(0, 0, 1280, 720)


def fit_window_to_rect(
    window: QWidget,
    avail: QRect,
    *,
    preferred_width: int | None = None,
    preferred_height: int | None = None,
    center: bool = True,
) -> None:
    """Ajusta uma janela principal à área útil informada, respeitando a barra de tarefas."""
    max_w = max(320, avail.width() - WINDOW_FRAME_WIDTH_ALLOWANCE)
    max_h = max(240, avail.height() - WINDOW_FRAME_HEIGHT_ALLOWANCE)

    if window.minimumWidth() > max_w:
        window.setMinimumWidth(max_w)
    if window.minimumHeight() > max_h:
        window.setMinimumHeight(max_h)

    hint = window.sizeHint()
    want_w = preferred_width if preferred_width is not None else max(window.width(), hint.width())
    want_h = preferred_height if preferred_height is not None else max(window.height(), hint.height())

    target_w = max(min(window.minimumWidth(), max_w), min(want_w, max_w))
    target_h = max(min(window.minimumHeight(), max_h), min(want_h, max_h))
    window.resize(target_w, target_h)

    if center:
        x = avail.left() + max(0, (avail.width() - target_w) // 2)
        y = avail.top() + max(0, (avail.height() - target_h - WINDOW_FRAME_HEIGHT_ALLOWANCE) // 2)
        window.move(x, y)


def fit_dialog_to_rect(
    dialog: QDialog,
    avail: QRect,
    *,
    preferred_width: int | None = None,
    preferred_height: int | None = None,
    center: bool = True,
) -> None:
    """Limita largura e altura de um diálogo à área útil da tela mantendo-o centralizado."""
    max_w = max(320, avail.width() - WINDOW_FRAME_WIDTH_ALLOWANCE)
    max_h = max(240, avail.height() - WINDOW_FRAME_HEIGHT_ALLOWANCE)

    if dialog.minimumWidth() > max_w:
        dialog.setMinimumWidth(max_w)
    if dialog.minimumHeight() > max_h:
        dialog.setMinimumHeight(max_h)

    hint = dialog.sizeHint()
    want_w = preferred_width if preferred_width is not None else max(dialog.minimumWidth(), hint.width())
    want_h = preferred_height if preferred_height is not None else max(dialog.minimumHeight(), hint.height())

    target_w = max(min(dialog.minimumWidth(), max_w), min(want_w, max_w))
    target_h = max(min(dialog.minimumHeight(), max_h), min(want_h, max_h))
    dialog.resize(target_w, target_h)

    if center:
        parent = dialog.parentWidget()
        if parent is not None and parent.isVisible():
            p_geo = parent.frameGeometry()
            cx = p_geo.left() + (p_geo.width() - target_w) // 2
            cy = p_geo.top() + (p_geo.height() - target_h) // 2
        else:
            cx = avail.left() + (avail.width() - target_w) // 2
            cy = avail.top() + (avail.height() - target_h) // 2
        x = max(avail.left(), min(cx, avail.right() - target_w))
        y = max(avail.top(), min(cy, avail.bottom() - target_h - WINDOW_FRAME_HEIGHT_ALLOWANCE))
        dialog.move(x, y)


class DialogScrollArea(QScrollArea):
    """Área rolável sem borda que preserva o tamanho natural em telas grandes e encolhe em telas menores."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dialogScrollArea")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.viewport().setObjectName("dialogScrollViewport")
        self.setStyleSheet(
            "QScrollArea#dialogScrollArea { background: transparent; border: none; }"
            "QWidget#dialogScrollViewport { background: transparent; }"
        )

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(240, 120)

    def sizeHint(self) -> QSize:  # noqa: N802
        if not isValid(self):
            return QSize(240, 120)
        content = self.widget()
        if content is not None and isValid(content):
            hint = content.sizeHint()
            return QSize(hint.width() + 18, hint.height() + 4)
        return super().sizeHint()


class _PageBody(QWidget):
    """Conteúdo de uma tela: só pede rolagem quando nem a altura mínima dos componentes cabe."""

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        layout = self.layout()
        if layout is None:
            return -1
        margins = layout.contentsMargins()
        inner = width - margins.left() - margins.right()
        items = [layout.itemAt(i) for i in range(layout.count())]
        # Mesma conta do QVBoxLayout ao distribuir a altura: o item que quebra linha recebe a altura
        # inteira do texto; os demais (tabelas) podem encolher até o mínimo.
        heights = [
            item.heightForWidth(inner) if item.hasHeightForWidth() else item.minimumSize().height()
            for item in items
            if not item.isEmpty()
        ]
        gaps = max(layout.spacing(), 0) * max(len(heights) - 1, 0)
        return sum(heights) + gaps + margins.top() + margins.bottom()


class CompactTableWidget(QTableWidget):
    """Tabela que não pede mais altura que a mínima; cresce só com o espaço que sobra na tela."""

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(super().sizeHint().width(), self.minimumHeight())


def scrollable_page_layout(page: QWidget) -> QVBoxLayout:
    """Cria o layout vertical de uma tela dentro de uma área rolável e o devolve para preenchimento.

    Em janelas grandes nada muda; em telas baixas a página rola, em vez de espremer tabelas e botões.
    """
    outer = QVBoxLayout(page)
    outer.setContentsMargins(0, 0, 0, 0)
    scroll = QScrollArea(page)
    scroll.setObjectName("pageScrollArea")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    # Fora da ordem do Tab: a área rola sozinha até o campo que recebe o foco.
    scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    scroll.viewport().setObjectName("pageScrollViewport")
    body = _PageBody(scroll)
    body.setObjectName("pageScrollBody")
    scroll.setStyleSheet(
        "QScrollArea#pageScrollArea { background: transparent; border: none; }"
        "QWidget#pageScrollViewport, QWidget#pageScrollBody { background: transparent; }"
    )
    layout = QVBoxLayout(body)
    scroll.setWidget(body)
    outer.addWidget(scroll)
    return layout


def keep_rows_visible(table: QTableWidget, rows: int) -> None:
    """Reserva altura para o cabeçalho, ``rows`` linhas e a barra de rolagem horizontal."""
    row_height = table.verticalHeader().defaultSectionSize()
    # 44 px é o cabeçalho com o tema aplicado; na abertura a tela é montada antes do tema.
    header_height = max(table.horizontalHeader().sizeHint().height(), 44)
    table.setMinimumHeight(header_height + rows * row_height + 14)


class _ScreenFitFilter(QObject):
    """Ajusta automaticamente a janela ou diálogo à área útil no evento Show."""

    def __init__(
        self,
        target: QWidget,
        *,
        is_dialog: bool,
        preferred_width: int | None,
        preferred_height: int | None,
        once: bool,
    ) -> None:
        super().__init__(target)
        self._is_dialog = is_dialog
        self._preferred_width = preferred_width
        self._preferred_height = preferred_height
        self._once = once
        self._fitted = False

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if not isValid(self):
            return False
        target = self.parent()
        if not isinstance(target, QWidget) or not isValid(target):
            return False
        if obj is target and event.type() == QEvent.Type.Show:
            if not (self._once and self._fitted):
                self._fitted = True
                avail = get_available_screen_rect(target)
                if self._is_dialog and isinstance(target, QDialog):
                    fit_dialog_to_rect(
                        target,
                        avail,
                        preferred_width=self._preferred_width,
                        preferred_height=self._preferred_height,
                    )
                else:
                    fit_window_to_rect(
                        target,
                        avail,
                        preferred_width=self._preferred_width,
                        preferred_height=self._preferred_height,
                    )
        return False


def install_responsive_dialog_fit(
    dialog: QDialog,
    *,
    preferred_width: int | None = None,
    preferred_height: int | None = None,
    min_width: int | None = None,
    min_height: int | None = None,
) -> None:
    """Garante que o diálogo nunca ultrapasse a área útil da tela ao ser exibido."""
    if min_width is not None:
        dialog.setMinimumWidth(min_width)
    if min_height is not None:
        dialog.setMinimumHeight(min_height)
    flt = _ScreenFitFilter(
        dialog,
        is_dialog=True,
        preferred_width=preferred_width,
        preferred_height=preferred_height,
        once=False,
    )
    dialog.installEventFilter(flt)


def install_responsive_window_fit(
    window: QWidget,
    *,
    preferred_width: int = 1200,
    preferred_height: int = 760,
) -> None:
    """Adapta a janela principal à área útil da tela na primeira exibição."""
    flt = _ScreenFitFilter(
        window,
        is_dialog=False,
        preferred_width=preferred_width,
        preferred_height=preferred_height,
        once=True,
    )
    window.installEventFilter(flt)


def make_dialog_scrollable(
    dialog: QDialog,
    body: QWidget | QLayout,
    footer: QWidget | QLayout | None = None,
    *,
    preferred_width: int | None = None,
    preferred_height: int | None = None,
    min_width: int = 360,
    min_height: int = 240,
    body_margins: tuple[int, int, int, int] = (24, 20, 24, 14),
    footer_margins: tuple[int, int, int, int] = (24, 12, 24, 18),
) -> DialogScrollArea:
    """Organiza um QDialog com corpo rolável e rodapé de ações fixo fora da rolagem."""
    c = ACTIVE_THEME.colors
    outer = QVBoxLayout(dialog)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(0)

    if isinstance(body, QWidget):
        body_widget = body
    else:
        body_widget = QWidget(dialog)
        body_widget.setObjectName("dialogScrollBody")
        body_widget.setStyleSheet("QWidget#dialogScrollBody { background: transparent; }")
        body.setContentsMargins(*body_margins)
        body_widget.setLayout(body)

    scroll = DialogScrollArea(dialog)
    scroll.setWidget(body_widget)
    outer.addWidget(scroll, stretch=1)

    if footer is not None:
        divider = QFrame(dialog)
        divider.setObjectName("dialogFooterDivider")
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFixedHeight(1)
        divider.setStyleSheet(
            f"QFrame#dialogFooterDivider {{ background-color: {c.border_subtle}; border: none; }}"
        )
        outer.addWidget(divider)

        footer_widget = QWidget(dialog)
        footer_widget.setObjectName("dialogPinnedFooter")
        footer_widget.setStyleSheet(
            f"QWidget#dialogPinnedFooter {{ background-color: {c.bg_card}; }}"
        )
        if isinstance(footer, QWidget):
            f_layout = QVBoxLayout(footer_widget)
            f_layout.setContentsMargins(*footer_margins)
            f_layout.addWidget(footer)
        else:
            footer.setContentsMargins(*footer_margins)
            footer_widget.setLayout(footer)
        outer.addWidget(footer_widget, stretch=0)

    install_responsive_dialog_fit(
        dialog,
        preferred_width=preferred_width,
        preferred_height=preferred_height,
        min_width=min_width,
        min_height=min_height,
    )
    return scroll
