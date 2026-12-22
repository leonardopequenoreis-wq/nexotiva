# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 176 — ações do GitHub fixadas por hash, com a versão exata ao lado, iguais em todo workflow.

Decisão do responsável (13/12/2026, "Aplicar como Inc 176"): as atualizações do Dependabot
(PR #8: actions/checkout 7.0.1; PR #10: actions/setup-python 7.1.0) entram pelo fluxo normal.
Os hashes foram conferidos contra as tags oficiais (git ls-remote).
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
USES = re.compile(r"^\s*-?\s*uses:\s*(?P<action>[^@\s]+)@(?P<ref>\S+)(?P<rest>.*)$")
EXPECTED = {
    "actions/checkout": ("3d3c42e5aac5ba805825da76410c181273ba90b1", "v7.0.1"),
    "actions/setup-python": ("6d4fd22b20465ccc0f7354476588e8df7c9ca0e0", "v7.1.0"),
}


def _uses() -> list[tuple[str, str, str, str]]:
    found = []
    for path in WORKFLOWS:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            match = USES.match(line)
            if match:
                found.append(
                    (f"{path.name}:{number}", match["action"], match["ref"], match["rest"])
                )
    return found


def test_every_action_is_pinned_by_sha_with_its_exact_version_alongside():
    assert _uses()
    for where, _action, ref, rest in _uses():
        assert re.fullmatch(r"[0-9a-f]{40}", ref), f"{where}: fixe pelo hash completo"
        # Versão exata (vX.Y.Z), como o Dependabot escreve: "# v6" não diz qual hash é qual.
        assert re.fullmatch(r"\s+# v\d+\.\d+\.\d+\s*", rest), f"{where}: comentário {rest!r}"


def test_each_action_uses_one_single_pin_in_every_workflow():
    pins: dict[str, set[str]] = {}
    for _where, action, ref, rest in _uses():
        pins.setdefault(action, set()).add(f"{ref}{rest.strip()}")
    assert {action: len(refs) for action, refs in pins.items()} == dict.fromkeys(pins, 1)


def test_checkout_and_setup_python_are_the_reviewed_versions():
    for where, action, ref, rest in _uses():
        if action in EXPECTED:
            sha, version = EXPECTED[action]
            assert (ref, rest.strip()) == (sha, f"# {version}"), where
