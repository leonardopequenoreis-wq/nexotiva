# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 178 — a SCA da CI audita as versões exatas do lock (C-10 da rodada 4 de auditoria).

Antes, o ``pip-audit`` recebia as faixas ``>=`` do ``pyproject.toml`` e resolvia as versões mais novas
do PyPI. O executável empacota as versões do ``requirements.lock``; uma falha publicada para uma delas
passava com a CI verde. Agora o ``pip-audit`` lê o lock, com hashes, sem resolver nada de novo.
"""

from __future__ import annotations

import re

from tests.unit.test_ci_lock_docs_inc164 import ROOT, _job, _locked_versions, _run_lines

JOB = "lint-sast-sca"


def _audit_commands() -> list[str]:
    # Só as chamadas da ferramenta; o nome do job também cita "pip-audit".
    return [
        line
        for line in _run_lines(_job(JOB)).splitlines()
        if re.search(r"-m pip_audit\b|^\s*(run:\s*)?pip-audit\b", line)
    ]


def test_pip_audit_reads_the_hashed_lock_without_resolving():
    commands = _audit_commands()
    # Duas bases: o mako 1.4.1 tinha um aviso na OSV e nenhum na do PyPI, e a CI ficava verde.
    assert ["--vulnerability-service osv" in command for command in commands] == [False, True], commands
    for command in commands:
        assert re.search(r"--requirement requirements\.lock\s*$", command), command
        for flag in ("--strict", "--disable-pip", "--require-hashes"):
            assert flag in command, flag


def test_declared_minimum_of_cryptography_has_no_known_vulnerability():
    # Abaixo da 50.0.0 há avisos publicados. O mínimo vale para quem instala sem o lock, e é ele que o
    # Scorecard avalia.
    for name in ("pyproject.toml", "requirements.txt"):
        minimum = re.search(r"cryptography>=(\d+)\.", (ROOT / name).read_text(encoding="utf-8"))
        assert minimum is not None and int(minimum.group(1)) >= 50, name


def test_pip_audit_no_longer_audits_the_pyproject_ranges():
    commands = _run_lines(_job(JOB))
    assert "pyproject.toml" not in commands
    assert "tomllib" not in commands
    assert "coopera-runtime.txt" not in commands


def test_the_audited_lock_pins_every_package_with_a_hash():
    # --disable-pip só é aceito com arquivo de requisitos todo fixado e com hash.
    from tests.unit.test_ci_lock_docs_inc164 import LOCK

    text = LOCK.read_text(encoding="utf-8")
    blocks = re.split(r"\n(?=[A-Za-z0-9])", text.split("\n\n", 1)[1].strip())
    assert len(blocks) == len(_locked_versions()) >= 60
    for block in blocks:
        assert re.match(r"^[A-Za-z0-9_.\-]+==\S+ \\", block), block.splitlines()[0]
        assert "--hash=sha256:" in block, block.splitlines()[0]
