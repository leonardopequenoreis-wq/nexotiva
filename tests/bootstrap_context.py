"""Verificador v2 de contexto assinado do controlador e contrato pré-pytest (B0.1-R).

Dependência explicitamente registrada (docs/plano_b0_1_r_v2_1_3_8.md §§ 7.1, 8.2, 19.2):
- O provisionamento real fora do repositório e o mecanismo Windows definitivo de confinamento
  ainda permanecem em aberto; por isso o ponto de entrada real (`tests/bootstrap_pytest.py`)
  segue bloqueado por `TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED = False`.
- Esta primeira etapa do verificador v2 opera exclusivamente na sonda de regressão com
  âncora sintética fixa (`tests/synthetic_trust_anchor_v2.json`), parser JSON fechado
  (sem BOM, duplicatas, floats ou campos extras), assinatura ES256 via Windows CNG
  (`bcrypt.dll`), vínculo de lançamento único e duplos de inspeção do processo filho.
- Os limites efetivamente medidos no processo/duplo são registrados separadamente das
  obrigações apenas declaradas pelo controlador (como `wall_timeout_s` e futuras
  comprovações confinadas de ACL e rede).
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import msvcrt
import os
import secrets
import stat
import struct
import sys
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from tests.path_validation import LexicalValidationError, validate_path_lexical
from tests.security_guard import SecurityIsolationError, assert_disposable_test_environment

CONTROLLER_CONTRACT_DEPENDENCY = (
    "OPEN_DEPENDENCY: Real provisioned trust anchor, OS confinement mechanism, and ACL/network trials "
    "(plano_b0_1_r_v2_1_3_8.md §§ 7.1, 8.2, 10.3, 19.2) remain open; "
    "v2 verifier regression runs exclusively under synthetic controller probe with fixed synthetic anchor."
)
BOOTSTRAP_SCHEMA_VERSION = "coopera.b01r.session_context.v2"
TRUST_ANCHOR_SCHEMA_VERSION = "coopera.b01r.trust_anchor.v2"
CONTEXT_DOMAIN_PREFIX = b"COOPERA-B01R-CTX-V2\x00"
SYNTHETIC_ISSUER_KIND = "SYNTHETIC_CONTROLLER"
SYNTHETIC_ANCHOR_FILENAME = "synthetic_trust_anchor_v2.json"
TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED = False
INSPECTOR_KIND_NATIVE_WIN32 = "NATIVE_WIN32"
INSPECTOR_KIND_SYNTHETIC_DOUBLE = "SYNTHETIC_DOUBLE"
ALLOWED_INSPECTOR_KINDS: frozenset[str] = frozenset(
    {INSPECTOR_KIND_NATIVE_WIN32, INSPECTOR_KIND_SYNTHETIC_DOUBLE}
)
MAX_ANCHOR_BYTES = 16 * 1024
MAX_CONTEXT_BYTES = 64 * 1024
UTF8_BOM = b"\xef\xbb\xbf"

BCRYPT_ECDSA_PUBLIC_P256_MAGIC = 0x31534345
BCRYPT_ECDSA_PRIVATE_P256_MAGIC = 0x32534345

FORBIDDEN_EXTERNAL_ENV_VARS: tuple[str, ...] = (
    "PYTEST_ADDOPTS",
    "PYTEST_PLUGINS",
    "PYTHONPATH",
    "PYTHONHOME",
)

# Vetor sintético público/privado apenas para testes (RFC 7515 Apêndice A.3.1 - P-256).
RFC7515_ES256_TEST_VECTOR: dict[str, Any] = {
    "key_id": "synthetic-es256-active-v2",
    "x_b64url": "f83OJ3D2xF1Bg8vub9tLe1gHMzV76e8Tus9uPHvRVEU",
    "y_b64url": "x_FEzRu9m36HLN_tue659LNpXW6pCyStikYjKIWI5a0",
    "d_b64url": "jpsQnnGQmL-YBIffH1136cspYG6-0iY7X1fCE9-E9LI",
    "public_key_p256_x962_b64url": (
        "BH_Nzidw9sRdQYPL7m_bS3tYBzM1e-nvE7rPbjx70VRFx_FEzRu9m36HLN_tue659LNpXW6pCyStikYjKIWI5a0"
    ),
    "signing_input": (
        b"eyJhbGciOiJFUzI1NiJ9."
        b"eyJpc3MiOiJqb2UiLA0KICJleHAiOjEzMDA4MTkzODAsDQogImh0dHA6Ly9leGFtcGxlLmNvbS9pc19yb290Ijp0cnVlfQ"
    ),
    "signature_b64url": (
        "DtEhU3ljbEg8L38VWAfUAqOyKAM6-Xx-F4GawxaepmXFCgfTjDxw5djxLa8ISlSApmWQxfKTUJqPP3-Kg6NU1Q"
    ),
}

_SHA256_HEX_CHARS = frozenset("0123456789abcdef")


class BootstrapValidationError(RuntimeError):
    """Lançada em modo fail-closed quando âncora, contexto v2 ou limites falham."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ProcessInspectionSnapshot:
    """Propriedades do processo filho e do pai observadas pelo inspetor/duplo de SO."""

    parent_pid: int
    parent_creation_time_100ns: int | None
    child_pid: int
    child_creation_time_100ns: int
    now_utc: str
    token_mode: str
    token_sid: str
    token_integrity_level: str
    token_elevation: int
    has_admin_group: bool
    network_capabilities: tuple[str, ...]
    is_in_job: bool
    job_kill_on_close: bool
    job_breakaway_allowed: bool
    job_active_process_limit: int | None
    job_job_memory_limit_bytes: int | None
    job_process_memory_limit_bytes: int | None
    parent_verified_via_inherited_handle: bool = False


class OSProcessInspector(Protocol):
    """Fronteira isolada para inspeção do processo filho, token e Job Object."""

    @property
    def inspector_kind(self) -> str:
        """Identifica explicitamente inspeção nativa Win32 ('NATIVE_WIN32') vs. duplo ('SYNTHETIC_DOUBLE')."""
        ...

    def inspect_process_snapshot(self) -> ProcessInspectionSnapshot:
        """Retorna retrato atual das propriedades mensuráveis do processo."""
        ...


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_BASIC_INFORMATION_CLASS = 0
SYSTEM_PROCESS_INFORMATION_CLASS = 5
STATUS_INFO_LENGTH_MISMATCH = 0xC0000004

TOKEN_QUERY = 0x0008
TOKEN_USER_CLASS = 1
TOKEN_GROUPS_CLASS = 2
TOKEN_ELEVATION_CLASS = 20
TOKEN_INTEGRITY_LEVEL_CLASS = 25
TOKEN_IS_APPCONTAINER_CLASS = 29
TOKEN_CAPABILITIES_CLASS = 30
TOKEN_APPCONTAINER_SID_CLASS = 31
SE_GROUP_ENABLED = 0x00000004
SE_GROUP_USE_FOR_DENY_ONLY = 0x00000010

JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS = 9
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

_INTEGRITY_RID_LABELS: dict[int, str] = {
    0x0000: "Untrusted",
    0x1000: "Low",
    0x2000: "Medium",
    0x2100: "MediumPlus",
    0x3000: "High",
    0x4000: "System",
    0x5000: "ProtectedProcess",
}
_ADMIN_GROUP_SIDS: frozenset[str] = frozenset({"S-1-5-32-544", "S-1-5-114"})


class _PROCESS_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("ExitStatus", ctypes.c_long),
        ("PebBaseAddress", ctypes.c_void_p),
        ("AffinityMask", ctypes.c_size_t),
        ("BasePriority", ctypes.c_long),
        ("UniqueProcessId", ctypes.c_size_t),
        ("InheritedFromUniqueProcessId", ctypes.c_size_t),
    ]


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [
        ("Length", wt.USHORT),
        ("MaximumLength", wt.USHORT),
        ("Buffer", wt.LPWSTR),
    ]


class _SYSTEM_PROCESS_INFORMATION_HEAD(ctypes.Structure):
    _fields_ = [
        ("NextEntryOffset", wt.ULONG),
        ("NumberOfThreads", wt.ULONG),
        ("WorkingSetPrivateSize", ctypes.c_int64),
        ("HardFaultCount", wt.ULONG),
        ("NumberOfThreadsHighWatermark", wt.ULONG),
        ("CycleTime", ctypes.c_uint64),
        ("CreateTime", ctypes.c_int64),
        ("UserTime", ctypes.c_int64),
        ("KernelTime", ctypes.c_int64),
        ("ImageName", _UNICODE_STRING),
        ("BasePriority", ctypes.c_long),
        ("UniqueProcessId", ctypes.c_void_p),
        ("InheritedFromUniqueProcessId", ctypes.c_void_p),
    ]


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Sid", ctypes.c_void_p),
        ("Attributes", wt.DWORD),
    ]


class _TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [
        ("Label", _SID_AND_ATTRIBUTES),
    ]


class _TOKEN_APPCONTAINER_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TokenAppContainer", ctypes.c_void_p),
    ]


