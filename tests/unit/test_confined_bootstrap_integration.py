# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regressão focada (com duplos e mocks Win32) da integração controlador + bootstrap + alvo mínimo pytest.

Escopo desta bateria (sem abrir sessão física no Windows Sandbox):
1. `Win32OSProcessInspector`: medição de pai/filho, tempos de criação, token AppContainer, SID,
   elevação, integridade, capacidades e limites do Job Object, com rejeição fail-closed quando
   qualquer informação estiver indisponível e separação explícita de `SyntheticOSProcessDouble`.
2. Emissão de contexto v2 pelo controlador sintético compatível com o schema fechado do verificador
   (`validate_controller_context_and_policy`), com horários UTC atuais, vínculo ao processo suspenso,
   política/caminhos/ambiente exatos, assinatura ES256 preservada e bloqueio a autoridade externa.
3. Caminho experimental separado (`tests/experimental_confined_bootstrap.py`), inventário fechado
   de runtime/repositório/dependências e travessia obrigatória da segunda barreira de `tests/conftest.py`
   antes de qualquer import de negócio (`coopera.*`), mantendo a entrada operacional travada.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import tests.synthetic_appcontainer_controller as ctrl_mod
from tests.bootstrap_context import (
    _JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
    _PROCESS_BASIC_INFORMATION,
    _SID_AND_ATTRIBUTES,
    _SYSTEM_PROCESS_INFORMATION_HEAD,
    _TOKEN_APPCONTAINER_INFORMATION,
    _TOKEN_GROUPS_HEADER,
    _TOKEN_MANDATORY_LABEL,
    INSPECTOR_KIND_NATIVE_WIN32,
    INSPECTOR_KIND_SYNTHETIC_DOUBLE,
    JOB_OBJECT_LIMIT_ACTIVE_PROCESS,
    JOB_OBJECT_LIMIT_BREAKAWAY_OK,
    JOB_OBJECT_LIMIT_JOB_MEMORY,
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    JOB_OBJECT_LIMIT_PROCESS_MEMORY,
    SE_GROUP_ENABLED,
    STATUS_INFO_LENGTH_MISMATCH,
    TOKEN_APPCONTAINER_SID_CLASS,
    TOKEN_CAPABILITIES_CLASS,
    TOKEN_ELEVATION_CLASS,
    TOKEN_GROUPS_CLASS,
    TOKEN_INTEGRITY_LEVEL_CLASS,
    TOKEN_IS_APPCONTAINER_CLASS,
    TOKEN_USER_CLASS,
    TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
    BootstrapValidationError,
    ProcessInspectionSnapshot,
    SyntheticOSProcessDouble,
    Win32OSProcessInspector,
    validate_controller_context_and_policy,
)
from tests.experimental_confined_bootstrap import evaluate_second_barrier_order
from tests.synthetic_appcontainer_controller import (
    CONFINED_BOOTSTRAP_REPORT_FILENAME,
    EXPERIMENTAL_CONFINED_BOOTSTRAP_TEST_FILES,
    EXPERIMENTAL_CONFINED_EXCLUDED_PACKAGES,
    EXPERIMENTAL_CONFINED_PYTEST_TARGET,
    EXPERIMENTAL_CONFINED_SITE_PACKAGES_ALLOWLIST,
    SANDBOX_MODE_COMBINED,
    SANDBOX_MODE_EXPERIMENTAL_ISOLATED,
    SANDBOX_MODE_STANDARD,
    ControllerPrototypeError,
    FakeWin32ControllerBackend,
    JobPolicyLimits,
    SuspendedProcessInfo,
    SyntheticAppContainerController,
    WfpDropEventRecord,
    _cli_main,
    build_confined_bootstrap_child_env,
    evaluate_confined_bootstrap_acceptance,
    stage_experimental_confined_bootstrap_assets,
    stage_host_confined_bootstrap_package,
    validate_confined_bootstrap_report_for_cleanup,
    verify_host_sandbox_outputs,
    write_sandbox_inventory_sha256sums,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP_SCRIPT = REPO_ROOT / "tests" / "bootstrap_pytest.py"
EXPERIMENTAL_BOOTSTRAP_SCRIPT = REPO_ROOT / "tests" / "experimental_confined_bootstrap.py"


def _resolve_host_venv_site_packages() -> Path:
    candidates = [
        REPO_ROOT / ".venv" / "Lib" / "site-packages",
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand.resolve()
    for sp in sys.path:
        p = Path(sp)
        if p.name == "site-packages" and (p / "pytest").is_dir():
            return p.resolve()
    raise RuntimeError("site-packages de teste com pytest/sqlalchemy/openpyxl não encontrado.")


HOST_SITE_PACKAGES = _resolve_host_venv_site_packages()


def _make_mock_win32_dlls(
    *,
    child_pid: int = 5200,
    child_creation_100ns: int = 133800000005000000,
    parent_pid: int = 5100,
    parent_creation_100ns: int = 133800000000000000,
    is_appcontainer: int = 1,
    token_sid: str = "S-1-15-2-100-200-300-400",
    token_elevation: int = 0,
    integrity_rid: int = 0x1000,
    groups: tuple[tuple[str, int], ...] = (("S-1-5-32-545", SE_GROUP_ENABLED),),
    capabilities: tuple[str, ...] = (),
    is_in_job: bool = True,
    job_limit_flags: int = (
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        | JOB_OBJECT_LIMIT_JOB_MEMORY
        | JOB_OBJECT_LIMIT_PROCESS_MEMORY
    ),
    job_active_limit: int = 1,
    job_mem_limit: int = 1024 * 1024 * 1024,
    proc_mem_limit: int = 512 * 1024 * 1024,
    fail_on: str | None = None,
    deny_open_parent: bool = False,
):
    """Constrói trio de mocks (kernel32, advapi32, ntdll) para testar Win32OSProcessInspector."""
    sid_token_map: dict[int, str] = {}
    rid_storage: list[Any] = []
    next_sid_addr = 0x10000

    def _alloc_sid_ptr(sid_str: str) -> int:
        nonlocal next_sid_addr
        next_sid_addr += 16
        sid_token_map[next_sid_addr] = sid_str
        return next_sid_addr

    def _pack_filetime(val_100ns: int) -> tuple[int, int]:
        return val_100ns & 0xFFFFFFFF, (val_100ns >> 32) & 0xFFFFFFFF

    def _byref_target(ptr_obj: Any) -> Any:
        return ptr_obj._obj

    class _MockK32:
        def GetCurrentProcess(self):
            return 0x1111

        def GetCurrentProcessId(self):
            return 0 if fail_on == "child_pid_zero" else child_pid

        def GetProcessTimes(self, h, c_p, e_p, k_p, u_p):
            if h == 0x1111 and fail_on == "child_times":
                return 0
            if h == 0x2222 and fail_on == "parent_times":
                return 0
            val = child_creation_100ns if h == 0x1111 else parent_creation_100ns
            lo, hi = _pack_filetime(val)
            ft = _byref_target(c_p)
            ft.dwLowDateTime = lo
            ft.dwHighDateTime = hi
            return 1

        def OpenProcess(self, access, inherit, pid):
            if deny_open_parent or fail_on == "parent_unavailable":
                return 0
            return 0x2222 if pid == parent_pid else 0

        def IsProcessInJob(self, proc_h, job_h, out_bool_p):
            if fail_on == "is_in_job":
                return 0
            _byref_target(out_bool_p).value = 1 if is_in_job else 0
            return 1

        def QueryInformationJobObject(self, job_h, info_cls, buf_p, buf_sz, ret_len_p):
            if fail_on == "job_query":
                return 0
            ext = _byref_target(buf_p)
            assert isinstance(ext, _JOBOBJECT_EXTENDED_LIMIT_INFORMATION)
            ext.BasicLimitInformation.LimitFlags = job_limit_flags
            ext.BasicLimitInformation.ActiveProcessLimit = job_active_limit
            ext.JobMemoryLimit = job_mem_limit
            ext.ProcessMemoryLimit = proc_mem_limit
            _byref_target(ret_len_p).value = 4 if fail_on == "job_truncated" else ctypes.sizeof(ext)
            return 1

        def CloseHandle(self, h):
            return 1

        def LocalFree(self, ptr):
            return 0

    class _MockAdv:
        def OpenProcessToken(self, proc_h, access, tok_p):
            if fail_on == "open_token":
                return 0
            _byref_target(tok_p).value = 0x3333
            return 1

        def IsTokenRestricted(self, tok_h):
            return 0

        def ConvertSidToStringSidW(self, psid, out_wstr_p):
            if fail_on == "sid_convert":
                return 0
            key = int(psid) if isinstance(psid, int) else int(getattr(psid, "value", 0) or 0)
            sid_s = sid_token_map.get(key)
            if sid_s is None:
                return 0
            wbuf = ctypes.create_unicode_buffer(sid_s)
            rid_storage.append(wbuf)
            _byref_target(out_wstr_p).value = wbuf.value
            return 1

        def GetSidSubAuthorityCount(self, psid):
            if fail_on == "integrity_subauth":
                return None
            cnt = ctypes.c_ubyte(1)
            rid_storage.append(cnt)
            return ctypes.pointer(cnt)

        def GetSidSubAuthority(self, psid, idx):
            rid_v = wt.DWORD(integrity_rid)
            rid_storage.append(rid_v)
            return ctypes.pointer(rid_v)

        def _build_groups_blob(self, entries: tuple[tuple[str, int], ...]) -> bytes:
            if not entries:
                return bytes(wt.DWORD(0))
            groups_offset = int(_TOKEN_GROUPS_HEADER.Groups.offset)
            entry_size = ctypes.sizeof(_SID_AND_ATTRIBUTES)
            total = groups_offset + len(entries) * entry_size
            raw = ctypes.create_string_buffer(total)
            ctypes.cast(raw, ctypes.POINTER(wt.DWORD)).contents.value = len(entries)
            arr = ctypes.cast(ctypes.addressof(raw) + groups_offset, ctypes.POINTER(_SID_AND_ATTRIBUTES))
            for i, (sid_s, attrs) in enumerate(entries):
                arr[i].Sid = _alloc_sid_ptr(sid_s)
                arr[i].Attributes = attrs
            return bytes(raw)

        def GetTokenInformation(self, tok_h, info_cls, buf, buf_len, ret_len_p):
            if info_cls == TOKEN_IS_APPCONTAINER_CLASS:
                if fail_on == "token_is_appcontainer":
                    return 0
                _byref_target(buf).value = is_appcontainer
                _byref_target(ret_len_p).value = 4
                return 1
            if info_cls == TOKEN_ELEVATION_CLASS:
                if fail_on == "token_elevation":
                    return 0
                _byref_target(buf).value = token_elevation
                _byref_target(ret_len_p).value = 4
                return 1
            if info_cls == TOKEN_APPCONTAINER_SID_CLASS:
                if fail_on == "token_ac_sid":
                    return 0
                blob = _TOKEN_APPCONTAINER_INFORMATION()
                blob.TokenAppContainer = 0 if fail_on == "token_ac_sid_null" else _alloc_sid_ptr(token_sid)
                raw = bytes(blob)
            elif info_cls == TOKEN_USER_CLASS:
                blob = _SID_AND_ATTRIBUTES()
                blob.Sid = _alloc_sid_ptr(token_sid)
                blob.Attributes = 0
                raw = bytes(blob)
            elif info_cls == TOKEN_INTEGRITY_LEVEL_CLASS:
                if fail_on == "token_integrity":
                    return 0
                blob = _TOKEN_MANDATORY_LABEL()
                blob.Label.Sid = _alloc_sid_ptr("S-1-16-4096")
                blob.Label.Attributes = 0
                raw = bytes(blob)
            elif info_cls == TOKEN_GROUPS_CLASS:
                if fail_on == "token_groups":
                    return 0
                raw = self._build_groups_blob(groups)
            elif info_cls == TOKEN_CAPABILITIES_CLASS:
                if fail_on == "token_capabilities":
                    return 0
                raw = self._build_groups_blob(tuple((c, SE_GROUP_ENABLED) for c in capabilities))
            else:
                return 0

            _byref_target(ret_len_p).value = len(raw)
            if buf is None or buf_len < len(raw):
                return 0
            ctypes.memmove(ctypes.addressof(buf), raw, len(raw))
            return 1

    class _MockNtdll:
        def __init__(self) -> None:
            self.sysinfo_calls = 0

        def NtQueryInformationProcess(self, proc_h, info_cls, buf_p, buf_sz, ret_len_p):
            if fail_on == "nt_pbi":
                return -1073741790  # STATUS_ACCESS_DENIED
            pbi = _byref_target(buf_p)
            assert isinstance(pbi, _PROCESS_BASIC_INFORMATION)
            pbi.UniqueProcessId = child_pid
            pbi.InheritedFromUniqueProcessId = 0 if fail_on == "parent_pid_zero" else parent_pid
            _byref_target(ret_len_p).value = ctypes.sizeof(pbi)
            return 0

        def NtQuerySystemInformation(self, info_cls, buf, buf_sz, ret_len_p):
            self.sysinfo_calls += 1
            if fail_on == "parent_unavailable":
                return -1073741790
            if self.sysinfo_calls == 1 and fail_on == "sysinfo_resize_once":
                _byref_target(ret_len_p).value = buf_sz + 1024
                return ctypes.c_long(STATUS_INFO_LENGTH_MISMATCH).value
            entry = _SYSTEM_PROCESS_INFORMATION_HEAD()
            entry.NextEntryOffset = 0
            entry.UniqueProcessId = parent_pid
            entry.CreateTime = parent_creation_100ns
            raw = bytes(entry)
            _byref_target(ret_len_p).value = len(raw)
            ctypes.memmove(ctypes.addressof(buf), raw, len(raw))
            return 0

    return lambda: (_MockK32(), _MockAdv(), _MockNtdll())


def _create_short_anchor_dir() -> Path:
    base = Path(tempfile.gettempdir()).resolve()
    root = base / f"b01r_int_{uuid.uuid4().hex[:8]}"
    root.mkdir()
    return root


def test_win32_inspector_measures_all_fields_and_separates_native_from_doubles():
    """Win32OSProcessInspector mede todos os campos exigidos e distingue-se explicitamente do duplo."""
    fixed_clock = lambda: datetime(2026, 11, 18, 22, 0, 5, tzinfo=UTC)  # noqa: E731
    inspector = Win32OSProcessInspector(dlls_factory=_make_mock_win32_dlls(), clock_fn=fixed_clock)
    double = SyntheticOSProcessDouble()

    assert inspector.inspector_kind == INSPECTOR_KIND_NATIVE_WIN32
    assert double.inspector_kind == INSPECTOR_KIND_SYNTHETIC_DOUBLE
    assert inspector.inspector_kind != double.inspector_kind

    snap = inspector.inspect_process_snapshot()
    assert snap == ProcessInspectionSnapshot(
        parent_pid=5100,
        parent_creation_time_100ns=133800000000000000,
        child_pid=5200,
        child_creation_time_100ns=133800000005000000,
        now_utc="2026-11-18T22:00:05Z",
        token_mode="APPCONTAINER",
        token_sid="S-1-15-2-100-200-300-400",
        token_integrity_level="Low",
        token_elevation=0,
        has_admin_group=False,
        network_capabilities=(),
        is_in_job=True,
        job_kill_on_close=True,
        job_breakaway_allowed=False,
        job_active_process_limit=1,
        job_job_memory_limit_bytes=1024 * 1024 * 1024,
        job_process_memory_limit_bytes=512 * 1024 * 1024,
    )

    # Fallback somente-leitura via NtQuerySystemInformation quando OpenProcess(parent) é negado
    inspector_fallback = Win32OSProcessInspector(
        dlls_factory=_make_mock_win32_dlls(deny_open_parent=True, fail_on="sysinfo_resize_once"),
        clock_fn=fixed_clock,
    )
    snap_fb = inspector_fallback.inspect_process_snapshot()
    assert snap_fb.parent_pid == 5100
    assert snap_fb.parent_creation_time_100ns == 133800000000000000


@pytest.mark.parametrize(
    ("kwargs", "expected_code"),
    [
        ({"fail_on": "child_pid_zero"}, "OS_INSPECTION_FAILED"),
        ({"fail_on": "child_times"}, "OS_INSPECTION_FAILED"),
        ({"fail_on": "nt_pbi"}, "OS_INSPECTION_PARENT_UNAVAILABLE"),
        ({"fail_on": "parent_pid_zero"}, "OS_INSPECTION_PARENT_UNAVAILABLE"),
        ({"fail_on": "parent_times"}, "OS_INSPECTION_FAILED"),
        ({"fail_on": "parent_unavailable"}, "OS_INSPECTION_PARENT_UNAVAILABLE"),
        ({"parent_creation_100ns": 133800000009000000}, "OS_INSPECTION_PARENT_UNAVAILABLE"),
        ({"fail_on": "open_token"}, "OS_INSPECTION_TOKEN_FAILED"),
        ({"fail_on": "token_is_appcontainer"}, "OS_INSPECTION_TOKEN_FAILED"),
        ({"fail_on": "token_ac_sid"}, "OS_INSPECTION_TOKEN_FAILED"),
        ({"fail_on": "token_ac_sid_null"}, "OS_INSPECTION_TOKEN_FAILED"),
        ({"token_sid": "S-1-5-21-not-appcontainer"}, "OS_INSPECTION_TOKEN_FAILED"),
        ({"fail_on": "token_elevation"}, "OS_INSPECTION_TOKEN_FAILED"),
        ({"fail_on": "token_integrity"}, "OS_INSPECTION_TOKEN_FAILED"),
        ({"fail_on": "integrity_subauth"}, "OS_INSPECTION_TOKEN_FAILED"),
        ({"integrity_rid": 0x9999}, "OS_INSPECTION_TOKEN_FAILED"),
        ({"fail_on": "token_groups"}, "OS_INSPECTION_TOKEN_FAILED"),
        ({"fail_on": "token_capabilities"}, "OS_INSPECTION_TOKEN_FAILED"),
        ({"fail_on": "sid_convert"}, "OS_INSPECTION_TOKEN_FAILED"),
        ({"fail_on": "is_in_job"}, "OS_INSPECTION_JOB_FAILED"),
        ({"fail_on": "job_query"}, "OS_INSPECTION_JOB_FAILED"),
        ({"fail_on": "job_truncated"}, "OS_INSPECTION_JOB_FAILED"),
    ],
)
def test_win32_inspector_fails_closed_when_any_measurement_is_unavailable(
    kwargs: dict[str, Any],
    expected_code: str,
):
    """Informação indisponível em qualquer etapa Win32 impede o aceite em modo fail-closed."""
    inspector = Win32OSProcessInspector(dlls_factory=_make_mock_win32_dlls(**kwargs))
    with pytest.raises(BootstrapValidationError, match=expected_code):
        inspector.inspect_process_snapshot()


def test_win32_inspector_flags_admin_group_capabilities_and_missing_job_limits():
    """Medição nativa captura grupo admin, capacidades de rede e ausência de limites de Job."""
    insp_admin = Win32OSProcessInspector(
        dlls_factory=_make_mock_win32_dlls(
            groups=(("S-1-5-32-544", SE_GROUP_ENABLED),),
            capabilities=("S-1-15-3-1",),
            job_limit_flags=JOB_OBJECT_LIMIT_BREAKAWAY_OK,
        )
    )
    snap = insp_admin.inspect_process_snapshot()
    assert snap.has_admin_group is True
    assert snap.network_capabilities == ("S-1-15-3-1",)
    assert snap.job_kill_on_close is False
    assert snap.job_breakaway_allowed is True
    assert snap.job_active_process_limit is None
    assert snap.job_job_memory_limit_bytes is None
    assert snap.job_process_memory_limit_bytes is None

    insp_no_job = Win32OSProcessInspector(dlls_factory=_make_mock_win32_dlls(is_in_job=False))
    snap_nj = insp_no_job.inspect_process_snapshot()
    assert snap_nj.is_in_job is False
    assert snap_nj.job_kill_on_close is False
    assert snap_nj.job_breakaway_allowed is True


def test_real_win32_inspector_reads_current_process():
    """Leitura Win32 real valida layouts ctypes e identidade do processo atual."""
    snap = Win32OSProcessInspector().inspect_process_snapshot()
    assert snap.child_pid == os.getpid()
    assert snap.parent_pid == os.getppid()
    assert 0 < snap.parent_creation_time_100ns <= snap.child_creation_time_100ns
    assert snap.token_sid.startswith("S-1-")
    assert snap.token_integrity_level in {"Untrusted", "Low", "Medium", "MediumPlus", "High", "System"}
    assert snap.token_mode in {"STANDARD", "RESTRICTED_TOKEN", "APPCONTAINER"}


@pytest.mark.parametrize("parent_attested", [False, True])
def test_controller_emits_v2_closed_schema_context_accepted_by_verifier_and_locked_for_real_entrypoint(parent_attested):
    """Controlador emite contexto v2 com horários atuais, vínculo exato e ES256 aceito pelo verificador."""
    root = _create_short_anchor_dir()
    try:
        disp_root = root / "disp"
        report_dir = root / "reports"
        backend = FakeWin32ControllerBackend()
        limits = JobPolicyLimits(
            kill_on_close=True,
            breakaway_allowed=False,
            active_process_limit=1,
            job_memory_limit_bytes=1024 * 1024 * 1024,
            process_memory_limit_bytes=512 * 1024 * 1024,
            wall_timeout_s=45,
        )
        controller = SyntheticAppContainerController(backend, limits=limits)
        state = controller.prepare_disposable_workspace(
            disposable_root=disp_root,
            external_report_dir=report_dir,
        )

        # Emite contexto apontando para o interpretador real do Host para validar identidade física no verificador
        proc_info = SuspendedProcessInfo(
            process_handle=101,
            thread_handle=102,
            pid=6200,
            creation_time_100ns=133900000005000000,
            parent_pid=6100,
            parent_creation_time_100ns=133900000000000000,
        )
        before_utc = datetime.now(UTC).replace(microsecond=0)
        ctx_path = controller._write_signed_single_launch_context(
            state,
            proc_info,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=Path(sys.executable),
            approved_site_packages=[HOST_SITE_PACKAGES],
            approved_targets=[EXPERIMENTAL_CONFINED_PYTEST_TARGET],
            expected_integrity_level="Low",
        )
        after_utc = datetime.now(UTC).replace(microsecond=0)

        envelope = json.loads(ctx_path.read_text(encoding="utf-8"))
        lb = envelope["payload"]["launch_binding"]
        issued_dt = datetime.strptime(lb["issued_at_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        expires_dt = datetime.strptime(lb["expires_at_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        assert before_utc <= issued_dt <= after_utc
        assert (expires_dt - issued_dt).total_seconds() == 45
        assert lb["expected_parent_pid"] == 6100
        assert lb["expected_child_pid"] == 6200

        # 1) Verificador aceita com Win32OSProcessInspector mockado (NATIVE_WIN32)
        mock_native = Win32OSProcessInspector(
            dlls_factory=_make_mock_win32_dlls(
                child_pid=6200,
                child_creation_100ns=133900000005000000,
                parent_pid=6100,
                parent_creation_100ns=133900000000000000,
                token_sid=state.appcontainer_sid,
                integrity_rid=0x1000,
                job_active_limit=1,
                job_mem_limit=1024 * 1024 * 1024,
                proc_mem_limit=512 * 1024 * 1024,
            ),
            clock_fn=lambda: issued_dt,
        )
        # Valida em subprocesso isolado (-I -S -B) sem herdar variáveis COOPERA_* da sessão externa
        check_code = (
            "import json, sys\n"
            f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
            "from tests.bootstrap_context import SyntheticOSProcessDouble, validate_controller_context_and_policy\n"
            f"dbl = SyntheticOSProcessDouble("
            f"parent_pid=6100, parent_creation_time_100ns=133900000000000000, "
            f"child_pid=6200, child_creation_time_100ns=133900000005000000, "
            f"now_utc={lb['issued_at_utc']!r}, token_mode='APPCONTAINER', "
            f"token_sid={state.appcontainer_sid!r}, token_integrity_level='Low', "
            f"token_elevation=0, has_admin_group=False, network_capabilities=(), "
            f"is_in_job=True, job_kill_on_close=True, job_breakaway_allowed=False, "
            f"job_active_process_limit=1, job_job_memory_limit_bytes={1024 * 1024 * 1024}, "
            f"job_process_memory_limit_bytes={512 * 1024 * 1024})\n"
            f"sess = validate_controller_context_and_policy("
            f"context_path_raw={str(ctx_path)!r}, "
            f"runtime_repo_root=__import__('pathlib').Path({str(REPO_ROOT)!r}), "
            f"requested_targets=[{EXPERIMENTAL_CONFINED_PYTEST_TARGET!r}], "
            f"allow_synthetic_controller=True, os_inspector=dbl)\n"
            "print(json.dumps({'guid': sess.guid, 'kind': sess.os_inspector_kind}))\n"
        )
        if parent_attested:
            check_code = check_code.replace(
                "sess = validate_controller_context_and_policy(",
                "from dataclasses import replace\n"
                "from tests.bootstrap_context import Win32OSProcessInspector\n"
                "Win32OSProcessInspector.inspect_process_snapshot = "
                "lambda self: replace(dbl.inspect_process_snapshot(), parent_creation_time_100ns=None)\n"
                "native = Win32OSProcessInspector(experimental_parent_attestation=True)\n"
                "sess = validate_controller_context_and_policy(",
            ).replace("os_inspector=dbl)", "os_inspector=native)")
            check_code += (
                "assert sess.declared_only_obligations['parent_identity_proof'] == 'ATTESTED_NOT_INDEPENDENT'\n"
                "assert sess.declared_only_obligations['attestation_authority'] == 'SYNTHETIC_KNOWN_KEY'\n"
                "assert 'launch_parent_process_verified' not in sess.measured_limits\n"
            )

        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            not in {
                "PYTEST_ADDOPTS",
                "PYTEST_PLUGINS",
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD",
                "PYTHONPATH",
                "PYTHONHOME",
                "COOPERA_TEST_ANCHOR",
                "COOPERA_DATA_DIR",
                "COOPERA_DB_PATH",
                "COOPERA_DEVICE_ID",
            }
        }
        proc = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", check_code],
            cwd=str(REPO_ROOT),
            env=clean_env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
        parsed = json.loads(proc.stdout.strip().splitlines()[-1])
        assert parsed == {
            "guid": state.guid,
            "kind": "NATIVE_WIN32" if parent_attested else INSPECTOR_KIND_SYNTHETIC_DOUBLE,
        }

        # Confirma também que o inspetor nativo mockado produz exatamente o snapshot esperado
        snap = mock_native.inspect_process_snapshot()
        assert snap.token_sid == state.appcontainer_sid
        assert snap.token_integrity_level == "Low"

        # 2) Entrada operacional real (`bootstrap_pytest.py`) CONTINUA rejeitando o contexto sintético
        assert TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED is False
        proc_real = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(BOOTSTRAP_SCRIPT),
                "--controller-context",
                str(ctx_path),
                "--target",
                EXPERIMENTAL_CONFINED_PYTEST_TARGET,
            ],
            cwd=str(REPO_ROOT),
            env=clean_env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        assert proc_real.returncode == 2
        assert "BOOTSTRAP_NAO_APROVADO" in proc_real.stderr
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_controller_and_experimental_bootstrap_reject_external_authority_selection(monkeypatch):
    """Controlador e bootstrap experimental rejeitam troca de autoridade por CLI ou ambiente."""
    root = _create_short_anchor_dir()
    try:
        backend = FakeWin32ControllerBackend()
        controller = SyntheticAppContainerController(backend)
        state = controller.prepare_disposable_workspace(
            disposable_root=root / "disp",
            external_report_dir=root / "reports",
        )
        proc_info = SuspendedProcessInfo(1, 2, 7000, 133900000005000000, 6999, 133900000000000000)

        for env_var in ("COOPERA_TRUST_ANCHOR", "COOPERA_CONTROLLER_KEY_FILE", "B01R_TRUST_ANCHOR", "B01R_KEY_FILE"):
            monkeypatch.setenv(env_var, str(root / "rogue.json"))
            with pytest.raises(ControllerPrototypeError, match="FORBIDDEN_AUTHORITY_OVERRIDE"):
                controller._write_signed_single_launch_context(state, proc_info)
            monkeypatch.delenv(env_var, raising=False)

        # CLI experimental proíbe --synthetic-os-double, --trust-anchor e --controller-key-file
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() not in {"PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONPATH", "PYTHONHOME"}
        }
        for bad_flag in ("--synthetic-os-double", "--trust-anchor", "--controller-key-file"):
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    str(EXPERIMENTAL_BOOTSTRAP_SCRIPT),
                    bad_flag,
                    str(root / "rogue.json"),
                ],
                cwd=str(REPO_ROOT),
                env=clean_env,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            assert proc.returncode == 2
            assert "FORBIDDEN_CLI_ARGUMENT" in proc.stderr
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_inspector_without_kind_is_rejected_fail_closed():
    """Inspetor sem inspector_kind válido é recusado antes do aceite."""
    class _UnmarkedInspector:
        def inspect_process_snapshot(self) -> ProcessInspectionSnapshot:
            return SyntheticOSProcessDouble().inspect_process_snapshot()

    with pytest.raises(BootstrapValidationError, match=r"BOOTSTRAP_NAO_APROVADO|INVALID_OS_INSPECTOR"):
        validate_controller_context_and_policy(
            context_path_raw="C:\\temp\\ctx.json",
            runtime_repo_root=REPO_ROOT,
            allow_synthetic_controller=True,
            os_inspector=_UnmarkedInspector(),  # type: ignore[arg-type]
        )


