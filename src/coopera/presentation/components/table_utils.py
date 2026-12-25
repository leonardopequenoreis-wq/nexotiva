# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Utilitários de dimensionamento responsivo e acessibilidade para tabelas PySide6."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from PySide6.QtCore import QEvent, QModelIndex, QObject, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QToolTip,
)
from shiboken6 import isValid

from coopera.presentation.components.readable_tooltip import plain_tooltip


class _ResponsiveColumnFilter(QObject):
    """Mantém larguras mínimas legíveis e expande a coluna principal quando há espaço sobrando."""

    def __init__(
        self,
        table: QTableWidget,
        min_widths: dict[int, int],
        fit_content_cols: set[int],
        stretch_col: int | None,
    ) -> None:
        super().__init__(table)
        self._table = table
        self._min_widths = dict(min_widths)
        self._fit_content_cols = set(fit_content_cols)
        self._stretch_col = stretch_col
        self._adjusting = False

    def rebalance(self) -> None:
        if self._adjusting or not isValid(self) or not isValid(self._table):
            return
        self._adjusting = True
        try:
            col_count = self._table.columnCount()
            if col_count <= 0:
                return
            header = self._table.horizontalHeader()
            header_fm = header.fontMetrics()
            content_fm = self._table.fontMetrics()

            desired: dict[int, int] = {}
            floor: dict[int, int] = {}  # até onde a coluna encolhe sem cortar título, valor ou situação
            for col in range(col_count):
                base = self._min_widths.get(col, 90)
                least = min(base, _SHORTEST_TEXT_COLUMN)
                header_item = self._table.horizontalHeaderItem(col)
                if header_item is not None:
                    # Garante cabeçalho legível com respiro para padding e seta de ordenação
                    hdr_w = header_fm.horizontalAdvance(header_item.text()) + 28
                    base = max(base, hdr_w)
                    least = max(least, hdr_w)

                if col in self._fit_content_cols:
                    for row in range(self._table.rowCount()):
                        item = self._table.item(row, col)
                        if item is not None and item.text():
                            cell_w = content_fm.horizontalAdvance(item.text()) + 24
                            base = max(base, cell_w)
                            least = max(least, cell_w)
                desired[col] = base
                floor[col] = least

            viewport = self._table.viewport()
            if not isValid(viewport):
                return
            viewport_w = viewport.width()
            visible_cols = [c for c in range(col_count) if not self._table.isColumnHidden(c)]
            total_w = sum(desired[c] for c in visible_cols)

            stretch_target = self._stretch_col
            if stretch_target is not None and (
                not (0 <= stretch_target < col_count) or self._table.isColumnHidden(stretch_target)
            ):
                stretch_target = visible_cols[0] if visible_cols else None

            if stretch_target is not None and viewport_w > total_w:
                desired[stretch_target] += viewport_w - total_w

            # R15: antes de rolar para o lado e esconder a última coluna, as colunas cedem a folga.
            # A principal (nome, descrição) só cede se com isso a tabela couber inteira.
            missing = total_w - viewport_w
            slack = {c: desired[c] - floor[c] for c in visible_cols if c != stretch_target}
            total_slack = sum(slack.values())
            if missing > 0 and total_slack > 0:
                share = min(1.0, missing / total_slack)
                for col, spare in slack.items():
                    desired[col] -= math.ceil(spare * share)
                missing -= total_slack
            if stretch_target is not None and 0 < missing <= desired[stretch_target] - floor[stretch_target]:
                desired[stretch_target] -= missing

            for col, width in desired.items():
                if not self._table.isColumnHidden(col):
                    self._table.setColumnWidth(col, width)
        except RuntimeError:
            return
        finally:
            self._adjusting = False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if not isValid(self) or not isValid(self._table):
            return False
        try:
            viewport = self._table.viewport()
            if isValid(viewport) and watched is viewport and event.type() in (
                QEvent.Type.Resize,
                QEvent.Type.Show,
            ):
                self.rebalance()
            return super().eventFilter(watched, event)
        except RuntimeError:
            return False


