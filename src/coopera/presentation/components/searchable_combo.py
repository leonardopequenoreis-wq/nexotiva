"""Helper reutilizável para combos com busca digitada sem acentos e sem distinção de caixa."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QModelIndex, QSortFilterProxyModel, Qt, QTimer
from PySide6.QtWidgets import QComboBox, QCompleter
from shiboken6 import isValid

from coopera.utils.validators import fold_search_text


class _AccentInsensitiveComboProxyModel(QSortFilterProxyModel):
    """Filtra itens do combo ignorando acentos e caixa sem alterar a grafia cadastrada."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._query = ""

    def set_query(self, text: str) -> None:
        folded = fold_search_text(text)
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self._query = folded
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self._query = folded
            self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:  # noqa: N802
        if not self._query:
            return True
        idx = self.sourceModel().index(source_row, 0, source_parent)
        return self._query in fold_search_text(str(idx.data() or ""))


class _AccentInsensitiveComboCompleter(QCompleter):
    """Completer que busca por substring sem acentos preservando a grafia exibida."""

    def __init__(self, proxy_model: _AccentInsensitiveComboProxyModel, parent=None) -> None:
        super().__init__(proxy_model, parent)
        self._proxy = proxy_model
        self.setFilterMode(Qt.MatchFlag.MatchContains)
        self.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)

    def setCompletionPrefix(self, prefix: str) -> None:  # noqa: N802
        self._proxy.set_query(prefix)
        super().setCompletionPrefix("")


def configure_searchable_combo(
    combo: QComboBox,
    *,
    placeholder: str = "",
    accessible_name: str = "",
) -> _AccentInsensitiveComboProxyModel:
    """Ativa busca digitada sem acentos em um QComboBox preservando a grafia original dos itens."""
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    if accessible_name:
        combo.setAccessibleName(accessible_name)

    proxy = _AccentInsensitiveComboProxyModel(combo)
    proxy.setSourceModel(combo.model())
    completer = _AccentInsensitiveComboCompleter(proxy, combo)
    combo.setCompleter(completer)

    def _reset_cursor_home() -> None:
        if not isValid(combo):
            return
        le = combo.lineEdit()
        if le is None or not isValid(le):
            return
        idx = combo.currentIndex()
        if idx >= 0 and le.text() == combo.itemText(idx):
            le.setCursorPosition(0)

    def _schedule_cursor_home(*_args) -> None:
        _reset_cursor_home()
        QTimer.singleShot(0, _reset_cursor_home)

    def _sync_activated(selected_text: str) -> None:
        idx = combo.findText(selected_text, Qt.MatchFlag.MatchFixedString)
        if idx >= 0:
            combo.setCurrentIndex(idx)
            _schedule_cursor_home()

    completer.activated[str].connect(_sync_activated)
    combo.currentIndexChanged.connect(_schedule_cursor_home)
    combo.activated.connect(_schedule_cursor_home)

    line_edit = combo.lineEdit()
    if line_edit is not None:
        if placeholder:
            line_edit.setPlaceholderText(placeholder)
        if accessible_name:
            line_edit.setAccessibleName(accessible_name)
        line_edit.textChanged.connect(proxy.set_query)

    # Mantém referência para evitar coleta prematura pelo GC do Python.
    combo._search_proxy = proxy  # type: ignore[attr-defined]
    combo._search_completer = completer  # type: ignore[attr-defined]
    return proxy


def resolve_combo_data(combo: QComboBox) -> tuple[Any, bool]:
    """Resolve o item selecionado/digitado em combo editável.

    Retorna ``(data, matched)``:
    - texto vazio -> ``(None, True)``
    - texto correspondente a um item (exato ou sem acentos) -> ``(itemData, True)``
    - texto preenchido que não corresponde a nenhum item -> ``(None, False)``
    """
    text = combo.currentText().strip()
    if not text:
        return None, True

    cur_idx = combo.currentIndex()
    if cur_idx >= 0 and combo.itemText(cur_idx).strip().lower() == text.lower():
        return combo.itemData(cur_idx), True

    exact_idx = combo.findText(text, Qt.MatchFlag.MatchFixedString)
    if exact_idx >= 0:
        return combo.itemData(exact_idx), True

    folded = fold_search_text(text)
    for idx in range(combo.count()):
        if fold_search_text(combo.itemText(idx)) == folded:
            return combo.itemData(idx), True

    return None, False
