# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Campo de data de baixas e lançamentos: limites e aviso de mês anterior (R5-06, 21/12/2026).

O calendário não deixa escolher data futura nem anterior à data de origem (a venda, por
exemplo). Uma data num mês anterior ao atual continua aceita, mas um aviso aparece logo abaixo:
o relatório daquele mês, talvez já entregue, vai mudar. A regra de verdade está no domínio
(``coopera.domain.money_dates``); esta tela só evita o clique errado e avisa antes.
"""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QLabel

from coopera.domain.money_dates import is_previous_month
from coopera.presentation.components.date_field import DateField
from coopera.presentation.styles.palette import palette

_MONTHS = (
    "janeiro", "fevereiro", "março", "abril", "maio", "junho",
    "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
)


def previous_month_warning(when: date, today: date) -> str:
    """Texto do aviso, ou vazio quando a data está no mês atual."""
    if not is_previous_month(when, today):
        return ""
    return (
        f"Atenção: a data cai em {_MONTHS[when.month - 1]} de {when.year}, um mês anterior ao atual. "
        "O relatório desse mês vai mudar."
    )


def guard_money_date(date_edit: DateField, *, not_before: date | None = None) -> QLabel:
    """Limita o calendário e devolve o rótulo de aviso, já ligado às mudanças de data."""
    today = QDate.currentDate()
    date_edit.setMaximumDate(today)
    if not_before is not None:
        date_edit.setMinimumDate(QDate(not_before.year, not_before.month, not_before.day))
    warning = QLabel()
    warning.setTextFormat(Qt.TextFormat.PlainText)
    warning.setWordWrap(True)
    warning.setAccessibleName("Aviso sobre a data escolhida")
    warning.setStyleSheet(f"color: {palette.expense_red}; font-size: 12px;")

    def _update(selected: QDate) -> None:
        text = previous_month_warning(selected.toPython(), today.toPython())
        warning.setText(text)
        warning.setVisible(bool(text))

    date_edit.dateChanged.connect(_update)
    _update(date_edit.date())
    return warning