class _TOKEN_GROUPS_HEADER(ctypes.Structure):
    _fields_ = [
        ("GroupCount", wt.DWORD),
        ("Groups", _SID_AND_ATTRIBUTES * 1),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wt.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wt.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wt.DWORD),
        ("SchedulingClass", wt.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(f"c{idx}", ctypes.c_uint64) for idx in range(6)]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _win32_process_inspection_dlls() -> tuple[Any, Any, Any]:
    """Carrega kernel32, advapi32 e ntdll com assinaturas tipadas para inspeção nativa."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)

    k32.GetCurrentProcess.argtypes = []
    k32.GetCurrentProcess.restype = wt.HANDLE
    k32.GetCurrentProcessId.argtypes = []
    k32.GetCurrentProcessId.restype = wt.DWORD
    k32.GetProcessTimes.argtypes = [
        wt.HANDLE,
        ctypes.POINTER(wt.FILETIME),
        ctypes.POINTER(wt.FILETIME),
        ctypes.POINTER(wt.FILETIME),
        ctypes.POINTER(wt.FILETIME),
    ]
    k32.GetProcessTimes.restype = wt.BOOL
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.OpenProcess.restype = wt.HANDLE
    k32.IsProcessInJob.argtypes = [wt.HANDLE, wt.HANDLE, ctypes.POINTER(wt.BOOL)]
    k32.IsProcessInJob.restype = wt.BOOL
    k32.QueryInformationJobObject.argtypes = [
        wt.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(wt.DWORD),
    ]
    k32.QueryInformationJobObject.restype = wt.BOOL
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.CloseHandle.restype = wt.BOOL
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    k32.LocalFree.restype = ctypes.c_void_p

    adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    adv.OpenProcessToken.restype = wt.BOOL
    adv.GetTokenInformation.argtypes = [
        wt.HANDLE,
        wt.DWORD,
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(wt.DWORD),
    ]
    adv.GetTokenInformation.restype = wt.BOOL
    adv.IsTokenRestricted.argtypes = [wt.HANDLE]
    adv.IsTokenRestricted.restype = wt.BOOL
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)]
    adv.ConvertSidToStringSidW.restype = wt.BOOL
    adv.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
    adv.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    adv.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wt.DWORD]
    adv.GetSidSubAuthority.restype = ctypes.POINTER(wt.DWORD)

    ntdll.NtQueryInformationProcess.argtypes = [
        wt.HANDLE,
        wt.ULONG,
        ctypes.c_void_p,
        wt.ULONG,
        ctypes.POINTER(wt.ULONG),
    ]
    ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    ntdll.NtQuerySystemInformation.argtypes = [
        wt.ULONG,
        ctypes.c_void_p,
        wt.ULONG,
        ctypes.POINTER(wt.ULONG),
    ]
    ntdll.NtQuerySystemInformation.restype = ctypes.c_long
    ntdll.NtQueryObject.argtypes = [
        wt.HANDLE,
        wt.ULONG,
        ctypes.c_void_p,
        wt.ULONG,
        ctypes.POINTER(wt.ULONG),
    ]
    ntdll.NtQueryObject.restype = ctypes.c_long
    k32.GetProcessId.argtypes = [wt.HANDLE]
    k32.GetProcessId.restype = wt.DWORD
    return k32, adv, ntdll


class _PUBLIC_OBJECT_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("Attributes", wt.ULONG),
        ("GrantedAccess", wt.DWORD),
        ("HandleCount", wt.ULONG),
        ("PointerCount", wt.ULONG),
        ("Reserved", wt.ULONG * 10),
    ]


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [
        ("Length", wt.USHORT),
        ("MaximumLength", wt.USHORT),
        ("Buffer", wt.LPWSTR),
    ]


class _PUBLIC_OBJECT_TYPE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TypeName", _UNICODE_STRING),
        ("Reserved", wt.ULONG * 22),
    ]


OBJECT_BASIC_INFORMATION_CLASS = 0
OBJECT_TYPE_INFORMATION_CLASS = 2


class Win32OSProcessInspector:
    """Inspetor nativo Win32 conforme OSProcessInspector; falha fechado se qualquer dado estiver indisponível."""

    def __init__(
        self,
        *,
        dlls_factory: Callable[[], tuple[Any, Any, Any]] | None = None,
        clock_fn: Callable[[], datetime] | None = None,
        parent_metadata_handle: int | None = None,
        experimental_parent_attestation: bool = False,
    ) -> None:
        self._experimental_parent_attestation = experimental_parent_attestation
        self._parent_metadata_handle = parent_metadata_handle
        self._last_parent_verified_via_inherited_handle = False
        self._dlls_factory = _win32_process_inspection_dlls if dlls_factory is None else dlls_factory
        self._clock_fn = (lambda: datetime.now(UTC)) if clock_fn is None else clock_fn
        self.last_snapshot: ProcessInspectionSnapshot | None = None

    @property
    def inspector_kind(self) -> str:
        """Identificador explícito de inspeção nativa Win32 (nunca duplo sintético)."""
        return INSPECTOR_KIND_NATIVE_WIN32

    def build_handle_reader(self) -> Win32SingleHandleReader:
        """Constrói leitor nativo por handle único sem simulação TOCTOU."""
        return Win32SingleHandleReader()

    @staticmethod
    def _filetime_to_100ns(ft: wt.FILETIME) -> int:
        return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)

    def _get_process_creation_time(self, k32: Any, proc_handle: Any, *, label: str) -> int:
        c, e, k, u = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
        if not k32.GetProcessTimes(proc_handle, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
            err = ctypes.get_last_error()
            raise BootstrapValidationError(
                "OS_INSPECTION_FAILED",
                f"GetProcessTimes falhou para '{label}' (WinError={err}).",
            )
        creation_100ns = self._filetime_to_100ns(c)
        if creation_100ns <= 0:
            raise BootstrapValidationError(
                "OS_INSPECTION_FAILED",
                f"Tempo de criação indisponível ou inválido para '{label}'.",
            )
        return creation_100ns

    @staticmethod
    def _query_parent_creation_time_via_sysinfo(ntdll: Any, parent_pid: int) -> tuple[int | None, str]:
        """Consulta somente-leitura via SystemProcessInformation quando OpenProcess(parent) é negado."""
        buf_size = 256 * 1024
        max_size = 16 * 1024 * 1024
        for _ in range(6):
            buf = ctypes.create_string_buffer(buf_size)
            ret_len = wt.ULONG(0)
            status = int(
                ntdll.NtQuerySystemInformation(
                    SYSTEM_PROCESS_INFORMATION_CLASS,
                    buf,
                    buf_size,
                    ctypes.byref(ret_len),
                )
            )
            if (status & 0xFFFFFFFF) == STATUS_INFO_LENGTH_MISMATCH:
                next_size = max(buf_size * 2, int(ret_len.value) + 65536)
                if next_size > max_size:
                    return None, f"NTSTATUS=0x{status & 0xFFFFFFFF:08X} (BUFFER_LIMIT_EXCEEDED)"
                buf_size = next_size
                continue
            if status != 0:
                return None, f"NTSTATUS=0x{status & 0xFFFFFFFF:08X}"

            base_addr = ctypes.addressof(buf)
            head_size = ctypes.sizeof(_SYSTEM_PROCESS_INFORMATION_HEAD)
            offset = 0
            while offset + head_size <= buf_size:
                entry = _SYSTEM_PROCESS_INFORMATION_HEAD.from_address(base_addr + offset)
                entry_pid = int(entry.UniqueProcessId or 0)
                if entry_pid == parent_pid:
                    create_time = int(entry.CreateTime)
                    if create_time > 0:
                        return create_time, "OK"
                    return None, "PARENT_FOUND_INVALID_CREATE_TIME"
                next_off = int(entry.NextEntryOffset)
                if next_off <= 0:
                    break
                offset += next_off
            return None, "STATUS_SUCCESS_PARENT_NOT_FOUND"
        return None, "BUFFER_RETRY_EXHAUSTED"

    def _query_parent_identity(
        self,
        *,
        k32: Any,
        ntdll: Any,
        cur_proc: Any,
        child_pid: int,
        child_creation_100ns: int,
    ) -> tuple[int, int | None]:
        pbi = _PROCESS_BASIC_INFORMATION()
        ret_len = wt.ULONG(0)
        status = int(
            ntdll.NtQueryInformationProcess(
                cur_proc,
                PROCESS_BASIC_INFORMATION_CLASS,
                ctypes.byref(pbi),
                ctypes.sizeof(pbi),
                ctypes.byref(ret_len),
            )
        )
        if status != 0:
            raise BootstrapValidationError(
                "OS_INSPECTION_PARENT_UNAVAILABLE",
                f"primary_query=NtQueryInformationProcess falhou (NTSTATUS=0x{status & 0xFFFFFFFF:08X}); "
                "alternative_query=NONE.",
            )
        parent_pid = int(pbi.InheritedFromUniqueProcessId)
        if parent_pid <= 0 or parent_pid == child_pid:
            raise BootstrapValidationError(
                "OS_INSPECTION_PARENT_UNAVAILABLE",
                f"primary_query=NtQueryInformationProcess retornou PID do pai indisponível ou inválido: {parent_pid}.",
            )

        if self._parent_metadata_handle is not None:
            raw_h = self._parent_metadata_handle
            self._parent_metadata_handle = None
            if isinstance(raw_h, bool) or not isinstance(raw_h, int) or raw_h <= 0:
                raise BootstrapValidationError(
                    "OS_INSPECTION_PARENT_UNAVAILABLE",
                    "Handle de metadados do processo pai inválido.",
                )
            h_parent = wt.HANDLE(raw_h)
            try:
                basic = _PUBLIC_OBJECT_BASIC_INFORMATION()
                obj_ret = wt.ULONG(0)
                st_basic = int(
                    ntdll.NtQueryObject(
                        h_parent,
                        OBJECT_BASIC_INFORMATION_CLASS,
                        ctypes.byref(basic),
                        ctypes.sizeof(basic),
                        ctypes.byref(obj_ret),
                    )
                )
                if st_basic != 0:
                    raise BootstrapValidationError(
                        "OS_INSPECTION_PARENT_UNAVAILABLE",
                        f"NtQueryObject(ObjectBasicInformation) falhou (NTSTATUS=0x{st_basic & 0xFFFFFFFF:08X}).",
                    )
                granted = int(basic.GrantedAccess)
                if granted != PROCESS_QUERY_LIMITED_INFORMATION:
                    raise BootstrapValidationError(
                        "OS_INSPECTION_PARENT_HANDLE_OVERPRIVILEGED",
                        f"Handle herdado do pai fora de PROCESS_QUERY_LIMITED_INFORMATION: 0x{granted:08X}.",
                    )

                type_buf = ctypes.create_string_buffer(256)
                type_ret = wt.ULONG(0)
                st_type = int(
                    ntdll.NtQueryObject(
                        h_parent,
                        OBJECT_TYPE_INFORMATION_CLASS,
                        type_buf,
                        len(type_buf),
                        ctypes.byref(type_ret),
                    )
                )
                if st_type != 0:
                    raise BootstrapValidationError(
                        "OS_INSPECTION_PARENT_UNAVAILABLE",
                        f"NtQueryObject(ObjectTypeInformation) falhou (NTSTATUS=0x{st_type & 0xFFFFFFFF:08X}).",
                    )
                type_info = _PUBLIC_OBJECT_TYPE_INFORMATION.from_buffer(type_buf)
                type_len_chars = int(type_info.TypeName.Length) // 2
                type_name = (
                    ctypes.wstring_at(type_info.TypeName.Buffer, type_len_chars)
                    if type_info.TypeName.Buffer and type_len_chars > 0
                    else ""
                )
                if type_name != "Process":
                    raise BootstrapValidationError(
                        "OS_INSPECTION_PARENT_UNAVAILABLE",
                        f"Handle herdado do pai não é um objeto Process: '{type_name}'.",
                    )

                handle_pid = int(k32.GetProcessId(h_parent))
                if handle_pid <= 0 or handle_pid != parent_pid or handle_pid == child_pid:
                    raise BootstrapValidationError(
                        "OS_INSPECTION_PARENT_UNAVAILABLE",
                        f"PID do handle herdado ({handle_pid}) diverge do pai herdado ({parent_pid}).",
                    )
                parent_creation_100ns = self._get_process_creation_time(
                    k32, h_parent, label="parent_metadata_handle"
                )
                if parent_creation_100ns > child_creation_100ns:
                    raise BootstrapValidationError(
                        "OS_INSPECTION_PARENT_UNAVAILABLE",
                        f"Tempo de criação do pai (pid={parent_pid}) é posterior ao filho.",
                    )
                self._last_parent_verified_via_inherited_handle = True
                return parent_pid, parent_creation_100ns
            finally:
                k32.CloseHandle(h_parent)

        parent_creation_100ns: int | None = None
        primary_winerror: int | None = None
        alt_result = "NOT_RUN"
        parent_handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, parent_pid)
        if parent_handle:
            try:
                parent_creation_100ns = self._get_process_creation_time(k32, parent_handle, label="parent_process")
            finally:
                k32.CloseHandle(parent_handle)
        else:
            primary_winerror = int(ctypes.get_last_error())
            parent_creation_100ns, alt_result = self._query_parent_creation_time_via_sysinfo(ntdll, parent_pid)

        if (
            self._experimental_parent_attestation
            and primary_winerror == 5
            and alt_result == "STATUS_SUCCESS_PARENT_NOT_FOUND"
        ):
            return parent_pid, None
        if parent_creation_100ns is None or parent_creation_100ns <= 0:
            err_part = f"WinError={primary_winerror}" if primary_winerror is not None else "handle_ok_sem_tempo"
            raise BootstrapValidationError(
                "OS_INSPECTION_PARENT_UNAVAILABLE",
                f"Tempo de criação do processo pai (pid={parent_pid}) indisponível; "
                f"primary_query=OpenProcess ({err_part}); "
                f"alternative_query=NtQuerySystemInformation (alternative_result={alt_result}); aceite bloqueado.",
            )
        if parent_creation_100ns > child_creation_100ns:
            raise BootstrapValidationError(
                "OS_INSPECTION_PARENT_UNAVAILABLE",
                f"Tempo de criação do pai (pid={parent_pid}) é posterior ao filho (possível reutilização de PID).",
            )
        return parent_pid, parent_creation_100ns

    @staticmethod
    def _sid_to_string(k32: Any, adv: Any, psid: Any, *, label: str) -> str:
        if not psid:
            raise BootstrapValidationError(
                "OS_INSPECTION_TOKEN_FAILED",
                f"Ponteiro de SID ausente para '{label}'.",
            )
        raw_ptr = wt.LPWSTR()
        if not adv.ConvertSidToStringSidW(psid, ctypes.byref(raw_ptr)):
            err = ctypes.get_last_error()
            raise BootstrapValidationError(
                "OS_INSPECTION_TOKEN_FAILED",
                f"ConvertSidToStringSidW falhou para '{label}' (WinError={err}).",
            )
        try:
            sid_str = str(raw_ptr.value or "").strip()
            if not sid_str:
                raise BootstrapValidationError(
                    "OS_INSPECTION_TOKEN_FAILED",
                    f"SID convertido vazio para '{label}'.",
                )
            return sid_str
        finally:
            k32.LocalFree(ctypes.cast(raw_ptr, ctypes.c_void_p))

    @staticmethod
    def _get_token_var(adv: Any, tok_h: Any, info_class: int, *, label: str) -> ctypes.Array[ctypes.c_char]:
        need = wt.DWORD(0)
        adv.GetTokenInformation(tok_h, info_class, None, 0, ctypes.byref(need))
        if not need.value:
            err = ctypes.get_last_error()
            raise BootstrapValidationError(
                "OS_INSPECTION_TOKEN_FAILED",
                f"GetTokenInformation(class={info_class}, '{label}') tamanho indisponível (WinError={err}).",
            )
        buf = ctypes.create_string_buffer(int(need.value))
        if not adv.GetTokenInformation(tok_h, info_class, buf, int(need.value), ctypes.byref(need)):
            err = ctypes.get_last_error()
            raise BootstrapValidationError(
                "OS_INSPECTION_TOKEN_FAILED",
                f"GetTokenInformation(class={info_class}, '{label}') falhou (WinError={err}).",
            )
        return buf

    @staticmethod
    def _parse_token_groups_sids(
        k32: Any,
        adv: Any,
        buf: ctypes.Array[ctypes.c_char],
        *,
        label: str,
    ) -> list[tuple[str, int]]:
        if len(buf) < ctypes.sizeof(wt.DWORD):
            raise BootstrapValidationError(
                "OS_INSPECTION_TOKEN_FAILED",
                f"Buffer insuficiente para '{label}' ({len(buf)} bytes).",
            )
        count = int(ctypes.cast(buf, ctypes.POINTER(wt.DWORD)).contents.value)
        if count == 0:
            return []
        groups_offset = int(_TOKEN_GROUPS_HEADER.Groups.offset)
        entry_size = ctypes.sizeof(_SID_AND_ATTRIBUTES)
        if groups_offset + (count * entry_size) > len(buf):
            raise BootstrapValidationError(
                "OS_INSPECTION_TOKEN_FAILED",
                f"Buffer truncado para '{label}' (count={count}, len={len(buf)}).",
            )
        arr = ctypes.cast(ctypes.addressof(buf) + groups_offset, ctypes.POINTER(_SID_AND_ATTRIBUTES))
        out: list[tuple[str, int]] = []
        for idx in range(count):
            sid_s = Win32OSProcessInspector._sid_to_string(k32, adv, arr[idx].Sid, label=f"{label}[{idx}]")
            out.append((sid_s, int(arr[idx].Attributes)))
        return out

    def _inspect_token(self, k32: Any, adv: Any, cur_proc: Any) -> tuple[str, str, str, int, bool, tuple[str, ...]]:
        tok = wt.HANDLE()
        if not adv.OpenProcessToken(cur_proc, TOKEN_QUERY, ctypes.byref(tok)):
            err = ctypes.get_last_error()
            raise BootstrapValidationError(
                "OS_INSPECTION_TOKEN_FAILED",
                f"OpenProcessToken falhou (WinError={err}).",
            )
        try:
            is_ac_val = wt.DWORD(0)
            ret = wt.DWORD(0)
            if not adv.GetTokenInformation(tok, TOKEN_IS_APPCONTAINER_CLASS, ctypes.byref(is_ac_val), 4, ctypes.byref(ret)):
                err = ctypes.get_last_error()
                raise BootstrapValidationError(
                    "OS_INSPECTION_TOKEN_FAILED",
                    f"GetTokenInformation(TokenIsAppContainer) falhou (WinError={err}).",
                )
            if bool(is_ac_val.value):
                token_mode = "APPCONTAINER"
            elif bool(adv.IsTokenRestricted(tok)):
                token_mode = "RESTRICTED_TOKEN"
            else:
                token_mode = "STANDARD"

            if token_mode == "APPCONTAINER":
                ac_buf = self._get_token_var(adv, tok, TOKEN_APPCONTAINER_SID_CLASS, label="TokenAppContainerSid")
                if len(ac_buf) < ctypes.sizeof(_TOKEN_APPCONTAINER_INFORMATION):
                    raise BootstrapValidationError(
                        "OS_INSPECTION_TOKEN_FAILED",
                        "Buffer insuficiente para TokenAppContainerSid.",
                    )
                ac_info = ctypes.cast(ac_buf, ctypes.POINTER(_TOKEN_APPCONTAINER_INFORMATION)).contents
                token_sid = self._sid_to_string(k32, adv, ac_info.TokenAppContainer, label="TokenAppContainerSid")
                if not token_sid.startswith("S-1-15-2-"):
                    raise BootstrapValidationError(
                        "OS_INSPECTION_TOKEN_FAILED",
                        f"SID de AppContainer inválido: '{token_sid}'.",
                    )
            else:
                usr_buf = self._get_token_var(adv, tok, TOKEN_USER_CLASS, label="TokenUser")
                if len(usr_buf) < ctypes.sizeof(_SID_AND_ATTRIBUTES):
                    raise BootstrapValidationError(
                        "OS_INSPECTION_TOKEN_FAILED",
                        "Buffer insuficiente para TokenUser.",
                    )
                usr_sa = ctypes.cast(usr_buf, ctypes.POINTER(_SID_AND_ATTRIBUTES)).contents
                token_sid = self._sid_to_string(k32, adv, usr_sa.Sid, label="TokenUser")

            elev_val = wt.DWORD(0)
            if not adv.GetTokenInformation(tok, TOKEN_ELEVATION_CLASS, ctypes.byref(elev_val), 4, ctypes.byref(ret)):
                err = ctypes.get_last_error()
                raise BootstrapValidationError(
                    "OS_INSPECTION_TOKEN_FAILED",
                    f"GetTokenInformation(TokenElevation) falhou (WinError={err}).",
                )
            token_elevation = int(elev_val.value)

            il_buf = self._get_token_var(adv, tok, TOKEN_INTEGRITY_LEVEL_CLASS, label="TokenIntegrityLevel")
            if len(il_buf) < ctypes.sizeof(_TOKEN_MANDATORY_LABEL):
                raise BootstrapValidationError(
                    "OS_INSPECTION_TOKEN_FAILED",
                    "Buffer insuficiente para TokenIntegrityLevel.",
                )
            tml = ctypes.cast(il_buf, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)).contents
            if not tml.Label.Sid:
                raise BootstrapValidationError(
                    "OS_INSPECTION_TOKEN_FAILED",
                    "SID de integridade ausente em TokenIntegrityLevel.",
                )
            cnt_ptr = adv.GetSidSubAuthorityCount(tml.Label.Sid)
            if not cnt_ptr or cnt_ptr.contents.value <= 0:
                raise BootstrapValidationError(
                    "OS_INSPECTION_TOKEN_FAILED",
                    "Subautoridade de integridade indisponível em TokenIntegrityLevel.",
                )
            rid_ptr = adv.GetSidSubAuthority(tml.Label.Sid, int(cnt_ptr.contents.value) - 1)
            if not rid_ptr:
                raise BootstrapValidationError(
                    "OS_INSPECTION_TOKEN_FAILED",
                    "RID de integridade indisponível em TokenIntegrityLevel.",
                )
            rid = int(rid_ptr.contents.value)
            integrity_label = _INTEGRITY_RID_LABELS.get(rid)
            if integrity_label is None:
                raise BootstrapValidationError(
                    "OS_INSPECTION_TOKEN_FAILED",
                    f"Nível de integridade desconhecido (RID=0x{rid:X}).",
                )

            groups_buf = self._get_token_var(adv, tok, TOKEN_GROUPS_CLASS, label="TokenGroups")
            groups = self._parse_token_groups_sids(k32, adv, groups_buf, label="TokenGroups")
            has_admin_group = any(
                sid_s in _ADMIN_GROUP_SIDS
                and bool(attrs & SE_GROUP_ENABLED)
                and not bool(attrs & SE_GROUP_USE_FOR_DENY_ONLY)
                for sid_s, attrs in groups
            )

            caps_buf = self._get_token_var(adv, tok, TOKEN_CAPABILITIES_CLASS, label="TokenCapabilities")
            cap_entries = self._parse_token_groups_sids(k32, adv, caps_buf, label="TokenCapabilities")
            capabilities = tuple(sorted(sid_s for sid_s, _attrs in cap_entries))
            return token_mode, token_sid, integrity_label, token_elevation, has_admin_group, capabilities
        finally:
            k32.CloseHandle(tok)

    def _inspect_job(
        self,
        k32: Any,
        cur_proc: Any,
    ) -> tuple[bool, bool, bool, int | None, int | None, int | None]:
        in_job = wt.BOOL(0)
        if not k32.IsProcessInJob(cur_proc, None, ctypes.byref(in_job)):
            err = ctypes.get_last_error()
            raise BootstrapValidationError(
                "OS_INSPECTION_JOB_FAILED",
                f"IsProcessInJob falhou (WinError={err}).",
            )
        if not bool(in_job.value):
            return False, False, True, None, None, None

        ext = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        ret_len = wt.DWORD(0)
        if not k32.QueryInformationJobObject(
            None,
            JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS,
            ctypes.byref(ext),
            ctypes.sizeof(ext),
            ctypes.byref(ret_len),
        ):
            err = ctypes.get_last_error()
            raise BootstrapValidationError(
                "OS_INSPECTION_JOB_FAILED",
                f"QueryInformationJobObject(ExtendedLimitInformation) falhou (WinError={err}).",
            )
        if int(ret_len.value) < ctypes.sizeof(ext):
            raise BootstrapValidationError(
                "OS_INSPECTION_JOB_FAILED",
                f"QueryInformationJobObject retornou estrutura incompleta ({ret_len.value} < {ctypes.sizeof(ext)}).",
            )
        flags = int(ext.BasicLimitInformation.LimitFlags)
        kill_on_close = bool(flags & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
        breakaway_allowed = bool(flags & (JOB_OBJECT_LIMIT_BREAKAWAY_OK | JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK))
        active_limit = int(ext.BasicLimitInformation.ActiveProcessLimit) if (flags & JOB_OBJECT_LIMIT_ACTIVE_PROCESS) else None
        job_mem = int(ext.JobMemoryLimit) if (flags & JOB_OBJECT_LIMIT_JOB_MEMORY) else None
        proc_mem = int(ext.ProcessMemoryLimit) if (flags & JOB_OBJECT_LIMIT_PROCESS_MEMORY) else None
        return True, kill_on_close, breakaway_allowed, active_limit, job_mem, proc_mem

    def inspect_process_snapshot(self) -> ProcessInspectionSnapshot:
        """Mede propriedades nativas do processo, pai, token AppContainer e Job Object em modo fail-closed."""
        if os.name != "nt":  # pragma: no cover - escopo Windows do projeto
            raise BootstrapValidationError(
                "OS_INSPECTION_UNAVAILABLE",
                "Win32OSProcessInspector requer Windows.",
            )
        k32, adv, ntdll = self._dlls_factory()
        cur_proc = k32.GetCurrentProcess()
        child_pid = int(k32.GetCurrentProcessId())
        if child_pid <= 0:
            raise BootstrapValidationError("OS_INSPECTION_FAILED", f"PID atual inválido: {child_pid}.")

        child_creation_100ns = self._get_process_creation_time(k32, cur_proc, label="current_process")
        self._last_parent_verified_via_inherited_handle = False
        parent_pid, parent_creation_100ns = self._query_parent_identity(
            k32=k32,
            ntdll=ntdll,
            cur_proc=cur_proc,
            child_pid=child_pid,
            child_creation_100ns=child_creation_100ns,
        )
        (
            token_mode,
            token_sid,
            integrity_label,
            token_elevation,
            has_admin_group,
            capabilities,
        ) = self._inspect_token(k32, adv, cur_proc)
        (
            is_in_job,
            job_kill_on_close,
            job_breakaway_allowed,
            job_active_limit,
            job_mem_limit,
            proc_mem_limit,
        ) = self._inspect_job(k32, cur_proc)

        now_utc = self._clock_fn().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        snapshot = ProcessInspectionSnapshot(
            parent_pid=parent_pid,
            parent_creation_time_100ns=parent_creation_100ns,
            child_pid=child_pid,
            child_creation_time_100ns=child_creation_100ns,
            now_utc=now_utc,
            token_mode=token_mode,
            token_sid=token_sid,
            token_integrity_level=integrity_label,
            token_elevation=token_elevation,
            has_admin_group=has_admin_group,
            network_capabilities=capabilities,
            is_in_job=is_in_job,
            job_kill_on_close=job_kill_on_close,
            job_breakaway_allowed=job_breakaway_allowed,
            job_active_process_limit=job_active_limit,
            job_job_memory_limit_bytes=job_mem_limit,
            job_process_memory_limit_bytes=proc_mem_limit,
            parent_verified_via_inherited_handle=self._last_parent_verified_via_inherited_handle,
        )
        self.last_snapshot = snapshot
        return snapshot


@dataclass(frozen=True)
class SyntheticOSProcessDouble:
    """Duplo sintético das APIs Win32 para regressão no Host sem confinamento real."""

    parent_pid: int = 4100
    parent_creation_time_100ns: int = 133700000000000000
    child_pid: int = 4200
    child_creation_time_100ns: int = 133700000005000000
    now_utc: str = "2026-11-15T12:00:05Z"
    token_mode: str = "APPCONTAINER"
    token_sid: str = "S-1-15-2-SYNTHETIC-TEST-ONLY"
    token_integrity_level: str = "AppContainer"
    token_elevation: int = 0
    has_admin_group: bool = False
    network_capabilities: tuple[str, ...] = ()
    is_in_job: bool = True
    job_kill_on_close: bool = True
    job_breakaway_allowed: bool = False
    job_active_process_limit: int | None = 1
    job_job_memory_limit_bytes: int | None = 1073741824
    job_process_memory_limit_bytes: int | None = 536870912
    simulate_toctou_on: str | None = None

    @property
    def inspector_kind(self) -> str:
        """Identificador explícito de duplo sintético (nunca inspeção nativa)."""
        return INSPECTOR_KIND_SYNTHETIC_DOUBLE

    def inspect_process_snapshot(self) -> ProcessInspectionSnapshot:
        """Retorna o retrato sintético configurado para o ensaio."""
        return ProcessInspectionSnapshot(
            parent_pid=self.parent_pid,
            parent_creation_time_100ns=self.parent_creation_time_100ns,
            child_pid=self.child_pid,
            child_creation_time_100ns=self.child_creation_time_100ns,
            now_utc=self.now_utc,
            token_mode=self.token_mode,
            token_sid=self.token_sid,
            token_integrity_level=self.token_integrity_level,
            token_elevation=self.token_elevation,
            has_admin_group=self.has_admin_group,
            network_capabilities=tuple(self.network_capabilities),
            is_in_job=self.is_in_job,
            job_kill_on_close=self.job_kill_on_close,
            job_breakaway_allowed=self.job_breakaway_allowed,
            job_active_process_limit=self.job_active_process_limit,
            job_job_memory_limit_bytes=self.job_job_memory_limit_bytes,
            job_process_memory_limit_bytes=self.job_process_memory_limit_bytes,
        )

    def build_handle_reader(self) -> Win32SingleHandleReader:
        """Constrói leitor por handle único, com simulação TOCTOU opcional apenas para sonda."""
        return Win32SingleHandleReader(simulate_toctou_on=self.simulate_toctou_on)

    def to_dict(self) -> dict[str, Any]:
        """Serializa o duplo sintético para arquivo auxiliar da sonda."""
        data = asdict(self)
        data["network_capabilities"] = list(self.network_capabilities)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SyntheticOSProcessDouble:
        """Constrói o duplo sintético validando tipos após parsing estrito."""
        allowed = {
            "parent_pid",
            "parent_creation_time_100ns",
            "child_pid",
            "child_creation_time_100ns",
            "now_utc",
            "token_mode",
            "token_sid",
            "token_integrity_level",
            "token_elevation",
            "has_admin_group",
            "network_capabilities",
            "is_in_job",
            "job_kill_on_close",
            "job_breakaway_allowed",
            "job_active_process_limit",
            "job_job_memory_limit_bytes",
            "job_process_memory_limit_bytes",
            "simulate_toctou_on",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise BootstrapValidationError(
                "SCHEMA_VIOLATION",
                f"Chaves desconhecidas no duplo de SO: {sorted(unknown)}.",
            )
        kwargs: dict[str, Any] = dict(data)
        if "network_capabilities" in kwargs:
            caps = kwargs["network_capabilities"]
            if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
                raise BootstrapValidationError(
                    "SCHEMA_VIOLATION",
                    "network_capabilities no duplo deve ser lista de strings.",
                )
            kwargs["network_capabilities"] = tuple(caps)
        if kwargs.get("simulate_toctou_on") not in {
            None,
            "trust_anchor_swap_before_open",
            "trust_anchor_swap_before_read",
            "trust_anchor_reparse_handle",
            "controller_context_swap_before_open",
            "controller_context_swap_before_read",
            "controller_context_reparse_handle",
        }:
            raise BootstrapValidationError(
                "SCHEMA_VIOLATION",
                f"Modo simulate_toctou_on inválido: {kwargs.get('simulate_toctou_on')!r}.",
            )
        return cls(**kwargs)


@dataclass(frozen=True)
class ValidatedBootstrapSession:
    """Contexto de sessão validado e vinculado em memória pelo bootstrap pré-pytest."""

    guid: str
    launch_id: str
    controller_id: str
    issuer_kind: str
    session_state: str
    anchor: str
    session_dir: str
    data_dir: str
    db_path: str
    log_path: str
    temp_dir: str
    basetemp: str
    cache_dir: str
    device_id: str
    approved_repo_root: str
    approved_src_dir: str
    approved_interpreter: str
    approved_site_packages: tuple[str, ...]
    approved_targets: tuple[str, ...]
    requested_targets: tuple[str, ...]
    context_digest: str
    pid: int
    runtime_nonce: str
    measured_limits: tuple[str, ...]
    declared_only_obligations: dict[str, str]
    synthetic_probe_mode: bool = False
    os_inspector_kind: str = INSPECTOR_KIND_SYNTHETIC_DOUBLE


@dataclass(frozen=True)
class SyntheticControllerSessionArtifacts:
    """Artefatos emitidos pelo controlador sintético (duplo) para testes de carga no Host."""

    guid: str
    launch_id: str
    anchor: Path
    session_dir: Path
    data_dir: Path
    db_path: Path
    audit_logs_dir: Path
    log_path: Path
    temp_dir: Path
    basetemp: Path
    cache_dir: Path
    context_path: Path
    payload: dict[str, Any]
    envelope: dict[str, Any]


_ACTIVE_BOOTSTRAP_SESSION: ValidatedBootstrapSession | None = None
_LAST_PROCESS_INSPECTION_SNAPSHOT: ProcessInspectionSnapshot | None = None


def _is_reparse_or_symlink(path: Path) -> bool:
    """Verifica sem seguir redirecionamento se o caminho é symlink ou reparse point Windows."""
    try:
        st = os.lstat(str(path))
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    if hasattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT") and hasattr(st, "st_file_attributes"):
        if bool(st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return True
    return False


def _canonical_path(lex_res) -> str:
    """Reconstrói o caminho canônico Windows a partir de LexicalValidationResult."""
    if lex_res.components:
        return f"{lex_res.drive}" + "\\".join(lex_res.components)
    return f"{lex_res.drive}"


def _physical_identity(path: Path) -> dict[str, int]:
    """Extrai identidade física estável (st_dev, st_ino) sem seguir symlinks."""
    st = os.lstat(str(path))
    return {"st_dev": int(st.st_dev), "st_ino": int(st.st_ino)}


def _canonical_json_bytes(obj: Any) -> bytes:
    """Serializa estrutura fechada sem floats em JSON canônico determinístico."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Recusa objetos JSON contendo chaves repetidas."""
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise BootstrapValidationError(
                "DUPLICATE_JSON_KEY",
                f"Chave JSON duplicada proibida: '{key}'.",
            )
        obj[key] = value
    return obj


