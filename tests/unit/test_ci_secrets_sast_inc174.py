# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 174 — CI com varredura de segredos (Gitleaks) e uma SAST extra (Semgrep).

Decisão do responsável pelo produto (13/12/2026, "Ferramentas na CI (D)"): o repositório continua
privado, sem CodeQL; a CI ganha ferramentas abertas, travadas por versão e hash, num job Linux.
O Gitleaks varre todo o histórico e bloqueia; o Semgrep começa só como relatório.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from tests.unit.test_ci_lock_docs_inc164 import _job, _run_lines

ROOT = Path(__file__).resolve().parents[2]
GITLEAKS_CONFIG = ROOT / ".gitleaks.toml"
JOB = "secrets-extra-sast"


def _secrets_job() -> str:
    return _job(JOB)


def test_job_runs_on_linux_with_the_full_history_and_no_stored_token():
    job = _secrets_job()
    assert "runs-on: ubuntu-latest" in job
    assert "fetch-depth: 0" in job  # todo o histórico: segredo apagado continua nos commits antigos
    assert "persist-credentials: false" in job
    assert "timeout-minutes:" in job


def test_gitleaks_is_pinned_and_checked_by_sha256_before_use():
    job = _secrets_job()
    assert re.search(r'GITLEAKS_VERSION: "\d+\.\d+\.\d+"', job)
    assert re.search(r'GITLEAKS_SHA256: "[0-9a-f]{64}"', job)
    commands = _run_lines(job)
    check = commands.index("sha256sum -c -")
    assert commands.index("curl -sSfL") < check < commands.index("tar -xzf")


def test_gitleaks_scans_history_redacted_and_fails_on_findings():
    commands = _run_lines(_secrets_job())
    line = next(item for item in commands.splitlines() if re.search(r'gitleaks"? git ', item))
    for flag in ("--config .gitleaks.toml", "--redact", "--exit-code 1"):
        assert flag in line, flag
    assert "|| true" not in line


def test_semgrep_image_is_pinned_by_digest_and_metrics_are_off():
    job = _secrets_job()
    assert re.search(r'SEMGREP_IMAGE: "semgrep/semgrep@sha256:[0-9a-f]{64}"', job)
    commands = _run_lines(job)
    assert "semgrep scan" in commands
    assert "--metrics off" in commands
    assert "--sarif-output=" in commands
    assert "upload-artifact@" in job
    # Desde o Inc 175 o Semgrep bloqueia: ver tests/unit/test_semgrep_blocking_inc175.py.


def test_gitleaks_exception_is_narrow():
    config = tomllib.loads(GITLEAKS_CONFIG.read_text(encoding="utf-8"))
    assert config["extend"]["useDefault"] is True
    assert "allowlist" not in config  # nenhuma exceção global
    allowlists = config["allowlists"]
    assert len(allowlists) == 1
    only = allowlists[0]
    assert only["targetRules"] == ["generic-api-key"]
    assert only["paths"] == ["^tests/"]
    # R5-10 (21/12/2026): caminho E valor; um segredo genérico qualquer em tests/ é acusado.
    assert only["condition"] == "AND"
    assert only["regexTarget"] == "secret"
    regexes = [re.compile(r) for r in only["regexes"]]
    assert all(r.pattern.startswith("^") and r.pattern.endswith("$") for r in regexes)
    assert any(r.search("senha-temp-12345") for r in regexes)
    assert not any(r.search("Zx9Qw7Rt5Yu3Io1Pa8Sd6Fg4Hj2Kl0Mn") for r in regexes)
    assert set(only) <= {"description", "targetRules", "paths", "condition", "regexTarget", "regexes"}


def test_every_action_in_the_new_job_is_pinned_by_commit_sha():
    for line in _secrets_job().splitlines():
        if "uses:" in line:
            assert re.search(r"@[0-9a-f]{40}\b", line), line.strip()
