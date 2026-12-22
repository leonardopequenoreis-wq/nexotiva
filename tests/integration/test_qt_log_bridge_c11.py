# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Resíduo do C-11 (rodada 5 de auditoria, 21/12/2026): mensagens nativas do Qt no log técnico."""

import logging
import os

import pytest
from PySide6.QtCore import qWarning
from PySide6.QtWidgets import QApplication

from coopera.presentation import qt_log_bridge


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_qt_warning_reaches_the_coopera_qt_logger(qapp, caplog):
    qt_log_bridge.install_qt_message_logging()
    qt_log_bridge.install_qt_message_logging()  # chamada repetida não empilha receptores
    try:
        with caplog.at_level(logging.WARNING, logger="coopera.qt"):
            qWarning("QObject::startTimer: Timers cannot be started from another thread")
    finally:
        qt_log_bridge.uninstall_qt_message_logging()
    lines = [r for r in caplog.records if r.name == "coopera.qt"]
    assert len(lines) == 1
    assert lines[0].levelno == logging.WARNING
    assert "Timers cannot be started from another thread" in lines[0].getMessage()


def test_uninstall_stops_forwarding(qapp, caplog):
    qt_log_bridge.install_qt_message_logging()
    qt_log_bridge.uninstall_qt_message_logging()
    with caplog.at_level(logging.WARNING, logger="coopera.qt"):
        qWarning("depois de remover")
    assert not [r for r in caplog.records if r.name == "coopera.qt"]
