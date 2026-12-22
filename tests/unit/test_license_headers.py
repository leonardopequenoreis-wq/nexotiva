# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Todo arquivo-fonte declara o detentor dos direitos autorais e a licença (OpenSSF, nível ouro).

Critérios ``copyright_per_file`` e ``license_per_file``. O detentor pode ser outra pessoa que
contribuiu, ou "Nexotiva contributors"; a licença é sempre a Apache-2.0 do projeto. Os dois avisos
podem vir numa linha só, como nos scripts curtos do sandbox, limitados a 10 linhas.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE_DIRS = ("src", "tests", "scripts", "fuzz", ".github")
SOURCE_SUFFIXES = {".py", ".ps1", ".mako", ".yml", ".yaml"}
ROOT_FILES = ("COOPERA.spec", "alembic.ini", "pyproject.toml")

COPYRIGHT = re.compile(r"^# Copyright \d{4}(-\d{4})? (?!SPDX-)\S.*$", re.MULTILINE)
LICENSE = re.compile(r"^# (?:Copyright .*\S )?SPDX-License-Identifier: Apache-2\.0$", re.MULTILINE)


def _source_files() -> list[Path]:
    found = [
        path
        for folder in SOURCE_DIRS
        for path in (REPO_ROOT / folder).rglob("*")
        if path.suffix in SOURCE_SUFFIXES and path.is_file() and "__pycache__" not in path.parts
    ]
    return found + [REPO_ROOT / name for name in ROOT_FILES]


def _has_header(text: str) -> bool:
    top = "\n".join(text.splitlines()[:6])
    return bool(COPYRIGHT.search(top) and LICENSE.search(top))


def test_every_source_file_declares_copyright_and_license():
    files = _source_files()
    assert len(files) > 600  # a busca encontrou mesmo o repositório

    missing = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in files
        if not _has_header(path.read_text(encoding="utf-8-sig"))
    ]
    assert missing == [], (
        "Inclua no topo do arquivo:\n# Copyright <ano> <seu nome>\n# SPDX-License-Identifier: Apache-2.0"
    )


def test_header_check_rejects_incomplete_or_late_headers():
    copyright_line = "# Copyright 2026 Nexotiva contributors"
    license_line = "# SPDX-License-Identifier: Apache-2.0"
    assert _has_header(f"{copyright_line}\n{license_line}\n\nimport os\n")
    assert _has_header(f"#!/usr/bin/env python\n{copyright_line}\n{license_line}\n")
    assert _has_header(f"{copyright_line}. SPDX-License-Identifier: Apache-2.0\n$x = 1\n")
    assert not _has_header(f"{copyright_line}\nimport os\n")
    assert not _has_header(f"{license_line}\nimport os\n")
    assert not _has_header("# Copyright 2026 SPDX-License-Identifier: Apache-2.0\n")
    assert not _has_header(f"{copyright_line}\n# SPDX-License-Identifier: GPL-3.0-only\n")
    assert not _has_header("x = 1\n" * 10 + f"{copyright_line}\n{license_line}\n")