# Largura mínima de uma coluna de texto quando a tabela não cabe; a dica mostra o texto inteiro.
_SHORTEST_TEXT_COLUMN = 96

# Folga para as margens internas da célula (texto + foco), em pixels.
_CELL_TEXT_MARGIN = 10


def elided_text_tooltip(view: QAbstractItemView, index: QModelIndex) -> str | None:
    """Texto inteiro da célula quando ele não cabe e aparece cortado com reticências (Inc 150).

    Devolve None quando o texto cabe ou quando a célula já tem dica própria.
    """
    if not index.isValid() or index.data(Qt.ItemDataRole.ToolTipRole):
        return None
    text = index.data(Qt.ItemDataRole.DisplayRole)
    if text is None or not str(text):
        return None
    text = str(text)
    available = view.visualRect(index).width() - _CELL_TEXT_MARGIN
    if view.fontMetrics().horizontalAdvance(text) <= available:
        return None
    return text


# O que vem depois do nome e separa uma pessoa da outra: "[C-01]", "(Vila Nova)", "[CPF •••4725]", "· 77ded417".
_QUALIFIER = r" \[[^\[\]]*\]| \([^()]*\)| · [0-9a-f]{8}"
_QUALIFIERS = re.compile(rf"(?:{_QUALIFIER})+$")
_SHORTEST_NAME = 5


def fitting_text(text: str, width: int, measure: Callable[[str], int]) -> str:
    """O texto da célula; se não couber, corta o nome e mantém o que separa uma pessoa da outra (25/12/2026).

    O corte comum tira o fim, e dois homônimos da mesma comunidade apareciam iguais na coluna estreita. Faltando
    espaço, sai antes o que vem depois de " — " e, por último, a comunidade de quem tem código ou outra marca.
    """
    if measure(text) <= width:
        return text
    head = text.partition(" — ")[0]
    found = _QUALIFIERS.search(head)
    if found is None:
        return text  # sem o que manter: a tabela corta o fim, como sempre
    name, marks = head[:found.start()], re.findall(_QUALIFIER, found.group())
    strong = [mark for mark in marks if not mark.startswith(" (")] or marks
    for tail in dict.fromkeys((found.group(), "".join(strong), strong[-1])):
        for size in range(len(name), min(_SHORTEST_NAME, len(name)) - 1, -1):
            shown = (name if size == len(name) else name[:size].rstrip() + "…") + tail
            if measure(shown) <= width:
                return shown
    return text


class ElidedTextTooltipDelegate(QStyledItemDelegate):
    """Mostra o texto inteiro na dica quando a célula o corta com reticências."""

    def shown_text(self, option: QStyleOptionViewItem, text: str) -> str:
        """O que a célula desenha. O texto dela, que leitores de tela e exportações usam, não muda."""
        return fitting_text(text, option.rect.width() - _CELL_TEXT_MARGIN, option.fontMetrics.horizontalAdvance)

    def paint(self, painter, option, index):
        cell = QStyleOptionViewItem(option)
        self.initStyleOption(cell, index)
        shown = self.shown_text(cell, cell.text)
        if shown == cell.text or cell.widget is None:
            super().paint(painter, option, index)
            return
        cell.text = shown
        cell.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, cell, painter, cell.widget)

    def helpEvent(self, event, view, option, index):  # noqa: N802 - assinatura do Qt
        if event.type() == QEvent.Type.ToolTip:
            text = elided_text_tooltip(view, index)
            if text is not None:
                QToolTip.showText(event.globalPos(), text, view)
                return True
        return super().helpEvent(event, view, option, index)


