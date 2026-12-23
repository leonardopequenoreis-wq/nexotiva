# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Gráfico de caixa com seleção por teclado e geometria derivada de Decimal."""

from decimal import Decimal

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from coopera.application.management_types import MonthPoint
from coopera.utils.formatting import format_currency, format_month


class CashChart(QWidget):
    month_selected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.points: tuple[MonthPoint, ...] = ()
        self.selected = -1
        self.setMinimumHeight(220)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Gráfico de entradas e saídas por mês")
        self.setToolTip("Selecione um mês para abrir seus lançamentos. Use as setas do teclado.")

    def set_points(self, points: tuple[MonthPoint, ...]) -> None:
        self.points = points
        self.selected = -1
        if not points:
            self.setAccessibleDescription(
                "Sem movimentações no período para exibir no gráfico de caixa."
            )
        else:
            total_in = sum((p.income for p in points), Decimal("0.00"))
            total_out = sum((p.expenses for p in points), Decimal("0.00"))
            balance = sum((p.net for p in points), Decimal("0.00"))
            detail = "; ".join(
                f"{format_month(p.month)}, entradas {format_currency(p.income)}, "
                f"saídas {format_currency(p.expenses)}"
                for p in points
            )
            self.setAccessibleDescription(
                f"Resumo do período: entradas {format_currency(total_in)}, "
                f"saídas {format_currency(total_out)}, saldo {format_currency(balance)}. {detail}"
            )
        self.update()

    def _select(self, index: int) -> None:
        if self.points:
            self.selected = max(0, min(index, len(self.points) - 1))
            self.month_selected.emit(self.points[self.selected].month)
            self.update()

    def mousePressEvent(self, event):  # noqa: N802
        if self.points and 12 <= event.position().x() <= self.width() - 12:
            width = max(1, self.width() - 24)
            self._select(int(event.position().x() - 12) * len(self.points) // width)
            self.setFocus()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Left, Qt.Key.Key_Home, Qt.Key.Key_End):
            if event.key() == Qt.Key.Key_Home:
                index = 0
            elif event.key() == Qt.Key.Key_End:
                index = len(self.points) - 1
            else:
                index = self.selected + (1 if event.key() == Qt.Key.Key_Right else -1)
            self._select(index)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#FFFFFF"))
        font = self.font()
        font.setPixelSize(max(12, font.pixelSize()))
        painter.setFont(font)
        painter.setPen(QColor("#334155"))
        painter.drawText(
            QRect(12, 4, self.width() - 24, 24),
            Qt.AlignmentFlag.AlignLeft,
            "Entradas (verde) e saídas (azul) — valores em R$",
        )
        peak = max((max(p.income, p.expenses) for p in self.points), default=Decimal(0))
        if not peak:
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, "Sem movimentação no período"
            )
            return
        painter.drawText(
            QRect(12, 30, self.width() - 24, 22),
            Qt.AlignmentFlag.AlignLeft,
            f"Escala máxima {format_currency(peak)}",
        )
        base = self.height() - 32
        available_height = max(1, base - 58)
        available_width = max(1, self.width() - 24)
        for index, point in enumerate(self.points):
            left = 12 + index * available_width // len(self.points)
            slot = max(1, available_width // len(self.points))
            if self.selected == index:
                painter.fillRect(left, 55, slot, base - 55, QColor("#EFF6FF"))
            bar_width = max(1, (slot - 10) // 2)
            for offset, amount, color in (
                (2, point.income, "#15803D"),
                (bar_width + 4, point.expenses, "#0B5FA5"),
            ):
                height = int(amount * available_height / peak)
                painter.fillRect(left + offset, base - height, bar_width, height, QColor(color))
            painter.setPen(QColor("#334155"))
            painter.drawText(
                QRect(left, base + 4, slot, 24),
                Qt.AlignmentFlag.AlignCenter,
                point.month[5:] + "/" + point.month[2:4],
            )
        if self.hasFocus():
            painter.setPen(QPen(QColor("#0B5FA5"), 2))
            painter.drawRect(self.rect().adjusted(1, 1, -2, -2))
