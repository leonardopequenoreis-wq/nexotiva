# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
from unittest.mock import Mock

import pytest

from tests.experimental_trace_preflight import run_preflight, verify_controls


def test_preflight_exports_only_after_confirmed_termination(tmp_path):
    events = []
    backend = Mock()
    backend.create_local_dir.return_value = Path("C:/local-session")
    backend.start.return_value = object()
    backend.ready.return_value = True
    backend.workload.side_effect = lambda: events.append("workload") or {"pid": 42}
    backend.stop.side_effect = lambda _: events.append("stop") or True
    backend.export.side_effect = lambda _: events.append("export") or True
    backend.copy_evidence.side_effect = lambda _: events.append("copy")
    result = run_preflight(backend, session_id="session", out=tmp_path)
    assert events == ["workload", "stop", "export", "copy"]
    assert result["status"] == "EXPORTED_UNVERIFIED"


def test_preflight_refuses_export_when_stop_is_unconfirmed(tmp_path):
    backend = Mock()
    backend.create_local_dir.return_value = Path("C:/local-session")
    backend.start.return_value = object()
    backend.ready.return_value = True
    backend.stop.return_value = False
    with pytest.raises(RuntimeError, match="término"):
        run_preflight(backend, session_id="session", out=tmp_path)
    backend.export.assert_not_called()
    backend.copy_evidence.assert_not_called()


def test_preflight_stops_capture_even_if_workload_fails(tmp_path):
    backend = Mock()
    backend.create_local_dir.return_value = Path("C:/local-session")
    backend.start.return_value = object()
    backend.ready.return_value = True
    backend.workload.side_effect = ValueError("workload")
    backend.stop.return_value = True
    with pytest.raises(ValueError, match="workload"):
        run_preflight(backend, session_id="session", out=tmp_path)
    backend.stop.assert_called_once()


def test_preflight_stops_if_readiness_fails(tmp_path):
    backend = Mock()
    backend.create_local_dir.return_value = Path("C:/local-session")
    backend.start.return_value = object()
    backend.ready.return_value = False
    backend.stop.return_value = True
    with pytest.raises(RuntimeError, match="Inicialização"):
        run_preflight(backend, session_id="session", out=tmp_path)
    backend.stop.assert_called_once()
    backend.export.assert_not_called()


def test_csv_requires_all_controls_from_measured_pid(tmp_path):
    csv_path = tmp_path / "capture.csv"
    csv_path.write_text(
        "PID,Operation,Path,Result\n"
        "42,CreateFile,C:\\pkg\\python.exe,SUCCESS\n"
        "42,CreateFile,C:\\pkg\\missing_unique,NAME NOT FOUND\n"
        "42,RegOpenKey,HKU\\x\\Software,SUCCESS\n"
        "99,RegOpenKey,HKU\\x\\Software\\missing_unique,NAME NOT FOUND\n",
        encoding="utf-8",
    )
    found = verify_controls(csv_path, {"pid": 42, "marker": "missing_unique"})
    assert found == {"file_exists": True, "file_missing": True, "registry_exists": True, "registry_missing": False}
