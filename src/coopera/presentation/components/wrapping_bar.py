# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Barra horizontal que passa para a linha de baixo o que não cabe, em vez de cortar os botões."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QLayoutItem, QWidget


class WrappingBar(QLayout):
    """Substitui ``QHBoxLayout`` nas barras de filtros e ações.

    Com espaço, fica igual a uma barra comum: o que vem depois de ``addStretch`` encosta à direita.
    Sem espaço, os itens seguem na linha seguinte, sempre com a largura inteira do texto.
    """

    def __init__(self) -> None:
        super().__init__()
        self._items: list[QLayoutItem] = []
        self._stretches: dict[int, int] = {}
        self._stretch_at: int | None = None

    def addWidget(self, widget: QWidget, stretch: int = 0) -> None:  # noqa: N802 - idem
        super().addWidget(widget)
        if stretch:
            self._stretches[id(self._items[-1])] = stretch

    def addStretch(self, _stretch: int = 0) -> None:  # noqa: N802 - mesmo nome do QHBoxLayout
        self._stretch_at = len(self._items)

    # --- contrato do QLayout -------------------------------------------------------------------
    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if not 0 <= index < len(self._items):
            return None
        if self._stretch_at is not None and index < self._stretch_at:
            self._stretch_at -= 1
        item = self._items.pop(index)
        self._stretches.pop(id(item), None)
        return item

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation.Horizontal

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self._measure(one_line=True)

    def minimumSize(self) -> QSize:  # noqa: N802
        return self._measure(one_line=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    # --- cálculo -------------------------------------------------------------------------------
    def _visible(self) -> list[tuple[int, QLayoutItem]]:
        return [(i, item) for i, item in enumerate(self._items) if not item.isEmpty()]

    def _gap(self) -> int:
        return max(self.spacing(), 0)

    def _measure(self, *, one_line: bool) -> QSize:
        hints = [item.sizeHint() for _, item in self._visible()]
        if not hints:
            return QSize(0, 0)
        widths = [hint.width() for hint in hints]
        width = sum(widths) + self._gap() * (len(widths) - 1) if one_line else max(widths)
        return QSize(width, max(hint.height() for hint in hints))

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        gap = self._gap()
        lines: list[list[tuple[int, QLayoutItem, QSize]]] = [[]]
        used = 0
        for index, item in self._visible():
            hint = item.sizeHint()
            if lines[-1] and used + gap + hint.width() > rect.width():
                lines.append([])
                used = 0
            used += hint.width() + (gap if lines[-1] else 0)
            lines[-1].append((index, item, hint))

        single = len(lines) == 1
        y = rect.y()
        for number, line in enumerate(lines):
            height = max((hint.height() for _, _, hint in line), default=0)
            if apply:
                spare = rect.width() - sum(h.width() for _, _, h in line) - gap * (len(line) - 1)
                x = rect.x()
                total = sum(self._stretches.get(id(item), 0) for _, item, _ in line)
                for index, item, hint in line:
                    if single and spare > 0 and self._stretch_at is not None and index >= self._stretch_at:
                        x += spare
                        spare = 0
                    share = self._stretches.get(id(item), 0)
                    width = hint.width() + (spare * share // total if share and spare > 0 else 0)
                    top = y + (height - hint.height()) // 2
                    size = QSize(min(width, rect.width()), hint.height())
                    item.setGeometry(QRect(QPoint(x, top), size))
                    x += width + gap
            y += height + (gap if number < len(lines) - 1 else 0)
        return y - rect.y()