def _reject_float(raw_value: str) -> Any:
    """Recusa números de ponto flutuante no contrato binário estrito."""
    raise BootstrapValidationError(
        "FLOAT_PROHIBITED",
        f"Número de ponto flutuante não permitido no contrato: '{raw_value}'.",
    )


def _reject_constant(raw_value: str) -> Any:
    """Recusa literais não finitos (NaN/Infinity/-Infinity)."""
    raise BootstrapValidationError(
        "NON_FINITE_NUMBER_PROHIBITED",
        f"Constante numérica não permitida no JSON: '{raw_value}'.",
    )


def parse_strict_json_bytes(raw_bytes: bytes, *, max_bytes: int, label: str) -> dict[str, Any]:
    """Decodifica objeto JSON fechando BOM, tamanho, UTF-8, floats e chaves duplicadas."""
    if len(raw_bytes) > max_bytes:
        raise BootstrapValidationError(
            "JSON_SIZE_EXCEEDED",
            f"Arquivo '{label}' excede limite de {max_bytes} bytes.",
        )
    if raw_bytes.startswith(UTF8_BOM):
        raise BootstrapValidationError(
            "BOM_PROHIBITED",
            f"BOM UTF-8 proibido em '{label}'.",
        )
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BootstrapValidationError(
            "INVALID_JSON_ENCODING",
            f"Codificação UTF-8 inválida em '{label}': {exc}",
        ) from exc

    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_float=_reject_float,
            parse_constant=_reject_constant,
        )
    except BootstrapValidationError:
        raise
    except json.JSONDecodeError as exc:
        raise BootstrapValidationError(
            "INVALID_JSON_SYNTAX",
            f"JSON malformado em '{label}': {exc}",
        ) from exc

    if not isinstance(parsed, dict):
        raise BootstrapValidationError(
            "INVALID_JSON_ROOT",
            f"Raiz de '{label}' deve ser um objeto JSON.",
        )
    return parsed


def _assert_exact_keys(
    obj: Any,
    required_keys: frozenset[str],
    *,
    label: str,
) -> dict[str, Any]:
    """Garante objeto fechado sem campos faltantes ou desconhecidos."""
    if not isinstance(obj, dict):
        raise BootstrapValidationError("SCHEMA_VIOLATION", f"'{label}' deve ser objeto JSON.")
    actual = set(obj.keys())
    missing = sorted(required_keys - actual)
    unknown = sorted(actual - required_keys)
    if missing:
        raise BootstrapValidationError(
            "MISSING_REQUIRED_FIELD",
            f"Campos obrigatórios ausentes em '{label}': {missing}.",
        )
    if unknown:
        raise BootstrapValidationError(
            "UNKNOWN_FIELD",
            f"Campos desconhecidos proibidos em '{label}': {unknown}.",
        )
    return obj


def _require_non_empty_str(val: Any, *, label: str) -> str:
    """Exige string não vazia e sem espaços nas extremidades."""
    if not isinstance(val, str) or not val or val != val.strip():
        raise BootstrapValidationError(
            "SCHEMA_VIOLATION",
            f"Campo '{label}' deve ser string não vazia sem whitespace externo.",
        )
    return val


def _require_strict_int(val: Any, *, label: str) -> int:
    """Exige inteiro estrito (excluindo booleanos)."""
    if isinstance(val, bool) or not isinstance(val, int):
        raise BootstrapValidationError("SCHEMA_VIOLATION", f"Campo '{label}' deve ser int.")
    return val


def _require_strict_bool(val: Any, *, label: str) -> bool:
    """Exige booleano estrito."""
    if not isinstance(val, bool):
        raise BootstrapValidationError("SCHEMA_VIOLATION", f"Campo '{label}' deve ser bool.")
    return val


def _require_sha256_hex(val: Any, *, label: str) -> str:
    """Valida string hexadecimal SHA-256 em minúsculas (64 caracteres)."""
    text = _require_non_empty_str(val, label=label)
    if len(text) != 64 or not set(text).issubset(_SHA256_HEX_CHARS):
        raise BootstrapValidationError(
            "SCHEMA_VIOLATION",
            f"Campo '{label}' deve ser digest SHA-256 hex minúsculo de 64 caracteres.",
        )
    return text


def _parse_utc_z(raw_ts: Any, *, label: str) -> datetime:
    """Analisa timestamp UTC estrito terminado em 'Z' (sem segundos fracionários)."""
    text = _require_non_empty_str(raw_ts, label=label)
    if len(text) != 20 or not text.endswith("Z"):
        raise BootstrapValidationError(
            "SCHEMA_VIOLATION",
            f"Timestamp '{label}' deve usar formato 'YYYY-MM-DDTHH:MM:SSZ'.",
        )
    try:
        dt = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError as exc:
        raise BootstrapValidationError("SCHEMA_VIOLATION", f"Timestamp '{label}' inválido.") from exc
    return dt


def decode_b64url_nopad(raw: Any, *, expected_len: int, label: str) -> bytes:
    """Decodifica Base64URL estrito sem padding '=' e valida comprimento exato."""
    text = _require_non_empty_str(raw, label=label)
    if "=" in text or "+" in text or "/" in text:
        raise BootstrapValidationError(
            "INVALID_SIGNATURE_FORMAT",
            f"'{label}' deve usar Base64URL sem padding '='.",
        )
    padded = text + ("=" * (-len(text) % 4))
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise BootstrapValidationError(
            "INVALID_SIGNATURE_FORMAT",
            f"'{label}' contém Base64URL inválido.",
        ) from exc
    if len(decoded) != expected_len:
        raise BootstrapValidationError(
            "INVALID_SIGNATURE_FORMAT",
            f"'{label}' deve ter exatamente {expected_len} bytes (obtido {len(decoded)}).",
        )
    return decoded


def decode_p256_x962_public_key(public_key_x962_b64url: str) -> tuple[bytes, bytes]:
    """Decodifica ponto P-256 não comprimido (0x04 || X || Y) para (X, Y)."""
    raw = decode_b64url_nopad(public_key_x962_b64url, expected_len=65, label="public_key_p256_x962")
    if raw[0] != 0x04:
        raise BootstrapValidationError(
            "INVALID_PUBLIC_KEY",
            "Chave pública P-256 deve iniciar com prefixo 0x04 (não comprimida).",
        )
    return raw[1:33], raw[33:65]


