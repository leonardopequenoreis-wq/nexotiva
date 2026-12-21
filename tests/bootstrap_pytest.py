"""Ponto de entrada real de bootstrap pré-pytest (B0.1-R, §§ 7.3–7.5, 8.2, 10.1, 11.1).

Execução esperada pelo plano:
    python -I -S -B tests/bootstrap_pytest.py --controller-context <ctx.json> [--target tests/...]

Propriedades de segurança:
1. Antes de importar dependências externas, pytest ou coopera.*, exige `-I -S -B` e ausência de `site`.
2. Carrega apenas auxiliares iniciais confiáveis (`path_validation`, `security_guard`, `bootstrap_context`)
   a partir da árvore aprovada do repositório via `importlib.util.spec_from_file_location`.
3. O chamador informa apenas `--controller-context` e `--target`; a âncora de confiança é fixa no
   componente pré-provisionado e não pode ser substituída por argumentos de CLI ou ambiente.
4. O ponto de entrada real rejeita todos os contextos (inclusive sintéticos válidos) enquanto o
   provisionamento real e o confinamento definitivo permanecerem pendentes (§§ 7.1, 8.2, 19.2).
5. Somente na sonda de regressão aprovada (`--synthetic-order-probe`): monta `sys.path` explícito,
   fixa `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`, importa `pytest` e repassa `--basetemp` da sessão.
"""

from __future__ import annotations

import importlib.util
import os
import stat
import sys
import types
from pathlib import Path

FORBIDDEN_ENV_VARS: tuple[str, ...] = (
    "PYTEST_ADDOPTS",
    "PYTEST_PLUGINS",
    "PYTHONPATH",
    "PYTHONHOME",
)


def _fail_early(code: str, message: str) -> int:
    """Emite erro estruturado em stderr e retorna código não zero antes do pytest."""
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.write(f"[BOOTSTRAP_FAIL_CLOSED] {code}: {message}\n")
    sys.stderr.flush()
    return 2


def _check_pre_helper_isolation() -> None:
    """Barreira 0 (apenas stdlib): valida `-I -S -B`, ausência de `site` e ambiente limpo."""
    if sys.flags.isolated != 1 or sys.flags.no_site != 1 or sys.flags.dont_write_bytecode != 1:
        raise RuntimeError(
            "BOOTSTRAP_NAO_APROVADO: O interpretador deve executar obrigatoriamente com '-I -S -B'."
        )
    if "site" in sys.modules:
        raise RuntimeError(
            "BOOTSTRAP_NAO_APROVADO: O módulo 'site' já foi carregado durante a inicialização."
        )
    for var_name in FORBIDDEN_ENV_VARS:
        val = os.environ.get(var_name, "")
        if val and val.strip():
            raise RuntimeError(
                f"FORBIDDEN_EXTERNAL_ENV_OPTION: Variável externa proibida definida no ambiente: {var_name}."
            )


