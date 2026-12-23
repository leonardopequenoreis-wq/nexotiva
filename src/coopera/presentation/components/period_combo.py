# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Escolha do período de uma lista: começa no ano atual para não ler todo o histórico."""

from __future__ import annotations

from datetime import date

from PySide6.QtWidgets import QComboBox

ALL_HISTORY = "Todo o histórico"


def include_years_since(combo: QComboBox, oldest: date | None) -> None:
    """Põe no filtro de anos os anteriores ao primeiro da lista, até o do registro mais antigo (R41)."""
    first = combo.itemData(0)
    if oldest is None or first is None:
        return
    combo.blockSignals(True)
    for year in range(first - 1, oldest.year - 1, -1):
        combo.insertItem(0, str(year), year)
    combo.blockSignals(False)


class PeriodCombo(QComboBox):
    """"Ano atual" (já escolhido) ou "Todo o histórico"."""

    def __init__(self, accessible_name: str, this_year: str = "Ano atual") -> None:
        super().__init__()
        self.setAccessibleName(accessible_name)
        self.addItem(this_year, "year")
        self.addItem(ALL_HISTORY, None)

    def start(self) -> date | None:
        """Primeiro dia do período; ``None`` quando é o histórico inteiro. Calculado a cada leitura."""
        return date(date.today().year, 1, 1) if self.currentData() == "year" else None

    def choose_silently(self, *, all_history: bool) -> None:
        """Troca a escolha sem disparar uma leitura: quem chama recarrega a tela."""
        was_blocked = self.blockSignals(True)
        try:
            self.setCurrentIndex(1 if all_history else 0)
        finally:
            self.blockSignals(was_blocked)
