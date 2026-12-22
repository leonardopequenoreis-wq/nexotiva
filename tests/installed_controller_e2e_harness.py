# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Harness versionado e parametrizado para ensaio ponta a ponta do controlador instalado B0.1-R.

Este módulo documenta e torna reproduzível, a partir do próprio repositório, o fluxo
controlador instalado -> AppContainer real (0 capacidades) + Job Object + handle
somente-metadados do pai (PROCESS_QUERY_LIMITED_INFORMATION = 0x1000) ->
bootstrap_pytest._execute_bootstrap -> 2ª barreira do conftest.py -> pytest.

Não contém credenciais, segredos nem caminhos fixos de máquina; todos os caminhos
e nomes de chave CNG são fornecidos explicitamente por argumentos.
"""

from __future__ import annotations

import builtins
import hashlib
import importlib.util
import json
import os
import secrets
import subprocess
import sys
import types
import uuid
from base64 import urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


def _b64u(data: bytes) -> str:
    return urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _icacls(*args: str) -> None:
    res = subprocess.run(["icacls", *args], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"icacls {' '.join(args)} falhou: {res.stdout} {res.stderr}")


def run_controller_side(
    *,
    work_root: Path,
    repo_root: Path,
    python_exe: Path,
    site_packages_dir: Path,
    controller_key_name: str = "COOPERA-B01R-Controller-v1",
    provisioner_key_name: str = "COOPERA-B01R-Provisioner-v1",
    target: str = "tests/unit/test_b01r_confined_bootstrap_target.py",
    package_root: Path | None = None,
    launcher_pid: int | None = None,
    launcher_sid: str | None = None,
    use_pipe_auth: bool = False,
    use_verified_package: bool = False,
) -> dict[str, Any]:
    """Executa o lado do controlador instalado: pacote real (opcional), pipe, CNG persistido, Job e handle 0x1000."""
    pkg_root = Path(os.path.abspath(package_root)) if package_root is not None else Path(os.path.abspath(work_root))
    effective_repo = (pkg_root / "repo") if use_verified_package else Path(os.path.abspath(repo_root))
    effective_python = (pkg_root / "py" / "python.exe") if use_verified_package else Path(os.path.abspath(python_exe))
    effective_site_packages = (pkg_root / "deps") if use_verified_package else Path(os.path.abspath(site_packages_dir))

    controller_package_verified = False
    controller_verified_before_any_tests_import = False
    controller_acl_allowlist_verified = False
    controller_ancestors_to_volume_root_verified = False
    controller_tree_subdirs_acl_verified_count: int | None = None
    controller_tree_files_acl_verified_count: int | None = None
    controller_runtime_verified_count: int | None = None
    controller_repo_tests_verified_count: int | None = None
    controller_deps_verified_count: int | None = None
    if use_verified_package:
        # Verifica manifesto, HKLM, runtime completo (py/), repo/tests/, deps/, ACL allowlist e ancestrais até a raiz
        # ANTES de importar qualquer módulo de tests.* (ALTO 1).
        controller_verified_before_any_tests_import = not any(m.startswith("tests.") for m in sys.modules)
        entry_mod = _load_module("_coopera_preload_verifier", effective_repo / "tests" / "installed_bootstrap_entry.py")
        pre = entry_mod.verify_package_before_code_load(
            pkg_root / "controller_install_config.json",
            verify_self_identity=True,
            self_path=Path(__file__),
            self_role="controller",
            allow_metadata_only_roles=frozenset({"journal"}),
            enforce_read_only_sddl=True,
            check_ancestors_to_volume_root=True,
        )
        controller_package_verified = True
        controller_acl_allowlist_verified = bool(pre["acl_allowlist_verified"])
        controller_ancestors_to_volume_root_verified = bool(pre["ancestors_to_volume_root_verified"])
        controller_tree_subdirs_acl_verified_count = int(pre["tree_subdirs_acl_verified_count"])
        controller_tree_files_acl_verified_count = int(pre["tree_files_acl_verified_count"])
        controller_runtime_verified_count = int(pre["runtime_verified_file_count"])
        controller_repo_tests_verified_count = int(pre["repo_tests_verified_file_count"])
        controller_deps_verified_count = int(pre["deps_verified_file_count"])

    if str(effective_repo) not in sys.path:
        sys.path.insert(0, str(effective_repo))
    from tests.bootstrap_context import _canonical_json_bytes, sign_v2_context_with_signer
    from tests.controller_provisioning_identity import read_current_windows_identity
    from tests.controller_provisioning_key import persisted_cng_signer, probe_key_visibility
    from tests.experimental_pipe_server import serve_provisioned_authorization, session_pipe_name
    from tests.installed_package import verify_controller_installed_package
    from tests.launch_consumption import (
        issue_provisioned_consumption_receipt,
        publish_experimental_consumption,
    )
    from tests.launch_journal import LaunchJournal
    from tests.path_validation import validate_path_lexical
    from tests.synthetic_appcontainer_controller import (
        JobPolicyLimits,
        RealWin32ControllerBackend,
        _canonical_path,
        _physical_identity,
    )

    sid, elevated, _, _ = read_current_windows_identity()
    prov_open = probe_key_visibility(provisioner_key_name)
    ctrl_open = probe_key_visibility(controller_key_name)
    if use_verified_package:
        anchor_cfg, controller_deps_verified_count = verify_controller_installed_package(pkg_root)
    else:
        anchor_cfg = json.loads((work_root / "anchor.data").read_text(encoding="utf-8"))
    pinned = anchor_cfg["pinned_policy"]

    backend = RealWin32ControllerBackend()
    guid = str(uuid.uuid4())
    launch_id = str(uuid.uuid4())
    profile_name = f"coopera.b01r.e2e.{guid[:8]}"
    app_sid = backend.create_appcontainer(profile_name)
    profile_removed = False
    job_active_at_end: int | None = None
    terminated = False
    exit_code: int | None = None
    child_pid: int | None = None
    pipe_launcher_authenticated = False
    try:
        anchor_dir = work_root / "a"
        session_dir = anchor_dir / f"coopera_test_{guid}"
        data_dir = session_dir / f"data_{guid}"
        audit_logs_dir = session_dir / "audit_logs"
        temp_dir = session_dir / "temp"
        basetemp_dir = session_dir / "pytest_basetemp"
        cache_dir = session_dir / "pytest_cache"
        child_out = work_root / "co"
        for directory in (anchor_dir, session_dir, data_dir, audit_logs_dir, temp_dir, cache_dir, child_out):
            directory.mkdir(parents=True, exist_ok=True)
        _icacls(str(session_dir), "/grant", f"*{app_sid}:(OI)(CI)(M)")
        _icacls(str(child_out), "/grant", f"*{app_sid}:(OI)(CI)(M)")

        limits = JobPolicyLimits(
            kill_on_close=True,
            breakaway_allowed=False,
            active_process_limit=1,
            job_memory_limit_bytes=2147483648,
            process_memory_limit_bytes=1073741824,
            wall_timeout_s=60,
        )
        job_handle = backend.create_job(limits)
        try:
            with persisted_cng_signer(controller_key_name) as (pub_x962, sign):
                if _b64u(pub_x962) != anchor_cfg["keys"][0]["public_key_p256_x962_b64url"]:
                    raise RuntimeError("Chave pública CNG do controlador diverge da âncora.")

                ctx_file = work_root / "ctx" / "context.json"
                ctx_file.parent.mkdir(exist_ok=True)
                child_report_path = child_out / "child_report.json"
                if use_verified_package:
                    entry_script = effective_repo / "tests" / "installed_bootstrap_entry.py"
                    cmd = [
                        str(effective_python),
                        "-I",
                        "-S",
                        "-B",
                        str(entry_script),
                        str(pkg_root / "child_install_config.json"),
                        str(ctx_file),
                        "{PARENT_METADATA_HANDLE}",
                        target,
                        str(child_report_path),
                    ]
                else:
                    harness_script = effective_repo / "tests" / "installed_controller_e2e_harness.py"
                    cmd = [
                        str(effective_python),
                        "-I",
                        "-S",
                        "-B",
                        str(harness_script),
                        "child",
                        str(work_root),
                        str(effective_repo),
                        str(ctx_file),
                        "{PARENT_METADATA_HANDLE}",
                        target,
                    ]
                env_map = {
                    "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
                    "TEMP": str(temp_dir),
                    "TMP": str(temp_dir),
                    "LOCALAPPDATA": str(temp_dir),
                    "USERPROFILE": str(temp_dir),
                }
                proc_info = backend.spawn_suspended_appcontainer_child(
                    cmd=cmd,
                    env=env_map,
                    cwd=effective_repo,
                    appcontainer_sid=app_sid,
                    scenario_mode="operational_e2e_probe",
                    network_target="127.0.0.1:0",
                    sentinels=None,
                    inherit_parent_metadata_handle=True,
                )
                child_pid = proc_info.pid
                resumed = False
                try:
                    if not backend.assign_process_to_job(job_handle, proc_info.process_handle):
                        raise RuntimeError("Falha ao associar processo filho ao Job Object.")
                    backend.verify_suspended_launch(proc_info, job_handle)

                    anchor_str = _canonical_path(validate_path_lexical(str(anchor_dir), purpose="ANCORA"))
                    session_str = _canonical_path(
                        validate_path_lexical(str(session_dir), purpose="SESSAO", anchor=anchor_str, expected_uuid=guid)
                    )
                    data_str = _canonical_path(
                        validate_path_lexical(str(data_dir), purpose="DADOS", anchor=anchor_str, expected_uuid=guid)
                    )
                    db_str = _canonical_path(
                        validate_path_lexical(
                            str(data_dir / "test.db"), purpose="BANCO_TESTE", anchor=anchor_str, expected_uuid=guid
                        )
                    )
                    audit_logs_str = _canonical_path(
                        validate_path_lexical(
                            str(audit_logs_dir), purpose="LOGS", anchor=anchor_str, expected_uuid=guid
                        )
                    )
                    log_str = _canonical_path(
                        validate_path_lexical(str(audit_logs_dir / "pytest_run.log"), purpose="ANCORA")
                    )
                    temp_str = _canonical_path(
                        validate_path_lexical(str(temp_dir), purpose="TEMP", anchor=anchor_str, expected_uuid=guid)
                    )
                    basetemp_str = _canonical_path(
                        validate_path_lexical(
                            str(basetemp_dir), purpose="BASETEMP", anchor=anchor_str, expected_uuid=guid
                        )
                    )
                    cache_str = _canonical_path(
                        validate_path_lexical(str(cache_dir), purpose="CACHE", anchor=anchor_str, expected_uuid=guid)
                    )
                    repo_str = _canonical_path(validate_path_lexical(str(effective_repo), purpose="ANCORA"))
                    src_str = _canonical_path(validate_path_lexical(str(effective_repo / "src"), purpose="ANCORA"))
                    interp_str = _canonical_path(validate_path_lexical(str(effective_python), purpose="ANCORA"))
                    sp_str = _canonical_path(
                        validate_path_lexical(str(effective_site_packages), purpose="ANCORA")
                    )

                    issued_dt = datetime.now(UTC).replace(microsecond=0)
                    expires_dt = issued_dt + timedelta(seconds=45)
                    deadline_dt = issued_dt + timedelta(seconds=60)
                    controller_id = str(anchor_cfg["approved_controller_id"])
                    device_id = f"op-b01r-{guid[:8]}"
                    acl_digest = hashlib.sha256(
                        _canonical_json_bytes({"expected_sid": app_sid, "root": str(work_root)})
                    ).hexdigest()

                    payload = {
                        "issuer_kind": "INDEPENDENT_CONTROLLER",
                        "controller_id": controller_id,
                        "session_state": "ACTIVE",
                        "guid": guid,
                        "launch_binding": {
                            "launch_id": launch_id,
                            "launch_nonce": secrets.token_hex(16),
                            "issued_at_utc": issued_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "expires_at_utc": expires_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "expected_parent_pid": int(proc_info.parent_pid),
                            "expected_parent_creation_time_100ns": int(proc_info.parent_creation_time_100ns),
                            "expected_child_pid": int(proc_info.pid),
                            "expected_child_creation_time_100ns": int(proc_info.creation_time_100ns),
                        },
                        "anchor": anchor_str,
                        "session_dir": session_str,
                        "data_dir": data_str,
                        "db_path": db_str,
                        "audit_logs_dir": audit_logs_str,
                        "log_path": log_str,
                        "temp_dir": temp_str,
                        "basetemp": basetemp_str,
                        "cache_dir": cache_str,
                        "physical_identities": {
                            "anchor": _physical_identity(Path(anchor_str)),
                            "session_dir": _physical_identity(Path(session_str)),
                            "data_dir": _physical_identity(Path(data_str)),
                            "audit_logs_dir": _physical_identity(Path(audit_logs_str)),
                            "temp_dir": _physical_identity(Path(temp_str)),
                            "cache_dir": _physical_identity(Path(cache_str)),
                            "approved_repo_root": _physical_identity(Path(repo_str)),
                            "approved_interpreter": _physical_identity(Path(interp_str)),
                        },
                        "resources": {
                            "session_dir": {"path": session_str, "owner": controller_id},
                            "data_dir": {"path": data_str, "owner": controller_id},
                            "db_path": {"path": db_str, "owner": controller_id},
                            "audit_logs_dir": {"path": audit_logs_str, "owner": controller_id},
                            "temp_dir": {"path": temp_str, "owner": controller_id},
                            "basetemp": {"path": basetemp_str, "owner": "pytest_child", "precreated": False},
                            "cache_dir": {"path": cache_str, "owner": controller_id},
                        },
                        "policy": {
                            "pinned_policy_digest_sha256": str(anchor_cfg["pinned_policy_digest_sha256"]),
                            "approved_repo_root": repo_str,
                            "approved_src_dir": src_str,
                            "approved_interpreter": interp_str,
                            "approved_site_packages": [sp_str],
                            "approved_targets": [target],
                            "allowed_plugins": str(pinned["allowed_plugins"]),
                            "python_flags": list(pinned["python_flags"]),
                        },
                        "confinement": {
                            "token_policy": {
                                "token_mode": "APPCONTAINER",
                                "expected_sid": app_sid,
                                "expected_integrity_level": "Low",
                                "elevation_disallowed": True,
                            },
                            "job_limits": {
                                "kill_on_close": True,
                                "breakaway_allowed": False,
                                "active_process_limit": 1,
                                "job_memory_limit_bytes": 2147483648,
                                "process_memory_limit_bytes": 1073741824,
                            },
                            "execution_deadline": {
                                "wall_timeout_s": 60,
                                "deadline_utc": deadline_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                "enforcement_status": "CONTROLLER_OBLIGATION",
                            },
                            "fs_acl_attestation": {
                                "expected_sid": app_sid,
                                "acl_manifest_digest_sha256": acl_digest,
                                "prod_tree_excluded": True,
                            },
                            "network_attestation": {
                                "network_mode": "BLOCKED",
                                "network_block_applied": True,
                                "network_capabilities": [],
                            },
                        },
                        "env_contract": {
                            "COOPERA_TEST_ANCHOR": anchor_str,
                            "COOPERA_DATA_DIR": data_str,
                            "COOPERA_DB_PATH": db_str,
                            "COOPERA_DEVICE_ID": device_id,
                            "TEMP": temp_str,
                            "TMP": temp_str,
                            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                        },
                    }
                    def _build_signed_context() -> bytes:
                        return sign_v2_context_with_signer(
                            payload=payload,
                            key_id=controller_key_name,
                            sign=sign,
                        )

                    journal = (
                        LaunchJournal(pkg_root / "ctrl" / "launch_journal.sqlite")
                        if use_verified_package
                        else LaunchJournal.provision(work_root / "ctrl" / "launch_journal.sqlite")
                    )

                    if use_pipe_auth:
                        import ctypes

                        def _publish_ctx(ctx_bytes: bytes, rcpt_bytes: bytes) -> None:
                            publish_experimental_consumption(ctx_file, ctx_bytes, rcpt_bytes)

                        def _resume_child() -> None:
                            nonlocal resumed
                            backend.resume_thread(proc_info.thread_handle)
                            resumed = True

                        pipe_name = session_pipe_name(launch_id)
                        if launcher_pid is not None and launcher_sid is not None:
                            ctrl_run = work_root / "ctrl_run"
                            ctrl_run.mkdir(parents=True, exist_ok=True)
                            (ctrl_run / "pipe_launch_id.txt").write_text(launch_id, encoding="utf-8")
                            # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
                            l_handle = int(backend._k32.OpenProcess(0x00101000, False, int(launcher_pid)) or 0)
                            if not l_handle:
                                raise RuntimeError(
                                    f"OpenProcess(launcher_pid={launcher_pid}) falhou: WinError={ctypes.get_last_error()}"
                                )
                            try:
                                serve_provisioned_authorization(
                                    pipe_name,
                                    controller_sid=sid,
                                    launcher_sid=launcher_sid,
                                    launcher_handle=l_handle,
                                    timeout_ms=15000,
                                    journal=journal,
                                    launch_id=launch_id,
                                    pid=proc_info.pid,
                                    creation_time=proc_info.creation_time_100ns,
                                    sign_context=_build_signed_context,
                                    key_id=controller_key_name,
                                    sign_bytes=sign,
                                    publish=_publish_ctx,
                                    resume=_resume_child,
                                )
                                pipe_launcher_authenticated = True
                            finally:
                                backend.close_handle(l_handle)
                        else:
                            launcher_code = (
                                "import sys; sys.path.insert(0, sys.argv[1]); "
                                "from tests.experimental_pipe_server import open_launcher_request; "
                                "h = open_launcher_request(sys.argv[2]); "
                                "sys.stdin.read(1)"
                            )
                            with subprocess.Popen(
                                [
                                    str(effective_python),
                                    "-I",
                                    "-B",
                                    "-c",
                                    launcher_code,
                                    str(effective_repo),
                                    launch_id,
                                ],
                                stdin=subprocess.PIPE,
                            ) as launcher_proc:
                                try:
                                    serve_provisioned_authorization(
                                        pipe_name,
                                        controller_sid=sid,
                                        launcher_sid=sid,
                                        launcher_handle=int(launcher_proc._handle),
                                        timeout_ms=15000,
                                        journal=journal,
                                        launch_id=launch_id,
                                        pid=proc_info.pid,
                                        creation_time=proc_info.creation_time_100ns,
                                        sign_context=_build_signed_context,
                                        key_id=controller_key_name,
                                        sign_bytes=sign,
                                        publish=_publish_ctx,
                                        resume=_resume_child,
                                    )
                                    pipe_launcher_authenticated = True
                                finally:
                                    if launcher_proc.stdin is not None:
                                        launcher_proc.stdin.close()
                                    launcher_proc.wait(timeout=10)
                    else:
                        context_bytes = _build_signed_context()
                        ctx_digest = hashlib.sha256(context_bytes).hexdigest()
                        journal.reserve(launch_id)
                        journal.consume(launch_id, ctx_digest, proc_info.pid, proc_info.creation_time_100ns)
                        receipt_bytes = issue_provisioned_consumption_receipt(
                            journal,
                            context_bytes,
                            launch_id=launch_id,
                            pid=proc_info.pid,
                            creation_time=proc_info.creation_time_100ns,
                            key_id=controller_key_name,
                            sign=sign,
                        )
                        publish_experimental_consumption(ctx_file, context_bytes, receipt_bytes)
                        backend.resume_thread(proc_info.thread_handle)
                        resumed = True

                    terminated, exit_code = backend.wait_process_terminated(proc_info.process_handle, 60000)
                    if not terminated:
                        backend.terminate_job(job_handle, 1)
                        terminated, exit_code = backend.wait_process_terminated(proc_info.process_handle, 10000)
                finally:
                    if not resumed:
                        backend.terminate_process(proc_info.process_handle)
                        backend.wait_process_terminated(proc_info.process_handle, 5000)
                    backend.close_handle(proc_info.thread_handle)
                    backend.close_handle(proc_info.process_handle)
                    import time

                    for _ in range(20):
                        job_active_at_end = backend.query_job_active_processes(job_handle)
                        if job_active_at_end == 0:
                            break
                        time.sleep(0.01)
        finally:
            backend.close_handle(job_handle)
    finally:
        hr = int(backend._userenv.DeleteAppContainerProfile(profile_name))
        profile_removed = hr == 0

    return {
        "controller_pid": os.getpid(),
        "controller_sid": sid,
        "controller_elevated": elevated,
        "controller_package_verified": controller_package_verified,
        "controller_verified_before_any_tests_import": controller_verified_before_any_tests_import,
        "controller_acl_allowlist_verified": controller_acl_allowlist_verified,
        "controller_ancestors_to_volume_root_verified": controller_ancestors_to_volume_root_verified,
        "controller_tree_subdirs_acl_verified_count": controller_tree_subdirs_acl_verified_count,
        "controller_tree_files_acl_verified_count": controller_tree_files_acl_verified_count,
        "controller_runtime_verified_count": controller_runtime_verified_count,
        "controller_repo_tests_verified_count": controller_repo_tests_verified_count,
        "controller_deps_verified_count": controller_deps_verified_count,
        "pipe_launcher_authenticated": pipe_launcher_authenticated,
        "authenticated_launcher_sid": (launcher_sid if launcher_sid is not None else sid),
        "launcher_distinct_from_controller": bool(
            pipe_launcher_authenticated and launcher_sid is not None and launcher_sid != sid
        ),
        "provisioner_key_open_status": f"0x{prov_open:08X}",
        "controller_key_open_status": f"0x{ctrl_open:08X}",
        "session_guid": guid,
        "launch_id": launch_id,
        "appcontainer_sid": app_sid,
        "appcontainer_profile_removed": profile_removed,
        "child_pid": child_pid,
        "child_terminated": terminated,
        "child_exit_code": exit_code,
        "job_active_processes_at_end": job_active_at_end,
    }


def _load_module(mod_name: str, file_path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Falha ao carregar {file_path}.")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def run_appcontainer_child_side(
    *,
    work_root: Path,
    repo_root: Path,
    context_path: str,
    parent_metadata_handle: int,
    target: str,
) -> int:
    """Executa o lado do filho AppContainer sob -I -S -B: valida HKLM/manifesto e chama _execute_bootstrap."""
    ordered_events: list[str] = []
    seen_imports: set[str] = set()

    def _rec_import(mod: str) -> None:
        if (
            mod in {"pytest", "pluggy", "coopera"}
            or mod.startswith(("_pytest.", "pluggy.", "coopera.", "tests."))
        ) and mod not in seen_imports:
            seen_imports.add(mod)
            ordered_events.append(f"import:{mod}")

    def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
        if event == "coopera.bootstrap.stage":
            ordered_events.append(f"stage:{args[0] if args else 'unknown'}")
        elif event == "import" and args:
            _rec_import(str(args[0]))

    orig_import = builtins.__import__

    def _spy_import(name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0) -> Any:  # noqa: A002
        _rec_import(str(name))
        return orig_import(name, globals, locals, fromlist, level)

    sys.addaudithook(_audit_hook)
    builtins.__import__ = _spy_import

    tests_dir = repo_root / "tests"
    if "tests" not in sys.modules:
        pkg = types.ModuleType("tests")
        pkg.__path__ = [str(tests_dir)]
        pkg.__package__ = "tests"
        sys.modules["tests"] = pkg

    _load_module("tests.path_validation", tests_dir / "path_validation.py")
    _load_module("tests.security_guard", tests_dir / "security_guard.py")
    bc = _load_module("tests.bootstrap_context", tests_dir / "bootstrap_context.py")
    _load_module("tests.provisioning_inventory", tests_dir / "provisioning_inventory.py")
    pm = _load_module("tests.provisioning_manifest", tests_dir / "provisioning_manifest.py")
    bp = _load_module("tests.bootstrap_pytest", tests_dir / "bootstrap_pytest.py")

    machine_pub = pm.read_machine_provisioner_public_key()
    anchor = pm.load_manifest_bound_operational_anchor(
        (work_root / "manifest.json").read_bytes(),
        provisioner_public_key=machine_pub,
        operational_anchor_bytes=(work_root / "anchor.data").read_bytes(),
        measured_inventory_bytes=(work_root / "inventory.json").read_bytes(),
    )

    rc = int(
        bp._execute_bootstrap(
            ["--controller-context", context_path, "--target", target],
            allow_synthetic_controller=True,
            use_native_win32_inspector=True,
            authenticated_operational_anchor=anchor,
            parent_metadata_handle=parent_metadata_handle,
        )
    )
    active_bc = sys.modules.get("tests.bootstrap_context", bc)
    session = active_bc.get_active_bootstrap_session()
    second_barrier_idx = (
        ordered_events.index("stage:conftest_second_barrier_ok")
        if "stage:conftest_second_barrier_ok" in ordered_events
        else -1
    )
    first_coopera_idx = next(
        (idx for idx, ev in enumerate(ordered_events) if ev.startswith("import:coopera")),
        len(ordered_events),
    )
    report = {
        "exit_code": rc,
        "issuer_kind": session.issuer_kind if session is not None else None,
        "os_inspector_kind": session.os_inspector_kind if session is not None else None,
        "measured_limits": list(session.measured_limits) if session is not None else [],
        "second_barrier_before_coopera_imports": 0 <= second_barrier_idx < first_coopera_idx,
        "ordered_events": ordered_events,
    }
    (work_root / "co" / "child_report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True), encoding="utf-8"
    )
    return rc


def verify_e2e_run_outcome(
    controller_report: dict[str, Any],
    child_report: dict[str, Any] | None,
    *,
    require_packaged_verification: bool = False,
    require_pipe_auth: bool = False,
) -> tuple[bool, list[str]]:
    """Valida todos os critérios objetivos do ensaio ponta a ponta em modo fail-closed."""
    errors: list[str] = []
    if controller_report.get("child_terminated") is not True:
        errors.append("CHILD_NOT_TERMINATED")
    if controller_report.get("child_exit_code") != 0:
        errors.append(f"CHILD_EXIT_CODE_NONZERO:{controller_report.get('child_exit_code')}")
    if controller_report.get("job_active_processes_at_end") != 0:
        errors.append(f"JOB_NOT_EMPTY:{controller_report.get('job_active_processes_at_end')}")
    if controller_report.get("appcontainer_profile_removed") is not True:
        errors.append("APPCONTAINER_PROFILE_NOT_REMOVED")
    if require_packaged_verification:
        if controller_report.get("controller_package_verified") is not True:
            errors.append("CONTROLLER_PACKAGE_NOT_VERIFIED")
        if controller_report.get("controller_verified_before_any_tests_import") is not True:
            errors.append("CONTROLLER_NOT_VERIFIED_BEFORE_TESTS_IMPORT")
        if controller_report.get("controller_acl_allowlist_verified") is not True:
            errors.append("CONTROLLER_ACL_ALLOWLIST_NOT_VERIFIED")
        if int(controller_report.get("controller_runtime_verified_count") or 0) <= 0:
            errors.append("CONTROLLER_RUNTIME_INVENTORY_NOT_VERIFIED")
        if int(controller_report.get("controller_repo_tests_verified_count") or 0) <= 0:
            errors.append("CONTROLLER_REPO_TESTS_INVENTORY_NOT_VERIFIED")
    if require_pipe_auth and controller_report.get("pipe_launcher_authenticated") is not True:
        errors.append("PIPE_LAUNCHER_NOT_AUTHENTICATED")
    if not isinstance(child_report, dict):
        errors.append("CHILD_REPORT_MISSING")
        return False, errors
    if child_report.get("exit_code") != 0:
        errors.append(f"CHILD_REPORT_EXIT_NONZERO:{child_report.get('exit_code')}")
    if child_report.get("issuer_kind") != "INDEPENDENT_CONTROLLER":
        errors.append(f"ISSUER_KIND_MISMATCH:{child_report.get('issuer_kind')}")
    if child_report.get("os_inspector_kind") != "NATIVE_WIN32":
        errors.append(f"INSPECTOR_KIND_MISMATCH:{child_report.get('os_inspector_kind')}")
    measured = set(child_report.get("measured_limits") or ())
    if "launch_parent_verified_via_inherited_handle" not in measured:
        errors.append("MISSING_INHERITED_HANDLE_LIMIT_LABEL")
    if "durable_consumption_receipt_verified" not in measured:
        errors.append("MISSING_CONSUMPTION_RECEIPT_LIMIT_LABEL")
    if child_report.get("second_barrier_before_coopera_imports") is not True:
        errors.append("SECOND_BARRIER_ORDER_NOT_PROVEN")
    if require_packaged_verification:
        if child_report.get("manifest_verified_before_any_package_import") is not True:
            errors.append("MANIFEST_NOT_VERIFIED_BEFORE_PACKAGE_IMPORT")
        if child_report.get("loaded_initial_modules_from_verified_bytes") is not True:
            errors.append("INITIAL_MODULES_NOT_LOADED_FROM_VERIFIED_BYTES")
        if child_report.get("helpers_reused_without_disk_reload") is not True:
            errors.append("HELPERS_RELOADED_FROM_DISK")
        if child_report.get("read_only_sddl_verified") is not True:
            errors.append("READ_ONLY_SDDL_NOT_VERIFIED")
        if child_report.get("acl_allowlist_verified") is not True:
            errors.append("ACL_ALLOWLIST_NOT_VERIFIED")
        if child_report.get("runtime_and_entry_identity_verified") is not True:
            errors.append("RUNTIME_AND_ENTRY_IDENTITY_NOT_VERIFIED")
        if (
            child_report.get("runtime_inventory_verified") is not True
            or int(child_report.get("runtime_verified_file_count") or 0) <= 0
        ):
            errors.append("RUNTIME_INVENTORY_NOT_VERIFIED")
        if (
            child_report.get("repo_tests_inventory_verified") is not True
            or int(child_report.get("repo_tests_verified_file_count") or 0) <= 0
        ):
            errors.append("REPO_TESTS_INVENTORY_NOT_VERIFIED")
        if (
            child_report.get("deps_inventory_verified") is not True
            or int(child_report.get("deps_verified_file_count") or 0) <= 0
        ):
            errors.append("DEPS_INVENTORY_NOT_VERIFIED")
        if child_report.get("journal_access_denied_winerror") != 5:
            errors.append(f"JOURNAL_NOT_DENIED_IN_CHILD:{child_report.get('journal_access_denied_winerror')}")
    return len(errors) == 0, errors


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) == 6 and args[0] == "child":
        try:
            return run_appcontainer_child_side(
                work_root=Path(args[1]),
                repo_root=Path(args[2]),
                context_path=args[3],
                parent_metadata_handle=int(args[4]),
                target=args[5],
            )
        except Exception:
            import traceback

            err_path = Path(args[1]) / "co" / "child_error.txt"
            err_path.parent.mkdir(parents=True, exist_ok=True)
            err_path.write_text(traceback.format_exc(), encoding="utf-8")
            raise
    if len(args) >= 4 and args[0] == "packaged-controller":
        pkg_root = Path(args[1])
        session_root = Path(args[2])
        target = args[3]
        l_pid: int | None = None
        l_sid: str | None = None
        idx = 4
        while idx < len(args):
            if args[idx] == "--launcher-pid" and idx + 1 < len(args):
                l_pid = int(args[idx + 1])
                idx += 2
            elif args[idx] == "--launcher-sid" and idx + 1 < len(args):
                l_sid = args[idx + 1]
                idx += 2
            else:
                raise SystemExit(f"Argumento inválido: {args[idx]}")
        report = run_controller_side(
            work_root=session_root,
            repo_root=pkg_root / "repo",
            python_exe=pkg_root / "py" / "python.exe",
            site_packages_dir=pkg_root / "deps",
            target=target,
            package_root=pkg_root,
            launcher_pid=l_pid,
            launcher_sid=l_sid,
            use_pipe_auth=True,
            use_verified_package=True,
        )
        child_report_path = session_root / "co" / "child_report.json"
        child_report = (
            json.loads(child_report_path.read_text(encoding="utf-8"))
            if child_report_path.is_file()
            else None
        )
        ok, errors = verify_e2e_run_outcome(
            report,
            child_report,
            require_packaged_verification=True,
            require_pipe_auth=True,
        )
        report["verification_ok"] = ok
        report["verification_errors"] = errors
        ctrl_out = session_root / "ctrl_run" / "controller_report.json"
        ctrl_out.parent.mkdir(parents=True, exist_ok=True)
        ctrl_out.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
        return 0 if ok else 2
    if len(args) >= 5 and args[0] == "controller":
        work_root = Path(args[1])
        report = run_controller_side(
            work_root=work_root,
            repo_root=Path(args[2]),
            python_exe=Path(args[3]),
            site_packages_dir=Path(args[4]),
        )
        child_report_path = work_root / "co" / "child_report.json"
        child_report = (
            json.loads(child_report_path.read_text(encoding="utf-8"))
            if child_report_path.is_file()
            else None
        )
        ok, errors = verify_e2e_run_outcome(report, child_report)
        report["verification_ok"] = ok
        report["verification_errors"] = errors
        (work_root / "ctrl" / "controller_report.json").write_text(
            json.dumps(report, indent=2, sort_keys=True), encoding="utf-8"
        )
        return 0 if ok else 2
    raise SystemExit("Uso: installed_controller_e2e_harness.py <packaged-controller|controller|child> <args...>")


if __name__ == "__main__":
    raise SystemExit(main())