@contextmanager
def _cng_ecdsa_p256_provider():
    """Abre o provedor Windows CNG ECDSA_P256 liberando recursos ao sair."""
    if os.name != "nt":  # pragma: no cover - escopo Windows do projeto
        raise BootstrapValidationError("UNSUPPORTED_OS", "Verificação CNG requer Windows.")
    bcrypt = ctypes.WinDLL("bcrypt")
    alg_handle = ctypes.c_void_p()
    status = bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(alg_handle), "ECDSA_P256", None, 0)
    if status != 0:
        raise BootstrapValidationError(
            "CRYPTO_PROVIDER_ERROR",
            f"Falha ao abrir provedor CNG ECDSA_P256: 0x{status & 0xFFFFFFFF:08x}.",
        )
    try:
        yield bcrypt, alg_handle
    finally:
        bcrypt.BCryptCloseAlgorithmProvider(alg_handle, 0)


def verify_es256_signature(
    *,
    signing_input: bytes,
    signature_b64url: str,
    public_key_x962_b64url: str,
) -> bool:
    """Verifica assinatura ES256 (ECDSA P-256 SHA-256, r||s 64 bytes) via Windows CNG."""
    sig_bytes = decode_b64url_nopad(signature_b64url, expected_len=64, label="signature.value_b64url")
    coord_x, coord_y = decode_p256_x962_public_key(public_key_x962_b64url)
    pub_blob = struct.pack("<II", BCRYPT_ECDSA_PUBLIC_P256_MAGIC, 32) + coord_x + coord_y
    digest = hashlib.sha256(signing_input).digest()

    with _cng_ecdsa_p256_provider() as (bcrypt, alg_handle):
        key_handle = ctypes.c_void_p()
        status_imp = bcrypt.BCryptImportKeyPair(
            alg_handle,
            None,
            "ECCPUBLICBLOB",
            ctypes.byref(key_handle),
            pub_blob,
            len(pub_blob),
            0,
        )
        if status_imp != 0:
            raise BootstrapValidationError(
                "INVALID_PUBLIC_KEY",
                f"Falha ao importar chave pública P-256 no CNG: 0x{status_imp & 0xFFFFFFFF:08x}.",
            )
        try:
            status_ver = bcrypt.BCryptVerifySignature(
                key_handle,
                None,
                digest,
                len(digest),
                sig_bytes,
                len(sig_bytes),
                0,
            )
            return status_ver == 0
        finally:
            bcrypt.BCryptDestroyKey(key_handle)


def sign_es256_bytes(
    *,
    signing_input: bytes,
    x_b64url: str,
    y_b64url: str,
    d_b64url: str,
) -> str:
    """Assina bytes com chave sintética P-256 via CNG (exclusivo de fixtures de teste)."""
    x = decode_b64url_nopad(x_b64url, expected_len=32, label="test_x")
    y = decode_b64url_nopad(y_b64url, expected_len=32, label="test_y")
    d = decode_b64url_nopad(d_b64url, expected_len=32, label="test_d")
    priv_blob = struct.pack("<II", BCRYPT_ECDSA_PRIVATE_P256_MAGIC, 32) + x + y + d
    digest = hashlib.sha256(signing_input).digest()

    with _cng_ecdsa_p256_provider() as (bcrypt, alg_handle):
        key_handle = ctypes.c_void_p()
        status_imp = bcrypt.BCryptImportKeyPair(
            alg_handle,
            None,
            "ECCPRIVATEBLOB",
            ctypes.byref(key_handle),
            priv_blob,
            len(priv_blob),
            0,
        )
        if status_imp != 0:
            raise BootstrapValidationError(
                "SYNTHETIC_SIGN_ERROR",
                f"Falha ao importar chave privada sintética: 0x{status_imp & 0xFFFFFFFF:08x}.",
            )
        try:
            sig_buf = (ctypes.c_ubyte * 64)()
            out_len = ctypes.c_ulong(0)
            status_sig = bcrypt.BCryptSignHash(
                key_handle,
                None,
                digest,
                len(digest),
                sig_buf,
                64,
                ctypes.byref(out_len),
                0,
            )
            if status_sig != 0 or out_len.value != 64:
                raise BootstrapValidationError(
                    "SYNTHETIC_SIGN_ERROR",
                    f"Falha ao assinar fixture sintética: 0x{status_sig & 0xFFFFFFFF:08x}.",
                )
            return base64.urlsafe_b64encode(bytes(sig_buf)).rstrip(b"=").decode("ascii")
        finally:
            bcrypt.BCryptDestroyKey(key_handle)


def _validate_uuid4_canonical(raw_guid: Any, *, label: str = "guid") -> str:
    """Valida UUID v4 estrito em representação canônica minúscula."""
    if not isinstance(raw_guid, str) or not raw_guid:
        raise BootstrapValidationError("INVALID_GUID", f"'{label}' ausente ou inválido.")
    try:
        parsed = uuid.UUID(raw_guid)
    except ValueError as exc:
        raise BootstrapValidationError("INVALID_GUID", f"'{label}' inválido: '{raw_guid}'.") from exc
    canonical = str(parsed)
    if parsed.version != 4 or raw_guid != canonical:
        raise BootstrapValidationError(
            "INVALID_GUID",
            f"'{label}' deve ser UUID v4 em formato canônico minúsculo.",
        )
    return canonical


def _assert_physical_dir_matches(path: Path, expected_id: Any, *, label: str) -> None:
    """Comprova existência física, ausência de reparse point e identidade (st_dev, st_ino)."""
    id_obj = _assert_exact_keys(expected_id, frozenset({"st_dev", "st_ino"}), label=f"physical.{label}")
    exp_dev = _require_strict_int(id_obj["st_dev"], label=f"physical.{label}.st_dev")
    exp_ino = _require_strict_int(id_obj["st_ino"], label=f"physical.{label}.st_ino")
    if _is_reparse_or_symlink(path):
        raise BootstrapValidationError("REPARSE_POINT_DETECTED", f"Caminho '{label}' é symlink/junction: '{path}'.")
    try:
        st = os.lstat(str(path))
    except OSError as exc:
        raise BootstrapValidationError("MISSING_RESOURCE", f"Recurso '{label}' inacessível: {exc}") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise BootstrapValidationError("NOT_A_DIRECTORY", f"Recurso '{label}' não é diretório: '{path}'.")
    if int(st.st_dev) != exp_dev or int(st.st_ino) != exp_ino:
        raise BootstrapValidationError("PHYSICAL_IDENTITY_MISMATCH", f"Identidade física divergente para '{label}'.")


FILE_TYPE_DISK = 0x0001
GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
OPEN_EXISTING = 3
FILE_ATTRIBUTE_DIRECTORY = 0x00000010
FILE_ATTRIBUTE_NORMAL = 0x00000080
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
INVALID_HANDLE_VALUE = wt.HANDLE(-1).value


class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wt.DWORD),
        ("ftCreationTime", wt.FILETIME),
        ("ftLastAccessTime", wt.FILETIME),
        ("ftLastWriteTime", wt.FILETIME),
        ("dwVolumeSerialNumber", wt.DWORD),
        ("nFileSizeHigh", wt.DWORD),
        ("nFileSizeLow", wt.DWORD),
        ("nNumberOfLinks", wt.DWORD),
        ("nFileIndexHigh", wt.DWORD),
        ("nFileIndexLow", wt.DWORD),
    ]