def test_experimental_confined_staging_and_second_barrier_traversal_with_minimal_allowlist():
    """Alvo mínimo executa sob -I -S -B usando APENAS repo_ro + deps_ro inventariados e atravessa a 2ª barreira."""
    root = _create_short_anchor_dir()
    try:
        disp_root = root / "disp"
        report_dir = root / "reports"
        backend = FakeWin32ControllerBackend()
        limits = JobPolicyLimits(
            kill_on_close=True,
            breakaway_allowed=False,
            active_process_limit=1,
            job_memory_limit_bytes=1024 * 1024 * 1024,
            process_memory_limit_bytes=512 * 1024 * 1024,
            wall_timeout_s=45,
        )
        controller = SyntheticAppContainerController(backend, limits=limits)
        state = controller.prepare_disposable_workspace(
            disposable_root=disp_root,
            external_report_dir=report_dir,
        )

        # Estágio do repositório mínimo (sem presentation) e apenas dependências da allowlist
        manifest = controller.prepare_experimental_confined_bootstrap_assets(
            state,
            repo_root=REPO_ROOT,
            source_site_packages=HOST_SITE_PACKAGES,
        )
        assert state.sentinels.staged_repo_ro_dir is not None
        assert state.sentinels.staged_site_packages_dir is not None
        assert state.sentinels.confined_bootstrap_report_file is not None
        assert manifest["site_packages"]["allowlist"] == sorted(EXPERIMENTAL_CONFINED_SITE_PACKAGES_ALLOWLIST)
        for excluded in EXPERIMENTAL_CONFINED_EXCLUDED_PACKAGES:
            assert not (state.sentinels.staged_site_packages_dir / excluded).exists()
        assert not (state.sentinels.staged_repo_ro_dir / "src" / "coopera" / "presentation").exists()
        assert state.applied_acl_manifest["staged_repo_ro"].endswith(":RX")
        assert state.applied_acl_manifest["staged_site_packages"].endswith(":RX")

        # Emite contexto v2 apontando para repo_ro, deps_ro/site-packages e interpretador real do Host
        launch_id = str(uuid.uuid4())
        proc_info = SuspendedProcessInfo(
            process_handle=201,
            thread_handle=202,
            pid=7200,
            creation_time_100ns=133950000005000000,
            parent_pid=7100,
            parent_creation_time_100ns=133950000000000000,
        )
        ctx_path = controller._write_signed_single_launch_context(
            state,
            proc_info,
            launch_id_override=launch_id,
            approved_repo_root=state.sentinels.staged_repo_ro_dir,
            approved_interpreter=Path(sys.executable),
            approved_site_packages=[state.sentinels.staged_site_packages_dir],
            approved_targets=[EXPERIMENTAL_CONFINED_PYTEST_TARGET],
            expected_integrity_level="Low",
        )
        env_raw = json.loads(ctx_path.read_text(encoding="utf-8"))
        issued_ts = env_raw["payload"]["launch_binding"]["issued_at_utc"]

        # Executa o caminho experimental em subprocesso -I -S -B a partir do repo_ro staged,
        # usando EXCLUSIVAMENTE o ambiente mínimo de build_confined_bootstrap_child_env e um duplo injetado em memória
        child_env = build_confined_bootstrap_child_env(state.sentinels)
        assert set(child_env.keys()) == {"SystemRoot", "LOCALAPPDATA", "TEMP", "TMP", "USERPROFILE"}
        runner_code = (
            "import importlib.util, sys\n"
            f"exp_path = {str(state.sentinels.staged_repo_ro_dir / 'tests' / 'experimental_confined_bootstrap.py')!r}\n"
            f"bc_path = {str(state.sentinels.staged_repo_ro_dir / 'tests' / 'bootstrap_context.py')!r}\n"
            "from pathlib import Path\n"
            "import types\n"
            f"tests_dir = Path({str(state.sentinels.staged_repo_ro_dir / 'tests')!r})\n"
            "tests_pkg = types.ModuleType('tests')\n"
            "tests_pkg.__path__ = [str(tests_dir)]\n"
            "tests_pkg.__package__ = 'tests'\n"
            "sys.modules['tests'] = tests_pkg\n"
            "for mod_name, fname in [('tests.path_validation', 'path_validation.py'), "
            "('tests.security_guard', 'security_guard.py'), ('tests.bootstrap_context', 'bootstrap_context.py')]:\n"
            "    sp = importlib.util.spec_from_file_location(mod_name, str(tests_dir / fname))\n"
            "    m = importlib.util.module_from_spec(sp)\n"
            "    sys.modules[mod_name] = m\n"
            "    sp.loader.exec_module(m)\n"
            "from tests.bootstrap_context import SyntheticOSProcessDouble\n"
            f"dbl = SyntheticOSProcessDouble("
            f"parent_pid=7100, parent_creation_time_100ns=133950000000000000, "
            f"child_pid=7200, child_creation_time_100ns=133950000005000000, "
            f"now_utc={issued_ts!r}, token_mode='APPCONTAINER', "
            f"token_sid={state.appcontainer_sid!r}, token_integrity_level='Low', "
            f"token_elevation=0, has_admin_group=False, network_capabilities=(), "
            f"is_in_job=True, job_kill_on_close=True, job_breakaway_allowed=False, "
            f"job_active_process_limit=1, job_job_memory_limit_bytes={1024 * 1024 * 1024}, "
            f"job_process_memory_limit_bytes={512 * 1024 * 1024})\n"
            "spec = importlib.util.spec_from_file_location('exp_boot', exp_path)\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            f"rc, _ = mod.run_experimental_confined_bootstrap("
            f"['--report-out', {str(state.sentinels.confined_bootstrap_report_file)!r}, '--', "
            f"'--controller-context', {str(ctx_path)!r}, '--target', {EXPERIMENTAL_CONFINED_PYTEST_TARGET!r}], "
            "os_inspector=dbl, emit_stdout_marker=True)\n"
            "raise SystemExit(rc)\n"
        )
        proc = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", runner_code],
            cwd=str(state.sentinels.staged_repo_ro_dir),
            env=child_env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
        assert state.sentinels.confined_bootstrap_report_file.is_file()
        report = json.loads(state.sentinels.confined_bootstrap_report_file.read_text(encoding="utf-8"))

        assert report["experimental_confined_bootstrap"] is True
        assert report["operational_entrypoint_locked"] is True
        assert report["os_inspector_kind"] == INSPECTOR_KIND_SYNTHETIC_DOUBLE
        assert report["exit_code"] == 0
        assert report["second_barrier_before_coopera_imports"] is True
        assert evaluate_second_barrier_order(report["ordered_events"]) is True
        assert report["basetemp_created"] is True
        assert report["site_modules"] == []
        assert report["external_plugin_modules_count"] == 0
        assert report["pytest_modules_count"] > 0
        assert report["coopera_modules_count"] > 0
        assert report["process_snapshot"]["token_sid"] == state.appcontainer_sid
        assert report["process_snapshot"]["token_integrity_level"] == "Low"

        # Critério nativo recusa relatório de duplo; critério com duplo aceita quando explicitamente permitido
        acc_native, reasons_native = evaluate_confined_bootstrap_acceptance(
            terminated=True,
            exit_code=0,
            bootstrap_report=report,
            expected_session_guid=state.guid,
            expected_launch_id=launch_id,
            expected_appcontainer_sid=state.appcontainer_sid,
            require_native_inspector=True,
        )
        assert acc_native is False
        assert f"NON_NATIVE_OS_INSPECTOR:{INSPECTOR_KIND_SYNTHETIC_DOUBLE}" in reasons_native

        acc_double, reasons_double = evaluate_confined_bootstrap_acceptance(
            terminated=True,
            exit_code=0,
            bootstrap_report=report,
            expected_session_guid=state.guid,
            expected_launch_id=launch_id,
            expected_appcontainer_sid=state.appcontainer_sid,
            require_native_inspector=False,
        )
        assert acc_double is True, f"reasons={reasons_double}"
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.parametrize("context_collision", [False, True])
def test_controller_experimental_bootstrap_trial_orchestration_with_fake_backend(context_collision):
    """Orquestração completa de run_experimental_confined_bootstrap_trial com duplo de backend."""
    from hashlib import sha256

    from tests.launch_journal import LaunchJournal

    root = _create_short_anchor_dir()
    try:
        captured_launch: dict[str, Any] = {}

        def _on_resume(proc_state, cmd_args, env_map, cwd_path) -> int:
            captured_launch["cmd"] = list(cmd_args)
            captured_launch["env"] = dict(env_map)
            captured_launch["cwd"] = cwd_path
            context_bytes = proc_state.sentinels.context_file.read_bytes()
            ctx_doc = json.loads(context_bytes)
            lb = ctx_doc["payload"]["launch_binding"]
            journal = LaunchJournal(proc_state.sentinels.tcb_ro_dir / "experimental_launches.sqlite")
            assert journal.confirmed(
                lb["launch_id"], sha256(context_bytes).hexdigest(), proc_state.pid, proc_state.creation_time
            )
            from tests.bootstrap_context import load_and_verify_fixed_trust_anchor
            from tests.launch_consumption import verify_experimental_consumption_receipt

            receipt_path = proc_state.sentinels.context_file.with_name(
                proc_state.sentinels.context_file.name + ".consumed.json"
            )
            verify_experimental_consumption_receipt(
                receipt_path.read_bytes(), context_bytes=context_bytes, launch_id=lb["launch_id"],
                pid=proc_state.pid, creation_time=proc_state.creation_time,
                anchor=load_and_verify_fixed_trust_anchor(), context_key_id=ctx_doc["signature"]["key_id"],
            )
            proc_state.sentinels.basetemp_dir.mkdir(parents=True, exist_ok=True)
            fake_report = {
                "schema_version": "coopera.b01r.experimental_confined_bootstrap_report.v1",
                "experimental_confined_bootstrap": True,
                "operational_entrypoint_locked": True,
                "os_inspector_kind": INSPECTOR_KIND_NATIVE_WIN32,
                "exit_code": 0,
                "probe_error": None,
                "second_barrier_before_coopera_imports": True,
                "session_guid": ctx_doc["payload"]["guid"],
                "launch_id": lb["launch_id"],
                "basetemp_created": True,
                "site_modules": [],
                "external_plugin_modules_count": 0,
                "pytest_modules_count": 12,
                "coopera_modules_count": 25,
                "sys_flags": {"isolated": 1, "no_site": 1, "dont_write_bytecode": 1},
                "process_snapshot": {
                    "token_mode": "APPCONTAINER",
                    "token_sid": proc_state.appcontainer_sid,
                    "token_elevation": 0,
                    "has_admin_group": False,
                    "network_capabilities": [],
                    "is_in_job": True,
                    "job_kill_on_close": True,
                    "job_breakaway_allowed": False,
                },
            }
            assert proc_state.sentinels.confined_bootstrap_report_file is not None
            proc_state.sentinels.confined_bootstrap_report_file.write_text(
                json.dumps(fake_report, indent=2), encoding="utf-8"
            )
            return 0

        backend = FakeWin32ControllerBackend(on_experimental_bootstrap_resume=_on_resume)
        controller = SyntheticAppContainerController(backend)
        state = controller.prepare_disposable_workspace(
            disposable_root=root / "disp",
            external_report_dir=root / "reports",
        )
        controller.prepare_experimental_confined_bootstrap_assets(
            state,
            repo_root=REPO_ROOT,
            source_site_packages=HOST_SITE_PACKAGES,
        )
        state.sentinels.context_file.write_bytes(b"prior-phase")
        if context_collision:
            context_path = state.sentinels.audit_logs_dir / "experimental_bootstrap_context.json"
            context_path.write_bytes(b"existing")
            with pytest.raises(FileExistsError):
                controller.run_experimental_confined_bootstrap_trial(state, require_native_inspector=True)
            assert not captured_launch
            assert context_path.read_bytes() == b"existing"
            assert not context_path.with_suffix(".json.consumed.json").exists()
            evidence, = controller.confirm_and_record_termination_while_handles_held(state)
            assert evidence.job_active_processes_at_check == 0
            controller.close_tracked_handles(state)
            controller.cleanup_disposable_workspace(state)
            return

        res = controller.run_experimental_confined_bootstrap_trial(state, require_native_inspector=True)
        assert state.sentinels.context_file.read_bytes() == b"prior-phase"
        assert res["accepted"] is True, f"failure_reasons={res['failure_reasons']}"
        assert res["outcome"] == "COMPLETED"
        assert res["operational_entrypoint_locked"] is True
        assert captured_launch["cwd"] == state.sentinels.staged_repo_ro_dir
        assert "-I" in captured_launch["cmd"] and "-S" in captured_launch["cmd"] and "-B" in captured_launch["cmd"]
        assert "experimental_confined_bootstrap.py" in captured_launch["cmd"][4]
        assert set(captured_launch["env"].keys()) == {"SystemRoot", "LOCALAPPDATA", "TEMP", "TMP", "USERPROFILE"}

        evidences = controller.confirm_and_record_termination_while_handles_held(state)
        assert len(evidences) == 1
        assert evidences[0].case_name == "experimental_confined_bootstrap"
        assert evidences[0].job_active_processes_at_check == 0
        controller.close_tracked_handles(state)
        controller.cleanup_disposable_workspace(state)
        assert not state.disposable_root.exists()
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_staging_rejects_missing_dependency_and_packages_host_manifest(tmp_path: Path):
    """Inventário fechado falha fechado se faltar dependência e gera manifesto completo no Host."""
    incomplete_sp = tmp_path / "incomplete_sp"
    incomplete_sp.mkdir()
    fake_py = tmp_path / "python.exe"
    fake_py.write_bytes(b"PY")

    with pytest.raises(ControllerPrototypeError, match="PACKAGE_INCOMPLETE"):
        stage_experimental_confined_bootstrap_assets(
            disposable_root=tmp_path / "disp",
            repo_root=REPO_ROOT,
            source_site_packages=incomplete_sp,
            runtime_python_exe=fake_py,
        )

    # Empacotamento no Host com robocopy simulado
    fake_py_prefix = tmp_path / "py_prefix"
    fake_py_prefix.mkdir()
    (fake_py_prefix / "python.exe").write_bytes(b"PYTHON_EXE")

    def _fake_robocopy(cmd: list[str]) -> int:
        src = Path(cmd[1])
        dst = Path(cmd[2])
        dst.mkdir(parents=True, exist_ok=True)
        for token in cmd[3:]:
            if token.startswith("/"):
                break
            if "*" in token:
                for p in src.glob(token):
                    if p.is_file():
                        shutil.copy2(p, dst / p.name)
            else:
                sf = src / token
                if sf.is_file():
                    shutil.copy2(sf, dst / token)
        return 1

    sess_dir = stage_host_confined_bootstrap_package(
        base_dir=tmp_path / "host_sessions",
        repo_root=REPO_ROOT,
        source_site_packages=HOST_SITE_PACKAGES,
        python_base_prefix=fake_py_prefix,
        robocopy_runner=_fake_robocopy,
    )
    host_manifest = json.loads((sess_dir / "pkg" / "confined_bootstrap_host_manifest.json").read_text(encoding="utf-8"))
    assert host_manifest["operational_entrypoint_locked"] is True
    assert host_manifest["target"] == EXPERIMENTAL_CONFINED_PYTEST_TARGET
    assert host_manifest["site_packages"]["allowlist"] == sorted(EXPERIMENTAL_CONFINED_SITE_PACKAGES_ALLOWLIST)
    for rel in EXPERIMENTAL_CONFINED_BOOTSTRAP_TEST_FILES:
        assert (sess_dir / "pkg" / "repo" / rel).is_file()
    for rel in (
        "tests/experimental_launcher_creation.py",
        "tests/experimental_launcher_token.py",
        "tests/experimental_process_security.py",
    ):
        assert (sess_dir / "pkg" / "repo" / rel).read_bytes() == (REPO_ROOT / rel).read_bytes()
    assert (sess_dir / "pkg" / "repo" / "scripts" / "b01r_sandbox" / "06-ensaio-bootstrap-confinado.ps1").is_file()


def _make_cli_double_session_runner(
    *,
    monkeypatch: pytest.MonkeyPatch,
    bootstrap_accepted: bool = True,
) -> FakeWin32ControllerBackend:
    """Configura FakeWin32ControllerBackend para atravessar as etapas CLI dos scripts com duplos."""
    backend_holder: dict[str, FakeWin32ControllerBackend] = {}

    def _wfp_5156_5157(child_pid: int, host: str, port: int, ts: str) -> list[WfpDropEventRecord]:
        srv_pid = backend_holder["b"].get_collector_server_pid()
        return [
            WfpDropEventRecord(
                event_id="sec-5156-child",
                pid=child_pid,
                remote_host=host,
                remote_port=port,
                timestamp_utc=ts,
                filter_id=66767,
                filter_origin="AppContainer Loopback",
                layer_name="%%14611",
                source_kind="SECURITY_5156",
                event_code=5156,
                direction="OUTBOUND",
                source_host="127.0.0.1",
                source_port=56179,
            ),
            WfpDropEventRecord(
                event_id="sec-5157-collector",
                pid=srv_pid,
                remote_host=host,
                remote_port=port,
                timestamp_utc=ts,
                filter_id=66773,
                filter_origin="AppContainer Loopback",
                layer_name="%%14610",
                source_kind="SECURITY_5157",
                event_code=5157,
                direction="INBOUND",
                source_host="127.0.0.1",
                source_port=56179,
            ),
        ]

    def _on_resume(proc_state, _cmd_args, _env_map, _cwd_path) -> int:
        ctx_doc = json.loads(proc_state.sentinels.context_file.read_text(encoding="utf-8"))
        lb = ctx_doc["payload"]["launch_binding"]
        proc_state.sentinels.basetemp_dir.mkdir(parents=True, exist_ok=True)
        fake_report = {
            "schema_version": "coopera.b01r.experimental_confined_bootstrap_report.v1",
            "experimental_confined_bootstrap": True,
            "operational_entrypoint_locked": True,
            "os_inspector_kind": INSPECTOR_KIND_NATIVE_WIN32,
            "exit_code": 0 if bootstrap_accepted else 2,
            "probe_error": None if bootstrap_accepted else "SECOND_BARRIER_FAILED",
            "second_barrier_before_coopera_imports": bootstrap_accepted,
            "session_guid": ctx_doc["payload"]["guid"],
            "launch_id": lb["launch_id"],
            "basetemp_created": bootstrap_accepted,
            "site_modules": [],
            "external_plugin_modules_count": 0,
            "pytest_modules_count": 12 if bootstrap_accepted else 0,
            "coopera_modules_count": 25 if bootstrap_accepted else 0,
            "sys_flags": {"isolated": 1, "no_site": 1, "dont_write_bytecode": 1},
            "process_snapshot": {
                "token_mode": "APPCONTAINER",
                "token_sid": proc_state.appcontainer_sid,
                "token_elevation": 0,
                "has_admin_group": False,
                "network_capabilities": [],
                "is_in_job": True,
                "job_kill_on_close": True,
                "job_breakaway_allowed": False,
            },
        }
        assert proc_state.sentinels.confined_bootstrap_report_file is not None
        proc_state.sentinels.confined_bootstrap_report_file.write_text(
            json.dumps(fake_report, indent=2),
            encoding="utf-8",
        )
        return 0 if bootstrap_accepted else 2

    backend = FakeWin32ControllerBackend(
        child_observation_overrides={
            "network_failure_kind": "TIMEOUT",
            "network_connect_result": "TIMEOUT: WinError 10060",
        },
        wfp_event_factory=_wfp_5156_5157,
        on_experimental_bootstrap_resume=_on_resume,
    )
    backend_holder["b"] = backend
    monkeypatch.setattr(ctrl_mod, "RealWin32ControllerBackend", lambda *a, **kw: backend)
    return backend


@pytest.fixture
def short_tmp() -> Path:
    with tempfile.TemporaryDirectory(prefix="b01r_") as td:
        yield Path(td)


def _setup_session_dir(tmp_path: Path, *, mode: str) -> tuple[Path, Path, Path, str]:
    fake_py = tmp_path / "py"
    fake_py.mkdir(parents=True, exist_ok=True)
    (fake_py / "python.exe").write_bytes(b"PY_RUNTIME")

    def _fake_robocopy(cmd: list[str]) -> int:
        src = Path(cmd[1])
        dst = Path(cmd[2])
        dst.mkdir(parents=True, exist_ok=True)
        for token in cmd[3:]:
            if token.startswith("/"):
                break
            if "*" in token:
                for p in src.glob(token):
                    if p.is_file():
                        shutil.copy2(p, dst / p.name)
            else:
                sf = src / token
                if sf.is_file():
                    shutil.copy2(sf, dst / token)
        return 1

    sess_dir = stage_host_confined_bootstrap_package(
        base_dir=tmp_path / "hs",
        repo_root=REPO_ROOT,
        source_site_packages=HOST_SITE_PACKAGES,
        python_base_prefix=fake_py,
        robocopy_runner=_fake_robocopy,
        expected_mode=mode,
    )
    host_session_id = json.loads((sess_dir / "host_expected_session.json").read_text(encoding="utf-8"))["host_session_id"]
    state_dir = tmp_path / "st"
    report_dir = sess_dir / "out" / "relatorios"
    return sess_dir, state_dir, report_dir, host_session_id


@pytest.mark.parametrize("mode", [SANDBOX_MODE_EXPERIMENTAL_ISOLATED, SANDBOX_MODE_COMBINED])
def test_cli_script_flow_isolated_and_combined_modes_succeed_and_verify_on_host(
    short_tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
):
    """Fluxo completo dos scripts (emissão, validação pré-limpeza, SHA256SUMS e verify-host) nos dois modos."""
    sess_dir, state_dir, report_dir, host_session_id = _setup_session_dir(short_tmp, mode=mode)
    monkeypatch.setenv("B01R_HOST_SESSION_ID", host_session_id)
    _make_cli_double_session_runner(monkeypatch=monkeypatch, bootstrap_accepted=True)

    assert _cli_main(["prepare", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    assert _cli_main(["control", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    if mode == SANDBOX_MODE_COMBINED:
        assert _cli_main(["confined", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    assert (
        _cli_main(
            [
                "confined-bootstrap",
                "--state-dir",
                str(state_dir),
                "--report-dir",
                str(report_dir),
                "--site-packages",
                str(HOST_SITE_PACKAGES),
            ]
        )
        == 0
    )

    assert (report_dir / CONFINED_BOOTSTRAP_REPORT_FILENAME).is_file()
    assert (report_dir / f"{CONFINED_BOOTSTRAP_REPORT_FILENAME}.sha256").is_file()

    assert (
        _cli_main(["verify-cleanup", "--state-dir", str(state_dir), "--report-dir", str(report_dir), "--mode", mode])
        == 0
    )
    assert not state_dir.exists()

    write_sandbox_inventory_sha256sums(report_dir)
    assert _cli_main(["verify-host", "--session-dir", str(sess_dir), "--mode", mode]) == 0
    verified = verify_host_sandbox_outputs(report_dir, expected_session_dir=sess_dir, mode=mode)
    assert verified["mode"] == mode
    assert verified["confined_bootstrap_report"]["accepted"] is True
    if mode == SANDBOX_MODE_COMBINED:
        assert verified["trial_report"]["suite_accepted"] is True
    else:
        assert verified["trial_report"] is None


def test_combined_mode_prior_suite_success_never_compensates_bootstrap_failure_and_preserves_records(
    short_tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """No modo combinado, sucesso de b01r_sandbox_trial_report.json nunca compensa reprovação do bootstrap."""
    sess_dir, state_dir, report_dir, host_session_id = _setup_session_dir(short_tmp, mode=SANDBOX_MODE_COMBINED)
    monkeypatch.setenv("B01R_HOST_SESSION_ID", host_session_id)
    _make_cli_double_session_runner(monkeypatch=monkeypatch, bootstrap_accepted=False)

    assert _cli_main(["prepare", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    assert _cli_main(["control", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    assert _cli_main(["confined", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    assert (
        _cli_main(
            [
                "confined-bootstrap",
                "--state-dir",
                str(state_dir),
                "--report-dir",
                str(report_dir),
                "--site-packages",
                str(HOST_SITE_PACKAGES),
            ]
        )
        == 2
    )

    trial_doc = json.loads((report_dir / "b01r_sandbox_trial_report.json").read_text(encoding="utf-8"))
    boot_doc = json.loads((report_dir / CONFINED_BOOTSTRAP_REPORT_FILENAME).read_text(encoding="utf-8"))
    assert trial_doc["suite_accepted"] is True
    assert boot_doc["accepted"] is False

    # Limpeza no modo combinado DEVE recusar e preservar disposable_root e todos os relatórios
    assert (
        _cli_main(
            [
                "verify-cleanup",
                "--state-dir",
                str(state_dir),
                "--report-dir",
                str(report_dir),
                "--mode",
                SANDBOX_MODE_COMBINED,
            ]
        )
        == 2
    )
    assert state_dir.exists()
    assert (report_dir / "b01r_sandbox_trial_report.json").is_file()
    assert (report_dir / CONFINED_BOOTSTRAP_REPORT_FILENAME).is_file()

    # Exportação e conferência no Host também rejeitam preservando todos os arquivos
    write_sandbox_inventory_sha256sums(report_dir)
    assert _cli_main(["verify-host", "--session-dir", str(sess_dir), "--mode", SANDBOX_MODE_COMBINED]) == 2
    with pytest.raises(ControllerPrototypeError, match="BOOTSTRAP_CRITERIA_FAILED"):
        verify_host_sandbox_outputs(report_dir, expected_session_dir=sess_dir, mode=SANDBOX_MODE_COMBINED)
    assert (report_dir / CONFINED_BOOTSTRAP_REPORT_FILENAME).is_file()


def test_experimental_cleanup_and_host_reject_missing_report_session_mismatch_and_unexpected_files(
    short_tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Relatório ausente, sessão divergente e arquivo inesperado falham preservando registros."""
    # 1) Relatório experimental ausente no modo experimental isolado -> preserva registros
    sess_m, state_m, rep_m, hsid_m = _setup_session_dir(short_tmp / "m", mode=SANDBOX_MODE_EXPERIMENTAL_ISOLATED)
    monkeypatch.setenv("B01R_HOST_SESSION_ID", hsid_m)
    _make_cli_double_session_runner(monkeypatch=monkeypatch, bootstrap_accepted=True)
    assert _cli_main(["prepare", "--state-dir", str(state_m), "--report-dir", str(rep_m)]) == 0
    assert _cli_main(["control", "--state-dir", str(state_m), "--report-dir", str(rep_m)]) == 0
    assert (
        _cli_main(
            [
                "verify-cleanup",
                "--state-dir",
                str(state_m),
                "--report-dir",
                str(rep_m),
                "--mode",
                SANDBOX_MODE_EXPERIMENTAL_ISOLATED,
            ]
        )
        == 2
    )
    assert state_m.exists()
    write_sandbox_inventory_sha256sums(rep_m)
    with pytest.raises(ControllerPrototypeError, match="MISSING_MANDATORY_REPORT"):
        verify_host_sandbox_outputs(rep_m, expected_session_dir=sess_m, mode=SANDBOX_MODE_EXPERIMENTAL_ISOLATED)

    # 2) Sessão/lançamento divergente e arquivo inesperado no modo experimental isolado -> preserva registros
    sess_d, state_d, rep_d, hsid_d = _setup_session_dir(short_tmp / "d", mode=SANDBOX_MODE_EXPERIMENTAL_ISOLATED)
    monkeypatch.setenv("B01R_HOST_SESSION_ID", hsid_d)
    _make_cli_double_session_runner(monkeypatch=monkeypatch, bootstrap_accepted=True)
    assert _cli_main(["prepare", "--state-dir", str(state_d), "--report-dir", str(rep_d)]) == 0
    assert _cli_main(["control", "--state-dir", str(state_d), "--report-dir", str(rep_d)]) == 0
    assert (
        _cli_main(
            [
                "confined-bootstrap",
                "--state-dir",
                str(state_d),
                "--report-dir",
                str(rep_d),
                "--site-packages",
                str(HOST_SITE_PACKAGES),
            ]
        )
        == 0
    )

    boot_path = rep_d / CONFINED_BOOTSTRAP_REPORT_FILENAME
    original_bytes = boot_path.read_bytes()
    tampered = json.loads(original_bytes.decode("utf-8"))
    tampered["session_binding"]["guid"] = str(uuid.uuid4())
    tampered_bytes = json.dumps(tampered, indent=2, ensure_ascii=True).encode("utf-8")
    boot_path.write_bytes(tampered_bytes)
    (rep_d / f"{CONFINED_BOOTSTRAP_REPORT_FILENAME}.sha256").write_text(
        __import__("hashlib").sha256(tampered_bytes).hexdigest() + "\n",
        encoding="utf-8",
    )

    assert (
        _cli_main(
            [
                "verify-cleanup",
                "--state-dir",
                str(state_d),
                "--report-dir",
                str(rep_d),
                "--mode",
                SANDBOX_MODE_EXPERIMENTAL_ISOLATED,
            ]
        )
        == 2
    )
    assert state_d.exists()
    write_sandbox_inventory_sha256sums(rep_d)
    with pytest.raises(ControllerPrototypeError, match="REPORT_SESSION_MISMATCH"):
        verify_host_sandbox_outputs(rep_d, expected_session_dir=sess_d, mode=SANDBOX_MODE_EXPERIMENTAL_ISOLATED)

    # Restaura relatório válido e adiciona arquivo inesperado -> UNEXPECTED_INVENTORY_FILENAME / UNEXPECTED_OUTPUT_FILE
    boot_path.write_bytes(original_bytes)
    (rep_d / f"{CONFINED_BOOTSTRAP_REPORT_FILENAME}.sha256").write_text(
        __import__("hashlib").sha256(original_bytes).hexdigest() + "\n",
        encoding="utf-8",
    )
    rogue_file = rep_d / "unexpected_extra.json"
    rogue_file.write_text("{}", encoding="utf-8")
    write_sandbox_inventory_sha256sums(rep_d)
    with pytest.raises(ControllerPrototypeError, match="UNEXPECTED_INVENTORY_FILENAME"):
        verify_host_sandbox_outputs(rep_d, expected_session_dir=sess_d, mode=SANDBOX_MODE_EXPERIMENTAL_ISOLATED)
    assert boot_path.is_file()
    assert validate_confined_bootstrap_report_for_cleanup is not None


def test_historical_evidence_directory_remains_compatible_with_verify_host(
    short_tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Evidência no formato legado STANDARD continua integralmente compatível com verify_host_sandbox_outputs."""
    state_dir = short_tmp / "st"
    rep_dir = short_tmp / "relatorios"
    rep_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.delenv("B01R_HOST_SESSION_ID", raising=False)
    _make_cli_double_session_runner(monkeypatch=monkeypatch, bootstrap_accepted=True)

    assert _cli_main(["prepare", "--state-dir", str(state_dir), "--report-dir", str(rep_dir)]) == 0
    assert _cli_main(["control", "--state-dir", str(state_dir), "--report-dir", str(rep_dir)]) == 0
    assert _cli_main(["confined", "--state-dir", str(state_dir), "--report-dir", str(rep_dir)]) == 0
    assert (
        _cli_main(
            [
                "verify-cleanup",
                "--state-dir",
                str(state_dir),
                "--report-dir",
                str(rep_dir),
                "--mode",
                SANDBOX_MODE_STANDARD,
            ]
        )
        == 0
    )
    write_sandbox_inventory_sha256sums(rep_dir)

    res_auto = verify_host_sandbox_outputs(rep_dir)
    assert res_auto["mode"] == SANDBOX_MODE_STANDARD
    assert res_auto["trial_report"]["suite_accepted"] is True
    assert res_auto["confined_bootstrap_report"] is None
    res_std = verify_host_sandbox_outputs(rep_dir, mode=SANDBOX_MODE_STANDARD)
    assert res_std["mode"] == SANDBOX_MODE_STANDARD


def _pin_guest_binding(monkeypatch: pytest.MonkeyPatch, sess_dir: Path) -> Path:
    """Aponta o binding somente leitura do convidado para o binding do pacote staged (duplo de C:\\pkg)."""
    binding = sess_dir / "pkg" / "host_session_binding.json"
    assert binding.is_file()
    monkeypatch.setattr(ctrl_mod, "_guest_binding_path", lambda: binding)
    return binding


def test_package_binding_carries_expected_mode_and_resolver_pins_it(
    short_tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    sess_dir, _state, _rep, host_session_id = _setup_session_dir(short_tmp, mode=SANDBOX_MODE_COMBINED)
    binding = _pin_guest_binding(monkeypatch, sess_dir)
    doc = json.loads(binding.read_text(encoding="utf-8"))
    assert doc == {"host_session_id": host_session_id, "expected_mode": SANDBOX_MODE_COMBINED}
    kw = {"has_trial_report": True, "has_bootstrap_report": False}
    assert ctrl_mod.resolve_cleanup_mode("auto", **kw) == SANDBOX_MODE_COMBINED
    assert ctrl_mod.resolve_cleanup_mode(SANDBOX_MODE_COMBINED, **kw) == SANDBOX_MODE_COMBINED
    for bad in (SANDBOX_MODE_STANDARD, SANDBOX_MODE_EXPERIMENTAL_ISOLATED):
        with pytest.raises(ControllerPrototypeError, match="SANDBOX_MODE_MISMATCH"):
            ctrl_mod.resolve_cleanup_mode(bad, **kw)


def test_historical_binding_without_expected_mode_keeps_standard_compatibility(
    short_tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    binding = short_tmp / "host_session_binding.json"
    binding.write_text(json.dumps({"host_session_id": "abc"}), encoding="utf-8")
    monkeypatch.setattr(ctrl_mod, "_guest_binding_path", lambda: binding)
    assert (
        ctrl_mod.resolve_cleanup_mode("auto", has_trial_report=True, has_bootstrap_report=False)
        == SANDBOX_MODE_STANDARD
    )
    with pytest.raises(ControllerPrototypeError, match="SANDBOX_MODE_UNPINNED"):
        ctrl_mod.resolve_cleanup_mode("auto", has_trial_report=True, has_bootstrap_report=True)
    with pytest.raises(ControllerPrototypeError, match="SANDBOX_MODE_MISMATCH"):
        ctrl_mod.resolve_cleanup_mode(SANDBOX_MODE_STANDARD, has_trial_report=True, has_bootstrap_report=True)


def test_combined_package_diagnostic_without_experimental_report_blocks_default_and_downgraded_cleanup(
    short_tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """Pacote combined, suíte anterior aprovada, diagnóstico sem relatório experimental: limpeza falha preservando tudo."""
    sess_dir, state_dir, report_dir, host_session_id = _setup_session_dir(short_tmp, mode=SANDBOX_MODE_COMBINED)
    monkeypatch.setenv("B01R_HOST_SESSION_ID", host_session_id)
    _pin_guest_binding(monkeypatch, sess_dir)
    _make_cli_double_session_runner(monkeypatch=monkeypatch, bootstrap_accepted=True)

    assert _cli_main(["prepare", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    assert _cli_main(["control", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    assert _cli_main(["confined", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    trial = report_dir / "b01r_sandbox_trial_report.json"
    assert json.loads(trial.read_text(encoding="utf-8"))["suite_accepted"] is True
    diag = report_dir / ctrl_mod.DIAGNOSTIC_REPORT_FILENAME
    diag.write_text(json.dumps({"synthetic": "falha experimental"}), encoding="utf-8")
    assert not (report_dir / CONFINED_BOOTSTRAP_REPORT_FILENAME).exists()

    before = sorted(p.name for p in report_dir.iterdir())
    base = ["verify-cleanup", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]
    # (a) caminho padrão sem B01R_MODE (--mode auto): modo fixado pelo pacote, relatório ausente -> falha
    assert _cli_main([*base, "--mode", "auto"]) == 2
    assert "MISSING_EXTERNAL_REPORT" in capsys.readouterr().err
    # (b) rebaixamento explícito para standard e para experimental_isolated -> rejeitado
    for bad in (SANDBOX_MODE_STANDARD, SANDBOX_MODE_EXPERIMENTAL_ISOLATED):
        assert _cli_main([*base, "--mode", bad]) == 2
        assert "SANDBOX_MODE_MISMATCH" in capsys.readouterr().err
    # (c) explícito combined: também falha
    assert _cli_main([*base, "--mode", SANDBOX_MODE_COMBINED]) == 2

    assert state_dir.exists()
    assert sorted(p.name for p in report_dir.iterdir()) == before
    assert trial.is_file() and diag.is_file()


def test_pre_pytest_rejection_preserves_audit_failure_code_in_exported_report_with_empty_logs(
    short_tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Rejeição antes do pytest preserva código específico do evento de auditoria no relatório mesmo sem logs."""
    from tests.experimental_confined_bootstrap import run_experimental_confined_bootstrap

    sess_dir, state_dir, report_dir, host_session_id = _setup_session_dir(
        short_tmp, mode=SANDBOX_MODE_EXPERIMENTAL_ISOLATED
    )
    monkeypatch.setenv("B01R_HOST_SESSION_ID", host_session_id)
    _pin_guest_binding(monkeypatch, sess_dir)

    def _on_resume_pre_pytest_fail(proc_state: Any, *_args: Any) -> int:
        # Simula rejeição antes do pytest emitindo evento de auditoria e retornando 2, sem stdout/stderr/logs
        class _FakeBootstrapMod:
            @staticmethod
            def _execute_bootstrap(*_a: Any, **_kw: Any) -> int:
                import sys as _sys

                _sys.audit("coopera.bootstrap.stage", "context_validation_failed", "INSPECTOR_TOKEN_MISMATCH")
                return 2

        import importlib.util as _ilu

        monkeypatch.setattr(_ilu, "module_from_spec", lambda _spec: _FakeBootstrapMod())
        monkeypatch.setattr(_ilu, "spec_from_file_location", lambda _n, _p: type("_S", (), {"loader": type("_L", (), {"exec_module": staticmethod(lambda _m: None)})()})())
        rc, _rep = run_experimental_confined_bootstrap(
            ["--report-out", str(proc_state.sentinels.confined_bootstrap_report_file), "--", "-q"]
        )
        return rc

    backend = FakeWin32ControllerBackend(
        child_observation_overrides={
            "network_failure_kind": "TIMEOUT",
            "network_connect_result": "TIMEOUT: WinError 10060",
        },
        on_experimental_bootstrap_resume=_on_resume_pre_pytest_fail,
    )
    monkeypatch.setattr(ctrl_mod, "RealWin32ControllerBackend", lambda *a, **kw: backend)

    assert _cli_main(["prepare", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    assert _cli_main(["control", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    assert (
        _cli_main(
            [
                "confined-bootstrap",
                "--state-dir",
                str(state_dir),
                "--report-dir",
                str(report_dir),
                "--site-packages",
                str(HOST_SITE_PACKAGES),
            ]
        )
        == 2
    )

    exported = json.loads((report_dir / CONFINED_BOOTSTRAP_REPORT_FILENAME).read_text(encoding="utf-8"))
    assert exported["accepted"] is False
    assert exported["operational_entrypoint_locked"] is True
    boot = exported["bootstrap_report"]
    assert boot["second_barrier_before_coopera_imports"] is False
    assert "stage:context_validation_failed" in boot["ordered_events"]
    assert boot["failure_code"] == "INSPECTOR_TOKEN_MISMATCH"
    assert isinstance(boot["probe_error"], str) and "INSPECTOR_TOKEN_MISMATCH" in boot["probe_error"]
    assert any("BOOTSTRAP_PROBE_ERROR:INSPECTOR_TOKEN_MISMATCH" in r for r in exported["failure_reasons"])


def test_parent_identity_primary_and_alternative_query_failures_reach_exported_report_before_pytest(
    short_tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Falha da consulta principal (OpenProcess + WinError) e alternativa (NtQuerySystemInformation) chega ao relatório antes do pytest."""
    from tests.experimental_confined_bootstrap import run_experimental_confined_bootstrap

    fake_k32 = type(
        "_FakeK32",
        (),
        {
            "GetCurrentProcess": staticmethod(lambda: 1),
            "GetCurrentProcessId": staticmethod(lambda: 2000),
            "GetProcessTimes": staticmethod(
                lambda _h, ct, _e, _k, _u: setattr(ct, "dwLowDateTime", 100) or True
            ),
            "OpenProcess": staticmethod(lambda *_a: 0),
            "CloseHandle": staticmethod(lambda _h: True),
        },
    )()
    fake_ntdll = type(
        "_FakeNt",
        (),
        {
            "NtQueryInformationProcess": staticmethod(
                lambda _h, _cls, pbi_ptr, _sz, _ret: (
                    setattr(ctypes.cast(pbi_ptr, ctypes.POINTER(_PROCESS_BASIC_INFORMATION)).contents, "InheritedFromUniqueProcessId", 1000)
                    or 0
                )
            ),
            "NtQuerySystemInformation": staticmethod(lambda *_a: 0xC0000001),
        },
    )()
    inspector = Win32OSProcessInspector()
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5)

    with pytest.raises(BootstrapValidationError, match="OS_INSPECTION_PARENT_UNAVAILABLE") as exc_info:
        inspector._query_parent_identity(
            k32=fake_k32,
            ntdll=fake_ntdll,
            cur_proc=1,
            child_pid=2000,
            child_creation_100ns=100,
        )
    msg = exc_info.value.message
    assert "primary_query=OpenProcess" in msg
    assert "WinError=5" in msg
    assert "alternative_query=NtQuerySystemInformation" in msg
    assert "alternative_result=NTSTATUS=0xC0000001" in msg

    experimental = Win32OSProcessInspector(experimental_parent_attestation=True)
    with monkeypatch.context() as scoped:
        scoped.setattr(
            experimental,
            "_query_parent_creation_time_via_sysinfo",
            lambda *_: (None, "STATUS_SUCCESS_PARENT_NOT_FOUND"),
        )
        assert experimental._query_parent_identity(
            k32=fake_k32,
            ntdll=fake_ntdll,
            cur_proc=1,
            child_pid=2000,
            child_creation_100ns=100,
        ) == (1000, None)

    sess_dir, state_dir, report_dir, host_session_id = _setup_session_dir(
        short_tmp, mode=SANDBOX_MODE_EXPERIMENTAL_ISOLATED
    )
    monkeypatch.setenv("B01R_HOST_SESSION_ID", host_session_id)
    _pin_guest_binding(monkeypatch, sess_dir)

    def _on_resume(proc_state: Any, *_args: Any) -> int:
        class _FakeBootstrapMod:
            @staticmethod
            def _execute_bootstrap(*_a: Any, **_kw: Any) -> int:
                import sys as _sys

                _sys.audit("coopera.bootstrap.stage", "context_validation_failed", "OS_INSPECTION_PARENT_UNAVAILABLE", msg)
                return 2

        import importlib.util as _ilu

        monkeypatch.setattr(_ilu, "module_from_spec", lambda _spec: _FakeBootstrapMod())
        monkeypatch.setattr(
            _ilu,
            "spec_from_file_location",
            lambda _n, _p: type("_S", (), {"loader": type("_L", (), {"exec_module": staticmethod(lambda _m: None)})()})(),
        )
        rc, _rep = run_experimental_confined_bootstrap(
            ["--report-out", str(proc_state.sentinels.confined_bootstrap_report_file), "--", "-q"]
        )
        return rc

    backend = FakeWin32ControllerBackend(
        child_observation_overrides={
            "network_failure_kind": "TIMEOUT",
            "network_connect_result": "TIMEOUT: WinError 10060",
        },
        on_experimental_bootstrap_resume=_on_resume,
    )
    monkeypatch.setattr(ctrl_mod, "RealWin32ControllerBackend", lambda *a, **kw: backend)

    assert _cli_main(["prepare", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    assert _cli_main(["control", "--state-dir", str(state_dir), "--report-dir", str(report_dir)]) == 0
    assert (
        _cli_main(
            [
                "confined-bootstrap",
                "--state-dir",
                str(state_dir),
                "--report-dir",
                str(report_dir),
                "--site-packages",
                str(HOST_SITE_PACKAGES),
            ]
        )
        == 2
    )

    exported = json.loads((report_dir / CONFINED_BOOTSTRAP_REPORT_FILENAME).read_text(encoding="utf-8"))
    assert exported["accepted"] is False
    boot = exported["bootstrap_report"]
    assert boot["second_barrier_before_coopera_imports"] is False
    assert boot["failure_code"] == "OS_INSPECTION_PARENT_UNAVAILABLE"
    assert "primary_query=OpenProcess" in boot["probe_error"]
    assert "WinError=5" in boot["probe_error"]
    assert "alternative_query=NtQuerySystemInformation" in boot["probe_error"]
    assert "alternative_result=NTSTATUS=0xC0000001" in boot["probe_error"]


def test_confined_pytest_mkdir_uses_dacl_only_for_validated_basetemp(monkeypatch, tmp_path):
    from tests import bootstrap_pytest

    dest = tmp_path / "pytest_basetemp"
    other = tmp_path / "other"
    sid = "S-1-15-2-123"
    real_mkdir = os.mkdir
    created = []

    def create(path, actual_sid):
        created.append((path, actual_sid))
        real_mkdir(path)

    monkeypatch.setattr(bootstrap_pytest, "_mkdir_confined_basetemp", create)

    def run(_args):
        other.mkdir(mode=0o700)
        dest.mkdir(mode=0o700)
        raise RuntimeError("test cleanup")

    with pytest.raises(RuntimeError, match="test cleanup"):
        bootstrap_pytest._run_confined_pytest(run, [], str(dest), sid)
    assert os.mkdir is real_mkdir
    assert created == [(str(dest), sid)]
    assert dest.is_dir() and other.is_dir()