def configure_responsive_table(
    table: QTableWidget,
    min_widths: dict[int, int],
    *,
    fit_content_cols: Iterable[int] = (),
    stretch_col: int | None = None,
) -> None:
    """Configura tabela com larguras mínimas garantidas, sem esmagamento em 980x620 e scroll horizontal sob demanda."""
    # C11: por padrão o Qt prende o Tab dentro da tabela, célula a célula; as setas já fazem esse papel.
    table.setTabKeyNavigation(False)
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    header.setMinimumSectionSize(min(min_widths.values(), default=75))
    for col in range(table.columnCount()):
        header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)

    table.setTextElideMode(Qt.TextElideMode.ElideRight)
    if type(table.itemDelegate()) is QStyledItemDelegate:
        table.setItemDelegate(ElidedTextTooltipDelegate(table))
    table.setHorizontalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
    table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    existing = getattr(table, "_responsive_col_filter", None)
    if existing is not None:
        table.viewport().removeEventFilter(existing)

    filt = _ResponsiveColumnFilter(
        table=table,
        min_widths=min_widths,
        fit_content_cols=set(fit_content_cols),
        stretch_col=stretch_col,
    )
    table._responsive_col_filter = filt  # type: ignore[attr-defined]
    table.viewport().installEventFilter(filt)
    filt.rebalance()


class SortableTableItem(QTableWidgetItem):
    """Célula que mostra um texto em pt-BR e ordena pelo valor (data, dinheiro, quantidade).

    A4 (22/12/2026): ordenar pelo texto punha R$ 90,00 acima de R$ 1.000,00 e 31/01 depois de 01/12.
    """

    def __init__(self, text: str, sort_key: object) -> None:
        super().__init__(text)
        self._sort_key = sort_key

    def __lt__(self, other: QTableWidgetItem) -> bool:
        other_key = getattr(other, "_sort_key", None)
        if self._sort_key is not None and other_key is not None:
            return self._sort_key < other_key
        return super().__lt__(other)


def code_sort_key(code: str | None) -> tuple[int, int, str]:
    """Ordem de um código digitado: números pelo valor (9, 10, 100), depois textos, depois vazios."""
    text = (code or "").strip()
    if text.isdecimal():
        return (0, int(text), text)
    return (1, 0, text.casefold()) if text else (2, 0, "")


def _record_id(table: QTableWidget, row: int) -> Any:
    """Identificador do registro da linha: o que a primeira coluna guarda, ou o ``id`` dele."""
    item = table.item(row, 0) if row >= 0 else None
    data = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
    data = data[0] if isinstance(data, (tuple, list)) and data else data
    return getattr(data, "id", data)


@contextmanager
def same_record_selected(*tables: QTableWidget) -> Iterator[None]:
    """Ao recarregar, a escolha acompanha o registro, e não o número da linha (25/12/2026).

    O Qt guarda a linha. Um registro novo no alto, ou um que saiu do filtro, deixava escolhido o de outra pessoa,
    com os botões de revogar e de cancelar ligados. Se o registro saiu da lista, nada fica escolhido. Vale para as
    tabelas que guardam o registro, ou o ``id`` dele, na primeira coluna.
    """
    chosen = [(table, record) for table in tables if (record := _record_id(table, table.currentRow())) is not None]
    yield
    for table, record in chosen:
        if _record_id(table, table.currentRow()) == record:
            continue
        row = next((r for r in range(table.rowCount()) if _record_id(table, r) == record), None)
        if row is not None:
            table.selectRow(row)
        else:
            table.setCurrentCell(-1, -1)
            table.clearSelection()


def finalize_table_display(table: QTableWidget) -> None:
    """Aplica tooltips completos em todas as células preenchidas e reequilibra larguras de coluna."""
    for row in range(table.rowCount()):
        for col in range(table.columnCount()):
            item = table.item(row, col)
            if item is not None and item.text() and not item.toolTip():
                item.setToolTip(plain_tooltip(item.text()))
    filt = getattr(table, "_responsive_col_filter", None)
    if filt is not None:
        filt.rebalance()
