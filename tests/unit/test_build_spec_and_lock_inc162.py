# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 162: decisões 5 e 8 do responsável pelo produto (12/12/2026).

* Decisão 5, "Versionar requirements.lock": versões exatas (``pip freeze`` do ``.venv``) versionadas,
  cobrindo toda dependência declarada no ``pyproject.toml`` com versão compatível. Inc 163 ("Adicionar
  hashes", 12/12/2026): cada pacote leva hashes SHA-256, para instalar com ``--require-hashes``.
* Decisão 8, "Versionar cópia limpa": ``COOPERA.spec`` versionado, só com caminhos relativos à pasta
  do próprio arquivo. Desde 27/12/2026 (X-11) é a única receita: ``scripts/build_exe.py`` só a chama.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / "requirements.lock"
SPEC = ROOT / "COOPERA.spec"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^=\s;@]+)$")
HASH = re.compile(r"^--hash=sha256:[0-9a-f]{64}$")


# --- requirements.lock ----------------------------------------------------------------------


def _entries() -> dict[str, tuple[str, list[str]]]:
    """``nome -> (versão, hashes)``; junta as linhas continuadas com barra invertida."""
    logical = re.sub(r"\\[ \t]*\r?\n[ \t]*", " ", LOCK.read_text(encoding="utf-8"))
    entries: dict[str, tuple[str, list[str]]] = {}
    for raw_line in logical.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        first, *options = line.split()
        match = PIN.match(first)
        assert match, f"linha fora do formato nome==versão: {line!r}"
        for option in options:
            assert HASH.match(option), f"opção inesperada em {first}: {option!r}"
        name = canonicalize_name(match.group(1))
        assert name not in entries, f"pacote repetido: {name}"
        entries[name] = (match.group(2), options)
    return entries


def _pins() -> dict[str, str]:
    return {name: version for name, (version, _hashes) in _entries().items()}


def test_every_pinned_package_carries_sha256_hashes():
    entries = _entries()
    assert entries
    for name, (_version, hashes) in entries.items():
        assert hashes, f"{name} sem hash"
        assert len(set(hashes)) == len(hashes), f"{name} com hash repetido"


def test_lock_pins_every_line_exactly_and_has_no_local_paths():
    text = LOCK.read_text(encoding="utf-8")
    assert "-e " not in text and "file://" not in text and " @ " not in text
    pins = _pins()
    assert "coopera" not in pins, "o próprio projeto não entra no lock"
    assert len(pins) >= 10


def test_lock_covers_every_declared_dependency_with_a_compatible_version():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = list(project["dependencies"])
    for extra in project.get("optional-dependencies", {}).values():
        declared += extra
    pins = _pins()
    for spec in declared:
        requirement = Requirement(spec)
        name = canonicalize_name(requirement.name)
        assert name in pins, f"{requirement.name} declarado no pyproject e ausente do lock"
        assert requirement.specifier.contains(pins[name], prereleases=True), (spec, pins[name])


def test_lock_says_how_it_was_generated():
    header = LOCK.read_text(encoding="utf-8").splitlines()[:6]
    assert any("pip freeze" in line for line in header)
    assert any("Python 3." in line for line in header)
    assert any("--generate-hashes" in line for line in header)
    assert any("--require-hashes" in line for line in header)


# --- COOPERA.spec ---------------------------------------------------------------------------


def test_spec_is_versioned_not_ignored():
    rules = [line.strip() for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()]
    assert "*.spec" in rules and "!COOPERA.spec" in rules
    assert rules.index("!COOPERA.spec") > rules.index("*.spec")


def test_spec_has_no_absolute_or_user_paths():
    text = SPEC.read_text(encoding="utf-8")
    assert not re.search(r"[A-Za-z]:[\\/]", text), "caminho com letra de unidade"
    for fragment in ("/Users/", "\\Users\\", "CooperaQA", "OneDrive", "/home/"):
        assert fragment not in text, fragment
    assert "SPECPATH" in text


class _Captured:
    def __init__(self):
        self.calls: dict[str, dict] = {}

    def factory(self, kind: str):
        def make(*args, **kwargs):
            self.calls[kind] = {"args": args, **kwargs}
            return type(kind, (), {"pure": [], "scripts": [], "binaries": [], "datas": []})()
        return make


