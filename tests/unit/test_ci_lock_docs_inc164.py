# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 164 — CI verde: a CI instala pelo lock com hashes, a integração cabe no tempo,
o Bandit não tem achado sem justificativa e licenças/documentação batem com o produto."""

from __future__ import annotations

import importlib.util
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "security-checks.yml"
LOCK = ROOT / "requirements.lock"
MIGRATIONS = ROOT / "src" / "coopera" / "infrastructure" / "database" / "migrations" / "versions"


def _workflow() -> str:
    return WORKFLOW.read_text(encoding="utf-8").replace("\r\n", "\n")


def _job(name: str) -> str:
    text = _workflow()
    start = text.index(f"\n  {name}:\n")
    nxt = re.search(r"\n  [a-z][a-z0-9-]*:\n", text[start + 1 :])
    return text[start : start + 1 + nxt.start()] if nxt else text[start:]


def _run_lines(job: str) -> str:
    """Só as linhas de comando, sem os comentários do YAML."""
    return "\n".join(line for line in job.splitlines() if not line.strip().startswith("#"))


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _locked_versions() -> dict[str, str]:
    text = LOCK.read_text(encoding="utf-8")
    return {_norm(n): v for n, v in re.findall(r"^([A-Za-z0-9_.\-]+)==([^\s\\]+)", text, re.MULTILINE)}


# --- CI ------------------------------------------------------------------------------------


def test_both_ci_jobs_install_exactly_the_hashed_lock():
    for job_name in ("lint-sast-sca", "synthetic-tests"):
        commands = _run_lines(_job(job_name))
        assert "--require-hashes -r requirements.lock" in commands, job_name
        # Nenhuma instalação que resolva versões por conta própria (pegaria a mais nova permitida).
        for line in commands.splitlines():
            if "pip install" in line and "--require-hashes" not in line:
                assert line.rstrip().endswith("pip install --no-deps --no-build-isolation ."), (
                    f"{job_name}: instalação fora do lock: {line.strip()}"
                )


def test_the_project_itself_is_installed_without_resolving_dependencies():
    commands = _run_lines(_job("synthetic-tests"))
    # Sem isolamento de build: o setuptools usado também vem do lock, nada é baixado sem trava.
    assert re.search(r"pip install --no-deps --no-build-isolation \.\s*$", commands, re.MULTILINE)
    lock_at = commands.index("--require-hashes -r requirements.lock")
    assert lock_at < commands.index("--no-deps --no-build-isolation ."), "o lock precisa vir antes"


def test_integration_job_has_time_to_finish_on_the_hosted_runner():
    job = _job("synthetic-tests")
    minutes = int(re.search(r"timeout-minutes:\s*(\d+)", job).group(1))
    # Localmente a suíte inteira leva ~37 min; no runner a integração passou de 20 min (CI #44/#45).
    assert minutes >= 60


def test_lint_tools_come_from_the_lock():
    locked = _locked_versions()
    for tool in ("ruff", "bandit", "pip-audit"):
        assert tool in locked, f"{tool} precisa estar travado no requirements.lock"
    assert "pip install ruff bandit pip-audit" not in _workflow()


# --- Bandit B608 ---------------------------------------------------------------------------


def test_every_interpolated_sql_in_migrations_is_justified_for_bandit():
    offenders: list[str] = []
    for path in sorted(MIGRATIONS.glob("*.py")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"op\.execute\(f[\"']", line) and "# nosec B608" not in line:
                offenders.append(f"{path.name}:{number}")
    assert offenders == []


def test_every_bandit_exception_in_migrations_has_its_reason_right_above():
    justified = 0
    for path in sorted(MIGRATIONS.glob("*.py")):
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if "# nosec B608" not in line:
                continue
            block: list[str] = []
            above = index - 1
            while above >= 0 and lines[above].strip().startswith("#"):
                block.insert(0, lines[above])
                above -= 1
            assert "constantes deste arquivo" in " ".join(block), f"{path.name}:{index + 1}"
            justified += 1
    assert justified == 2  # as duas reconstruções da migração 020


# --- Licenças ------------------------------------------------------------------------------


def test_third_party_notice_lists_every_runtime_package_at_the_locked_version():
    spec = importlib.util.spec_from_file_location(
        "gen_tp_inc164", ROOT / "scripts" / "generate_third_party_licenses.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    notice = (ROOT / "LICENSES" / "THIRD_PARTY.txt").read_text(encoding="utf-8")
    listed = {_norm(n): v for n, v in re.findall(r"^  - (\S+) (\S+) \|", notice, re.MULTILINE)}
    locked = _locked_versions()
    for package in module.RUNTIME_PACKAGES:
        key = _norm(package)
        assert key in listed, f"{package} ausente do THIRD_PARTY.txt"
        assert listed[key] == locked[key], f"{package}: aviso {listed[key]} x lock {locked[key]}"


def test_third_party_notice_names_the_python_of_the_lock():
    lock_python = re.search(r"Python (3\.\d+\.\d+)", LOCK.read_text(encoding="utf-8")).group(1)
    notice = (ROOT / "LICENSES" / "THIRD_PARTY.txt").read_text(encoding="utf-8")
    assert f"  - CPython {lock_python} | PSF-2.0" in notice


# --- Documentação --------------------------------------------------------------------------


def _current_schema() -> str:
    config = (ROOT / "src" / "coopera" / "config.py").read_text(encoding="utf-8")
    return re.findall(r'schema_version: str = "(\d{3}_[a-z_]+)"', config)[-1]


def test_readme_build_and_upgrade_instructions_match_the_product():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "dist/COOPERA/" not in readme and "dist/Nexotiva/" in readme
    assert "release-0.9.1" not in readme
    assert "(`011_receiving`)" not in readme
    assert f"`{_current_schema()}`" in readme


def test_roadmap_marks_the_current_version():
    roadmap = (ROOT / "docs" / "roadmap.md").read_text(encoding="utf-8")
    assert "VERSÃO 0.1 — Fundação e Fluxos Centrais (Atual)" not in roadmap
    current = re.findall(r"^### \[x\] VERSÃO ([\d.]+) .*\(Atual\)$", roadmap, re.MULTILINE)
    assert current == [tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]]
