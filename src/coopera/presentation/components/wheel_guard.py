# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Roda do mouse não troca seletor, número nem data de quem não está em uso (M9, 22/12/2026).

Ao rolar um formulário, a roda parava em cima de um campo e mudava a categoria ou a data sem a pessoa
notar. Um filtro único na aplicação resolve para todas as telas:

- quando o ponteiro entra no campo, ele deixa de aceitar o foco pela roda (o Qt daria o foco e em
  seguida trocaria o valor);
- a roda sobre um campo sem foco é recusada e segue para a tela, que rola normalmente.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QComboBox

_GUARDED = (QComboBox, QAbstractSpinBox)
_ENTER, _WHEEL = QEvent.Type.Enter, QEvent.Type.Wheel


class _WheelGuard(QObject):
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - API do Qt
        kind = event.type()
        if kind not in (_ENTER, _WHEEL) or not isinstance(watched, _GUARDED):
            return False
        if watched.focusPolicy() == Qt.FocusPolicy.WheelFocus:
            watched.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        if kind == _WHEEL and not watched.hasFocus():
            event.ignore()  # sem aceitar, o Qt entrega a roda ao componente de fora (a tela rola)
            return True
        return False


def install_wheel_guard(app: QApplication) -> None:
    """Instala o filtro uma vez por aplicação (chamadas repetidas não duplicam)."""
    if app.findChild(_WheelGuard) is None:
        app.installEventFilter(_WheelGuard(app))