def _run_spec(monkeypatch) -> dict[str, dict]:
    """Executa o spec como o PyInstaller; ambiente igual ao lock e sem apagar caches (Inc 187)."""
    import importlib.metadata
    import shutil

    lock = (ROOT / "requirements.lock").read_text(encoding="utf-8")
    pins = {n.lower(): v for n, v in re.findall(r"^([A-Za-z0-9_.\-]+)==([^\s\\;]+)", lock, re.MULTILINE)}
    monkeypatch.setattr(importlib.metadata, "version", lambda name: pins[name.lower()])
    monkeypatch.setattr(shutil, "rmtree", lambda *a, **k: None)
    captured = _Captured()
    namespace = {"SPECPATH": str(ROOT), "__file__": str(SPEC)}
    for kind in ("Analysis", "PYZ", "EXE", "COLLECT"):
        namespace[kind] = captured.factory(kind)
    exec(compile(SPEC.read_text(encoding="utf-8"), str(SPEC), "exec"), namespace)  # noqa: S102
    return captured.calls


def _build_exe_command(monkeypatch) -> list[str]:
    """Comando que ``scripts/build_exe.py`` montaria, sem rodar o PyInstaller nem regravar licenças."""
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    sys.modules.pop("build_exe", None)
    import build_exe

    # O comando não depende do que está instalado aqui: a conferência do ambiente tem testes próprios (inc170).
    pins = dict(build_exe._PIN.findall((ROOT / build_exe.LOCK_FILE).read_text(encoding="utf-8")))
    monkeypatch.setattr(build_exe, "_installed_version", pins.get)
    monkeypatch.setattr(build_exe, "generate_third_party_licenses", lambda path: Path(path))
    monkeypatch.setattr(build_exe.package_contents, "problems", lambda _internal: [])  # não há pasta montada
    commands: list[list[str]] = []

    class _Done:
        returncode = 0

    monkeypatch.setattr(build_exe.subprocess, "run", lambda cmd, **kw: commands.append(cmd) or _Done())
    build_exe.build()
    (cmd,) = commands
    return [str(part) for part in cmd]


def test_build_always_compiles_from_scratch(monkeypatch):
    # Achado de 26/12/2026: sem --clean, o PyInstaller pôs no executável o código compilado no dia anterior.
    assert "--clean" in _build_exe_command(monkeypatch)


def test_build_runs_the_versioned_recipe_and_nothing_else(monkeypatch):
    command = _build_exe_command(monkeypatch)
    assert command[1:] == ["-m", "PyInstaller", "--noconfirm", "--clean", str(SPEC)]


def test_spec_builds_one_folder_without_console(monkeypatch):
    calls = _run_spec(monkeypatch)
    analysis, exe, collect = calls["Analysis"], calls["EXE"], calls["COLLECT"]
    src = ROOT / "src"
    assert [Path(p) for p in analysis["args"][0]] == [src / "coopera" / "main.py"]
    assert [Path(p) for p in analysis["pathex"]] == [src]
    assert exe["name"] == collect["name"] == "Nexotiva"
    assert exe["console"] is False and exe["exclude_binaries"] is True
    assert {Path(source).name for source, dest in analysis["datas"] if dest == "LICENSES"} == {
        "LGPL-3.0.txt", "GPL-3.0.txt", "OFL-1.1-Montserrat.txt", "THIRD_PARTY.txt",
    }
    assert {Path(source).name for source, dest in analysis["datas"] if dest == "."} == {"alembic.ini", "LICENSE", "NOTICE"}
    folders = {dest: Path(source) for source, dest in analysis["datas"] if dest not in (".", "LICENSES")}
    assert folders == {
        "coopera/infrastructure/database/migrations": src / "coopera" / "infrastructure" / "database" / "migrations",
        "coopera/presentation/assets": src / "coopera" / "presentation" / "assets",
    }
    assert set(analysis["hiddenimports"]) == {
        "PySide6.QtSvg", "rfc8785", "openpyxl", "logging.config", "logging.handlers",
    }
    assert Path(exe["icon"]) == src / "coopera" / "presentation" / "assets" / "brand" / "nexotiva_app.ico"
    assert exe["upx"] is False and collect["upx"] is False  # as DLLs vão como vieram


def test_spec_data_sources_exist(monkeypatch):
    calls = _run_spec(monkeypatch)
    for source, _dest in calls["Analysis"]["datas"]:
        if Path(source).name == "THIRD_PARTY.txt":
            continue  # gerado no build
        assert Path(source).exists(), source
    assert Path(calls["EXE"]["icon"]).is_file()
