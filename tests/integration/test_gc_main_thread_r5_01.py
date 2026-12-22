# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""R5-01 (rodada 5 de auditoria, 21/12/2026): coleta de lixo só na thread principal.

A coleta cíclica finaliza objetos na thread que a dispara. Na restauração e na cópia de
segurança, que rodam em ``QThread``, isso podia destruir telas do Qt fora da thread da interface
(mesmo mecanismo da queda nativa de 13/12/2026). Estes testes conferem que:

- ``collect_garbage`` coleta direto na thread principal e, numa thread de trabalho com a ponte da
  interface instalada, pede a coleta à thread principal;
- a ponte respeita o prazo quando a thread principal não atende;
- a restauração e ``DatabaseManager.disconnect`` passam por ``collect_garbage``, e o
  ``disconnect`` só coleta depois de soltar o próprio lock.
"""

import gc
import os
import threading
import time

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from coopera.application import restore_coordinator as restore_module
from coopera.application.restore_coordinator import RestoreCoordinator
from coopera.infrastructure.database import connection as connection_module
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.presentation.gc_bridge import MainThreadGarbageCollector
from coopera.utils import gc_policy


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def collect_threads(monkeypatch):
    """Troca ``gc.collect`` por um registro da thread em que cada coleta aconteceu."""
    threads: list[str] = []

    def fake_collect(generation: int = 2) -> int:
        threads.append(threading.current_thread().name)
        return 0

    monkeypatch.setattr(gc, "collect", fake_collect)
    yield threads
    gc_policy.set_main_thread_requester(None)


def _run_in_worker(target) -> threading.Thread:
    worker = threading.Thread(target=target, name="trabalho-r5", daemon=True)
    worker.start()
    return worker


def test_collect_on_main_thread_runs_directly(collect_threads):
    assert gc_policy.collect_garbage() is True
    assert collect_threads == [threading.main_thread().name]


def test_worker_without_interface_keeps_collecting_directly(collect_threads):
    result: list[bool] = []
    _run_in_worker(lambda: result.append(gc_policy.collect_garbage())).join(5)
    assert result == [True]
    assert collect_threads == ["trabalho-r5"]


def test_worker_with_requester_never_collects_in_worker(collect_threads):
    calls: list[float] = []

    def requester(timeout: float) -> bool:
        calls.append(timeout)
        return True

    gc_policy.set_main_thread_requester(requester)
    _run_in_worker(lambda: gc_policy.collect_garbage(timeout=1.5)).join(5)
    assert calls == [1.5]
    assert collect_threads == []


def test_bridge_collects_worker_requests_on_main_thread(qapp, collect_threads):
    bridge = MainThreadGarbageCollector(check_interval_ms=60_000, full_interval_ms=60_000)
    bridge.install()
    try:
        assert not gc.isenabled()
        result: list[bool] = []
        worker = _run_in_worker(lambda: result.append(gc_policy.collect_garbage(timeout=5.0)))
        deadline = time.monotonic() + 5
        while worker.is_alive() and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.005)
        worker.join(1)
    finally:
        bridge.uninstall()
    assert result == [True]
    assert collect_threads == [threading.main_thread().name]


def test_bridge_gives_up_after_timeout_without_collecting_in_worker(qapp, collect_threads):
    bridge = MainThreadGarbageCollector(check_interval_ms=60_000, full_interval_ms=60_000)
    bridge.install()
    try:
        result: list[bool] = []
        # A thread principal não processa eventos: o pedido vence o prazo.
        _run_in_worker(lambda: result.append(gc_policy.collect_garbage(timeout=0.05))).join(5)
    finally:
        bridge.uninstall()
        QCoreApplication.processEvents()  # atende o pedido atrasado, já na thread principal
    assert result == [False]
    assert "trabalho-r5" not in collect_threads


def test_bridge_restores_previous_gc_state(qapp):
    was_enabled = gc.isenabled()
    bridge = MainThreadGarbageCollector()
    bridge.install()
    assert not gc.isenabled()
    assert bridge.installed
    bridge.uninstall()
    assert gc.isenabled() is was_enabled
    assert not bridge.installed


def test_restore_file_retry_uses_main_thread_collection(tmp_path, monkeypatch):
    src = tmp_path / "novo.db"
    dest = tmp_path / "ativo.db"
    src.write_bytes(b"novo")
    dest.write_bytes(b"antigo")
    calls: list[str] = []
    monkeypatch.setattr(restore_module, "collect_garbage", lambda: calls.append("coleta"))
    real_replace = os.replace
    attempts = {"n": 0}

    def flaky_replace(a, b):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise PermissionError("arquivo em uso")
        real_replace(a, b)

    monkeypatch.setattr(restore_module.os, "replace", flaky_replace)
    RestoreCoordinator._replace_file_with_retry(src, dest, delay=0.0, max_delay=0.0)
    assert calls == ["coleta"]
    assert dest.read_bytes() == b"novo"


def test_disconnect_collects_only_after_releasing_state_lock(monkeypatch):
    lock_was_free: list[bool] = []

    def probe_lock() -> None:
        # Tenta o lock de outra thread: se estiver preso, a ponte poderia travar até o prazo.
        result: list[bool] = []

        def try_acquire() -> None:
            acquired = DatabaseManager._state_lock.acquire(blocking=False)
            if acquired:
                DatabaseManager._state_lock.release()
            result.append(acquired)

        probe = threading.Thread(target=try_acquire)
        probe.start()
        probe.join(5)
        lock_was_free.extend(result)

    monkeypatch.setattr(connection_module, "collect_garbage", probe_lock)
    DatabaseManager.disconnect()
    assert lock_was_free == [True]
