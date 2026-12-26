# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 170 — build pelo lock (N05 do segundo agente).

O build confere o ambiente contra o ``requirements.lock`` antes do PyInstaller, e o README instala pelo
lock com hashes.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# --- N05: build pelo lock ------------------------------------------------------------------------


@pytest.fixture
def build_module(monkeypatch):
    stub = types.ModuleType("generate_third_party_licenses")
    stub.generate_third_party_licenses = lambda *_a, **_k: None
    monkeypatch.setitem(sys.modules, "generate_third_party_licenses", stub)
    spec = importlib.util.spec_from_file_location("build_exe_inc170", ROOT / "scripts" / "build_exe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LOCK = "pyinstaller==6.22.3 \\\n    --hash=sha256:aa\nPySide6==6.11.0 \\\n    --hash=sha256:bb\n# pip==26.0\n"


def test_lock_check_lists_missing_and_divergent_packages(build_module):
    installed = {"pyinstaller": "6.0.0"}
    problems = build_module.locked_environment_problems(LOCK, installed.get)
    assert problems == [
        "pyinstaller: instalado 6.0.0, travado em 6.22.3",
        "PySide6: não instalado (travado em 6.11.0)",
    ]
    assert build_module.locked_environment_problems(LOCK, {"pyinstaller": "6.22.3", "PySide6": "6.11.0"}.get) == []
    assert build_module.locked_environment_problems("# vazio\n", {}.get) == ["requirements.lock sem versões travadas"]


def test_real_lock_pins_pyinstaller_and_matches_itself(build_module):
    text = (ROOT / "requirements.lock").read_text(encoding="utf-8")
    pins = dict(build_module._PIN.findall(text))
    assert "pyinstaller" in pins and "pyside6" in {n.lower() for n in pins}
    assert build_module.locked_environment_problems(text, pins.get) == []


def test_build_stops_before_pyinstaller_when_environment_differs(build_module, monkeypatch):
    calls = []
    monkeypatch.setattr(build_module, "_installed_version", lambda _name: "0.0")
    monkeypatch.setattr(build_module.subprocess, "run", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(build_module, "generate_third_party_licenses", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(build_module.shutil, "rmtree", lambda *a, **k: calls.append(a))
    with pytest.raises(SystemExit) as stop:
        build_module.build()
    assert stop.value.code == 1 and calls == []


def test_documented_ways_to_build_never_reuse_old_code_nor_leave_the_lock():
    spec = (ROOT / "COOPERA.spec").read_text(encoding="utf-8")
    usage = [line for line in spec.splitlines() if "-m PyInstaller" in line]
    assert usage and all("--clean" in line for line in usage)
    guide = (ROOT / "docs" / "development.md").read_text(encoding="utf-8")
    assert "pip install pyinstaller" not in guide
    assert "-m pip install --require-hashes -r requirements.lock" in guide


def test_readme_builds_from_the_lock_with_hashes():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme[readme.index("## Empacotamento Windows"):]
    section = section[: section.index("\n## ", 4)] if "\n## " in section[4:] else section
    assert "pip install pyinstaller" not in readme
    assert "-m pip install --require-hashes -r requirements.lock" in section
    assert "requirements.lock" in section and "build_exe.py" in section
