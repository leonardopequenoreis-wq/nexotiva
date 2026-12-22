# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Executa a regressão sintética da B0.1-R no Windows."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

_TARGETS = {"all": "tests", "unit": "tests/unit", "integration": "tests/integration"}


def _git(repo: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(  # noqa: S603 - argumentos fixos, sem shell
            ["git", *args], cwd=repo, capture_output=True, check=False, timeout=60  # noqa: S607 - git do PATH do desenvolvedor
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.decode("utf-8", "replace") if result.returncode == 0 else None


def _revision_line(repo: Path, suite: str) -> str:
    """Identifica no log a revisão e o estado local exatos que foram testados (somente leitura)."""
    head = (_git(repo, "rev-parse", "HEAD") or "indisponível").strip()
    status = _git(repo, "status", "--porcelain", "--untracked-files=all")
    diff = _git(repo, "diff", "HEAD", "--binary")
    paths = _git(repo, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    if status is None or diff is None or paths is None:
        return f"[RUNNER] suite={suite} revision={head} worktree=indisponível"
    changed = len([line for line in status.splitlines() if line.strip()])
    fingerprint = hashlib.sha256((head + "\0" + status + "--diff--" + diff).encode("utf-8"))
    try:
        root = repo.resolve()
        for name in sorted(set(paths.split("\0")) - {""}):
            path = repo / name
            # Nunca siga arquivos ligados para fora do checkout ao produzir evidência.
            if not path.resolve().is_relative_to(root) or path.is_symlink():
                raise ValueError("Arquivo fora do checkout ou link simbólico.")
            fingerprint.update(name.encode("utf-8") + b"\0")
            if not path.exists():
                fingerprint.update(b"deleted\0")
                continue
            fingerprint.update(b"file\0")
            content = hashlib.sha256()
            with path.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    content.update(chunk)
            fingerprint.update(content.digest())
    except (OSError, ValueError):
        return f"[RUNNER] suite={suite} revision={head} worktree=indisponível"
    digest = fingerprint.hexdigest()
    return (
        f"[RUNNER] suite={suite} revision={head} changed_files={changed} worktree_sha256={digest}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=_TARGETS, default="all", nargs="?")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("A sonda sintética da B0.1-R requer Windows.")

    repo = Path(__file__).absolute().parents[1]
    sys.path.insert(0, str(repo))
    from tests.bootstrap_context import SyntheticOSProcessDouble, issue_synthetic_controller_session

    target = _TARGETS[args.suite]
    print(_revision_line(repo, args.suite), flush=True)
    dependencies = list(
        dict.fromkeys(
            [repo / ".venv" / "Lib" / "site-packages", Path(sysconfig.get_path("purelib"))]
        )
    )
    # ignore_cleanup_errors=True evita falso exit code 1 no Windows quando o AV/SO
    # mantém temporariamente algum handle de SQLite/lock aberto no teardown do temp_dir.
    with tempfile.TemporaryDirectory(prefix="cb_", ignore_cleanup_errors=True) as temp_dir:
        anchor = Path(temp_dir)
        inspector = SyntheticOSProcessDouble()
        inspector_file = anchor / "process_double.json"
        inspector_file.write_text(json.dumps(inspector.to_dict()), encoding="utf-8")
        session = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=repo,
            approved_interpreter=sys.executable,
            approved_site_packages=dependencies,
            approved_targets=[target],
            os_double=inspector,
        )
        result = subprocess.run(  # noqa: S603 - argumentos fixos, sem shell
            # Semgrep: lista de argumentos sem shell; o alvo vem das opções fixas do argparse.
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(repo / "tests" / "bootstrap_probe.py"),
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(inspector_file),
                "--",
                "--controller-context",
                str(session.context_path),
                "--target",
                target,
            ],
            cwd=repo,
            check=False,
        )
        sys.stdout.flush()
        print(f"[RUNNER] exit_code={result.returncode}", flush=True)
        return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
