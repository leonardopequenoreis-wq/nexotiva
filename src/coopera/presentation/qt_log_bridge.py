# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Mensagens nativas do Qt no log técnico (resíduo do C-11, 21/12/2026).

O Qt avisa problemas sérios por mensagens próprias, que não passam pelo ``logging`` do Python:
por exemplo "QObject::startTimer: Timers cannot be started from another thread", o sinal que
antecedia a queda nativa de 13/12/2026. Sem um receptor, elas iam só para o console, que não
existe no executável, e se perdiam. Este receptor as manda para o logger ``coopera.qt``, que
passa pelo mesmo filtro de dados sensíveis do resto do log, e depois chama o receptor anterior.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QtMsgType, qInstallMessageHandler

_LEVELS = {
    QtMsgType.QtDebugMsg: logging.DEBUG,
    QtMsgType.QtInfoMsg: logging.INFO,
    QtMsgType.QtWarningMsg: logging.WARNING,
    QtMsgType.QtCriticalMsg: logging.ERROR,
    QtMsgType.QtFatalMsg: logging.CRITICAL,
}

_logger = logging.getLogger("coopera.qt")
_state: dict[str, Any] = {"installed": False, "previous": None}


def _describe(context: Any) -> str:
    category = getattr(context, "category", None) or ""
    file = getattr(context, "file", None) or ""
    line = getattr(context, "line", 0) or 0
    where = f" ({file}:{line})" if file else ""
    return f"[{category}]{where}" if category and category != "default" else where


def _handle(msg_type: QtMsgType, context: Any, message: str) -> None:
    # Chamado pelo Qt em qualquer thread: nunca pode deixar exceção escapar para o C++.
    try:
        _logger.log(_LEVELS.get(msg_type, logging.WARNING), "Qt%s: %s", _describe(context), message)
    except Exception:  # noqa: BLE001, S110 - o log não pode derrubar o aplicativo
        pass
    previous: Callable[[QtMsgType, Any, str], None] | None = _state["previous"]
    if previous is not None:
        try:
            previous(msg_type, context, message)
        except Exception:  # noqa: BLE001, S110
            pass


def install_qt_message_logging() -> None:
    """Instala o receptor uma vez; chamadas repetidas não empilham receptores."""
    if _state["installed"]:
        return
    _state["previous"] = qInstallMessageHandler(_handle)
    _state["installed"] = True


def uninstall_qt_message_logging() -> None:
    """Devolve o receptor anterior (usado nos testes)."""
    if not _state["installed"]:
        return
    qInstallMessageHandler(_state["previous"])
    _state["previous"] = None
    _state["installed"] = False
