# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Campo de data único do programa (22/12/2026).

O ``QDateEdit`` puro trocava a data digitada sem avisar: ao completar o dia ele pula sozinho para o
mês, e a barra que a pessoa digita pula de novo, para o ano. ``05/11/2026`` virava ``05/12/2026``.
Aqui o texto digitado é a verdade: ele é lido inteiro, de uma vez, e ou vira exatamente aquela data
ou é recusado com explicação. O valor antigo nunca volta calado no lugar do que foi digitado.

Aceita ``05/11/2026``, ``5/11/2026``, ``05-11-2026``, ``05.11.2026``, ``05112026``, ``05/11/26``
(20xx), a forma ``2026-11-05`` colada de planilha, e a escolha pelo calendário. As setas para cima e
para baixo mudam um dia; PageUp e PageDown, um mês.

Quem usa o campo chama :func:`dates_are_valid` antes de gravar ou consultar.
"""

from __future__ import annotations

import re

from PySide6.QtCore import QDate, QDateTime, Qt, QTimer
from PySide6.QtGui import QFocusEvent, QHideEvent, QKeyEvent, QMouseEvent, QValidator
from PySide6.QtWidgets import QAbstractSpinBox, QDateEdit, QMessageBox, QWidget

_FORMAT = "dd/MM/yyyy"
_OLDEST_YEAR = 1900
# Ano de dois dígitos vira 20xx; muito à frente ("99" = 2099) quase sempre é engano: pede os quatro.
_SHORT_YEAR_AHEAD = 20
_EXAMPLE = "Digite dia, mês e ano, por exemplo 05/11/2026."

_DAY_FIRST = re.compile(r"([0-9]{1,2})\s*[/.\-]\s*([0-9]{1,2})\s*[/.\-]\s*([0-9]{4}|[0-9]{2})")
_DIGITS_ONLY = re.compile(r"([0-9]{2})([0-9]{2})([0-9]{4}|[0-9]{2})")
_YEAR_FIRST = re.compile(r"([0-9]{4})-([0-9]{1,2})-([0-9]{1,2})")


def read_typed_date(text: str) -> tuple[QDate, str]:
    """Lê a data escrita e devolve ``(data, "")`` ou ``(QDate(), motivo da recusa)``."""
    text = text.strip()
    if not text:
        return QDate(), "Informe a data. " + _EXAMPLE
    if match := _YEAR_FIRST.fullmatch(text):
        year, month, day = match.groups()
    elif match := _DAY_FIRST.fullmatch(text) or _DIGITS_ONLY.fullmatch(text):
        day, month, year = match.groups()
    else:
        return QDate(), f"“{text[:30]}” não é uma data completa. {_EXAMPLE}"
    full_year = int(year)
    if len(year) == 2:
        full_year += 2000
        if full_year > QDate.currentDate().year() + _SHORT_YEAR_AHEAD:
            return QDate(), f"Escreva o ano de “{text}” com quatro dígitos."
    found = QDate(full_year, int(month), int(day))
    if not found.isValid():
        return QDate(), f"O dia “{text}” não existe no calendário. {_EXAMPLE}"
    if found.year() < _OLDEST_YEAR:
        return QDate(), f"Confira o ano da data “{text}”."
    return found, ""


class DateField(QDateEdit):
    """``QDateEdit`` que guarda exatamente a data digitada ou se declara inválido.

    ``optional=True`` aceita o campo em branco; nesse caso ``date()`` devolve ``QDate()`` nulo.
    ``date()`` também é nulo enquanto o texto não for uma data aceita (veja :meth:`problem`).
    """

    def __init__(self, value: QDate | None = None, parent: QWidget | None = None, *, optional: bool = False) -> None:
        super().__init__(parent)
        self._optional = optional
        # O Qt move o cursor de seção em seção (dia, mês, ano) a cada tecla; é isso que trocava a data.
        self.lineEdit().cursorPositionChanged.disconnect()
        self.lineEdit().textEdited.connect(lambda _text: self._mark_problem(""))
        self.lineEdit().setPlaceholderText("dd/mm/aaaa")
        self.setKeyboardTracking(False)
        self.setDisplayFormat(_FORMAT)
        self.setCalendarPopup(True)
        if value is not None:
            self.setDate(value)

    # --- leitura ------------------------------------------------------------------------------

    def _read(self) -> tuple[QDate, str]:
        text = self.lineEdit().text()
        if self._optional and not text.strip():
            return QDate(), ""
        found, reason = read_typed_date(text)
        if reason:
            return QDate(), reason
        if found > self.maximumDate():
            return QDate(), f"A data não pode ser depois de {self.maximumDate().toString(_FORMAT)}. Confira o ano."
        if found < self.minimumDate():
            return QDate(), f"A data não pode ser antes de {self.minimumDate().toString(_FORMAT)}. Confira o ano."
        return found, ""

    def problem(self) -> str:
        """Motivo pelo qual o texto atual não serve, ou vazio."""
        return self._read()[1]

    def date(self) -> QDate:
        """Data escrita no campo; nula quando está em branco (opcional) ou quando não serve."""
        self.commit()
        return self._read()[0]

    def commit(self) -> None:
        """Assume o texto digitado: escreve por extenso e avisa a mudança, ou marca o erro."""
        found, reason = self._read()
        self._mark_problem(reason)
        if found.isValid() and (found != super().date() or self.lineEdit().text() != found.toString(_FORMAT)):
            self.setDate(found)

    def set_blank(self) -> None:
        """Deixa em branco um campo opcional."""
        self.lineEdit().clear()

    def _mark_problem(self, reason: str) -> None:
        if bool(self.property("invalidDate")) != bool(reason):
            self.setProperty("invalidDate", bool(reason))
            self.style().unpolish(self)
            self.style().polish(self)
        self.lineEdit().setToolTip(reason)

    # --- comportamento do Qt substituído --------------------------------------------------------

    def validate(self, text: str, pos: int) -> tuple[QValidator.State, str, int]:
        """Deixa escrever qualquer texto; quem recusa, e explica, é :meth:`problem`."""
        return QValidator.State.Acceptable, text, pos

    def fixup(self, text: str) -> str:
        return text

    def dateTimeFromText(self, text: str) -> QDateTime:  # noqa: N802 - API do Qt
        found = self._read()[0]
        return (found if found.isValid() else super().date()).startOfDay()

    def focusInEvent(self, event: QFocusEvent) -> None:  # noqa: N802
        super().focusInEvent(event)
        if event.reason() not in (Qt.FocusReason.PopupFocusReason, Qt.FocusReason.ActiveWindowFocusReason):
            # Tudo selecionado: digitar troca a data inteira, sem misturar com a que estava lá.
            self.lineEdit().selectAll()
            if event.reason() == Qt.FocusReason.MouseFocusReason:
                QTimer.singleShot(0, self.lineEdit(), self.lineEdit().selectAll)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802
        self.commit()
        if self.problem():
            # O Qt trocaria o texto errado pela data antiga; aqui ele fica à vista para corrigir.
            self.lineEdit().event(event)
            QWidget.focusOutEvent(self, event)
            return
        super().focusOutEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802
        self.commit()
        QWidget.hideEvent(self, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.commit()
            self.editingFinished.emit()
            event.ignore()  # o diálogo continua recebendo o Enter
            return
        QAbstractSpinBox.keyPressEvent(self, event)

    def focusNextPrevChild(self, forward: bool) -> bool:  # noqa: N802
        """Tab sai do campo, em vez de passar por dia, mês e ano."""
        return QWidget.focusNextPrevChild(self, forward)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self.commit()  # o calendário abre na data digitada
        super().mousePressEvent(event)

    def stepEnabled(self) -> QAbstractSpinBox.StepEnabledFlag:  # noqa: N802
        return QAbstractSpinBox.StepEnabledFlag.StepUpEnabled | QAbstractSpinBox.StepEnabledFlag.StepDownEnabled

    def stepBy(self, steps: int) -> None:  # noqa: N802
        current = self.date()
        if current.isValid():
            self.setDate(current.addMonths(steps // 10) if abs(steps) >= 10 else current.addDays(steps))
            self.lineEdit().selectAll()


def dates_are_valid(parent: QWidget, *fields: DateField) -> bool:
    """Confere os campos de data antes de gravar; no primeiro errado avisa, leva o foco e devolve falso.

    Campo desligado (por exemplo a validade de uma reserva sem validade) não é conferido.
    """
    for field in fields:
        if not field.isEnabled():
            continue
        field.commit()
        if reason := field.problem():
            name = field.accessibleName()
            QMessageBox.warning(parent, "Confira a data", f"{name}: {reason}" if name else reason)
            field.setFocus(Qt.FocusReason.OtherFocusReason)
            field.lineEdit().selectAll()
            return False
    return True