def _is_lstat_reparse(path: Path) -> bool:
    """Verifica sem seguir redirecionamentos se um caminho é symlink ou reparse point."""
    st = os.lstat(str(path))
    if stat.S_ISLNK(st.st_mode):
        return True
    if hasattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT") and hasattr(st, "st_file_attributes"):
        if bool(st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return True
    return False


def _load_trusted_module(module_name: str, file_path: Path):
    """Carrega um módulo auxiliar confiável diretamente de seu caminho aprovado sem tocar sys.path."""
    if _is_lstat_reparse(file_path):
        raise RuntimeError(f"REPARSE_POINT_DETECTED: Auxiliar inicial é symlink/junction: '{file_path}'.")
    st = os.lstat(str(file_path))
    if not stat.S_ISREG(st.st_mode):
        raise RuntimeError(f"NOT_A_FILE: Auxiliar inicial inválido: '{file_path}'.")

    spec = importlib.util.spec_from_file_location(module_name, str(file_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"LOAD_ERROR: Não foi possível criar spec para '{file_path}'.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _load_initial_helpers() -> tuple[Path, object]:
    """Carrega apenas os auxiliares iniciais confiáveis a partir de localização aprovada (§ 7.4)."""
    script_path = Path(os.path.abspath(__file__))
    tests_dir = script_path.parent
    repo_root = tests_dir.parent

    if script_path.name != "bootstrap_pytest.py" or tests_dir.name != "tests":
        raise RuntimeError(f"BOOTSTRAP_NAO_APROVADO: Localização não aprovada do bootstrap: '{script_path}'.")

    for dir_path in (repo_root, tests_dir):
        if _is_lstat_reparse(dir_path):
            raise RuntimeError(f"REPARSE_POINT_DETECTED: Diretório confiável é symlink/junction: '{dir_path}'.")
        if not stat.S_ISDIR(os.lstat(str(dir_path)).st_mode):
            raise RuntimeError(f"MISSING_DIR: Diretório confiável inválido: '{dir_path}'.")

    if "tests" not in sys.modules:
        tests_pkg = types.ModuleType("tests")
        tests_pkg.__path__ = [str(tests_dir)]
        tests_pkg.__package__ = "tests"
        sys.modules["tests"] = tests_pkg

    _load_trusted_module("tests.path_validation", tests_dir / "path_validation.py")
    _load_trusted_module("tests.security_guard", tests_dir / "security_guard.py")
    bootstrap_context_mod = _load_trusted_module("tests.bootstrap_context", tests_dir / "bootstrap_context.py")
    return repo_root, bootstrap_context_mod


def _validate_preloaded_verified_helpers(preloaded: dict[str, object]) -> tuple[Path, object]:
    """Valida e reutiliza auxiliares iniciais já carregados de bytes autenticados em memória (sem reabertura em disco)."""
    script_path = Path(os.path.abspath(__file__))
    tests_dir = script_path.parent
    repo_root = tests_dir.parent

    if script_path.name != "bootstrap_pytest.py" or tests_dir.name != "tests":
        raise RuntimeError(f"BOOTSTRAP_NAO_APROVADO: Localização não aprovada do bootstrap: '{script_path}'.")

    expected = {
        "tests.path_validation": tests_dir / "path_validation.py",
        "tests.security_guard": tests_dir / "security_guard.py",
        "tests.bootstrap_context": tests_dir / "bootstrap_context.py",
    }
    if not isinstance(preloaded, dict) or set(preloaded.keys()) != set(expected.keys()):
        raise RuntimeError("PRELOADED_HELPERS_INVALID: Conjunto de auxiliares pré-carregados inválido.")

    for mod_name, expected_path in expected.items():
        mod = preloaded[mod_name]
        if not isinstance(mod, types.ModuleType):
            raise RuntimeError(f"PRELOADED_HELPERS_INVALID: '{mod_name}' não é um módulo.")
        if sys.modules.get(mod_name) is not mod:
            raise RuntimeError(f"PRELOADED_HELPERS_INVALID: '{mod_name}' diverge de sys.modules.")
        if getattr(mod, "_COOPERA_VERIFIED_BYTES_LOADED", False) is not True:
            raise RuntimeError(f"PRELOADED_HELPERS_INVALID: '{mod_name}' sem marcação de bytes verificados.")
        mod_file = getattr(mod, "__file__", None)
        if not isinstance(mod_file, str) or os.path.normcase(os.path.abspath(mod_file)) != os.path.normcase(
            os.path.abspath(expected_path)
        ):
            raise RuntimeError(f"PRELOADED_HELPERS_INVALID: __file__ de '{mod_name}' diverge do pacote aprovado.")

    return repo_root, preloaded["tests.bootstrap_context"]


def _parse_strict_argv(argv: list[str]) -> tuple[str | None, list[str]]:
    """Analisa exclusivamente os argumentos aprovados, proibindo seleção externa de chave ou âncora."""
    context_path: str | None = None
    targets: list[str] = []

    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--controller-context":
            if idx + 1 >= len(argv):
                raise ValueError("INVALID_CLI: '--controller-context' exige valor.")
            context_path = argv[idx + 1]
            idx += 2
        elif arg.startswith("--controller-context="):
            context_path = arg.split("=", 1)[1]
            idx += 1
        elif arg == "--target":
            if idx + 1 >= len(argv):
                raise ValueError("INVALID_CLI: '--target' exige valor.")
            targets.append(argv[idx + 1])
            idx += 2
        elif arg.startswith("--target="):
            targets.append(arg.split("=", 1)[1])
            idx += 1
        else:
            raise ValueError(f"FORBIDDEN_CLI_ARGUMENT: Argumento externo ou não autorizado: '{arg}'.")

    return context_path, targets


def _set_disposable_user_environment(temp_dir):
    for name in ("LOCALAPPDATA", "TEMP", "TMP", "TMPDIR", "USERPROFILE"):
        os.environ[name] = temp_dir


def _configure_explicit_sys_path_and_env(session) -> None:
    """Constrói sys.path explícito e ambiente controlado ANTES de importar pytest (§§ 7.4, 10.1)."""
    import tempfile

    # Remove qualquer variável perigosa em defesa em profundidade
    for var_name in FORBIDDEN_ENV_VARS:
        os.environ.pop(var_name, None)

    os.environ["COOPERA_TEST_ANCHOR"] = session.anchor
    os.environ["COOPERA_DATA_DIR"] = session.data_dir
    os.environ["COOPERA_DB_PATH"] = session.db_path
    os.environ["COOPERA_DEVICE_ID"] = session.device_id
    _set_disposable_user_environment(session.temp_dir)
    # tempfile pode ter armazenado o diretório anterior antes da validação.
    tempfile.tempdir = session.temp_dir
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"

    # Preserva apenas caminhos da stdlib já presentes sob -I -S (sem adicionar site nem .pth)
    stdlib_entries = [entry for entry in sys.path if entry]
    explicit_paths = [
        session.approved_repo_root,
        session.approved_src_dir,
        *session.approved_site_packages,
    ]
    new_sys_path: list[str] = []
    seen: set[str] = set()
    for entry in (*explicit_paths, *stdlib_entries):
        norm_key = entry.lower()
        if norm_key not in seen:
            seen.add(norm_key)
            new_sys_path.append(entry)
    sys.path[:] = new_sys_path


def _mkdir_confined_basetemp(path: str, appcontainer_sid: str) -> None:
    """Cria exclusivamente o diretório temporário validado com DACL própria."""
    import ctypes
    import re
    from ctypes import wintypes as wt

    if re.fullmatch(r"S-1-15-2-(?:[0-9]+-)*[0-9]+", appcontainer_sid) is None:
        raise ValueError("SID do AppContainer inválido.")

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", wt.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", wt.BOOL)]

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    convert = adv.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wt.LPCWSTR, wt.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wt.DWORD)]
    convert.restype = wt.BOOL
    create = k32.CreateDirectoryW
    create.argtypes = [wt.LPCWSTR, ctypes.POINTER(SecurityAttributes)]
    create.restype = wt.BOOL
    free = k32.LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    descriptor = ctypes.c_void_p()
    sddl = f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)(A;OICI;FA;;;{appcontainer_sid})"
    if not convert(sddl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attrs = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        if not create(path, ctypes.byref(attrs)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        free(descriptor)


def _run_confined_pytest(pytest_main, args: list[str], basetemp: str, appcontainer_sid: str) -> int:
    """Aplica a DACL apenas à criação de basetemp solicitada pelo pytest."""
    original_mkdir = os.mkdir
    approved = os.path.normcase(os.path.normpath(basetemp))

    def mkdir(path, mode=0o777, *, dir_fd=None):
        raw = os.fspath(path)
        if dir_fd is None and mode == 0o700 and isinstance(raw, str) and os.path.normcase(os.path.normpath(raw)) == approved:
            _mkdir_confined_basetemp(basetemp, appcontainer_sid)
            return
        original_mkdir(path, mode, dir_fd=dir_fd)

    os.mkdir = mkdir
    try:
        return int(pytest_main(args))
    finally:
        os.mkdir = original_mkdir


def _execute_bootstrap(
    raw_argv: list[str],
    *,
    allow_synthetic_controller: bool = False,
    use_native_win32_inspector: bool = False,
    synthetic_os_inspector: object | None = None,
    synthetic_os_double_raw: dict[str, object] | None = None,
    authenticated_operational_anchor: dict[str, object] | None = None,
    parent_metadata_handle: int | None = None,
    preloaded_verified_helpers: dict[str, object] | None = None,
) -> int:
    """Executa o fluxo sequencial pré-pytest (§ 7.4); o ponto de entrada real bloqueia sintéticos."""
    # Etapas 1–2: isolação do interpretador e carregamento restrito dos auxiliares confiáveis
    try:
        _check_pre_helper_isolation()
        sys.audit("coopera.bootstrap.stage", "pre_helper_isolation_ok")
        if preloaded_verified_helpers is not None:
            if authenticated_operational_anchor is None or not allow_synthetic_controller:
                raise RuntimeError(
                    "PRELOADED_HELPERS_UNAUTHORIZED: Auxiliares pré-carregados exigem âncora operacional autenticada."
                )
            repo_root, bootstrap_context_mod = _validate_preloaded_verified_helpers(preloaded_verified_helpers)
            sys.audit("coopera.bootstrap.stage", "helpers_reused_from_verified_bytes")
        else:
            repo_root, bootstrap_context_mod = _load_initial_helpers()
        sys.audit("coopera.bootstrap.stage", "helpers_loaded")
    except RuntimeError as exc:
        return _fail_early("PRE_HELPER_BLOCK", str(exc))

    # Parsing estrito de argumentos antes de qualquer dependência ou pytest
    try:
        context_path_raw, requested_targets = _parse_strict_argv(raw_argv)
    except ValueError as exc:
        return _fail_early("INVALID_CLI", str(exc))

    if (
        use_native_win32_inspector
        or synthetic_os_inspector is not None
        or synthetic_os_double_raw is not None
    ) and not allow_synthetic_controller:
        return _fail_early("BOOTSTRAP_NAO_APROVADO", "Inspetor experimental/duplo não autorizado no ponto de entrada real.")

    if use_native_win32_inspector and (synthetic_os_inspector is not None or synthetic_os_double_raw is not None):
        return _fail_early(
            "CONFLICTING_OS_INSPECTOR",
            "Inspeção nativa Win32 não pode ser combinada com duplo sintético de SO.",
        )

    # Etapas 3–4: validar âncora fixa, assinatura ES256, vínculo de lançamento e limites/controles
    if authenticated_operational_anchor is not None and (
        not use_native_win32_inspector
        or synthetic_os_inspector is not None
        or synthetic_os_double_raw is not None
    ):
        return _fail_early(
            "CONFLICTING_OS_INSPECTOR",
            "Âncora operacional exige inspetor nativo Win32 (duplo sintético proibido).",
        )
    bootstrap_error_cls = bootstrap_context_mod.BootstrapValidationError
    try:
        inspector = synthetic_os_inspector
        if use_native_win32_inspector:
            if authenticated_operational_anchor is not None and parent_metadata_handle is None:
                raise bootstrap_error_cls(
                    "OS_INSPECTION_PARENT_UNAVAILABLE",
                    "Âncora operacional exige parent_metadata_handle (sem atestado experimental do pai).",
                )
            inspector = bootstrap_context_mod.Win32OSProcessInspector(
                experimental_parent_attestation=(
                    authenticated_operational_anchor is None and parent_metadata_handle is None
                ),
                parent_metadata_handle=parent_metadata_handle,
            )
        elif inspector is None and synthetic_os_double_raw is not None:
            inspector = bootstrap_context_mod.SyntheticOSProcessDouble.from_dict(synthetic_os_double_raw)
        session = bootstrap_context_mod.validate_controller_context_and_policy(
            context_path_raw=context_path_raw,
            runtime_repo_root=repo_root,
            requested_targets=requested_targets or None,
            allow_synthetic_controller=allow_synthetic_controller,
            os_inspector=inspector,
            authenticated_operational_anchor=authenticated_operational_anchor,
            require_consumption_receipt=(
                use_native_win32_inspector or authenticated_operational_anchor is not None
            ),
        )
    except bootstrap_error_cls as exc:
        sys.audit("coopera.bootstrap.stage", "context_validation_failed", exc.code, exc.message)
        return _fail_early(exc.code, exc.message)

    sys.audit("coopera.bootstrap.stage", "context_validated", session.guid)

    # Etapas 5–7: sys.path explícito (sem .pth/sitecustomize/usercustomize) e política de plugins
    _configure_explicit_sys_path_and_env(session)
    sys.audit("coopera.bootstrap.stage", "sys_path_and_policy_configured", session.basetemp)

    # Etapa 8: importar pytest somente após todas as validações e configurações anteriores
    import pytest

    sys.audit("coopera.bootstrap.stage", "pytest_imported")

    # Etapa 9–10: argumentos fixos, --basetemp derivado da sessão aprovada (§ 11.1) e execução
    fixed_args = [
        f"--basetemp={session.basetemp}",
        "-v",
        "--strict-markers",
        "-o",
        "addopts=",
        "-o",
        "pythonpath=",
        "-o",
        f"cache_dir={session.cache_dir}",
        *session.requested_targets,
    ]
    if use_native_win32_inspector:
        snapshot = bootstrap_context_mod.get_last_process_inspection_snapshot()
        if snapshot is None or snapshot.token_mode != "APPCONTAINER":
            return _fail_early("OS_INSPECTION_UNAVAILABLE", "Token AppContainer não comprovado.")
        return _run_confined_pytest(pytest.main, fixed_args, session.basetemp, snapshot.token_sid)
    return int(pytest.main(fixed_args))


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada real: rejeita também contextos sintéticos até existir contrato independente."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    return _execute_bootstrap(raw_argv, allow_synthetic_controller=False)


if __name__ == "__main__":
    raise SystemExit(main())
