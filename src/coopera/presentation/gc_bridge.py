# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Coleta de lixo do Python na thread principal do Qt (R5-01, 21/12/2026).

Desliga a coleta automática, que rodaria em qualquer thread que alocasse memória, inclusive nas
``QThread`` de cópia de segurança e de restauração, e passa a coletar só na thread principal:

- um ``QTimer`` faz a coleta das gerações novas quando o contador passa do limite do próprio
  Python, e uma coleta completa a cada ``full_interval_ms``;
- pedidos de outras threads (``coopera.utils.gc_policy.collect_garbage``) chegam por sinal
  enfileirado e são atendidos na thread principal.
"""

import gc
import threading

from PySide6.QtCore import QCoreApplication, QObject, Qt, QTimer, Signal

from coopera.utils.gc_policy import set_main_thread_requester


class MainThreadGarbageCollector(QObject):
    """Executa toda a coleta de lixo do Python na thread principal da interface."""

    _collect_requested = Signal(object)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        check_interval_ms: int = 500,
        full_interval_ms: int = 30_000,
    ) -> None:
        super().__init__(parent)
        self._was_enabled: bool | None = None
        self._collect_requested.connect(
            self._collect_for_request, Qt.ConnectionType.QueuedConnection
        )
        self._young_timer = QTimer(self)
        self._young_timer.setInterval(check_interval_ms)
        self._young_timer.timeout.connect(self._collect_young_if_due)
        self._full_timer = QTimer(self)
        self._full_timer.setInterval(full_interval_ms)
        self._full_timer.timeout.connect(gc.collect)

    @property
    def installed(self) -> bool:
        return self._was_enabled is not None

    def install(self) -> None:
        """Desliga a coleta automática e passa a coletar só nesta thread (a principal)."""
        if self.installed:
            return
        self._was_enabled = gc.isenabled()
        gc.disable()
        set_main_thread_requester(self.request_collection)
        if QCoreApplication.instance() is not None:
            self._young_timer.start()
            self._full_timer.start()

    def uninstall(self) -> None:
        """Para os timers, remove o requisitante e devolve a coleta automática ao estado anterior."""
        if not self.installed:
            return
        self._young_timer.stop()
        self._full_timer.stop()
        set_main_thread_requester(None)
        if self._was_enabled:
            gc.enable()
        self._was_enabled = None

    def request_collection(self, timeout: float) -> bool:
        """Pede uma coleta à thread principal e espera até ``timeout`` segundos por ela."""
        if threading.current_thread() is threading.main_thread():
            gc.collect()
            return True
        done = threading.Event()
        self._collect_requested.emit(done)
        return done.wait(timeout)

    def _collect_for_request(self, done: threading.Event) -> None:
        try:
            gc.collect()
        finally:
            done.set()

    @staticmethod
    def _collect_young_if_due() -> None:
        if gc.get_count()[0] > gc.get_threshold()[0]:
            gc.collect(1)
