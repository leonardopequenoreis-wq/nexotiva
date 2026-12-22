# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Caminho experimental separado para bootstrap pré-pytest sob confinamento real (B0.1-R).

IMPORTANTE:
- Este módulo NÃO é o ponto de entrada operacional (`tests/bootstrap_pytest.py`).
- A trava operacional (`TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED = False`) permanece ativa;
  `tests/bootstrap_pytest.py` segue rejeitando contextos sintéticos.
- Na linha de comando (execução confinada), este caminho utiliza EXCLUSIVAMENTE o inspetor
  nativo `Win32OSProcessInspector` e proíbe a passagem de duplos (`--synthetic-os-double`) ou
  qualquer seleção externa de âncora/chave de confiança (`--trust-anchor`, `--controller-key-file`).
- O alvo pytest executado atravessa obrigatoriamente a segunda barreira de `tests/conftest.py`
  antes de qualquer import de negócio (`coopera.*`), sem contornar essa barreira.

Uso (sob AppContainer + Job Object):
    python -I -S -B tests/experimental_confined_bootstrap.py [--report-out <arquivo.json>] \\
        -- --controller-context <ctx.json> --target tests/unit/test_b01r_confined_bootstrap_target.py
"""

from __future__ import annotations

import builtins
import importlib.util
import json
import os
import stat
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

REPORT_SCHEMA_VERSION = "coopera.b01r.experimental_confined_bootstrap_report.v1"
FORBIDDEN_ENV_VARS: tuple[str, ...] = (
    "PYTEST_ADDOPTS",
    "PYTEST_PLUGINS",
    "PYTHONPATH",
    "PYTHONHOME",
)
FORBIDDEN_AUTHORITY_ENV_VARS: tuple[str, ...] = (
    "COOPERA_TRUST_ANCHOR",
    "COOPERA_CONTROLLER_KEY_FILE",
    "B01R_TRUST_ANCHOR",
    "B01R_KEY_FILE",
)
INTERESTING_PREFIXES: tuple[str, ...] = (
    "site",
    "sitecustomize",
    "usercustomize",
    "tests.path_validation",
    "tests.security_guard",
    "tests.bootstrap_context",
    "tests.conftest",
    "pytest",
    "_pytest",
    "pluggy",
    "coopera",
)


def _is_interesting_module(name: str) -> bool:
    if not name:
        return False
    for prefix in INTERESTING_PREFIXES:
        if name == prefix or name.startswith(prefix + "."):
            return True
    if name.startswith("pytest_"):
        return True
    return False


def _is_reparse(path: Path) -> bool:
    st = os.lstat(str(path))
    if stat.S_ISLNK(st.st_mode):
        return True
    if hasattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT") and hasattr(st, "st_file_attributes"):
        if bool(st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return True
    return False


def _parse_experimental_argv(argv: list[str]) -> tuple[str | None, list[str]]:
    """Aceita apenas --report-out e argumentos do bootstrap; proíbe duplos e troca de autoridade."""
    report_out: str | None = None
    forwarded: list[str] = []
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--":
            forwarded.extend(argv[idx + 1 :])
            break
        if arg == "--report-out":
            if idx + 1 >= len(argv):
                raise ValueError("INVALID_CLI: '--report-out' exige caminho de saída.")
            report_out = argv[idx + 1]
            idx += 2
        elif arg.startswith("--report-out="):
            report_out = arg.split("=", 1)[1]
            idx += 1
        elif arg.startswith("--synthetic-os-double") or arg.startswith("--trust-anchor") or arg.startswith("--controller-key"):
            raise ValueError(f"FORBIDDEN_CLI_ARGUMENT: Opção proibida no caminho experimental confinado: '{arg}'.")
        else:
            forwarded.append(arg)
            idx += 1

    for fwd in forwarded:
        if fwd.startswith("--synthetic-os-double") or fwd.startswith("--trust-anchor") or fwd.startswith("--controller-key"):
            raise ValueError(f"FORBIDDEN_CLI_ARGUMENT: Opção proibida no caminho experimental confinado: '{fwd}'.")
    return report_out, forwarded


def evaluate_second_barrier_order(ordered_events: list[str]) -> bool:
    """Confirma que a segunda barreira do conftest foi atravessada antes de qualquer import coopera.*."""
    required_stages = (
        "stage:pre_helper_isolation_ok",
        "stage:helpers_loaded",
        "stage:context_validated",
        "stage:sys_path_and_policy_configured",
        "import:pytest",
        "stage:pytest_imported",
        "stage:conftest_entered",
        "stage:conftest_second_barrier_ok",
    )
    positions: list[int] = []
    for item in required_stages:
        if item not in ordered_events:
            return False
        positions.append(ordered_events.index(item))
    if positions != sorted(positions):
        return False

    coopera_indices = [
        i for i, ev in enumerate(ordered_events) if ev == "import:coopera" or ev.startswith("import:coopera.")
    ]
    if not coopera_indices:
        return False
    return positions[-1] < coopera_indices[0]


def run_experimental_confined_bootstrap(
    argv: list[str] | None = None,
    *,
    os_inspector: object | None = None,
    emit_stdout_marker: bool = True,
) -> tuple[int, dict[str, Any]]:
    """Executa o caminho experimental do bootstrap confinado e retorna (exit_code, report).

    Na invocação via CLI (`main()`), `os_inspector` é sempre `None`, forçando o uso exclusivo
    de `Win32OSProcessInspector` (inspeção nativa Win32). A injeção em memória de `os_inspector`
    existe apenas para testes unitários com duplos no Host e fica registrada explicitamente em
    `os_inspector_kind` no relatório.
    """
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    report_out_raw: str | None = None
    ordered_events: list[str] = []
    seen_imports: set[str] = set()
    exit_code = 2
    probe_error: str | None = None
    audit_failure_code: str | None = None
    audit_failure_detail: str | None = None
    active_inspector: object | None = os_inspector
    operational_locked = True
    active_session = None

    def _record_import(mod_name: str) -> None:
        if _is_interesting_module(mod_name) and mod_name not in seen_imports:
            seen_imports.add(mod_name)
            ordered_events.append(f"import:{mod_name}")

    def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
        nonlocal audit_failure_code, audit_failure_detail
        if event == "coopera.bootstrap.stage":
            stage = str(args[0]) if args else "unknown"
            ordered_events.append(f"stage:{stage}")
            if stage.endswith("_failed") and len(args) >= 2 and args[1] is not None:
                raw_code = str(args[1]).replace("\r", " ").replace("\n", " ").strip()
                if raw_code:
                    audit_failure_code = raw_code[:128]
                if len(args) >= 3 and args[2] is not None:
                    raw_detail = str(args[2]).replace("\r", " ").replace("\n", " ").strip()
                    if raw_detail:
                        audit_failure_detail = raw_detail[:512]
        elif event == "import" and args:
            _record_import(str(args[0]))

    orig_import = builtins.__import__

    def _spy_import(name, globals=None, locals=None, fromlist=(), level=0):
        _record_import(str(name))
        return orig_import(name, globals, locals, fromlist, level)

    sys.addaudithook(_audit_hook)
    builtins.__import__ = _spy_import

    try:
        for auth_var in FORBIDDEN_AUTHORITY_ENV_VARS:
            raw_auth = os.environ.get(auth_var, "")
            if raw_auth and raw_auth.strip():
                raise ValueError(
                    f"FORBIDDEN_AUTHORITY_OVERRIDE: Variável de seleção externa de autoridade proibida: {auth_var}."
                )

        report_out_raw, bootstrap_args = _parse_experimental_argv(raw_argv)

        bootstrap_path = Path(os.path.abspath(__file__)).parent / "bootstrap_pytest.py"
        if _is_reparse(bootstrap_path) or not stat.S_ISREG(os.lstat(str(bootstrap_path)).st_mode):
            raise RuntimeError(f"REPARSE_POINT_DETECTED: bootstrap_pytest inválido em '{bootstrap_path}'.")

        spec = importlib.util.spec_from_file_location("bootstrap_pytest_experimental", str(bootstrap_path))
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Falha ao carregar bootstrap_pytest em '{bootstrap_path}'.")
        bootstrap_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap_mod)

        if active_inspector is None:
            exit_code = int(
                bootstrap_mod._execute_bootstrap(
                    bootstrap_args,
                    allow_synthetic_controller=True,
                    use_native_win32_inspector=True,
                )
            )
        else:
            exit_code = int(
                bootstrap_mod._execute_bootstrap(
                    bootstrap_args,
                    allow_synthetic_controller=True,
                    synthetic_os_inspector=active_inspector,
                )
            )
    except ValueError as exc:
        probe_error = str(exc)
        sys.stderr.write(f"[BOOTSTRAP_FAIL_CLOSED] {exc}\n")
        sys.stderr.flush()
        exit_code = 2
    except SystemExit as exc:
        code = exc.code
        exit_code = int(code) if isinstance(code, int) else 1
    except Exception as exc:
        probe_error = f"{type(exc).__name__}: {exc}"
        sys.stderr.write(f"[BOOTSTRAP_FAIL_CLOSED] EXPERIMENTAL_BOOTSTRAP_ERROR: {probe_error}\n")
        sys.stderr.flush()
        exit_code = 2
    finally:
        builtins.__import__ = orig_import

    if exit_code != 0 and not probe_error:
        if audit_failure_code and audit_failure_detail:
            probe_error = f"{audit_failure_code}: {audit_failure_detail}"
        elif audit_failure_code:
            probe_error = f"{audit_failure_code}: Rejeicao antes do pytest na validacao de contexto."
        else:
            probe_error = f"NONZERO_EXIT_{exit_code}: Bootstrap encerrado com codigo {exit_code} sem detalhe."

    loaded_modules = sorted(sys.modules.keys())
    pytest_modules = [m for m in loaded_modules if m == "pytest" or m.startswith("_pytest.")]
    pluggy_modules = [m for m in loaded_modules if m == "pluggy" or m.startswith("pluggy.")]
    external_plugin_modules = [m for m in loaded_modules if m.startswith("pytest_")]
    coopera_modules = [m for m in loaded_modules if m == "coopera" or m.startswith("coopera.")]
    site_modules = [m for m in loaded_modules if m in {"site", "sitecustomize", "usercustomize"}]

    bc_mod = sys.modules.get("tests.bootstrap_context")
    if bc_mod is not None:
        operational_locked = not bool(getattr(bc_mod, "TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED", False))
        active_session = bc_mod.get_active_bootstrap_session()

    os_inspector_kind = (
        active_session.os_inspector_kind
        if active_session is not None
        else (
            str(getattr(active_inspector, "inspector_kind", "UNKNOWN"))
            if active_inspector is not None
            else "NATIVE_WIN32"
        )
    )
    last_snap = None
    if bc_mod is not None and hasattr(bc_mod, "get_last_process_inspection_snapshot"):
        last_snap = bc_mod.get_last_process_inspection_snapshot()
    if last_snap is None and active_inspector is not None:
        last_snap = getattr(active_inspector, "last_snapshot", None)
    limits_audit = (
        {
            "os_inspector_kind": active_session.os_inspector_kind,
            "measured_limits": list(active_session.measured_limits),
            "declared_only_obligations": dict(active_session.declared_only_obligations),
        }
        if active_session is not None
        else None
    )

    report: dict[str, Any] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "experimental_confined_bootstrap": True,
        "operational_entrypoint_locked": operational_locked,
        "os_inspector_kind": os_inspector_kind,
        "exit_code": exit_code,
        "probe_error": probe_error,
        "failure_code": audit_failure_code,
        "second_barrier_before_coopera_imports": evaluate_second_barrier_order(ordered_events),
        "session_guid": active_session.guid if active_session is not None else "",
        "launch_id": active_session.launch_id if active_session is not None else "",
        "basetemp_created": bool(active_session is not None and Path(active_session.basetemp).is_dir()),
        "limits_audit": limits_audit,
        "process_snapshot": asdict(last_snap) if last_snap is not None else None,
        "sys_flags": {
            "isolated": int(sys.flags.isolated),
            "no_site": int(sys.flags.no_site),
            "dont_write_bytecode": int(sys.flags.dont_write_bytecode),
            "no_user_site": int(sys.flags.no_user_site),
            "ignore_environment": int(sys.flags.ignore_environment),
        },
        "ordered_events": ordered_events,
        "pytest_modules_count": len(pytest_modules),
        "pluggy_modules_count": len(pluggy_modules),
        "external_plugin_modules_count": len(external_plugin_modules),
        "external_plugin_modules": external_plugin_modules,
        "coopera_modules_count": len(coopera_modules),
        "site_modules": site_modules,
        "env_snapshot": {
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": os.environ.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD"),
            "PYTEST_ADDOPTS": os.environ.get("PYTEST_ADDOPTS"),
            "PYTEST_PLUGINS": os.environ.get("PYTEST_PLUGINS"),
            "PYTHONPATH": os.environ.get("PYTHONPATH"),
            "PYTHONHOME": os.environ.get("PYTHONHOME"),
            "COOPERA_TEST_ANCHOR": os.environ.get("COOPERA_TEST_ANCHOR"),
            "COOPERA_DATA_DIR": os.environ.get("COOPERA_DATA_DIR"),
            "COOPERA_DB_PATH": os.environ.get("COOPERA_DB_PATH"),
            "TEMP": os.environ.get("TEMP"),
            "TMP": os.environ.get("TMP"),
        },
    }

    if report_out_raw:
        out_path = Path(report_out_raw)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")

    if emit_stdout_marker:
        sys.stdout.write(f"[CONFINED_BOOTSTRAP_RESULT] {json.dumps(report, ensure_ascii=True, sort_keys=True)}\n")
        sys.stdout.flush()

    return exit_code, report


def main(argv: list[str] | None = None) -> int:
    """Entrada CLI experimental: exige inspeção nativa Win32, sem duplos nem troca de autoridade."""
    exit_code, _report = run_experimental_confined_bootstrap(argv, os_inspector=None, emit_stdout_marker=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
