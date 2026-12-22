# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes reais de concorrência entre processos do sistema operacional (sem duplos).

Valida o comportamento real do lock de arquivo entre processos (`CrossProcessDatabaseLock`
via Win32 `LockFileEx`) e a integridade do SQLite WAL sob gravações concorrentes de
processos independentes em diretório temporário isolado.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from coopera.domain.backup_exceptions import DatabaseUnderMaintenanceError
from coopera.infrastructure.database.connection import CrossProcessDatabaseLock

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC_ROOT = _REPO_ROOT / "src"


def _subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{_SRC_ROOT}{os.pathsep}{existing}" if existing else str(_SRC_ROOT)
    return env


def test_real_os_exclusive_lock_blocks_peer_process_fail_closed(tmp_path: Path):
    """Processo filho com lock exclusivo bloqueia outro processo com DatabaseUnderMaintenanceError."""
    db_path = tmp_path / "mp_lock.db"
    db_path.write_bytes(b"")
    ready_file = tmp_path / "lock_ready.flag"
    release_file = tmp_path / "lock_release.flag"

    holder_script = textwrap.dedent(
        """
        import sys, time
        from pathlib import Path
        from coopera.infrastructure.database.connection import CrossProcessDatabaseLock

        db_path = Path(sys.argv[1])
        ready_file = Path(sys.argv[2])
        release_file = Path(sys.argv[3])

        lock = CrossProcessDatabaseLock(db_path, exclusive=True)
        lock.acquire()
        try:
            ready_file.write_text("LOCKED", encoding="utf-8")
            deadline = time.monotonic() + 15.0
            while not release_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
        finally:
            lock.release()
        """
    )

    proc = subprocess.Popen(
        [sys.executable, "-c", holder_script, str(db_path), str(ready_file), str(release_file)],
        env=_subprocess_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # Aguarda o processo filho adquirir o lock exclusivo real do SO
        import time

        deadline = time.monotonic() + 10.0
        while not ready_file.exists() and time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=5)
                pytest.fail(f"Processo detentor encerrou prematuramente: rc={proc.returncode}, out={out}, err={err}")
            time.sleep(0.05)
        assert ready_file.exists(), "Processo filho não sinalizou aquisição do lock exclusivo."

        # Outro processo (este processo) deve falhar fechado ao tentar adquirir lock compartilhado
        peer_lock = CrossProcessDatabaseLock(db_path, exclusive=False)
        with pytest.raises(DatabaseUnderMaintenanceError):
            peer_lock.acquire()
    finally:
        release_file.write_text("GO", encoding="utf-8")
        out, err = proc.communicate(timeout=10)
        assert proc.returncode == 0, f"Processo detentor falhou ao liberar lock: out={out}, err={err}"

    # Após liberação pelo processo filho, este processo adquire normalmente
    peer_lock_after = CrossProcessDatabaseLock(db_path, exclusive=False)
    peer_lock_after.acquire()
    peer_lock_after.release()


def test_real_os_concurrent_sqlite_wal_writers_preserve_integrity(tmp_path: Path):
    """Dois processos reais gravando concorrentemente em SQLite WAL mantêm integridade total."""
    db_path = tmp_path / "mp_wal.db"
    init_conn = sqlite3.connect(str(db_path))
    init_conn.execute("PRAGMA journal_mode=WAL;")
    init_conn.execute("PRAGMA foreign_keys=ON;")
    init_conn.execute(
        "CREATE TABLE mp_events (id INTEGER PRIMARY KEY AUTOINCREMENT, worker TEXT NOT NULL, seq INTEGER NOT NULL);"
    )
    init_conn.commit()
    init_conn.close()

    writer_script = textwrap.dedent(
        """
        import sqlite3, sys
        db_path, worker, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
        conn = sqlite3.connect(db_path, timeout=15.0, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute("PRAGMA journal_mode=WAL;")
        for i in range(count):
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute("INSERT INTO mp_events (worker, seq) VALUES (?, ?);", (worker, i))
            conn.execute("COMMIT;")
        conn.close()
        """
    )

    p1 = subprocess.Popen(
        [sys.executable, "-c", writer_script, str(db_path), "worker_a", "40"],
        env=_subprocess_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    p2 = subprocess.Popen(
        [sys.executable, "-c", writer_script, str(db_path), "worker_b", "40"],
        env=_subprocess_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out1, err1 = p1.communicate(timeout=30)
    out2, err2 = p2.communicate(timeout=30)
    assert p1.returncode == 0, f"worker_a falhou: {out1} {err1}"
    assert p2.returncode == 0, f"worker_b falhou: {out2} {err2}"

    check = sqlite3.connect(str(db_path))
    total = check.execute("SELECT COUNT(*) FROM mp_events;").fetchone()[0]
    integrity = check.execute("PRAGMA integrity_check;").fetchall()
    fk_errors = check.execute("PRAGMA foreign_key_check;").fetchall()
    check.close()

    assert total == 80
    assert integrity == [("ok",)]
    assert fk_errors == []