def _win32_kernel32():
    """Carrega kernel32 com assinaturas tipadas para abertura e inspeção por handle único."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [
        wt.LPCWSTR,
        wt.DWORD,
        wt.DWORD,
        ctypes.c_void_p,
        wt.DWORD,
        wt.DWORD,
        wt.HANDLE,
    ]
    k32.CreateFileW.restype = wt.HANDLE
    k32.GetFileType.argtypes = [wt.HANDLE]
    k32.GetFileType.restype = wt.DWORD
    k32.GetFileInformationByHandle.argtypes = [wt.HANDLE, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION)]
    k32.GetFileInformationByHandle.restype = wt.BOOL
    k32.GetFinalPathNameByHandleW.argtypes = [wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD]
    k32.GetFinalPathNameByHandleW.restype = wt.DWORD
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.CloseHandle.restype = wt.BOOL
    return k32


def _read_owner_and_dacl_sddl(handle: wt.HANDLE, *, object_type: int = 1) -> str:
    """Mede proprietário e DACL pelo handle Win32 e recusa DACL nula."""
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    pointer = ctypes.POINTER(ctypes.c_void_p)
    adv.GetSecurityInfo.argtypes = [wt.HANDLE, ctypes.c_int, wt.DWORD, *([pointer] * 5)]
    adv.GetSecurityInfo.restype = wt.DWORD
    convert = adv.ConvertSecurityDescriptorToStringSecurityDescriptorW
    convert.argtypes = [ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.POINTER(wt.LPWSTR), ctypes.POINTER(wt.DWORD)]
    convert.restype = wt.BOOL

    security_flags = 0x00000001 | 0x00000004  # OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    owner, dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    sddl = wt.LPWSTR()
    try:
        status = adv.GetSecurityInfo(
            handle, object_type, security_flags, ctypes.byref(owner), None,
            ctypes.byref(dacl), None, ctypes.byref(descriptor),
        )
        if status or not owner or not dacl or not descriptor:
            raise BootstrapValidationError(
                "HANDLE_SECURITY_UNAVAILABLE", f"Proprietário ou DACL do arquivo indisponível (WinError {status})."
            )
        if not convert(descriptor, 1, security_flags, ctypes.byref(sddl), None) or not sddl.value:
            raise BootstrapValidationError("HANDLE_SECURITY_UNAVAILABLE", "Conversão do descritor de segurança falhou.")
        return sddl.value
    finally:
        if sddl:
            kernel.LocalFree(ctypes.cast(sddl, ctypes.c_void_p))
        if descriptor:
            kernel.LocalFree(descriptor)


@dataclass(frozen=True)
class VerifiedHandleFileResult:
    """Resultado de leitura limitada e inspeção física pelo mesmo handle."""

    canonical_path: str
    raw_bytes: bytes
    bytes_consumed: int
    st_dev: int
    st_ino: int
    file_attributes: int
    file_type: int
    final_path: str | None = None
    owner_and_dacl_sddl: str | None = None


class Win32SingleHandleReader:
    """Leitor fail-closed: valida caminho lexical antes, abre sem reparse, inspeciona e lê no mesmo handle."""

    _MAX_FINAL_PATH_CHARS = 32768

    def __init__(
        self,
        *,
        lstat_fn: Callable[[str], os.stat_result] | None = None,
        on_before_open: Callable[[str, str], None] | None = None,
        on_before_read: Callable[[str, str], None] | None = None,
        simulate_toctou_on: str | None = None,
        k32_factory: Callable[[], Any] | None = None,
        open_osfhandle_fn: Callable[[int, int], int] | None = None,
        read_fn: Callable[[int, int], bytes] | None = None,
        initial_path_buf_chars: int = 1024,
    ) -> None:
        self._lstat = os.lstat if lstat_fn is None else lstat_fn
        self._on_before_open = on_before_open
        self._on_before_read = on_before_read
        self._simulate_toctou_on = simulate_toctou_on
        self._k32_factory = _win32_kernel32 if k32_factory is None else k32_factory
        self._open_osfhandle = msvcrt.open_osfhandle if open_osfhandle_fn is None else open_osfhandle_fn
        self._read = os.read if read_fn is None else read_fn
        self._initial_path_buf_chars = initial_path_buf_chars
        self.last_bytes_consumed: int = 0
        self.last_result: VerifiedHandleFileResult | None = None

    def _verify_final_path_by_handle(
        self,
        *,
        k32: Any,
        os_handle: wt.HANDLE,
        canonical_str: str,
        label: str,
    ) -> str:
        """Confirma o caminho completo pelo mesmo handle antes da primeira leitura."""
        buf_chars = max(1, int(self._initial_path_buf_chars))
        path_buf = ctypes.create_unicode_buffer(buf_chars)
        final_len = int(k32.GetFinalPathNameByHandleW(os_handle, path_buf, buf_chars, 0))
        if final_len <= 0:
            err = ctypes.get_last_error()
            raise BootstrapValidationError(
                "HANDLE_FINAL_PATH_FAILED",
                f"GetFinalPathNameByHandleW falhou (retorno {final_len}, WinError {err}) para '{label}'.",
            )

        if final_len >= buf_chars:
            if final_len > self._MAX_FINAL_PATH_CHARS:
                raise BootstrapValidationError(
                    "HANDLE_FINAL_PATH_INCOMPLETE",
                    f"Tamanho requerido do caminho final ({final_len}) excede limite para '{label}'.",
                )
            retry_chars = final_len
            path_buf = ctypes.create_unicode_buffer(retry_chars)
            retry_len = int(k32.GetFinalPathNameByHandleW(os_handle, path_buf, retry_chars, 0))
            if retry_len <= 0:
                err = ctypes.get_last_error()
                raise BootstrapValidationError(
                    "HANDLE_FINAL_PATH_FAILED",
                    f"GetFinalPathNameByHandleW falhou na repetição (retorno {retry_len}, WinError {err}) para '{label}'.",
                )
            if retry_len >= retry_chars:
                raise BootstrapValidationError(
                    "HANDLE_FINAL_PATH_INCOMPLETE",
                    f"Caminho final permaneceu incompleto após repetição ({retry_len} >= {retry_chars}) para '{label}'.",
                )
            final_len = retry_len

        final_raw = path_buf.value[:final_len]
        if len(final_raw) != final_len:
            raise BootstrapValidationError(
                "HANDLE_FINAL_PATH_INCOMPLETE",
                f"Caminho retornado para '{label}' está incompleto ou truncado em NUL.",
            )
        if not final_raw.startswith("\\\\?\\") or final_raw.upper().startswith("\\\\?\\UNC\\"):
            raise BootstrapValidationError(
                "TOCTOU_REPLACEMENT_DETECTED",
                f"Prefixo de caminho resolvido pelo handle de '{label}' não autorizado: '{final_raw}'.",
            )
        final_path = final_raw[4:]
        if final_path.lower() != canonical_str.lower():
            raise BootstrapValidationError(
                "TOCTOU_REPLACEMENT_DETECTED",
                f"Caminho completo resolvido pelo handle de '{label}' diverge do caminho validado.",
            )
        return final_path

    def read_verified_bounded_file(
        self,
        raw_path: str,
        *,
        max_bytes: int,
        label: str,
        purpose: str = "ANCORA",
        lexical_error_code: str = "INVALID_PATH",
        chain_stop_at: Path | None = None,
        expected_physical_id: tuple[int, int] | None = None,
        include_security: bool = False,
        metadata_only: bool = False,
    ) -> VerifiedHandleFileResult:
        """Executa validação lexical prévia e lê no máximo max_bytes + 1 pelo mesmo handle."""
        if os.name != "nt":  # pragma: no cover - escopo Windows do projeto
            raise BootstrapValidationError("UNSUPPORTED_OS", "Leitura por handle Win32 requer Windows.")

        # 1. Barreira lexical pura: zero acesso físico antes de validar o caminho.
        try:
            lex = validate_path_lexical(str(raw_path), purpose=purpose)
        except LexicalValidationError as exc:
            raise BootstrapValidationError(lexical_error_code, f"{exc.code}: {exc.message}") from exc

        canonical_str = _canonical_path(lex)
        canonical_path = Path(canonical_str)

        # 2. Cadeia de diretórios sem reparse antes de abrir o alvo.
        stop_dir = canonical_path.parent if chain_stop_at is None else chain_stop_at
        _check_chain_no_reparse(canonical_path.parent, stop_at=stop_dir)

        # 3. Inspeção prévia sem seguir symlinks.
        try:
            pre_st = self._lstat(canonical_str)
        except OSError as exc:
            raise BootstrapValidationError("MISSING_RESOURCE", f"Arquivo '{label}' não encontrado: '{canonical_str}'.") from exc
        if stat.S_ISLNK(pre_st.st_mode) or (
            hasattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT")
            and hasattr(pre_st, "st_file_attributes")
            and bool(pre_st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        ):
            raise BootstrapValidationError("REPARSE_POINT_DETECTED", f"Arquivo '{label}' é symlink/reparse.")
        if not stat.S_ISREG(pre_st.st_mode):
            raise BootstrapValidationError("NOT_A_FILE", f"Caminho '{label}' não é arquivo regular.")

        if self._on_before_open is not None:
            self._on_before_open(canonical_str, label)

        # 4. Abertura única sem seguir reparse e bloqueando escrita/deleção concorrente (somente FILE_SHARE_READ).
        k32 = self._k32_factory()
        handle = k32.CreateFileW(
            canonical_str,
            GENERIC_READ,
            FILE_SHARE_READ,
            None,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        if not handle or handle == INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            if err in (2, 3):
                raise BootstrapValidationError("MISSING_RESOURCE", f"Arquivo '{label}' inacessível (WinError {err}).")
            raise BootstrapValidationError("OPEN_HANDLE_FAILED", f"Falha ao abrir '{label}' (WinError {err}).")

        fd: int | None = None
        try:
            fd = self._open_osfhandle(int(handle), os.O_RDONLY | os.O_BINARY)
        except OSError as exc:
            k32.CloseHandle(handle)
            raise BootstrapValidationError("OPEN_HANDLE_FAILED", f"Falha ao associar descritor a '{label}': {exc}") from exc

        try:
            os_handle = wt.HANDLE(msvcrt.get_osfhandle(fd))

            # 5. Identidade, atributos físicos e caminho completo verificados PELO MESMO HANDLE antes de ler bytes.
            file_type = int(k32.GetFileType(os_handle))
            if file_type != FILE_TYPE_DISK:
                raise BootstrapValidationError("NOT_A_FILE", f"Handle de '{label}' não aponta para arquivo em disco.")

            bhfi = _BY_HANDLE_FILE_INFORMATION()
            if not k32.GetFileInformationByHandle(os_handle, ctypes.byref(bhfi)):
                err = ctypes.get_last_error()
                raise BootstrapValidationError("HANDLE_INSPECTION_FAILED", f"Falha ao inspecionar '{label}' (WinError {err}).")

            attrs = int(bhfi.dwFileAttributes)
            if self._simulate_toctou_on == f"{label}_reparse_handle":
                attrs |= FILE_ATTRIBUTE_REPARSE_POINT
            if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                raise BootstrapValidationError("REPARSE_POINT_DETECTED", f"Handle de '{label}' é reparse point.")
            if attrs & FILE_ATTRIBUTE_DIRECTORY:
                raise BootstrapValidationError("NOT_A_FILE", f"Handle de '{label}' é diretório.")

            fst_pre = os.fstat(fd)
            if not stat.S_ISREG(fst_pre.st_mode):
                raise BootstrapValidationError("NOT_A_FILE", f"Descritor de '{label}' não é arquivo regular.")

            handle_dev = int(fst_pre.st_dev)
            handle_ino = int(fst_pre.st_ino)
            if self._simulate_toctou_on == f"{label}_swap_before_open":
                handle_ino ^= 0x1

            if (int(pre_st.st_dev), int(pre_st.st_ino)) != (handle_dev, handle_ino):
                raise BootstrapValidationError(
                    "TOCTOU_REPLACEMENT_DETECTED",
                    f"Substituição detectada entre inspeção prévia e abertura do handle de '{label}'.",
                )
            if expected_physical_id is not None and (handle_dev, handle_ino) != expected_physical_id:
                raise BootstrapValidationError(
                    "PHYSICAL_IDENTITY_MISMATCH",
                    f"Identidade física do handle de '{label}' diverge da esperada.",
                )

            final_path = self._verify_final_path_by_handle(
                k32=k32,
                os_handle=os_handle,
                canonical_str=canonical_str,
                label=label,
            )

            if self._on_before_read is not None:
                self._on_before_read(canonical_str, label)

            # 6. Leitura binária limitada pelo mesmo handle: consome no máximo max_bytes + 1 bytes brutos.
            read_cap = 0 if metadata_only else max_bytes + 1
            chunks: list[bytes] = []
            consumed = 0
            self.last_bytes_consumed = 0
            while consumed < read_cap:
                chunk = self._read(fd, read_cap - consumed)
                if not chunk:
                    break
                chunks.append(chunk)
                consumed += len(chunk)
                self.last_bytes_consumed = consumed
                if consumed > max_bytes:
                    raise BootstrapValidationError(
                        "JSON_SIZE_EXCEEDED",
                        f"Arquivo '{label}' excede limite de {max_bytes} bytes (detectado com {consumed} bytes lidos).",
                    )

            # 7. Revalidação do mesmo handle e da entrada após a leitura.
            bhfi_post = _BY_HANDLE_FILE_INFORMATION()
            if not k32.GetFileInformationByHandle(os_handle, ctypes.byref(bhfi_post)):
                raise BootstrapValidationError("HANDLE_INSPECTION_FAILED", f"Falha na rechecagem do handle de '{label}'.")
            fst_post = os.fstat(fd)
            post_ino = int(fst_post.st_ino)
            if self._simulate_toctou_on == f"{label}_swap_before_read":
                post_ino ^= 0x2
            if (int(fst_post.st_dev), post_ino) != (handle_dev, handle_ino) or (
                int(bhfi_post.dwFileAttributes) & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY)
            ):
                raise BootstrapValidationError(
                    "TOCTOU_REPLACEMENT_DETECTED",
                    f"Mutação detectada no handle de '{label}' durante a leitura.",
                )
            try:
                post_st = self._lstat(canonical_str)
            except OSError as exc:
                raise BootstrapValidationError(
                    "TOCTOU_REPLACEMENT_DETECTED",
                    f"Arquivo '{label}' tornou-se inacessível entre inspeção e leitura: {exc}",
                ) from exc
            if (int(post_st.st_dev), int(post_st.st_ino)) != (handle_dev, handle_ino):
                raise BootstrapValidationError(
                    "TOCTOU_REPLACEMENT_DETECTED",
                    f"Substituição detectada em '{label}' entre abertura do handle e fim da leitura.",
                )

            raw_bytes = b"".join(chunks)
            result = VerifiedHandleFileResult(
                canonical_path=canonical_str,
                raw_bytes=raw_bytes,
                bytes_consumed=consumed,
                st_dev=handle_dev,
                st_ino=handle_ino,
                file_attributes=attrs,
                file_type=file_type,
                final_path=final_path,
                owner_and_dacl_sddl=_read_owner_and_dacl_sddl(os_handle) if include_security else None,
            )
            self.last_result = result
            return result
        finally:
            os.close(fd)


def _inspect_regular_non_reparse_file_identity(path: Path, *, label: str) -> dict[str, int]:
    """Valida arquivo regular sem reparse e extrai (st_dev, st_ino) pelo mesmo handle."""
    k32 = _win32_kernel32()
    handle = k32.CreateFileW(
        str(path),
        GENERIC_READ,
        FILE_SHARE_READ,
        None,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if not handle or handle == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        raise BootstrapValidationError("MISSING_RESOURCE", f"Arquivo '{label}' inacessível (WinError {err}).")
    try:
        fd = msvcrt.open_osfhandle(int(handle), os.O_RDONLY | os.O_BINARY)
    except OSError as exc:
        k32.CloseHandle(handle)
        raise BootstrapValidationError("OPEN_HANDLE_FAILED", f"Falha ao inspecionar '{label}': {exc}") from exc
    try:
        os_handle = wt.HANDLE(msvcrt.get_osfhandle(fd))
        if int(k32.GetFileType(os_handle)) != FILE_TYPE_DISK:
            raise BootstrapValidationError("NOT_A_FILE", f"'{label}' não é arquivo em disco.")
        bhfi = _BY_HANDLE_FILE_INFORMATION()
        if not k32.GetFileInformationByHandle(os_handle, ctypes.byref(bhfi)):
            raise BootstrapValidationError("HANDLE_INSPECTION_FAILED", f"Falha ao obter atributos de '{label}'.")
        if int(bhfi.dwFileAttributes) & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY):
            raise BootstrapValidationError("REPARSE_POINT_DETECTED", f"Arquivo '{label}' é reparse point ou diretório.")
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise BootstrapValidationError("NOT_A_FILE", f"Caminho '{label}' não é arquivo regular.")
        return {"st_dev": int(fst.st_dev), "st_ino": int(fst.st_ino)}
    finally:
        os.close(fd)


def _check_chain_no_reparse(path: Path, *, stop_at: Path | None = None) -> None:
    """Verifica que nenhum segmento existente até stop_at é reparse/symlink."""
    current = path
    stop_key = str(stop_at).lower() if stop_at is not None else None
    while True:
        if _is_reparse_or_symlink(current):
            raise BootstrapValidationError(
                "REPARSE_POINT_DETECTED",
                f"Segmento da cadeia é symlink/reparse point: '{current}'.",
            )
        if stop_key is not None and str(current).lower() == stop_key:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent


def validate_python_startup_isolation(env: dict[str, str] | None = None) -> None:
    """Confirma execução sob perfil `-I -S -B` e rejeita opções externas perigosas (§§ 7.3, 10.1)."""
    if sys.flags.isolated != 1 or sys.flags.no_site != 1 or sys.flags.dont_write_bytecode != 1:
        raise BootstrapValidationError(
            "BOOTSTRAP_NAO_APROVADO",
            "O interpretador deve ser iniciado obrigatoriamente com -I -S -B.",
        )
    if "site" in sys.modules:
        raise BootstrapValidationError(
            "BOOTSTRAP_NAO_APROVADO",
            "O módulo 'site' foi carregado antes do bootstrap; inicialização automática proibida.",
        )
    active_env = os.environ if env is None else env
    for var_name in FORBIDDEN_EXTERNAL_ENV_VARS:
        raw_val = active_env.get(var_name, "")
        if raw_val and raw_val.strip():
            raise BootstrapValidationError(
                "FORBIDDEN_EXTERNAL_ENV_OPTION",
                f"Variável externa proibida presente no ambiente inicial: {var_name}.",
            )


def _resolve_fixed_synthetic_anchor_path() -> tuple[str, Path]:
    """Resolve e valida lexicalmente a localização fixa da âncora sintética (zero acesso físico)."""
    tests_dir = Path(os.path.abspath(__file__)).parent
    anchor_file = tests_dir / SYNTHETIC_ANCHOR_FILENAME
    try:
        anchor_lex = validate_path_lexical(str(anchor_file), purpose="ANCORA")
    except LexicalValidationError as exc:
        raise BootstrapValidationError("INVALID_TRUST_ANCHOR", f"{exc.code}: {exc.message}") from exc
    return _canonical_path(anchor_lex), tests_dir.parent


def load_and_verify_fixed_trust_anchor(
    anchor_file: Path | None = None,
    *,
    handle_reader: Win32SingleHandleReader | None = None,
) -> dict[str, Any]:
    """Lê e valida a âncora sintética fixa no mesmo handle com limite estrito e parser fechado."""
    if anchor_file is None:
        raw_anchor_str, stop_at = _resolve_fixed_synthetic_anchor_path()
    else:
        raw_anchor_str = str(anchor_file)
        stop_at = None

    reader = Win32SingleHandleReader() if handle_reader is None else handle_reader
    read_res = reader.read_verified_bounded_file(
        raw_anchor_str,
        max_bytes=MAX_ANCHOR_BYTES,
        label="trust_anchor",
        purpose="ANCORA",
        lexical_error_code="INVALID_TRUST_ANCHOR",
        chain_stop_at=stop_at,
    )
    return _parse_trust_anchor(read_res.raw_bytes, expected_purpose="SYNTHETIC_REGRESSION_PROBE_ONLY")


def _parse_trust_anchor(raw_anchor: bytes, *, expected_purpose: str) -> dict[str, Any]:
    anchor = parse_strict_json_bytes(raw_anchor, max_bytes=MAX_ANCHOR_BYTES, label="trust_anchor")

    _assert_exact_keys(
        anchor,
        frozenset(
            {
                "schema_version",
                "purpose",
                "anchor_epoch",
                "min_key_epoch",
                "approved_controller_id",
                "revoked_key_ids",
                "keys",
                "pinned_policy",
                "pinned_policy_digest_sha256",
            }
        ),
        label="trust_anchor",
    )
    if anchor["schema_version"] != TRUST_ANCHOR_SCHEMA_VERSION:
        raise BootstrapValidationError("INVALID_TRUST_ANCHOR", "Versão de schema da âncora não aprovada.")
    if anchor["purpose"] != expected_purpose:
        raise BootstrapValidationError("INVALID_TRUST_ANCHOR", "Finalidade declarada da âncora inválida.")

    _require_strict_int(anchor["anchor_epoch"], label="trust_anchor.anchor_epoch")
    _require_strict_int(anchor["min_key_epoch"], label="trust_anchor.min_key_epoch")
    _require_non_empty_str(anchor["approved_controller_id"], label="trust_anchor.approved_controller_id")

    revoked_raw = anchor["revoked_key_ids"]
    if not isinstance(revoked_raw, list) or not all(isinstance(k, str) for k in revoked_raw):
        raise BootstrapValidationError("INVALID_TRUST_ANCHOR", "revoked_key_ids deve ser lista de strings.")

    keys_raw = anchor["keys"]
    if not isinstance(keys_raw, list) or not keys_raw:
        raise BootstrapValidationError("INVALID_TRUST_ANCHOR", "Lista keys da âncora vazia.")
    seen_kids: set[str] = set()
    for idx, entry in enumerate(keys_raw):
        key_obj = _assert_exact_keys(
            entry,
            frozenset(
                {
                    "key_id",
                    "alg",
                    "key_epoch",
                    "status",
                    "not_before_utc",
                    "not_after_utc",
                    "public_key_p256_x962_b64url",
                }
            ),
            label=f"trust_anchor.keys[{idx}]",
        )
        kid = _require_non_empty_str(key_obj["key_id"], label="key_id")
        if kid in seen_kids:
            raise BootstrapValidationError("INVALID_TRUST_ANCHOR", f"key_id duplicado na âncora: '{kid}'.")
        seen_kids.add(kid)
        if key_obj["alg"] != "ES256":
            raise BootstrapValidationError("INVALID_TRUST_ANCHOR", f"Algoritmo não suportado na âncora: '{key_obj['alg']}'.")
        _require_strict_int(key_obj["key_epoch"], label="key_epoch")
        if key_obj["status"] not in {"ACTIVE", "GRACE_VERIFY_ONLY", "REVOKED"}:
            raise BootstrapValidationError("INVALID_TRUST_ANCHOR", f"Status inválido de chave: '{key_obj['status']}'.")
        _parse_utc_z(key_obj["not_before_utc"], label="key.not_before_utc")
        _parse_utc_z(key_obj["not_after_utc"], label="key.not_after_utc")
        decode_p256_x962_public_key(key_obj["public_key_p256_x962_b64url"])

    pinned_policy = _assert_exact_keys(
        anchor["pinned_policy"],
        frozenset(
            {
                "issuer_kind",
                "allowed_plugins",
                "python_flags",
                "max_launch_ttl_seconds",
                "require_non_admin_token",
                "required_network_mode",
                "required_job_limits",
            }
        ),
        label="trust_anchor.pinned_policy",
    )
    _assert_exact_keys(
        pinned_policy["required_job_limits"],
        frozenset(
            {
                "kill_on_close",
                "breakaway_allowed",
                "max_active_process_limit",
                "max_job_memory_limit_bytes",
                "max_process_memory_limit_bytes",
            }
        ),
        label="trust_anchor.pinned_policy.required_job_limits",
    )
    expected_digest = _require_sha256_hex(anchor["pinned_policy_digest_sha256"], label="pinned_policy_digest_sha256")
    actual_digest = hashlib.sha256(_canonical_json_bytes(pinned_policy)).hexdigest()
    if actual_digest != expected_digest:
        raise BootstrapValidationError(
            "ANCHOR_INTEGRITY_FAILED",
            "Digest SHA-256 da política pinada na âncora não confere.",
        )
    return anchor


def _normalize_repo_target(raw_target: str, approved_repo_root: Path) -> str:
    """Valida lexicalmente um alvo de teste e garante confinamento em <repo_root>/tests."""
    if not isinstance(raw_target, str) or not raw_target.strip():
        raise BootstrapValidationError("INVALID_TARGET", "Alvo de teste vazio.")
    if "\x00" in raw_target:
        raise BootstrapValidationError("INVALID_TARGET", "Alvo contém caractere nulo.")
    if raw_target.startswith("-"):
        raise BootstrapValidationError("FORBIDDEN_CLI_ARGUMENT", f"Argumento externo proibido: '{raw_target}'.")

    raw_clean = raw_target.strip().replace("/", "\\")
    if os.path.isabs(raw_clean) or raw_clean.startswith("\\\\") or (len(raw_clean) >= 2 and raw_clean[1] == ":"):
        candidate_raw = raw_clean
    else:
        if ".." in Path(raw_clean).parts:
            raise BootstrapValidationError("INVALID_TARGET", f"Travessia '..' proibida no alvo: '{raw_target}'.")
        candidate_raw = str(approved_repo_root / raw_clean)

    try:
        target_lex = validate_path_lexical(candidate_raw, purpose="ANCORA")
        tests_root_lex = validate_path_lexical(str(approved_repo_root / "tests"), purpose="ANCORA")
    except LexicalValidationError as exc:
        raise BootstrapValidationError("INVALID_TARGET", f"Alvo '{raw_target}' inválido [{exc.code}]: {exc.message}") from exc

    tk = target_lex.comparison_key
    rk = tests_root_lex.comparison_key
    if len(tk) < len(rk) or tk[: len(rk)] != rk:
        raise BootstrapValidationError("OUT_OF_SCOPE_TARGET", f"Alvo '{raw_target}' reside fora de '<repo_root>\\tests'.")
    rel_parts = target_lex.components[len(tests_root_lex.components) :]
    if not rel_parts:
        return "tests"
    return "tests\\" + "\\".join(rel_parts)


def _assert_target_is_authorized(normalized_target: str, approved_targets: list[str], approved_repo_root: Path) -> None:
    """Confirma que o alvo normalizado é autorizado pela política assinada do controlador."""
    target_lex = validate_path_lexical(str(approved_repo_root / normalized_target), purpose="ANCORA")
    tk = target_lex.comparison_key
    for allowed_raw in approved_targets:
        allowed_norm = _normalize_repo_target(allowed_raw, approved_repo_root)
        allowed_lex = validate_path_lexical(str(approved_repo_root / allowed_norm), purpose="ANCORA")
        ak = allowed_lex.comparison_key
        if len(tk) >= len(ak) and tk[: len(ak)] == ak:
            return
    raise BootstrapValidationError(
        "UNAUTHORIZED_TARGET",
        f"Alvo '{normalized_target}' não autorizado pela política aprovada: {approved_targets}.",
    )


def sign_v2_context_with_signer(
    *,
    payload: dict[str, Any],
    key_id: str,
    sign: Callable[[bytes], bytes],
) -> bytes:
    """Assina um envelope de contexto v2 usando assinador CNG provisionado (sem chave sintética)."""
    if not isinstance(key_id, str) or not key_id.strip() or len(key_id) > 128:
        raise BootstrapValidationError("INVALID_ATTESTATION", "key_id inválido para assinatura de contexto v2.")
    if key_id == RFC7515_ES256_TEST_VECTOR["key_id"]:
        raise BootstrapValidationError("INVALID_ATTESTATION", "Chave sintética proibida no assinador provisionado.")
    raw_sig = sign(CONTEXT_DOMAIN_PREFIX + _canonical_json_bytes(payload))
    if not isinstance(raw_sig, bytes) or len(raw_sig) != 64:
        raise BootstrapValidationError("INVALID_ATTESTATION", "Assinador CNG retornou assinatura de tamanho inválido.")
    sig_b64url = base64.urlsafe_b64encode(raw_sig).rstrip(b"=").decode("ascii")
    envelope = {
        "schema_version": BOOTSTRAP_SCHEMA_VERSION,
        "payload": payload,
        "signature": {
            "alg": "ES256",
            "key_id": key_id,
            "value_b64url": sig_b64url,
        },
    }
    return _canonical_json_bytes(envelope)


def _verify_signature_against_anchor(
    *,
    envelope: dict[str, Any],
    anchor: dict[str, Any],
    now_dt: datetime,
) -> dict[str, Any]:
    """Verifica schema do envelope e assinatura ES256 contra chave ativa da âncora fixa."""
    _assert_exact_keys(envelope, frozenset({"schema_version", "payload", "signature"}), label="context_envelope")
    if envelope["schema_version"] != BOOTSTRAP_SCHEMA_VERSION:
        raise BootstrapValidationError(
            "INVALID_SCHEMA",
            f"Versão de schema não aprovada: '{envelope['schema_version']}'.",
        )
    payload = envelope["payload"]
    if not isinstance(payload, dict):
        raise BootstrapValidationError("SCHEMA_VIOLATION", "Campo 'payload' deve ser objeto JSON.")

    sig_obj = _assert_exact_keys(
        envelope["signature"],
        frozenset({"alg", "key_id", "value_b64url"}),
        label="signature",
    )
    if sig_obj["alg"] != "ES256":
        raise BootstrapValidationError("INVALID_ATTESTATION", f"Algoritmo inválido: '{sig_obj['alg']}'.")
    key_id = _require_non_empty_str(sig_obj["key_id"], label="signature.key_id")

    keys_by_id = {entry["key_id"]: entry for entry in anchor["keys"]}
    key_entry = keys_by_id.get(key_id)
    if key_entry is None:
        raise BootstrapValidationError("UNKNOWN_KEY_ID", f"Chave '{key_id}' não consta na âncora fixa.")

    signing_input = CONTEXT_DOMAIN_PREFIX + _canonical_json_bytes(payload)
    sig_ok = verify_es256_signature(
        signing_input=signing_input,
        signature_b64url=sig_obj["value_b64url"],
        public_key_x962_b64url=key_entry["public_key_p256_x962_b64url"],
    )
    if not sig_ok:
        raise BootstrapValidationError("INVALID_ATTESTATION", "Assinatura ES256 do contexto inválida.")

    if key_id in anchor["revoked_key_ids"] or key_entry["status"] == "REVOKED":
        raise BootstrapValidationError("KEY_REVOKED", f"Chave '{key_id}' está revogada na âncora.")
    if key_entry["status"] != "ACTIVE":
        raise BootstrapValidationError(
            "KEY_NOT_ACTIVE_FOR_LAUNCH",
            f"Chave '{key_id}' possui status '{key_entry['status']}' e não autoriza novo lançamento.",
        )
    if key_entry["key_epoch"] < anchor["min_key_epoch"]:
        raise BootstrapValidationError(
            "KEY_EPOCH_TOO_LOW",
            f"Época da chave ({key_entry['key_epoch']}) inferior ao mínimo ({anchor['min_key_epoch']}).",
        )

    nb_dt = _parse_utc_z(key_entry["not_before_utc"], label="anchor.not_before_utc")
    na_dt = _parse_utc_z(key_entry["not_after_utc"], label="anchor.not_after_utc")
    if not (nb_dt <= now_dt <= na_dt):
        raise BootstrapValidationError("KEY_EXPIRED_OR_NOT_YET_VALID", f"Chave '{key_id}' fora da janela temporal.")
    return payload


def _validate_launch_binding_and_controls(
    *,
    payload: dict[str, Any],
    anchor: dict[str, Any],
    snapshot: ProcessInspectionSnapshot,
    now_dt: datetime,
    allow_parent_attestation: bool = False,
) -> tuple[str, tuple[str, ...], dict[str, str]]:
    """Valida vínculo ao lançamento único, controles obrigatórios e limites medidos vs. declarados."""
    lb = _assert_exact_keys(
        payload["launch_binding"],
        frozenset(
            {
                "launch_id",
                "launch_nonce",
                "issued_at_utc",
                "expires_at_utc",
                "expected_parent_pid",
                "expected_parent_creation_time_100ns",
                "expected_child_pid",
                "expected_child_creation_time_100ns",
            }
        ),
        label="payload.launch_binding",
    )
    launch_id = _validate_uuid4_canonical(lb["launch_id"], label="launch_id")
    launch_nonce = _require_non_empty_str(lb["launch_nonce"], label="launch_nonce")
    if len(launch_nonce) < 32:
        raise BootstrapValidationError("SCHEMA_VIOLATION", "launch_nonce insuficiente (< 32 caracteres).")

    issued_dt = _parse_utc_z(lb["issued_at_utc"], label="launch_binding.issued_at_utc")
    expires_dt = _parse_utc_z(lb["expires_at_utc"], label="launch_binding.expires_at_utc")
    ttl_seconds = (expires_dt - issued_dt).total_seconds()
    max_ttl = anchor["pinned_policy"]["max_launch_ttl_seconds"]
    if ttl_seconds <= 0 or ttl_seconds > max_ttl:
        raise BootstrapValidationError("INVALID_LAUNCH_TTL", f"TTL de lançamento inválido: {ttl_seconds}s.")
    if now_dt < issued_dt or now_dt > expires_dt:
        raise BootstrapValidationError("LAUNCH_EXPIRED", "Contexto fora da janela de lançamento único.")

    exp_ppid = _require_strict_int(lb["expected_parent_pid"], label="expected_parent_pid")
    exp_ptime = _require_strict_int(lb["expected_parent_creation_time_100ns"], label="expected_parent_creation_time_100ns")
    exp_cpid = _require_strict_int(lb["expected_child_pid"], label="expected_child_pid")
    exp_ctime = _require_strict_int(lb["expected_child_creation_time_100ns"], label="expected_child_creation_time_100ns")

    observed_parent_time = snapshot.parent_creation_time_100ns
    parent_attested = observed_parent_time is None
    if parent_attested and not (allow_parent_attestation and snapshot.token_mode == "APPCONTAINER"):
        raise BootstrapValidationError("OS_INSPECTION_PARENT_UNAVAILABLE", "Horário do pai não medido.")
    if (
        exp_ppid <= 0
        or not 0 < exp_ptime <= exp_ctime
        or snapshot.parent_pid != exp_ppid
        or (not parent_attested and observed_parent_time != exp_ptime)
    ):
        raise BootstrapValidationError("LAUNCH_BINDING_MISMATCH", "Identidade de kernel do processo pai diverge.")
    if snapshot.child_pid != exp_cpid or snapshot.child_creation_time_100ns != exp_ctime:
        raise BootstrapValidationError("LAUNCH_BINDING_MISMATCH", "Identidade de kernel do processo filho diverge.")

    conf = _assert_exact_keys(
        payload["confinement"],
        frozenset(
            {
                "token_policy",
                "job_limits",
                "execution_deadline",
                "fs_acl_attestation",
                "network_attestation",
            }
        ),
        label="payload.confinement",
    )

    # 1) Controle de token restrito / sem elevação administrativa
    tok = _assert_exact_keys(
        conf["token_policy"],
        frozenset({"token_mode", "expected_sid", "expected_integrity_level", "elevation_disallowed"}),
        label="confinement.token_policy",
    )
    if _require_strict_bool(tok["elevation_disallowed"], label="token_policy.elevation_disallowed") is not True:
        raise BootstrapValidationError("CONFINEMENT_POLICY_MISMATCH", "elevation_disallowed deve ser true.")
    exp_token_mode = _require_non_empty_str(tok["token_mode"], label="token_policy.token_mode")
    if exp_token_mode not in {"APPCONTAINER", "RESTRICTED_TOKEN"}:
        raise BootstrapValidationError("CONFINEMENT_POLICY_MISMATCH", f"token_mode inválido: '{exp_token_mode}'.")
    exp_sid = _require_non_empty_str(tok["expected_sid"], label="token_policy.expected_sid")
    exp_il = _require_non_empty_str(tok["expected_integrity_level"], label="token_policy.expected_integrity_level")

    if snapshot.token_elevation != 0 or snapshot.has_admin_group:
        raise BootstrapValidationError("CONFINEMENT_CONTROL_FAILED", "Processo executa com elevação ou grupo administrativo.")
    if snapshot.token_mode != exp_token_mode or snapshot.token_sid != exp_sid or snapshot.token_integrity_level != exp_il:
        raise BootstrapValidationError("CONFINEMENT_CONTROL_FAILED", "Token do processo diverge da política assinada.")

    # 2) Job Object e cobertura dos limites exigidos pela política
    job = _assert_exact_keys(
        conf["job_limits"],
        frozenset(
            {
                "kill_on_close",
                "breakaway_allowed",
                "active_process_limit",
                "job_memory_limit_bytes",
                "process_memory_limit_bytes",
            }
        ),
        label="confinement.job_limits",
    )
    req_job = anchor["pinned_policy"]["required_job_limits"]
    if _require_strict_bool(job["kill_on_close"], label="job_limits.kill_on_close") is not req_job["kill_on_close"]:
        raise BootstrapValidationError("CONFINEMENT_POLICY_MISMATCH", "job_limits.kill_on_close diverge da política.")
    if _require_strict_bool(job["breakaway_allowed"], label="job_limits.breakaway_allowed") is not req_job["breakaway_allowed"]:
        raise BootstrapValidationError("CONFINEMENT_POLICY_MISMATCH", "job_limits.breakaway_allowed deve ser false.")

    decl_proc_lim = _require_strict_int(job["active_process_limit"], label="job_limits.active_process_limit")
    decl_job_mem = _require_strict_int(job["job_memory_limit_bytes"], label="job_limits.job_memory_limit_bytes")
    decl_proc_mem = _require_strict_int(job["process_memory_limit_bytes"], label="job_limits.process_memory_limit_bytes")
    if decl_proc_lim <= 0 or decl_proc_lim > req_job["max_active_process_limit"]:
        raise BootstrapValidationError("CONFINEMENT_POLICY_MISMATCH", "active_process_limit excede teto da política.")
    if decl_job_mem <= 0 or decl_job_mem > req_job["max_job_memory_limit_bytes"]:
        raise BootstrapValidationError("CONFINEMENT_POLICY_MISMATCH", "job_memory_limit_bytes excede teto da política.")
    if decl_proc_mem <= 0 or decl_proc_mem > req_job["max_process_memory_limit_bytes"]:
        raise BootstrapValidationError("CONFINEMENT_POLICY_MISMATCH", "process_memory_limit_bytes excede teto da política.")

    if not snapshot.is_in_job or not snapshot.job_kill_on_close or snapshot.job_breakaway_allowed:
        raise BootstrapValidationError(
            "CONFINEMENT_CONTROL_FAILED",
            "Associação ao Job Object ausente ou sem KILL_ON_JOB_CLOSE / bloqueio de breakaway.",
        )
    if snapshot.job_active_process_limit is None or not (1 <= snapshot.job_active_process_limit <= decl_proc_lim):
        raise BootstrapValidationError(
            "CONFINEMENT_CONTROL_FAILED",
            "Limite medido de processos ativos no Job Object ausente ou superior à política.",
        )
    if snapshot.job_job_memory_limit_bytes is None or not (1 <= snapshot.job_job_memory_limit_bytes <= decl_job_mem):
        raise BootstrapValidationError(
            "CONFINEMENT_CONTROL_FAILED",
            "Limite medido de memória do Job Object ausente ou superior à política.",
        )
    if snapshot.job_process_memory_limit_bytes is None or not (1 <= snapshot.job_process_memory_limit_bytes <= decl_proc_mem):
        raise BootstrapValidationError(
            "CONFINEMENT_CONTROL_FAILED",
            "Limite medido de memória por processo no Job Object ausente ou superior à política.",
        )

    # 3) Prazo de execução: obrigação do controlador até haver evidência real de aplicação
    deadline = _assert_exact_keys(
        conf["execution_deadline"],
        frozenset({"wall_timeout_s", "deadline_utc", "enforcement_status"}),
        label="confinement.execution_deadline",
    )
    wall_timeout_s = _require_strict_int(deadline["wall_timeout_s"], label="execution_deadline.wall_timeout_s")
    if wall_timeout_s <= 0:
        raise BootstrapValidationError("CONFINEMENT_POLICY_MISMATCH", "wall_timeout_s deve ser positivo.")
    deadline_dt = _parse_utc_z(deadline["deadline_utc"], label="execution_deadline.deadline_utc")
    if deadline_dt != issued_dt + timedelta(seconds=wall_timeout_s):
        raise BootstrapValidationError(
            "CONFINEMENT_POLICY_MISMATCH",
            "deadline_utc inconsistente com issued_at_utc + wall_timeout_s.",
        )
    if deadline["enforcement_status"] != "CONTROLLER_OBLIGATION":
        raise BootstrapValidationError(
            "CONFINEMENT_POLICY_MISMATCH",
            "enforcement_status de execution_deadline deve declarar 'CONTROLLER_OBLIGATION'.",
        )

    # 4) Atestados declarados de ACL de arquivos e rede (efeito real reservado a ensaio confinado)
    acl_att = _assert_exact_keys(
        conf["fs_acl_attestation"],
        frozenset({"expected_sid", "acl_manifest_digest_sha256", "prod_tree_excluded"}),
        label="confinement.fs_acl_attestation",
    )
    if acl_att["expected_sid"] != exp_sid:
        raise BootstrapValidationError("CONFINEMENT_POLICY_MISMATCH", "expected_sid em fs_acl_attestation diverge.")
    _require_sha256_hex(acl_att["acl_manifest_digest_sha256"], label="fs_acl_attestation.acl_manifest_digest_sha256")
    if _require_strict_bool(acl_att["prod_tree_excluded"], label="fs_acl_attestation.prod_tree_excluded") is not True:
        raise BootstrapValidationError("CONFINEMENT_POLICY_MISMATCH", "Árvore de produção deve ser declarada excluída.")

    net_att = _assert_exact_keys(
        conf["network_attestation"],
        frozenset({"network_mode", "network_block_applied", "network_capabilities"}),
        label="confinement.network_attestation",
    )
    if net_att["network_mode"] != anchor["pinned_policy"]["required_network_mode"]:
        raise BootstrapValidationError("CONFINEMENT_POLICY_MISMATCH", "network_mode diverge da política.")
    if _require_strict_bool(net_att["network_block_applied"], label="network_attestation.network_block_applied") is not True:
        raise BootstrapValidationError("CONFINEMENT_CONTROL_FAILED", "network_block_applied deve ser true.")
    if net_att["network_capabilities"] != [] or snapshot.network_capabilities:
        raise BootstrapValidationError(
            "CONFINEMENT_CONTROL_FAILED",
            "Capacidades de rede detectadas no contexto ou no token.",
        )

    measured_limits = (
        "python_startup_flags_isb",
        "launch_parent_pid_verified" if parent_attested else "launch_parent_process_verified",
        *(("launch_parent_verified_via_inherited_handle",) if snapshot.parent_verified_via_inherited_handle else ()),
        "launch_child_process_verified",
        "launch_claim_exclusive_created",
        "basetemp_uncreated_pre_pytest",
        "token_not_elevated",
        "token_no_admin_group",
        "token_sid_and_integrity_verified",
        "job_associated",
        "job_kill_on_close",
        "job_breakaway_disallowed",
        "job_active_process_limit",
        "job_job_memory_limit_bytes",
        "job_process_memory_limit_bytes",
    )
    declared_only_obligations = {
        "wall_timeout_s": "DECLARED_CONTROLLER_OBLIGATION",
        "fs_acl_confinement": "DECLARED_AWAITING_CONFINED_TRIAL",
        "network_isolation": "DECLARED_AWAITING_CONFINED_TRIAL",
    }
    if parent_attested:
        declared_only_obligations["parent_identity_proof"] = "ATTESTED_NOT_INDEPENDENT"
        declared_only_obligations["attestation_authority"] = "SYNTHETIC_KNOWN_KEY"
    return launch_id, measured_limits, declared_only_obligations


def validate_controller_context_and_policy(
    *,
    context_path_raw: str | None,
    key_file_raw: str | None = None,
    trust_anchor_override_raw: str | None = None,
    runtime_repo_root: Path,
    requested_targets: list[str] | None = None,
    env: dict[str, str] | None = None,
    allow_synthetic_controller: bool = False,
    os_inspector: OSProcessInspector | None = None,
    anchor_file_override: Path | None = None,
    authenticated_operational_anchor: dict[str, Any] | None = None,
    handle_reader: Win32SingleHandleReader | None = None,
    require_consumption_receipt: bool = False,
) -> ValidatedBootstrapSession:
    """Valida âncora fixa, assinatura ES256, lançamento único e controles v2 antes do pytest."""
    global _ACTIVE_BOOTSTRAP_SESSION, _LAST_PROCESS_INSPECTION_SNAPSHOT
    _LAST_PROCESS_INSPECTION_SNAPSHOT = None

    active_env = os.environ if env is None else env
    validate_python_startup_isolation(active_env)

    if key_file_raw is not None or trust_anchor_override_raw is not None:
        raise BootstrapValidationError(
            "FORBIDDEN_AUTHORITY_OVERRIDE",
            "O processo de testes não pode escolher chave ou âncora de verificação.",
        )

    if not context_path_raw or not str(context_path_raw).strip():
        raise BootstrapValidationError(
            "BOOTSTRAP_NAO_APROVADO",
            "Contexto verificável do controlador ausente (--controller-context). "
            "Variáveis de ambiente isoladas não concedem sessão válida (§ 8.2).",
        )

    if not TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED and not allow_synthetic_controller:
        raise BootstrapValidationError(
            "BOOTSTRAP_NAO_APROVADO",
            "Contrato aprovado para verificar o controlador por fonte de confiança independente "
            "permanece indefinido (§§ 7.1, 8.2, 19.2); o ponto de entrada real rejeita contextos sintéticos.",
        )

    if os_inspector is None:
        raise BootstrapValidationError(
            "MISSING_OS_INSPECTOR",
            "Inspetor/duplo de propriedades do processo não fornecido à sonda v2.",
        )

    inspector_kind = getattr(os_inspector, "inspector_kind", None)
    if not isinstance(inspector_kind, str) or inspector_kind not in ALLOWED_INSPECTOR_KINDS:
        raise BootstrapValidationError(
            "INVALID_OS_INSPECTOR",
            f"Inspetor de SO deve declarar inspector_kind explícito em {sorted(ALLOWED_INSPECTOR_KINDS)}.",
        )

    # Barreira lexical prévia em ambas as entradas antes de qualquer acesso físico.
    try:
        validate_path_lexical(str(context_path_raw), purpose="ANCORA")
    except LexicalValidationError as exc:
        raise BootstrapValidationError("INVALID_CONTEXT_PATH", f"{exc.code}: {exc.message}") from exc

    active_reader = handle_reader
    if active_reader is None:
        if hasattr(os_inspector, "build_handle_reader"):
            active_reader = os_inspector.build_handle_reader()
        else:
            active_reader = Win32SingleHandleReader()

    if authenticated_operational_anchor is not None:
        if anchor_file_override is not None:
            raise BootstrapValidationError(
                "FORBIDDEN_AUTHORITY_OVERRIDE",
                "Não é permitido combinar âncora operacional autenticada com anchor_file_override.",
            )
        if (
            not isinstance(authenticated_operational_anchor, dict)
            or authenticated_operational_anchor.get("purpose") != "OPERATIONAL_CONTROLLER"
            or authenticated_operational_anchor.get("pinned_policy", {}).get("issuer_kind") != "INDEPENDENT_CONTROLLER"
        ):
            raise BootstrapValidationError(
                "INVALID_TRUST_ANCHOR",
                "Âncora operacional autenticada inválida ou fora do domínio INDEPENDENT_CONTROLLER.",
            )
        synthetic_keys = {
            decode_p256_x962_public_key(entry["public_key_p256_x962_b64url"])
            for entry in load_and_verify_fixed_trust_anchor(handle_reader=active_reader)["keys"]
        }
        op_keys = {
            decode_p256_x962_public_key(entry["public_key_p256_x962_b64url"])
            for entry in authenticated_operational_anchor.get("keys", [])
        }
        if not op_keys or (synthetic_keys & op_keys):
            raise BootstrapValidationError(
                "INVALID_TRUST_ANCHOR",
                "Âncora operacional vazia ou contendo chave sintética.",
            )
        anchor = authenticated_operational_anchor
    else:
        anchor = load_and_verify_fixed_trust_anchor(anchor_file_override, handle_reader=active_reader)

    ctx_read = active_reader.read_verified_bounded_file(
        str(context_path_raw),
        max_bytes=MAX_CONTEXT_BYTES,
        label="controller_context",
        purpose="ANCORA",
        lexical_error_code="INVALID_CONTEXT_PATH",
    )
    envelope = parse_strict_json_bytes(
        ctx_read.raw_bytes,
        max_bytes=MAX_CONTEXT_BYTES,
        label="controller_context",
    )

    snapshot = os_inspector.inspect_process_snapshot()
    _LAST_PROCESS_INSPECTION_SNAPSHOT = snapshot
    now_dt = _parse_utc_z(snapshot.now_utc, label="os_inspector.now_utc")
    payload = _verify_signature_against_anchor(envelope=envelope, anchor=anchor, now_dt=now_dt)

    _assert_exact_keys(
        payload,
        frozenset(
            {
                "issuer_kind",
                "controller_id",
                "session_state",
                "guid",
                "launch_binding",
                "anchor",
                "session_dir",
                "data_dir",
                "db_path",
                "audit_logs_dir",
                "log_path",
                "temp_dir",
                "basetemp",
                "cache_dir",
                "physical_identities",
                "resources",
                "policy",
                "confinement",
                "env_contract",
            }
        ),
        label="payload",
    )

    if payload["issuer_kind"] != anchor["pinned_policy"]["issuer_kind"]:
        raise BootstrapValidationError("INVALID_ISSUER", "issuer_kind diverge da âncora.")
    controller_id = _require_non_empty_str(payload["controller_id"], label="payload.controller_id")
    if controller_id != anchor["approved_controller_id"]:
        raise BootstrapValidationError("INVALID_CONTROLLER_ID", "controller_id diverge da âncora fixa.")
    if payload["session_state"] != "ACTIVE":
        raise BootstrapValidationError("INACTIVE_SESSION", f"session_state inválido: '{payload['session_state']}'.")

    guid = _validate_uuid4_canonical(payload["guid"], label="payload.guid")
    launch_id, measured_limits, declared_only = _validate_launch_binding_and_controls(
        payload=payload,
        anchor=anchor,
        snapshot=snapshot,
        now_dt=now_dt,
        allow_parent_attestation=(
            allow_synthetic_controller
            and not TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED
            and type(os_inspector) is Win32OSProcessInspector
            and os_inspector._experimental_parent_attestation
            and anchor_file_override is None
            and envelope["signature"]["key_id"] == RFC7515_ES256_TEST_VECTOR["key_id"]
            and any(
                key["key_id"] == envelope["signature"]["key_id"]
                and decode_p256_x962_public_key(key["public_key_p256_x962_b64url"])
                == tuple(
                    decode_b64url_nopad(RFC7515_ES256_TEST_VECTOR[name], expected_len=32, label=name)
                    for name in ("x_b64url", "y_b64url")
                )
                for key in anchor["keys"]
            )
        ),
    )

    if require_consumption_receipt:
        from tests.launch_consumption import (
            MAX_RECEIPT_BYTES,
            verify_experimental_consumption_receipt,
            verify_provisioned_consumption_receipt,
        )

        receipt_path = Path(context_path_raw).with_name(Path(context_path_raw).name + ".consumed.json")
        receipt = active_reader.read_verified_bounded_file(
            str(receipt_path), max_bytes=MAX_RECEIPT_BYTES, label="consumption_receipt",
            purpose="ANCORA", lexical_error_code="INVALID_CONSUMPTION_PATH",
        )
        verifier = (
            verify_provisioned_consumption_receipt
            if anchor.get("purpose") == "OPERATIONAL_CONTROLLER"
            else verify_experimental_consumption_receipt
        )
        verifier(
            receipt.raw_bytes, context_bytes=ctx_read.raw_bytes, launch_id=launch_id,
            pid=snapshot.child_pid, creation_time=snapshot.child_creation_time_100ns,
            anchor=anchor, context_key_id=envelope["signature"]["key_id"],
        )
        measured_limits += ("durable_consumption_receipt_verified",)

    anchor_raw = payload["anchor"]
    session_raw = payload["session_dir"]
    data_raw = payload["data_dir"]
    db_raw = payload["db_path"]
    audit_logs_raw = payload["audit_logs_dir"]
    log_raw = payload["log_path"]
    temp_raw = payload["temp_dir"]
    basetemp_raw = payload["basetemp"]
    cache_raw = payload["cache_dir"]

    try:
        anchor_lex = validate_path_lexical(anchor_raw, purpose="ANCORA")
        session_lex = validate_path_lexical(session_raw, purpose="SESSAO", anchor=anchor_raw, expected_uuid=guid)
        data_lex = validate_path_lexical(data_raw, purpose="DADOS", anchor=anchor_raw, expected_uuid=guid)
        db_lex = validate_path_lexical(db_raw, purpose="BANCO_TESTE", anchor=anchor_raw, expected_uuid=guid)
        audit_logs_lex = validate_path_lexical(audit_logs_raw, purpose="LOGS", anchor=anchor_raw, expected_uuid=guid)
        log_lex = validate_path_lexical(log_raw, purpose="ANCORA")
        temp_lex = validate_path_lexical(temp_raw, purpose="TEMP", anchor=anchor_raw, expected_uuid=guid)
        basetemp_lex = validate_path_lexical(basetemp_raw, purpose="BASETEMP", anchor=anchor_raw, expected_uuid=guid)
        cache_lex = validate_path_lexical(cache_raw, purpose="CACHE", anchor=anchor_raw, expected_uuid=guid)
    except LexicalValidationError as exc:
        raise BootstrapValidationError("LEXICAL_VALIDATION_FAILED", f"[{exc.code}]: {exc.message}") from exc

    if log_lex.comparison_key != (*audit_logs_lex.comparison_key, "pytest_run.log"):
        raise BootstrapValidationError("LEXICAL_VALIDATION_FAILED", "log_path deve terminar em audit_logs\\pytest_run.log.")

    anchor_str = _canonical_path(anchor_lex)
    session_str = _canonical_path(session_lex)
    data_str = _canonical_path(data_lex)
    db_str = _canonical_path(db_lex)
    audit_logs_str = _canonical_path(audit_logs_lex)
    log_str = _canonical_path(log_lex)
    temp_str = _canonical_path(temp_lex)
    basetemp_str = _canonical_path(basetemp_lex)
    cache_str = _canonical_path(cache_lex)

    phys = _assert_exact_keys(
        payload["physical_identities"],
        frozenset(
            {
                "anchor",
                "session_dir",
                "data_dir",
                "audit_logs_dir",
                "temp_dir",
                "cache_dir",
                "approved_repo_root",
                "approved_interpreter",
            }
        ),
        label="payload.physical_identities",
    )
    _assert_physical_dir_matches(Path(anchor_str), phys["anchor"], label="anchor")
    _assert_physical_dir_matches(Path(session_str), phys["session_dir"], label="session_dir")
    _assert_physical_dir_matches(Path(data_str), phys["data_dir"], label="data_dir")
    _assert_physical_dir_matches(Path(audit_logs_str), phys["audit_logs_dir"], label="audit_logs_dir")
    _assert_physical_dir_matches(Path(temp_str), phys["temp_dir"], label="temp_dir")
    _assert_physical_dir_matches(Path(cache_str), phys["cache_dir"], label="cache_dir")

    basetemp_path = Path(basetemp_str)
    if _is_reparse_or_symlink(basetemp_path):
        raise BootstrapValidationError("BASETEMP_REPARSE_DETECTED", f"basetemp possui reparse: '{basetemp_path}'.")
    try:
        os.lstat(str(basetemp_path))
    except FileNotFoundError:
        pass
    else:
        raise BootstrapValidationError("BASETEMP_PRECREATED", "pytest_basetemp já existe antes do pytest (§ 11.1).")

    resources = _assert_exact_keys(
        payload["resources"],
        frozenset({"session_dir", "data_dir", "db_path", "audit_logs_dir", "temp_dir", "basetemp", "cache_dir"}),
        label="payload.resources",
    )
    for key in ("session_dir", "data_dir", "temp_dir"):
        entry = resources[key]
        if not isinstance(entry, dict) or entry.get("owner") != controller_id:
            raise BootstrapValidationError("INVALID_RESOURCE_OWNER", f"Propriedade inválida para '{key}'.")

    policy = _assert_exact_keys(
        payload["policy"],
        frozenset(
            {
                "pinned_policy_digest_sha256",
                "approved_repo_root",
                "approved_src_dir",
                "approved_interpreter",
                "approved_site_packages",
                "approved_targets",
                "allowed_plugins",
                "python_flags",
            }
        ),
        label="payload.policy",
    )
    if policy["pinned_policy_digest_sha256"] != anchor["pinned_policy_digest_sha256"]:
        raise BootstrapValidationError("POLICY_DIVERGENCE", "pinned_policy_digest_sha256 diverge da âncora fixa.")
    if policy["allowed_plugins"] != anchor["pinned_policy"]["allowed_plugins"]:
        raise BootstrapValidationError("INVALID_PLUGIN_POLICY", "allowed_plugins diverge da política pinada.")
    if policy["python_flags"] != anchor["pinned_policy"]["python_flags"]:
        raise BootstrapValidationError("POLICY_DIVERGENCE", "python_flags diverge da política pinada.")

    repo_lex = validate_path_lexical(policy["approved_repo_root"], purpose="ANCORA")
    repo_str = _canonical_path(repo_lex)
    runtime_repo_lex = validate_path_lexical(str(runtime_repo_root), purpose="ANCORA")
    if repo_lex.comparison_key != runtime_repo_lex.comparison_key:
        raise BootstrapValidationError("REPO_ROOT_MISMATCH", f"Repositório diverge da política ('{repo_str}').")
    approved_repo_path = Path(repo_str)
    _assert_physical_dir_matches(approved_repo_path, phys["approved_repo_root"], label="approved_repo_root")

    src_lex = validate_path_lexical(policy["approved_src_dir"], purpose="ANCORA")
    src_str = _canonical_path(src_lex)
    expected_src_lex = validate_path_lexical(str(approved_repo_path / "src"), purpose="ANCORA")
    if src_lex.comparison_key != expected_src_lex.comparison_key:
        raise BootstrapValidationError("INVALID_SRC_POLICY", "Diretório src fora do repositório aprovado.")
    approved_src_path = Path(src_str)
    if _is_reparse_or_symlink(approved_src_path) or not approved_src_path.is_dir():
        raise BootstrapValidationError("MISSING_SRC_DIR", f"Diretório src inválido: '{approved_src_path}'.")

    interp_lex = validate_path_lexical(policy["approved_interpreter"], purpose="ANCORA")
    interp_str = _canonical_path(interp_lex)
    exe_lex = validate_path_lexical(sys.executable, purpose="ANCORA")
    if interp_lex.comparison_key != exe_lex.comparison_key:
        raise BootstrapValidationError("INTERPRETER_MISMATCH", f"Interpretador diverge da política ('{interp_str}').")
    exe_path = Path(_canonical_path(exe_lex))
    actual_interp_id = _inspect_regular_non_reparse_file_identity(exe_path, label="sys.executable")
    interp_phys = _assert_exact_keys(
        phys["approved_interpreter"],
        frozenset({"st_dev", "st_ino"}),
        label="physical.approved_interpreter",
    )
    if actual_interp_id != {
        "st_dev": _require_strict_int(interp_phys["st_dev"], label="approved_interpreter.st_dev"),
        "st_ino": _require_strict_int(interp_phys["st_ino"], label="approved_interpreter.st_ino"),
    }:
        raise BootstrapValidationError("INTERPRETER_IDENTITY_MISMATCH", "Identidade física do Python diverge.")

    raw_sp_list = policy["approved_site_packages"]
    if not isinstance(raw_sp_list, list) or not raw_sp_list:
        raise BootstrapValidationError("INVALID_SITE_PACKAGES", "Lista approved_site_packages inválida.")
    approved_sp: list[str] = []
    for raw_sp in raw_sp_list:
        sp_lex = validate_path_lexical(raw_sp, purpose="ANCORA")
        sp_str = _canonical_path(sp_lex)
        sp_path = Path(sp_str)
        _check_chain_no_reparse(sp_path, stop_at=sp_path.parent)
        if not sp_path.is_dir():
            raise BootstrapValidationError("MISSING_SITE_PACKAGES", f"site-packages ausente: '{sp_path}'.")
        approved_sp.append(sp_str)

    raw_approved_targets = policy["approved_targets"]
    if not isinstance(raw_approved_targets, list) or not raw_approved_targets:
        raise BootstrapValidationError("INVALID_TARGETS", "Política deve definir approved_targets.")
    normalized_approved_targets = tuple(_normalize_repo_target(t, approved_repo_path) for t in raw_approved_targets)
    req_list = requested_targets if requested_targets else [normalized_approved_targets[0]]
    normalized_requested_targets = tuple(_normalize_repo_target(t, approved_repo_path) for t in req_list)
    for norm_t in normalized_requested_targets:
        _assert_target_is_authorized(norm_t, list(normalized_approved_targets), approved_repo_path)

    env_contract = _assert_exact_keys(
        payload["env_contract"],
        frozenset(
            {
                "COOPERA_TEST_ANCHOR",
                "COOPERA_DATA_DIR",
                "COOPERA_DB_PATH",
                "COOPERA_DEVICE_ID",
                "TEMP",
                "TMP",
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD",
            }
        ),
        label="payload.env_contract",
    )
    expected_env_checks = {
        "COOPERA_TEST_ANCHOR": anchor_str,
        "COOPERA_DATA_DIR": data_str,
        "COOPERA_DB_PATH": db_str,
        "TEMP": temp_str,
        "TMP": temp_str,
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    }
    for env_key, expected_val in expected_env_checks.items():
        if env_contract[env_key] != expected_val:
            raise BootstrapValidationError("ENV_CONTRACT_MISMATCH", f"Contrato env_contract diverge para {env_key}.")
    for coop_key in ("COOPERA_TEST_ANCHOR", "COOPERA_DATA_DIR", "COOPERA_DB_PATH"):
        if coop_key in active_env and active_env[coop_key].strip() != expected_env_checks[coop_key]:
            raise BootstrapValidationError("ENV_TAMPERING_DETECTED", f"Variável {coop_key} diverge da sessão assinada.")
    device_id = _require_non_empty_str(env_contract["COOPERA_DEVICE_ID"], label="env_contract.COOPERA_DEVICE_ID")

    try:
        assert_disposable_test_environment(
            data_dir_override=data_str,
            db_path_override=db_str,
            temp_root_override=anchor_str,
        )
    except SecurityIsolationError as exc:
        raise BootstrapValidationError("SECURITY_GUARD_REJECTED", str(exc)) from exc

    # Marca atômica de consumo único do lançamento (impede segunda apresentação do mesmo contexto)
    claim_path = Path(temp_str) / f"launch_{launch_id}.claim"
    try:
        fd = os.open(str(claim_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise BootstrapValidationError(
            "SECOND_PRESENTATION_REJECTED",
            f"Contexto de lançamento '{launch_id}' já foi consumido; reapresentação proibida.",
        ) from exc
    except OSError as exc:
        raise BootstrapValidationError("LAUNCH_CLAIM_FAILED", f"Falha ao registrar consumo único: {exc}") from exc
    try:
        os.write(
            fd,
            json.dumps({"launch_id": launch_id, "child_pid": snapshot.child_pid}, ensure_ascii=True).encode("utf-8"),
        )
    finally:
        os.close(fd)

    context_digest = hashlib.sha256(CONTEXT_DOMAIN_PREFIX + _canonical_json_bytes(payload)).hexdigest()
    validated = ValidatedBootstrapSession(
        guid=guid,
        launch_id=launch_id,
        controller_id=controller_id,
        issuer_kind=str(payload["issuer_kind"]),
        session_state="ACTIVE",
        anchor=anchor_str,
        session_dir=session_str,
        data_dir=data_str,
        db_path=db_str,
        log_path=log_str,
        temp_dir=temp_str,
        basetemp=basetemp_str,
        cache_dir=cache_str,
        device_id=device_id,
        approved_repo_root=repo_str,
        approved_src_dir=src_str,
        approved_interpreter=interp_str,
        approved_site_packages=tuple(approved_sp),
        approved_targets=normalized_approved_targets,
        requested_targets=normalized_requested_targets,
        context_digest=context_digest,
        pid=os.getpid(),
        runtime_nonce=secrets.token_hex(16),
        measured_limits=measured_limits,
        declared_only_obligations=declared_only,
        synthetic_probe_mode=bool(allow_synthetic_controller),
        os_inspector_kind=inspector_kind,
    )
    _ACTIVE_BOOTSTRAP_SESSION = validated
    return validated


def issue_synthetic_controller_session(
    anchor_dir: str | Path,
    *,
    approved_repo_root: str | Path,
    approved_interpreter: str | Path,
    approved_site_packages: list[str | Path],
    approved_targets: list[str] | None = None,
    os_double: SyntheticOSProcessDouble | None = None,
    controller_id: str = "synthetic_controller_b01r_v2",
    device_id: str = "synthetic-device-b01r",
    session_guid: str | None = None,
    launch_id: str | None = None,
    key_id: str = RFC7515_ES256_TEST_VECTOR["key_id"],
    signing_key_coords: tuple[str, str, str] | None = None,
    payload_mutator=None,
) -> SyntheticControllerSessionArtifacts:
    """Duplo de controlador sintético v2: cria sessão por GUID e emite contexto assinado em ES256."""
    guid = _validate_uuid4_canonical(session_guid or str(uuid.uuid4()), label="session_guid")
    lid = _validate_uuid4_canonical(launch_id or str(uuid.uuid4()), label="launch_id")
    double = os_double if os_double is not None else SyntheticOSProcessDouble()
    anchor_cfg = load_and_verify_fixed_trust_anchor()

    anchor_lex = validate_path_lexical(str(anchor_dir), purpose="ANCORA")
    repo_lex = validate_path_lexical(str(approved_repo_root), purpose="ANCORA")
    interp_lex = validate_path_lexical(str(approved_interpreter), purpose="ANCORA")

    anchor_str = _canonical_path(anchor_lex)
    repo_str = _canonical_path(repo_lex)
    interp_str = _canonical_path(interp_lex)
    anchor_path = Path(anchor_str)
    repo_path = Path(repo_str)
    interp_path = Path(interp_str)
    src_path = repo_path / "src"

    norm_site_packages = [_canonical_path(validate_path_lexical(str(sp), purpose="ANCORA")) for sp in approved_site_packages]
    targets = approved_targets if approved_targets is not None else ["tests"]

    session_dir = anchor_path / f"coopera_test_{guid}"
    session_dir.mkdir(exist_ok=False)
    data_dir = session_dir / f"data_{guid}"
    data_dir.mkdir(exist_ok=False)
    audit_logs_dir = session_dir / "audit_logs"
    audit_logs_dir.mkdir(exist_ok=False)
    temp_dir = session_dir / "temp"
    temp_dir.mkdir(exist_ok=False)
    cache_dir = session_dir / "pytest_cache"
    cache_dir.mkdir(exist_ok=False)

    db_path = data_dir / "test.db"
    log_path = audit_logs_dir / "pytest_run.log"
    basetemp = session_dir / "pytest_basetemp"

    issued_dt = datetime.strptime("2026-11-15T12:00:00Z", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    wall_timeout_s = 120
    payload: dict[str, Any] = {
        "issuer_kind": SYNTHETIC_ISSUER_KIND,
        "controller_id": controller_id,
        "session_state": "ACTIVE",
        "guid": guid,
        "launch_binding": {
            "launch_id": lid,
            "launch_nonce": secrets.token_hex(16),
            "issued_at_utc": "2026-11-15T12:00:00Z",
            "expires_at_utc": "2026-11-15T12:00:45Z",
            "expected_parent_pid": double.parent_pid,
            "expected_parent_creation_time_100ns": double.parent_creation_time_100ns,
            "expected_child_pid": double.child_pid,
            "expected_child_creation_time_100ns": double.child_creation_time_100ns,
        },
        "anchor": anchor_str,
        "session_dir": str(session_dir),
        "data_dir": str(data_dir),
        "db_path": str(db_path),
        "audit_logs_dir": str(audit_logs_dir),
        "log_path": str(log_path),
        "temp_dir": str(temp_dir),
        "basetemp": str(basetemp),
        "cache_dir": str(cache_dir),
        "physical_identities": {
            "anchor": _physical_identity(anchor_path),
            "session_dir": _physical_identity(session_dir),
            "data_dir": _physical_identity(data_dir),
            "audit_logs_dir": _physical_identity(audit_logs_dir),
            "temp_dir": _physical_identity(temp_dir),
            "cache_dir": _physical_identity(cache_dir),
            "approved_repo_root": _physical_identity(repo_path),
            "approved_interpreter": _physical_identity(interp_path),
        },
        "resources": {
            "session_dir": {"path": str(session_dir), "owner": controller_id},
            "data_dir": {"path": str(data_dir), "owner": controller_id},
            "db_path": {"path": str(db_path), "owner": controller_id},
            "audit_logs_dir": {"path": str(audit_logs_dir), "owner": controller_id},
            "temp_dir": {"path": str(temp_dir), "owner": controller_id},
            "basetemp": {"path": str(basetemp), "owner": "pytest_child", "precreated": False},
            "cache_dir": {"path": str(cache_dir), "owner": controller_id},
        },
        "policy": {
            "pinned_policy_digest_sha256": anchor_cfg["pinned_policy_digest_sha256"],
            "approved_repo_root": repo_str,
            "approved_src_dir": str(src_path),
            "approved_interpreter": interp_str,
            "approved_site_packages": norm_site_packages,
            "approved_targets": list(targets),
            "allowed_plugins": "NONE_AUTOLOAD",
            "python_flags": ["-I", "-S", "-B"],
        },
        "confinement": {
            "token_policy": {
                "token_mode": double.token_mode,
                "expected_sid": double.token_sid,
                "expected_integrity_level": double.token_integrity_level,
                "elevation_disallowed": True,
            },
            "job_limits": {
                "kill_on_close": True,
                "breakaway_allowed": False,
                "active_process_limit": 1,
                "job_memory_limit_bytes": 1073741824,
                "process_memory_limit_bytes": 536870912,
            },
            "execution_deadline": {
                "wall_timeout_s": wall_timeout_s,
                "deadline_utc": (issued_dt + timedelta(seconds=wall_timeout_s)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "enforcement_status": "CONTROLLER_OBLIGATION",
            },
            "fs_acl_attestation": {
                "expected_sid": double.token_sid,
                "acl_manifest_digest_sha256": hashlib.sha256(b"synthetic-acl-manifest-v2").hexdigest(),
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
            "COOPERA_DATA_DIR": str(data_dir),
            "COOPERA_DB_PATH": str(db_path),
            "COOPERA_DEVICE_ID": device_id,
            "TEMP": str(temp_dir),
            "TMP": str(temp_dir),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        },
    }
    if payload_mutator is not None:
        payload_mutator(payload)

    if signing_key_coords is not None:
        x_b64, y_b64, d_b64 = signing_key_coords
    else:
        x_b64 = RFC7515_ES256_TEST_VECTOR["x_b64url"]
        y_b64 = RFC7515_ES256_TEST_VECTOR["y_b64url"]
        d_b64 = RFC7515_ES256_TEST_VECTOR["d_b64url"]

    sig_b64 = sign_es256_bytes(
        signing_input=CONTEXT_DOMAIN_PREFIX + _canonical_json_bytes(payload),
        x_b64url=x_b64,
        y_b64url=y_b64,
        d_b64url=d_b64,
    )
    envelope = {
        "schema_version": BOOTSTRAP_SCHEMA_VERSION,
        "payload": payload,
        "signature": {
            "alg": "ES256",
            "key_id": key_id,
            "value_b64url": sig_b64,
        },
    }
    context_path = audit_logs_dir / "controller_context.json"
    context_path.write_text(json.dumps(envelope, indent=2, ensure_ascii=True), encoding="utf-8")

    return SyntheticControllerSessionArtifacts(
        guid=guid,
        launch_id=lid,
        anchor=anchor_path,
        session_dir=session_dir,
        data_dir=data_dir,
        db_path=db_path,
        audit_logs_dir=audit_logs_dir,
        log_path=log_path,
        temp_dir=temp_dir,
        basetemp=basetemp,
        cache_dir=cache_dir,
        context_path=context_path,
        payload=payload,
        envelope=envelope,
    )


def get_active_bootstrap_session() -> ValidatedBootstrapSession | None:
    """Retorna a sessão validada vinculada ao processo atual pelo bootstrap."""
    return _ACTIVE_BOOTSTRAP_SESSION


def get_last_process_inspection_snapshot() -> ProcessInspectionSnapshot | None:
    """Retorna o último retrato de inspeção de processo observado pelo verificador."""
    return _LAST_PROCESS_INSPECTION_SNAPSHOT


def clear_active_bootstrap_session() -> None:
    """Limpa o vínculo em memória (uso exclusivo em encerramento controlado)."""
    global _ACTIVE_BOOTSTRAP_SESSION, _LAST_PROCESS_INSPECTION_SNAPSHOT
    _LAST_PROCESS_INSPECTION_SNAPSHOT = None
    _ACTIVE_BOOTSTRAP_SESSION = None


def assert_bootstrap_validated_context() -> ValidatedBootstrapSession:
    """Segunda barreira (conftest.py, § 7.5): confirma contexto validado antes de imports de negócio."""
    validate_python_startup_isolation()

    session = _ACTIVE_BOOTSTRAP_SESSION
    if session is None:
        raise BootstrapValidationError(
            "BOOTSTRAP_NAO_APROVADO",
            "Execução bloqueada no conftest: processo não iniciou pelo bootstrap pré-pytest validado. "
            "Variáveis de ambiente isoladas (COOPERA_DATA_DIR/COOPERA_DB_PATH) não autorizam sessão.",
        )

    if session.issuer_kind == SYNTHETIC_ISSUER_KIND and not session.synthetic_probe_mode:
        raise BootstrapValidationError(
            "BOOTSTRAP_NAO_APROVADO",
            "Sessão sintética não autorizada fora do modo explícito de sonda.",
        )

    if session.pid != os.getpid():
        raise BootstrapValidationError(
            "PID_MISMATCH",
            "Contexto de bootstrap pertence a outro PID; herança implícita não permitida.",
        )

    if os.environ.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "") != "1":
        raise BootstrapValidationError("PLUGIN_POLICY_VIOLATION", "PYTEST_DISABLE_PLUGIN_AUTOLOAD deve ser '1'.")

    expected_env = {
        "COOPERA_TEST_ANCHOR": session.anchor,
        "COOPERA_DATA_DIR": session.data_dir,
        "COOPERA_DB_PATH": session.db_path,
        "COOPERA_DEVICE_ID": session.device_id,
        "LOCALAPPDATA": session.temp_dir,
        "TEMP": session.temp_dir,
        "TMP": session.temp_dir,
        "TMPDIR": session.temp_dir,
        "USERPROFILE": session.temp_dir,
    }
    for key, val in expected_env.items():
        if os.environ.get(key) != val:
            raise BootstrapValidationError("ENV_DRIFT_DETECTED", f"Variável {key} divergiu após bootstrap.")

    try:
        assert_disposable_test_environment(
            data_dir_override=session.data_dir,
            db_path_override=session.db_path,
            temp_root_override=session.anchor,
        )
    except SecurityIsolationError as exc:
        raise BootstrapValidationError("SECOND_BARRIER_GUARD_FAILED", str(exc)) from exc

    return session
