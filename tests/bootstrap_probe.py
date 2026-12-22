# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Sonda externa executável fora do pytest para observar a ordem de carga do bootstrap.

Uso (sem carregar pytest diretamente):
    python -I -S -B tests/bootstrap_probe.py [--report-out <arquivo.json>] [-- <args para bootstrap_pytest>]

Registra em ordem cronológica eventos de importação e estágios de validação do `bootstrap_pytest.py`,
comprovando diretamente quando `pytest`, plugins externos e `coopera.*` permanecem com zero imports.
"""

from __future__ import annotations

import builtins
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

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
    """Filtra módulos relevantes para comprovação da ordem de carga e isolamento."""
    if not name:
        return False
    for prefix in INTERESTING_PREFIXES:
        if name == prefix or name.startswith(prefix + "."):
            return True
    if name.startswith("pytest_"):
        return True
    return False


def _parse_probe_args(argv: list[str]) -> tuple[str | None, bool, str | None, list[str]]:
    """Extrai opções exclusivas da sonda e preserva demais argumentos para o bootstrap."""
    report_out: str | None = None
    synthetic_order_probe = False
    os_double_path: str | None = None
    forwarded: list[str] = []
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--":
            forwarded.extend(argv[idx + 1 :])
            break
        if arg == "--synthetic-order-probe":
            synthetic_order_probe = True
            idx += 1
        elif arg == "--synthetic-os-double":
            if idx + 1 >= len(argv):
                raise ValueError("--synthetic-os-double exige caminho de arquivo.")
            os_double_path = argv[idx + 1]
            idx += 2
        elif arg.startswith("--synthetic-os-double="):
            os_double_path = arg.split("=", 1)[1]
            idx += 1
        elif arg == "--report-out":
            if idx + 1 >= len(argv):
                raise ValueError("--report-out exige caminho de saída.")
            report_out = argv[idx + 1]
            idx += 2
        elif arg.startswith("--report-out="):
            report_out = arg.split("=", 1)[1]
            idx += 1
        else:
            forwarded.append(arg)
            idx += 1
    if os_double_path is not None and not synthetic_order_probe:
        raise ValueError("--synthetic-os-double só é permitido em --synthetic-order-probe.")
    return report_out, synthetic_order_probe, os_double_path, forwarded


def main(argv: list[str] | None = None) -> int:
    """Executa a entrada real (padrão) ou a sonda sintética de ordem (`--synthetic-order-probe`)."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    report_out_raw, synthetic_order_probe, os_double_path, bootstrap_args = _parse_probe_args(raw_argv)

    os_double_raw: dict[str, Any] | None = None
    if os_double_path is not None:
        os_double_raw = json.loads(Path(os_double_path).read_text(encoding="utf-8"))

    ordered_events: list[str] = []
    seen_imports: set[str] = set()

    def _record_import(mod_name: str) -> None:
        if _is_interesting_module(mod_name) and mod_name not in seen_imports:
            seen_imports.add(mod_name)
            ordered_events.append(f"import:{mod_name}")

    def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
        if event == "coopera.bootstrap.stage":
            stage = str(args[0]) if args else "unknown"
            ordered_events.append(f"stage:{stage}")
        elif event == "import" and args:
            _record_import(str(args[0]))

    orig_import = builtins.__import__

    def _spy_import(name, globals=None, locals=None, fromlist=(), level=0):
        _record_import(str(name))
        return orig_import(name, globals, locals, fromlist, level)

    sys.addaudithook(_audit_hook)
    builtins.__import__ = _spy_import

    exit_code = 1
    probe_error: str | None = None
    try:
        bootstrap_path = Path(os.path.abspath(__file__)).parent / "bootstrap_pytest.py"
        spec = importlib.util.spec_from_file_location("bootstrap_pytest_entry", str(bootstrap_path))
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Falha ao carregar bootstrap_pytest em '{bootstrap_path}'.")
        bootstrap_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap_mod)
        if synthetic_order_probe:
            exit_code = int(
                bootstrap_mod._execute_bootstrap(
                    bootstrap_args,
                    allow_synthetic_controller=True,
                    synthetic_os_double_raw=os_double_raw,
                )
            )
        else:
            exit_code = int(bootstrap_mod.main(bootstrap_args))
    except SystemExit as exc:
        code = exc.code
        exit_code = int(code) if isinstance(code, int) else 1
    except Exception as exc:  # pragma: no cover - proteção defensiva da sonda
        probe_error = f"{type(exc).__name__}: {exc}"
        exit_code = 3
    finally:
        builtins.__import__ = orig_import

    loaded_modules = sorted(sys.modules.keys())
    pytest_modules = [m for m in loaded_modules if m == "pytest" or m.startswith("_pytest.")]
    pluggy_modules = [m for m in loaded_modules if m == "pluggy" or m.startswith("pluggy.")]
    external_plugin_modules = [m for m in loaded_modules if m.startswith("pytest_")]
    coopera_modules = [m for m in loaded_modules if m == "coopera" or m.startswith("coopera.")]
    site_modules = [m for m in loaded_modules if m in {"site", "sitecustomize", "usercustomize"}]

    bc_mod = sys.modules.get("tests.bootstrap_context")
    active_session = bc_mod.get_active_bootstrap_session() if bc_mod is not None else None
    limits_audit = (
        {
            "os_inspector_kind": active_session.os_inspector_kind,
            "measured_limits": list(active_session.measured_limits),
            "declared_only_obligations": dict(active_session.declared_only_obligations),
        }
        if active_session is not None
        else None
    )

    report = {
        "exit_code": exit_code,
        "synthetic_order_probe": synthetic_order_probe,
        "probe_error": probe_error,
        "limits_audit": limits_audit,
        "sys_flags": {
            "isolated": int(sys.flags.isolated),
            "no_site": int(sys.flags.no_site),
            "dont_write_bytecode": int(sys.flags.dont_write_bytecode),
            "no_user_site": int(sys.flags.no_user_site),
            "ignore_environment": int(sys.flags.ignore_environment),
        },
        "ordered_events": ordered_events,
        "pytest_modules_count": len(pytest_modules),
        "pytest_modules": pytest_modules,
        "pluggy_modules_count": len(pluggy_modules),
        "external_plugin_modules_count": len(external_plugin_modules),
        "external_plugin_modules": external_plugin_modules,
        "coopera_modules_count": len(coopera_modules),
        "coopera_modules": coopera_modules,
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
        "sys_path_at_exit": list(sys.path),
    }

    payload_json = json.dumps(report, ensure_ascii=True, sort_keys=True)
    if report_out_raw:
        Path(report_out_raw).write_text(json.dumps(report, indent=2, ensure_ascii=True), encoding="utf-8")
    sys.stdout.write(f"[BOOTSTRAP_PROBE_RESULT] {payload_json}\n")
    sys.stdout.flush()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
