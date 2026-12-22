# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 175 — Semgrep bloqueante, com exceções só onde a triagem provou falso positivo.

Decisão do responsável (13/12/2026, "Sim, bloqueante"). Triagem da CI #58: os 8 achados eram
falsos positivos. O SQL da varredura numérica foi reescrito sem f-string; as migrações já
aplicadas e o executor de testes ficaram como estão, cada um com ``# nosemgrep: <regra>``
(regra com o nome completo, como o Semgrep exige) e o motivo logo acima.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.test_ci_lock_docs_inc164 import _job, _run_lines

ROOT = Path(__file__).resolve().parents[2]
SCANNED = ("src", "scripts")  # as mesmas pastas que a CI entrega ao Semgrep
SQL_TEXT = "python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text"
SUBPROCESS = (
    "python.lang.security.audit.dangerous-subprocess-use-tainted-env-args"
    ".dangerous-subprocess-use-tainted-env-args"
)
MIGRATIONS = "src/coopera/infrastructure/database/migrations/versions"
# Exceções aceitas na triagem de 13/12/2026: arquivo -> (regra, quantidade).
TRIAGED = {
    f"{MIGRATIONS}/009_performance_indexes_and_cpf_uniqueness.py": (SQL_TEXT, 4),
    f"{MIGRATIONS}/020_cooperative_state_and_pairing_method.py": (SQL_TEXT, 2),
    "scripts/run_synthetic_tests.py": (SUBPROCESS, 1),
}
NOSEMGREP = re.compile(r"#\s*nosemgrep\b(?P<rest>.*)$")


def _nosemgrep_lines() -> list[tuple[str, int, list[str]]]:
    found = []
    for folder in SCANNED:
        for path in sorted((ROOT / folder).rglob("*.py")):
            lines = path.read_text(encoding="utf-8").splitlines()
            for index, line in enumerate(lines):
                if "nosemgrep" in line:
                    found.append((path.relative_to(ROOT).as_posix(), index, lines))
    return found


def test_semgrep_blocks_the_ci():
    commands = _run_lines(_job("secrets-extra-sast"))
    start = commands.index("semgrep scan")
    scan = commands[start : commands.index(" src scripts", start)]  # o comando inteiro do Semgrep
    assert " --error " in f"{scan} "
    assert "DECISÃO PENDENTE" not in _job("secrets-extra-sast")


def test_every_exception_names_one_full_rule_and_has_its_reason_right_above():
    for rel, index, lines in _nosemgrep_lines():
        where = f"{rel}:{index + 1}"
        rest = NOSEMGREP.search(lines[index]).group("rest")
        # Uma regra só, com o namespace completo (sem ela, o comentário calaria todas as regras).
        assert re.fullmatch(r":\s*[a-z0-9_-]+(\.[a-z0-9_-]+){2,}\s*", rest), where
        # Só em linha própria: no fim da linha anterior ao achado o Semgrep ignora o comentário
        # (CI #60: o do executor de testes não valeu). Vale para a linha seguinte, que é código.
        assert lines[index].strip().startswith("# nosemgrep"), f"{where}: use linha própria"
        above = index - 1
        assert lines[above].strip().startswith("# Semgrep:"), where
        assert len(lines[above].split()) >= 6, f"{where}: motivo curto demais"
        following = lines[index + 1].strip()
        assert following and not following.startswith("#"), where


def test_exceptions_are_exactly_the_triaged_ones():
    counted: dict[str, tuple[str, int]] = {}
    for rel, index, lines in _nosemgrep_lines():
        rule = NOSEMGREP.search(lines[index]).group("rest").strip(": ").strip()
        previous_rule, total = counted.get(rel, (rule, 0))
        assert previous_rule == rule, rel
        counted[rel] = (rule, total + 1)
    assert counted == TRIAGED


def test_numeric_scan_builds_no_sql_by_hand():
    source = (ROOT / "src/coopera/application/numeric_integrity.py").read_text(encoding="utf-8")
    assert not re.search(r"text\(\s*f[\"']", source)
    assert not re.search(r"f[\"']\s*SELECT", source)
    assert "nosemgrep" not in source and "noqa: S608" not in source
