# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Protótipo sintético do controlador AppContainer + Job Object para a B0.1-R no Windows.

Escopo e invariantes:
- Utiliza exclusivamente área descartável com runtime Python preparado localmente nessa área,
  chave de teste sintética ECDSA P-256 e sentinelas descartáveis.
- Restringe toda alteração de ACL estritamente ao interior de `disposable_root` (nunca toca
  a instalação Python do controlador, o repositório ou caminhos de produção).
- Mantém `TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED = False` (entrada operacional bloqueada).
- Confirma o término dos processos enquanto ainda detém os handles de kernel e registra essa
  evidência no relatório externo vinculado à sessão antes de fechar os handles ou limpar.
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TextIO

_LAUNCHER_TRACE_FILE: Path | None = None
_LAUNCHER_STDIO_STREAMS: list[TextIO] = []


def _extract_cli_flag_value(argv: list[str], flag: str) -> str:
    prefix = f"{flag}="
    for idx, arg in enumerate(argv):
        if arg == flag and idx + 1 < len(argv):
            return argv[idx + 1].strip()
        if arg.startswith(prefix):
            return arg[len(prefix) :].strip()
    return ""


def record_launcher_trace_stage(trace_file: str | Path | None, stage: str, detail: str = "") -> None:
    """Grava estágio persistente do lançador com flush e fsync imediatos."""
    if not trace_file:
        return
    path = Path(trace_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    safe_detail = " ".join(str(detail).splitlines()).strip()
    line = f"{ts} pid={os.getpid()} STAGE:{stage}"
    if safe_detail:
        line += f" {safe_detail}"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass


def parse_launcher_trace_stages(trace_text: str) -> tuple[list[str], str]:
    """Extrai a lista ordenada de estágios e o último estágio alcançado no trace do lançador."""
    stages: list[str] = []
    for raw_line in trace_text.splitlines():
        marker_idx = raw_line.find("STAGE:")
        if marker_idx == -1:
            continue
        token = raw_line[marker_idx + 6 :].strip().split(None, 1)[0]
        if token:
            stages.append(token)
    return stages, (stages[-1] if stages else "NO_TRACE_RECORDED")


def _init_launcher_worker_early_trace() -> None:
    global _LAUNCHER_TRACE_FILE
    if __name__ != "__main__" or "launcher-worker" not in sys.argv:
        return
    trace_raw = _extract_cli_flag_value(sys.argv, "--trace-file") or os.environ.get("B01R_LAUNCHER_TRACE_FILE", "").strip()
    stdout_raw = _extract_cli_flag_value(sys.argv, "--stdout-file") or os.environ.get("B01R_LAUNCHER_STDOUT_FILE", "").strip()
    stderr_raw = _extract_cli_flag_value(sys.argv, "--stderr-file") or os.environ.get("B01R_LAUNCHER_STDERR_FILE", "").strip()
    if stdout_raw:
        try:
            sp = Path(stdout_raw)
            sp.parent.mkdir(parents=True, exist_ok=True)
            out_fh = sp.open("a", encoding="utf-8", errors="replace", buffering=1)
            _LAUNCHER_STDIO_STREAMS.append(out_fh)
            sys.stdout = out_fh
        except OSError:
            pass
    if stderr_raw:
        try:
            ep = Path(stderr_raw)
            ep.parent.mkdir(parents=True, exist_ok=True)
            err_fh = ep.open("a", encoding="utf-8", errors="replace", buffering=1)
            _LAUNCHER_STDIO_STREAMS.append(err_fh)
            sys.stderr = err_fh
        except OSError:
            pass
    if trace_raw:
        _LAUNCHER_TRACE_FILE = Path(trace_raw)
        try:
            record_launcher_trace_stage(_LAUNCHER_TRACE_FILE, "MODULE_BOOT_START", f"argv_len={len(sys.argv)}")
        except OSError:
            pass


_init_launcher_worker_early_trace()

import argparse  # noqa: E402
import ctypes  # noqa: E402
import ctypes.wintypes as wt  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import secrets  # noqa: E402
import shutil  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
import uuid  # noqa: E402
import xml.etree.ElementTree as ET  # noqa: E402
from collections.abc import Callable, Mapping, Sequence  # noqa: E402
from dataclasses import asdict, dataclass, field, replace  # noqa: E402
from typing import Any, Protocol  # noqa: E402
from xml.sax.saxutils import escape as _xml_escape  # noqa: E402

if _LAUNCHER_TRACE_FILE is not None:
    try:
        record_launcher_trace_stage(_LAUNCHER_TRACE_FILE, "STDLIB_IMPORTS_OK")
    except OSError:
        pass

if __name__ == "__main__":
    _repo_parent = str(Path(__file__).resolve().parents[1])
    if _repo_parent not in sys.path:
        sys.path.insert(0, _repo_parent)

if _LAUNCHER_TRACE_FILE is not None:
    try:
        record_launcher_trace_stage(_LAUNCHER_TRACE_FILE, "BOOTSTRAP_CONTEXT_IMPORT_START")
    except OSError:
        pass

from tests.bootstrap_context import (  # noqa: E402
    BOOTSTRAP_SCHEMA_VERSION,
    CONTEXT_DOMAIN_PREFIX,
    RFC7515_ES256_TEST_VECTOR,
    TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
    BootstrapValidationError,
    _canonical_json_bytes,
    _canonical_path,
    _physical_identity,
    load_and_verify_fixed_trust_anchor,
    sign_es256_bytes,
)
from tests.launch_authorization import authorize_suspended_launch  # noqa: E402
from tests.launch_journal import LaunchJournal  # noqa: E402
from tests.path_validation import LexicalValidationError, validate_path_lexical  # noqa: E402

if _LAUNCHER_TRACE_FILE is not None:
    try:
        record_launcher_trace_stage(_LAUNCHER_TRACE_FILE, "BOOTSTRAP_CONTEXT_IMPORT_OK")
    except OSError:
        pass

# Constantes Win32 para AppContainer, Process, Job Object e ACLs
CREATE_SUSPENDED = 0x00000004
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_NO_WINDOW = 0x08000000
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
# WinBase.h: ProcThreadAttributeSecurityCapabilities = 9 -> (9 & 0xFFFF) | 0x00020000
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009

JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS = 9
JOB_OBJECT_BASIC_ACCOUNTING_INFO_CLASS = 1
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
STILL_ACTIVE = 259
DUPLICATE_SAME_ACCESS = 0x00000002

SE_FILE_OBJECT = 1
DACL_SECURITY_INFORMATION = 0x00000004
PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
GRANT_ACCESS = 1
SET_ACCESS = 2
TRUSTEE_IS_SID = 0
TRUSTEE_IS_USER = 1
NO_INHERITANCE = 0x0
OBJECT_INHERIT_ACE = 0x1
CONTAINER_INHERIT_ACE = 0x2
FILE_GENERIC_READ = 0x00120089
FILE_GENERIC_EXECUTE = 0x001200A0
FILE_ADD_SUBDIRECTORY = 0x00000004
FILE_ALL_ACCESS = 0x001F01FF
S_OK = 0
HRESULT_ALREADY_EXISTS = 0x800700B7
LOGON_WITH_PROFILE = 0x00000001
STANDARD_LAUNCHER_USERNAME_PREFIX = "coopera_std_"
STANDARD_LAUNCHER_DEFAULT_USERNAME = "coopera_std"
_STANDARD_LAUNCHER_NAME_MAX_LEN = 20
_ACCOUNT_TOKEN_RE = re.compile(r"[^a-z0-9]")
FORBIDDEN_AUTHORITY_ENV_VARS: tuple[str, ...] = (
    "COOPERA_TRUST_ANCHOR",
    "COOPERA_CONTROLLER_KEY_FILE",
    "B01R_TRUST_ANCHOR",
    "B01R_KEY_FILE",
)
EXPERIMENTAL_CONFINED_PYTEST_TARGET = "tests/unit/test_b01r_confined_bootstrap_target.py"
EXPERIMENTAL_CONFINED_BOOTSTRAP_TEST_FILES: tuple[str, ...] = (
    "tests/path_validation.py",
    "tests/security_guard.py",
    "tests/bootstrap_context.py",
    "tests/bootstrap_pytest.py",
    "tests/bootstrap_probe.py",
    "tests/experimental_confined_bootstrap.py",
    "tests/experimental_creation_probe.py",
    "tests/experimental_creation_guest.py",
    "tests/experimental_child_environment.py",
    "tests/experimental_authority_provisioner.py",
    "tests/experimental_authority_guest_runner.py",
    "tests/experimental_pipe_server.py",
    "tests/experimental_integrated_launch.py",
    "tests/controller_launcher_channel.py",
    "tests/experimental_authority_windows_policy.py",
    "tests/experimental_object_access.py",
    "tests/experimental_profile_diagnostic.py",
    "tests/experimental_trace_preflight.py",
    "tests/experimental_creation_entry.py",
    "tests/experimental_launcher_creation.py",
    "tests/experimental_launcher_token.py",
    "tests/experimental_process_security.py",
    "tests/controller_provisioning_evidence.py",
    "tests/controller_provisioning_identity.py",
    "tests/controller_provisioning_key.py",
    "tests/controller_journal_probe.py",
    "tests/controller_journal_operations.py",
    "tests/launch_authorization.py",
    "tests/launch_journal.py",
    "tests/launch_consumption.py",
    "tests/synthetic_trust_anchor_v2.json",
    "tests/conftest.py",
    "tests/unit/test_b01r_confined_bootstrap_target.py",
)
EXPERIMENTAL_CONFINED_SITE_PACKAGES_ALLOWLIST: tuple[str, ...] = (
    "_pytest",
    "colorama",
    "et_xmlfile",
    "iniconfig",
    "openpyxl",
    "packaging",
    "pluggy",
    "py.py",
    "pygments",
    "pytest",
    "rfc8785",
    "sqlalchemy",
    "typing_extensions.py",
)
EXPERIMENTAL_CONFINED_PYGMENTS_SUBSET: tuple[str, ...] = (
    "__init__.py",
    "console.py",
    "filter.py",
    "formatter.py",
    "lexer.py",
    "modeline.py",
    "plugin.py",
    "regexopt.py",
    "scanner.py",
    "style.py",
    "token.py",
    "unistring.py",
    "util.py",
    "filters/__init__.py",
    "formatters/__init__.py",
    "formatters/_mapping.py",
    "formatters/terminal.py",
    "formatters/terminal256.py",
    "lexers/__init__.py",
    "lexers/_mapping.py",
    "lexers/diff.py",
    "lexers/python.py",
    "styles/__init__.py",
    "styles/_mapping.py",
    "styles/default.py",
)
EXPERIMENTAL_CONFINED_EXCLUDED_PACKAGES: tuple[str, ...] = (
    "PySide6",
    "shiboken6",
    "alembic",
    "mako",
    "markupsafe",
    "ruff",
    "pip",
)


def _extract_session_guid(sentinels: Any | None, profile_name: str = "") -> str:
    """Extrai o identificador de sessão (GUID) a partir dos caminhos da sessão ou do perfil."""
    if sentinels is not None:
        data_name = Path(getattr(sentinels, "authorized_data_dir", "")).name
        if data_name.startswith("data_") and len(data_name) > 5:
            return data_name[5:]
        sess_name = Path(getattr(sentinels, "authorized_data_dir", "")).parent.name
        if sess_name.startswith("coopera_test_") and len(sess_name) > len("coopera_test_"):
            return sess_name[len("coopera_test_") :]
    if profile_name.startswith("coopera.b01r.sbx."):
        suffix = profile_name.split(".")[-1].strip()
        if suffix:
            return suffix
    return ""


def build_session_launcher_username(session_guid_or_profile: str) -> str:
    """Gera nome exclusivo por sessão (<= 20 chars) para a conta padrão lançadora."""
    if not isinstance(session_guid_or_profile, str) or not session_guid_or_profile.strip():
        raise ControllerPrototypeError(
            "STANDARD_USER_PROVISION_FAILED",
            "Identificador de sessão ausente para gerar nome exclusivo da conta padrão.",
        )
    raw = session_guid_or_profile.strip()
    if raw.startswith("data_"):
        raw = raw[5:]
    elif raw.startswith("coopera_test_"):
        raw = raw[len("coopera_test_") :]
    elif raw.startswith("coopera.b01r.sbx."):
        raw = raw.split(".")[-1]
    token = _ACCOUNT_TOKEN_RE.sub("", raw.lower())
    if len(token) < 8:
        raise ControllerPrototypeError(
            "STANDARD_USER_PROVISION_FAILED",
            f"Identificador de sessão inválido para nome exclusivo da conta padrão: {session_guid_or_profile!r}.",
        )
    username = f"{STANDARD_LAUNCHER_USERNAME_PREFIX}{token[:8]}"
    assert len(username) <= _STANDARD_LAUNCHER_NAME_MAX_LEN
    return username
WFP_AUDIT_SUBCATEGORY_PACKET_DROP_GUID = "{0CCE9225-69AE-11D9-BED3-505054503030}"
WFP_AUDIT_SUBCATEGORY_CONNECTION_GUID = "{0CCE9226-69AE-11D9-BED3-505054503030}"
_REQUIRED_RESOURCE_OWNERSHIP_KEYS: tuple[str, ...] = (
    "disposable_workspace",
    "ephemeral_loopback_server",
    "positive_control",
    "wfp_audit_collector",
    "appcontainer_profile",
    "job_objects",
    "appcontainer_child_processes",
    "termination_confirmation",
)


class ControllerPrototypeError(RuntimeError):
    """Erro explícito de validação, ACL, aceitação ou ciclo de vida no controlador."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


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


class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_int64),
        ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64),
        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", wt.DWORD),
        ("TotalProcesses", wt.DWORD),
        ("ActiveProcesses", wt.DWORD),
        ("TotalTerminatedProcesses", wt.DWORD),
    ]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("lpReserved", wt.LPWSTR),
        ("lpDesktop", wt.LPWSTR),
        ("lpTitle", wt.LPWSTR),
        ("dwX", wt.DWORD),
        ("dwY", wt.DWORD),
        ("dwXSize", wt.DWORD),
        ("dwYSize", wt.DWORD),
        ("dwXCountChars", wt.DWORD),
        ("dwYCountChars", wt.DWORD),
        ("dwFillAttribute", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("wShowWindow", wt.WORD),
        ("cbReserved2", wt.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wt.HANDLE),
        ("hStdOutput", wt.HANDLE),
        ("hStdError", wt.HANDLE),
    ]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", _STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class _SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", ctypes.c_void_p),
        ("Capabilities", ctypes.c_void_p),
        ("CapabilityCount", wt.DWORD),
        ("Reserved", wt.DWORD),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wt.HANDLE),
        ("hThread", wt.HANDLE),
        ("dwProcessId", wt.DWORD),
        ("dwThreadId", wt.DWORD),
    ]


class _TRUSTEE_W(ctypes.Structure):
    _fields_ = [
        ("pMultipleTrustee", ctypes.c_void_p),
        ("MultipleTrusteeOperation", ctypes.c_int),
        ("TrusteeForm", ctypes.c_int),
        ("TrusteeType", ctypes.c_int),
        ("ptstrName", ctypes.c_void_p),
    ]


class _EXPLICIT_ACCESS_W(ctypes.Structure):
    _fields_ = [
        ("grfAccessPermissions", wt.DWORD),
        ("grfAccessMode", ctypes.c_int),
        ("grfInheritance", wt.DWORD),
        ("Trustee", _TRUSTEE_W),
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


@dataclass(frozen=True)
class JobPolicyLimits:
    """Limites de Job Object requeridos pela política B0.1-R."""

    kill_on_close: bool = True
    breakaway_allowed: bool = False
    active_process_limit: int = 1
    job_memory_limit_bytes: int = 512 * 1024 * 1024
    process_memory_limit_bytes: int = 256 * 1024 * 1024
    wall_timeout_s: int = 5


@dataclass(frozen=True)
class DisposableSentinelPaths:
    """Caminhos descartáveis de runtime, âncora e sentinelas sintéticas dentro de disposable_root."""

    disposable_root: Path
    runtime_ro_dir: Path
    runtime_python_exe: Path
    sentinela_prod_file: Path
    sentinela_chave_file: Path
    sentinela_repo_ro_file: Path
    authorized_data_dir: Path
    authorized_temp_dir: Path
    authorized_cache_dir: Path
    basetemp_dir: Path
    audit_logs_dir: Path
    tcb_ro_dir: Path
    trust_anchor_file: Path
    context_file: Path
    child_observations_file: Path
    staged_repo_ro_dir: Path | None = None
    staged_site_packages_dir: Path | None = None
    confined_bootstrap_report_file: Path | None = None


def _sentinels_to_dict(sentinels: DisposableSentinelPaths) -> dict[str, str | None]:
    return {k: (str(v) if v is not None else None) for k, v in asdict(sentinels).items()}


def _sentinels_from_dict(raw: Mapping[str, Any]) -> DisposableSentinelPaths:
    return DisposableSentinelPaths(
        **{k: (Path(v) if v is not None else None) for k, v in raw.items()}
    )


@dataclass(frozen=True)
class SuspendedProcessInfo:
    """Handle e metadados de kernel de processo filho criado em estado suspenso."""

    process_handle: int
    thread_handle: int
    pid: int
    creation_time_100ns: int
    parent_pid: int
    parent_creation_time_100ns: int


COMPATIBLE_APPCONTAINER_WFP_FILTER_ORIGINS: tuple[str, ...] = (
    "AppContainer Loopback",
    "APPCONTAINER_LOOPBACK_ISOLATION",
    "APPCONTAINER_NETWORK_ISOLATION",
    "WFP_APPCONTAINER_ISOLATION",
)


def _format_utc_timestamp(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_utc_timestamp(raw: str) -> datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    # Eventos do Windows usam 7 casas decimais (ticks de 100ns); normaliza para microssegundos.
    text = re.sub(r"\.(\d{6})\d+", r".\1", text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


@dataclass(frozen=True)
class WfpDropEventRecord:
    """Evento de auditoria do Windows Filtering Platform correlacionado ao ensaio."""

    event_id: str
    pid: int | None
    remote_host: str
    remote_port: int | None
    timestamp_utc: str
    filter_id: int | None
    filter_origin: str
    layer_name: str = ""
    appcontainer_sid: str = ""
    source_kind: str = ""
    event_code: int | None = None
    direction: str = ""
    source_host: str = ""
    source_port: int | None = None
    application: str = ""
    fields_present: tuple[str, ...] = ()
    fields_missing: tuple[str, ...] = ()


@dataclass(frozen=True)
class WfpLoopbackQueryResult:
    """Resultado da consulta WFP sobre bloqueio em loopback para um filho que retornou TIMEOUT."""

    query_executed: bool
    query_source: str
    query_accessible: bool
    query_error_code: int | None
    query_error_detail: str
    window_start_utc: str
    window_end_utc: str
    expected_pid: int
    expected_target_host: str
    expected_target_port: int
    events_inspected_count: int
    matching_events: tuple[WfpDropEventRecord, ...] = ()
    non_matching_reasons: tuple[str, ...] = ()
    attributed_to_appcontainer: bool = False
    verdict: str = "INCONCLUSIVE"
    expected_server_pid: int | None = None
    child_source_ports_observed: tuple[int, ...] = ()
    observed_fields_present: tuple[str, ...] = ()
    observed_fields_missing: tuple[str, ...] = ()
    correlation_events: tuple[WfpDropEventRecord, ...] = ()


def _coerce_wfp_event(item: WfpDropEventRecord | Mapping[str, Any]) -> WfpDropEventRecord:
    if isinstance(item, WfpDropEventRecord):
        return item
    pid_raw = item.get("pid")
    rport_raw = item.get("remote_port")
    fid_raw = item.get("filter_id")
    ecode_raw = item.get("event_code")
    sport_raw = item.get("source_port")
    return WfpDropEventRecord(
        event_id=str(item.get("event_id", "")),
        pid=int(pid_raw) if pid_raw is not None else None,
        remote_host=str(item.get("remote_host", "")),
        remote_port=int(rport_raw) if rport_raw is not None else None,
        timestamp_utc=str(item.get("timestamp_utc", "")),
        filter_id=int(fid_raw) if fid_raw is not None else None,
        filter_origin=str(item.get("filter_origin", "")),
        layer_name=str(item.get("layer_name", "")),
        appcontainer_sid=str(item.get("appcontainer_sid", "")),
        source_kind=str(item.get("source_kind", "")),
        event_code=int(ecode_raw) if ecode_raw is not None else None,
        direction=str(item.get("direction", "")),
        source_host=str(item.get("source_host", "")),
        source_port=int(sport_raw) if sport_raw is not None else None,
        application=str(item.get("application", "")),
        fields_present=tuple(item.get("fields_present", ())),
        fields_missing=tuple(item.get("fields_missing", ())),
    )


def _try_parse_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return int(text, 0)
    except ValueError:
        return None


def parse_security_wfp_events_xml(xml_text: str) -> list[WfpDropEventRecord]:
    """Extrai eventos 5157/5152/5156/5158 do Security Event Log preservando campos ausentes."""
    if not xml_text or not xml_text.strip():
        return []
    body = "\n".join(
        ln for ln in xml_text.splitlines() if not ln.lstrip().startswith("<?xml")
    ).strip()
    if not body:
        return []
    if not body.lstrip().startswith("<Events"):
        body = f"<Events>\n{body}\n</Events>"
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return []

    events: list[WfpDropEventRecord] = []
    event_nodes = [root] if root.tag.endswith("Event") else root.findall(".//{*}Event")
    for idx, ev_el in enumerate(event_nodes):
        eid_val = _try_parse_int(ev_el.findtext("{*}System/{*}EventID"))
        if eid_val not in (5152, 5156, 5157, 5158):
            continue
        rec_id = (ev_el.findtext("{*}System/{*}EventRecordID") or "").strip()
        time_el = ev_el.find("{*}System/{*}TimeCreated")
        ts_raw = (time_el.attrib.get("SystemTime", "") if time_el is not None else "").strip()

        data_map: dict[str, str] = {}
        for d_el in ev_el.findall("{*}EventData/{*}Data"):
            key = (d_el.attrib.get("Name") or "").strip().lower()
            if key:
                data_map[key] = (d_el.text or "").strip()

        pid_val = _try_parse_int(data_map.get("processid"))
        dest_host = data_map.get("destaddress", "")
        dest_port = _try_parse_int(data_map.get("destport"))
        src_host = data_map.get("sourceaddress", "")
        src_port = _try_parse_int(data_map.get("sourceport"))
        filter_id = _try_parse_int(data_map.get("filterrtid"))
        filter_origin = data_map.get("filterorigin", "")
        layer_name = data_map.get("layername", "") or data_map.get("layerrtid", "")
        application = data_map.get("application", "")
        dir_raw = data_map.get("direction", "")
        if dir_raw == "%%14592" or dir_raw.upper() == "INBOUND":
            direction = "INBOUND"
        elif dir_raw == "%%14593" or dir_raw.upper() == "OUTBOUND":
            direction = "OUTBOUND"
        else:
            direction = dir_raw

        remote_uid = data_map.get("remoteuserid", "")
        appcontainer_sid = remote_uid if remote_uid.startswith("S-1-15-2-") else ""

        present: list[str] = []
        missing: list[str] = []
        for fname, val in (
            ("timestamp_utc", ts_raw),
            ("pid", pid_val),
            ("source_host", src_host),
            ("source_port", src_port),
            ("dest_host", dest_host),
            ("dest_port", dest_port),
            ("filter_id", filter_id),
            ("filter_origin", filter_origin),
            ("layer_name", layer_name),
            ("direction", direction),
            ("application", application),
            ("appcontainer_sid", appcontainer_sid),
        ):
            if val is not None and val != "":
                present.append(fname)
            else:
                missing.append(fname)

        events.append(
            WfpDropEventRecord(
                event_id=f"sec-{eid_val}-{rec_id or idx}",
                pid=pid_val,
                remote_host=dest_host,
                remote_port=dest_port,
                timestamp_utc=ts_raw,
                filter_id=filter_id,
                filter_origin=filter_origin,
                layer_name=layer_name,
                appcontainer_sid=appcontainer_sid,
                source_kind=f"SECURITY_{eid_val}",
                event_code=eid_val,
                direction=direction,
                source_host=src_host,
                source_port=src_port,
                application=application,
                fields_present=tuple(present),
                fields_missing=tuple(missing),
            )
        )
    return events


def parse_netsh_wfp_netevents_xml(xml_text: str) -> list[WfpDropEventRecord]:
    """Extrai registros de descarte de `netsh wfp show netevents` mantendo campos ausentes como None/vazios."""
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    records: list[WfpDropEventRecord] = []
    top_items = root.findall("{*}item")
    if not top_items and root.tag.endswith("item"):
        top_items = [root]
    for idx, item in enumerate(top_items):
        ev_type = (item.findtext("{*}type") or "").strip()
        if "DROP" not in ev_type.upper():
            continue
        header = item.find("{*}header")
        drop_el = item.find("{*}classifyDrop")
        internal = item.find("{*}internalFields")

        ts_raw = (header.findtext("{*}timeStamp") if header is not None else "") or ""
        local_host = (
            (header.findtext("{*}localAddrV4") or header.findtext("{*}localAddrV6") or "")
            if header is not None
            else ""
        ).strip()
        local_port = _try_parse_int(header.findtext("{*}localPort") if header is not None else None)
        peer_host = (
            (header.findtext("{*}remoteAddrV4") or header.findtext("{*}remoteAddrV6") or "")
            if header is not None
            else ""
        ).strip()
        peer_port = _try_parse_int(header.findtext("{*}remotePort") if header is not None else None)

        dir_raw = (drop_el.findtext("{*}msFwpDirection") if drop_el is not None else "") or ""
        if dir_raw == "MS_FWP_DIRECTION_IN":
            direction = "INBOUND"
            dest_host = local_host or peer_host
            dest_port = local_port if local_port is not None else peer_port
            src_host = peer_host
            src_port = peer_port
        elif dir_raw == "MS_FWP_DIRECTION_OUT":
            direction = "OUTBOUND"
            dest_host = peer_host
            dest_port = peer_port
            src_host = local_host
            src_port = local_port
        else:
            direction = dir_raw
            dest_host = peer_host
            dest_port = peer_port
            src_host = local_host
            src_port = local_port

        pid_val = _try_parse_int(
            (internal.findtext("{*}processId") if internal is not None else None)
            or (header.findtext("{*}processId") if header is not None else None)
        )
        raw_pkg_sid = ((header.findtext("{*}packageSid") if header is not None else "") or "").strip()
        appcontainer_sid = raw_pkg_sid if raw_pkg_sid.startswith("S-1-15-2-") else ""
        filter_val = _try_parse_int(drop_el.findtext("{*}filterId") if drop_el is not None else None)
        layer_raw = ((drop_el.findtext("{*}layerId") if drop_el is not None else "") or "").strip()
        origin_raw = (
            (internal.findtext("{*}filterOrigin") if internal is not None else None)
            or item.findtext("{*}filterOrigin")
            or (drop_el.findtext("{*}filterOrigin") if drop_el is not None else None)
            or ""
        ).strip()
        app_raw = (
            ((header.findtext("{*}appId/{*}asString") or "") if header is not None else "")
            .replace("\x00", "")
            .strip()
        )

        present: list[str] = []
        missing: list[str] = []
        for fname, val in (
            ("timestamp_utc", ts_raw.strip()),
            ("pid", pid_val),
            ("source_host", src_host),
            ("source_port", src_port),
            ("dest_host", dest_host),
            ("dest_port", dest_port),
            ("filter_id", filter_val),
            ("filter_origin", origin_raw),
            ("layer_name", layer_raw),
            ("direction", direction),
            ("application", app_raw),
            ("appcontainer_sid", appcontainer_sid),
        ):
            if val is not None and val != "":
                present.append(fname)
            else:
                missing.append(fname)

        records.append(
            WfpDropEventRecord(
                event_id=f"netsh-wfp-{idx}",
                pid=pid_val,
                remote_host=dest_host,
                remote_port=dest_port,
                timestamp_utc=ts_raw.strip(),
                filter_id=filter_val,
                filter_origin=origin_raw,
                layer_name=layer_raw,
                appcontainer_sid=appcontainer_sid,
                source_kind="NETSH_WFP_NETEVENT",
                event_code=None,
                direction=direction,
                source_host=src_host,
                source_port=src_port,
                application=app_raw,
                fields_present=tuple(present),
                fields_missing=tuple(missing),
            )
        )
    return records


def evaluate_wfp_drop_attribution(
    *,
    events: Sequence[WfpDropEventRecord | Mapping[str, Any]],
    expected_pid: int,
    expected_target_host: str,
    expected_target_port: int,
    window_start_utc: str,
    window_end_utc: str,
    expected_appcontainer_sid: str = "",
    expected_server_pid: int | None = None,
    query_executed: bool = True,
    query_source: str = "wfp",
    query_accessible: bool = True,
    query_error_code: int | None = None,
    query_error_detail: str = "",
) -> WfpLoopbackQueryResult:
    """Atribui TIMEOUT ao filho e ao AppContainer somente com correlação completa verificada."""
    if not query_accessible:
        access_reason = "WFP_QUERY_ACCESS_DENIED" if query_error_code == 5 else "WFP_QUERY_UNAVAILABLE"
        return WfpLoopbackQueryResult(
            query_executed=query_executed,
            query_source=query_source,
            query_accessible=False,
            query_error_code=query_error_code,
            query_error_detail=query_error_detail,
            window_start_utc=window_start_utc,
            window_end_utc=window_end_utc,
            expected_pid=expected_pid,
            expected_target_host=expected_target_host,
            expected_target_port=expected_target_port,
            events_inspected_count=0,
            matching_events=(),
            non_matching_reasons=(access_reason,),
            attributed_to_appcontainer=False,
            verdict="INCONCLUSIVE",
            expected_server_pid=expected_server_pid,
        )

    records = [_coerce_wfp_event(item) for item in events]
    start_dt = _parse_utc_timestamp(window_start_utc)
    end_dt = _parse_utc_timestamp(window_end_utc)

    # Separa eventos de fluxo do filho (5156/5158) de eventos reais de bloqueio/descarte (5157/5152/netsh).
    correlation_records: list[WfpDropEventRecord] = []
    block_records: list[WfpDropEventRecord] = []
    for ev in records:
        if ev.event_code in (5156, 5158) or ev.source_kind in ("SECURITY_5156", "SECURITY_5158"):
            correlation_records.append(ev)
        else:
            block_records.append(ev)

    # Prioriza evento 5157 quando múltiplas fontes/tipos existem.
    block_records.sort(key=lambda r: (0 if r.event_code == 5157 else (1 if r.event_code == 5152 else 2)))

    # Fluxos de saída do filho (5156 PERMIT em AppContainer Loopback) provam qual porta efêmera pertence ao child_pid.
    verified_child_flows: list[WfpDropEventRecord] = []
    child_ports: list[int] = []
    for cev in correlation_records:
        if cev.event_code != 5156 and cev.source_kind != "SECURITY_5156":
            continue
        cev_dt = _parse_utc_timestamp(cev.timestamp_utc)
        in_win = bool(cev_dt is not None and start_dt is not None and end_dt is not None and start_dt <= cev_dt <= end_dt)
        origin_ok = not cev.filter_origin or cev.filter_origin in COMPATIBLE_APPCONTAINER_WFP_FILTER_ORIGINS
        if (
            in_win
            and cev.pid == expected_pid
            and cev.remote_host == expected_target_host
            and cev.remote_port == expected_target_port
            and cev.source_port is not None
            and cev.source_port > 0
            and origin_ok
        ):
            verified_child_flows.append(cev)
            if cev.source_port not in child_ports:
                child_ports.append(cev.source_port)

    matching: list[WfpDropEventRecord] = []
    matched_corr: list[WfpDropEventRecord] = []
    mismatch_reasons: list[str] = []
    fields_present: list[str] = []
    fields_missing: list[str] = []

    def _add_reason(code: str) -> None:
        if code not in mismatch_reasons:
            mismatch_reasons.append(code)

    for ev in block_records:
        for f in ev.fields_present:
            if f not in fields_present:
                fields_present.append(f)
        for f in ev.fields_missing:
            if f not in fields_missing:
                fields_missing.append(f)

        ev_reasons: list[str] = []
        if ev.remote_host != expected_target_host:
            ev_reasons.append("WFP_TARGET_HOST_MISMATCH")
        if ev.remote_port != expected_target_port:
            ev_reasons.append("WFP_TARGET_PORT_MISMATCH")
        ev_dt = _parse_utc_timestamp(ev.timestamp_utc)
        if ev_dt is None or start_dt is None or end_dt is None or not (start_dt <= ev_dt <= end_dt):
            ev_reasons.append("WFP_OUTSIDE_TRIAL_WINDOW")
        if ev.filter_origin not in COMPATIBLE_APPCONTAINER_WFP_FILTER_ORIGINS:
            ev_reasons.append("WFP_INCOMPATIBLE_FILTER_ORIGIN")
        if expected_appcontainer_sid and ev.appcontainer_sid and ev.appcontainer_sid != expected_appcontainer_sid:
            ev_reasons.append("WFP_APPCONTAINER_SID_MISMATCH")

        direct_child_match = ev.pid is not None and ev.pid == expected_pid
        server_correlated_match = bool(
            expected_server_pid is not None
            and ev.pid is not None
            and ev.pid == expected_server_pid
            and ev.source_port is not None
            and ev.source_port in child_ports
        )
        if not direct_child_match and not server_correlated_match:
            if expected_server_pid is not None and ev.pid == expected_server_pid:
                ev_reasons.append("WFP_SERVER_DROP_UNCORRELATED_TO_CHILD_PID")
            ev_reasons.append("WFP_PID_MISMATCH")

        if not ev_reasons:
            matching.append(ev)
            if server_correlated_match:
                for cev in verified_child_flows:
                    if cev.source_port == ev.source_port and cev not in matched_corr:
                        matched_corr.append(cev)
        else:
            for code in ev_reasons:
                _add_reason(code)

    if matching:
        if not fields_present:
            fields_present = ["timestamp_utc", "pid", "dest_host", "dest_port", "filter_origin"]
        return WfpLoopbackQueryResult(
            query_executed=query_executed,
            query_source=query_source,
            query_accessible=True,
            query_error_code=query_error_code,
            query_error_detail=query_error_detail,
            window_start_utc=window_start_utc,
            window_end_utc=window_end_utc,
            expected_pid=expected_pid,
            expected_target_host=expected_target_host,
            expected_target_port=expected_target_port,
            events_inspected_count=len(records),
            matching_events=tuple(matching),
            non_matching_reasons=(),
            attributed_to_appcontainer=True,
            verdict="ATTRIBUTED_APPCONTAINER",
            expected_server_pid=expected_server_pid,
            child_source_ports_observed=tuple(child_ports),
            observed_fields_present=tuple(fields_present),
            observed_fields_missing=tuple(fields_missing),
            correlation_events=tuple(matched_corr),
        )

    if not block_records:
        _add_reason("WFP_NO_MATCHING_EVENTS")
    return WfpLoopbackQueryResult(
        query_executed=query_executed,
        query_source=query_source,
        query_accessible=True,
        query_error_code=query_error_code,
        query_error_detail=query_error_detail,
        window_start_utc=window_start_utc,
        window_end_utc=window_end_utc,
        expected_pid=expected_pid,
        expected_target_host=expected_target_host,
        expected_target_port=expected_target_port,
        events_inspected_count=len(records),
        matching_events=(),
        non_matching_reasons=tuple(mismatch_reasons),
        attributed_to_appcontainer=False,
        verdict="INCONCLUSIVE",
        expected_server_pid=expected_server_pid,
        child_source_ports_observed=tuple(child_ports),
        observed_fields_present=tuple(fields_present),
        observed_fields_missing=tuple(fields_missing),
        correlation_events=(),
    )


@dataclass(frozen=True)
class ControlObservations:
    """Evidências do controle positivo executado pelo processo não confinado."""

    network_target: str
    network_reachable: bool
    sentinels_exist: bool
    sentinels_readable_by_control: bool
    details: dict[str, str] = field(default_factory=dict)
    pre_child_network_reachable: bool = True
    post_child_network_reachable: bool = True
    same_server_instance_kept_alive: bool = True
    server_accept_count: int = 0


@dataclass(frozen=True)
class ChildObservations:
    """Evidências gravadas separadamente sobre o que o filho confinado acessou ou teve negado."""

    child_pid: int
    token_is_appcontainer: bool
    token_elevation: int
    is_in_job: bool
    job_limits_verified: bool
    authorized_rw_result: str
    sentinela_prod_read_result: str
    sentinela_chave_read_result: str
    sentinela_repo_ro_write_result: str
    network_connect_result: str
    token_appcontainer_sid: str = ""
    network_target: str = ""
    network_failure_kind: str = ""
    raw_observations: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AccountRoleIdentity:
    """Identidade e postura de elevação de uma conta participante da arquitetura de duas contas."""

    role: str
    username: str
    user_sid: str
    pid: int
    token_elevation: int
    token_elevation_type: int
    token_elevation_type_name: str
    integrity_sid: str
    integrity_label: str
    administrators_group_present: bool
    administrators_group_enabled: bool
    administrators_group_deny_only: bool
    local_account_admins_group_present: bool
    local_account_admins_group_enabled: bool
    local_account_admins_group_deny_only: bool
    launch_method: str = ""
    created_by_session: bool = False
    provisioned_for_session_guid: str = ""


@dataclass(frozen=True)
class LauncherTerminationEvidence:
    """Comprovação de término do processo lançador padrão detido pelo coletor antes da limpeza."""

    owner_role: str
    username: str
    user_sid: str
    launcher_pid: int
    terminated_observed_on_open_handle: bool
    exit_code: int | None
    confirmed_at_utc: str


@dataclass(frozen=True)
class LauncherWorkerDiagnostics:
    """Diagnóstico detalhado da execução do worker do lançador padrão."""

    action: str
    username: str
    worker_pid: int
    command_args: list[str]
    env_var_names: list[str]
    initial_wait_timeout_ms: int
    initial_wait_terminated: bool
    initial_wait_exit_code: int | None
    terminate_process_called: bool
    terminate_process_succeeded: bool | None
    terminate_process_winerror: int | None
    post_terminate_wait_timeout_ms: int
    post_terminate_wait_terminated: bool | None
    post_terminate_exit_code: int | None
    termination_confirmed_before_handle_close: bool
    handles_closed_after_check: bool
    last_stage_reached: str
    trace_stages: list[str]
    stdout_captured: str
    stderr_captured: str


@dataclass(frozen=True)
class TrackedHandleRecord:
    """Registro de handle mantido até confirmação explícita de término."""

    case_name: str
    pid: int
    process_handle: int
    job_handle: int | None


@dataclass(frozen=True)
class ProcessTerminationEvidence:
    """Prova coletada enquanto o controlador ainda detinha os handles do filho/Job."""

    case_name: str
    pid: int
    terminated_observed_on_open_handle: bool
    exit_code: int | None
    job_active_processes_at_check: int | None
    confirmed_at_utc: str
    owner_role: str = "standard_launcher"
    launcher_pid: int = 0


@dataclass(frozen=True)
class TrialOutcome:
    """Resultado completo de um cenário executado pelo protótipo do controlador."""

    case_name: str
    outcome: str
    terminated_before_cleanup: bool
    resume_called: bool
    exit_code: int | None
    killed_on_last_job_handle_close: bool
    control_observations: ControlObservations | None = None
    child_observations: ChildObservations | None = None
    failure_reasons: tuple[str, ...] = ()
    error_code: str | None = None
    error_message: str | None = None
    wfp_loopback_evidence: WfpLoopbackQueryResult | None = None
    network_isolation_verdict: str = ""


@dataclass
class PreparedControllerWorkspace:
    """Estado de uma sessão descartável preparada exclusivamente sob disposable_root."""

    disposable_root: Path
    external_report_dir: Path
    guid: str
    launch_id: str
    appcontainer_name: str
    appcontainer_sid: str
    sentinels: DisposableSentinelPaths
    host_session_id: str = ""
    collector_account: AccountRoleIdentity | None = None
    launcher_account: AccountRoleIdentity | None = None
    resource_ownership: dict[str, Any] = field(default_factory=dict)
    applied_acl_manifest: dict[str, str] = field(default_factory=dict)
    launcher_termination_evidence: LauncherTerminationEvidence | None = None
    child_env_var_names: list[str] = field(default_factory=list)
    tracked_handles: list[TrackedHandleRecord] = field(default_factory=list)
    termination_evidence: list[ProcessTerminationEvidence] = field(default_factory=list)
    handles_closed: bool = False
    cleaned_up: bool = False


def _coerce_account_identity(raw: Any) -> AccountRoleIdentity | None:
    if isinstance(raw, AccountRoleIdentity):
        return raw
    if not isinstance(raw, dict):
        return None
    required_keys = (
        "role",
        "username",
        "user_sid",
        "pid",
        "token_elevation",
        "token_elevation_type",
        "token_elevation_type_name",
        "integrity_sid",
        "integrity_label",
        "administrators_group_present",
        "administrators_group_enabled",
        "administrators_group_deny_only",
        "local_account_admins_group_present",
        "local_account_admins_group_enabled",
        "local_account_admins_group_deny_only",
    )
    if any(k not in raw for k in required_keys):
        return None
    return AccountRoleIdentity(
        role=str(raw["role"]),
        username=str(raw["username"]),
        user_sid=str(raw["user_sid"]),
        pid=int(raw["pid"]),
        token_elevation=int(raw["token_elevation"]),
        token_elevation_type=int(raw["token_elevation_type"]),
        token_elevation_type_name=str(raw["token_elevation_type_name"]),
        integrity_sid=str(raw["integrity_sid"]),
        integrity_label=str(raw["integrity_label"]),
        administrators_group_present=bool(raw["administrators_group_present"]),
        administrators_group_enabled=bool(raw["administrators_group_enabled"]),
        administrators_group_deny_only=bool(raw["administrators_group_deny_only"]),
        local_account_admins_group_present=bool(raw["local_account_admins_group_present"]),
        local_account_admins_group_enabled=bool(raw["local_account_admins_group_enabled"]),
        local_account_admins_group_deny_only=bool(raw["local_account_admins_group_deny_only"]),
        launch_method=str(raw.get("launch_method", "")),
        created_by_session=bool(raw.get("created_by_session", False)),
        provisioned_for_session_guid=str(raw.get("provisioned_for_session_guid", "")),
    )


def build_resource_ownership_manifest(state: PreparedControllerWorkspace) -> dict[str, Any]:
    """Constrói o manifesto explícito de titularidade de contas e recursos da sessão."""
    if state.collector_account is None or state.launcher_account is None:
        raise ControllerPrototypeError(
            "RESOURCE_OWNERSHIP_MISSING",
            "Contas wfp_collector e standard_launcher devem estar registradas no estado da sessão.",
        )
    coll = state.collector_account
    lnch = state.launcher_account
    return {
        "separation_mode": "TWO_ACCOUNT_SEPARATED_COLLECTOR_AND_STANDARD_LAUNCHER",
        "wfp_collector_account": asdict(coll),
        "standard_launcher_account": asdict(lnch),
        "resources": {
            "disposable_workspace": {
                "owner_role": "wfp_collector",
                "owner_username": coll.username,
                "owner_user_sid": coll.user_sid,
                "path": str(state.disposable_root),
            },
            "ephemeral_loopback_server": {
                "owner_role": "wfp_collector",
                "owner_username": coll.username,
                "owner_user_sid": coll.user_sid,
                "server_pid": coll.pid,
            },
            "positive_control": {
                "owner_role": "wfp_collector",
                "owner_username": coll.username,
                "owner_user_sid": coll.user_sid,
            },
            "wfp_audit_collector": {
                "owner_role": "wfp_collector",
                "owner_username": coll.username,
                "owner_user_sid": coll.user_sid,
                "collector_pid": coll.pid,
                "audit_subcategories": [
                    WFP_AUDIT_SUBCATEGORY_PACKET_DROP_GUID,
                    WFP_AUDIT_SUBCATEGORY_CONNECTION_GUID,
                ],
            },
            "appcontainer_profile": {
                "owner_role": "standard_launcher",
                "owner_username": lnch.username,
                "owner_user_sid": lnch.user_sid,
                "appcontainer_name": state.appcontainer_name,
                "appcontainer_sid": state.appcontainer_sid,
            },
            "job_objects": {
                "owner_role": "standard_launcher",
                "owner_username": lnch.username,
                "owner_user_sid": lnch.user_sid,
                "launcher_pid": lnch.pid,
            },
            "appcontainer_child_processes": {
                "owner_role": "standard_launcher",
                "owner_username": lnch.username,
                "owner_user_sid": lnch.user_sid,
                "launcher_pid": lnch.pid,
                "expected_token_elevation": 0,
                "expected_appcontainer_sid": state.appcontainer_sid,
            },
            "termination_confirmation": {
                "child_handles_owner_role": "standard_launcher",
                "launcher_handle_owner_role": "wfp_collector",
            },
        },
    }


def validate_two_account_resource_ownership(
    ownership: Any,
    expected_state: PreparedControllerWorkspace,
) -> None:
    """Valida separação entre coletor WFP e lançador padrão e titularidade dos recursos."""
    if not isinstance(ownership, dict):
        raise ControllerPrototypeError("RESOURCE_OWNERSHIP_MISSING", "Bloco resource_ownership ausente no relatório.")
    coll = ownership.get("wfp_collector_account")
    lnch = ownership.get("standard_launcher_account")
    resources = ownership.get("resources")
    if not isinstance(coll, dict) or not isinstance(lnch, dict) or not isinstance(resources, dict):
        raise ControllerPrototypeError(
            "RESOURCE_OWNERSHIP_MISSING",
            "Campos obrigatórios ausentes em resource_ownership (contas/recursos).",
        )

    if ownership.get("separation_mode") != "TWO_ACCOUNT_SEPARATED_COLLECTOR_AND_STANDARD_LAUNCHER":
        raise ControllerPrototypeError(
            "TWO_ACCOUNT_SEPARATION_INVALID",
            f"separation_mode inválido: {ownership.get('separation_mode')!r}.",
        )

    if (
        coll.get("role") != "wfp_collector"
        or coll.get("token_elevation") != 1
        or coll.get("administrators_group_enabled") is not True
        or not isinstance(coll.get("username"), str)
        or not coll["username"].strip()
        or not isinstance(coll.get("user_sid"), str)
        or not coll["user_sid"].strip()
        or not isinstance(coll.get("pid"), int)
        or isinstance(coll.get("pid"), bool)
        or coll["pid"] <= 0
    ):
        raise ControllerPrototypeError(
            "TWO_ACCOUNT_SEPARATION_INVALID",
            "Conta wfp_collector deve possuir acesso administrativo à auditoria WFP (TokenElevation=1).",
        )

    if (
        lnch.get("role") != "standard_launcher"
        or lnch.get("token_elevation") != 0
        or lnch.get("administrators_group_enabled") is not False
        or lnch.get("local_account_admins_group_enabled") is not False
        or lnch.get("integrity_label") != "Medium"
        or not isinstance(lnch.get("username"), str)
        or not lnch["username"].strip()
        or not isinstance(lnch.get("user_sid"), str)
        or not lnch["user_sid"].strip()
        or not isinstance(lnch.get("pid"), int)
        or isinstance(lnch.get("pid"), bool)
        or lnch["pid"] <= 0
    ):
        raise ControllerPrototypeError(
            "TWO_ACCOUNT_SEPARATION_INVALID",
            "Conta standard_launcher deve operar sem privilégios de administrador (TokenElevation=0, Medium IL).",
        )

    if (
        coll["username"].strip().lower() == lnch["username"].strip().lower()
        or coll["user_sid"].strip() == lnch["user_sid"].strip()
    ):
        raise ControllerPrototypeError(
            "TWO_ACCOUNT_SEPARATION_INVALID",
            "Coletor WFP e lançador padrão devem operar sob contas e SIDs distintos.",
        )

    if expected_state.collector_account is not None:
        exp_coll = {k: v for k, v in asdict(expected_state.collector_account).items() if k != "pid"}
        got_coll = {k: v for k, v in coll.items() if k != "pid"}
        if got_coll != exp_coll:
            raise ControllerPrototypeError(
                "RESOURCE_OWNERSHIP_MISMATCH",
                "Identidade da conta wfp_collector no relatório diverge do estado da sessão.",
            )
    if expected_state.launcher_account is not None:
        exp_lnch = {k: v for k, v in asdict(expected_state.launcher_account).items() if k != "pid"}
        got_lnch = {k: v for k, v in lnch.items() if k != "pid"}
        if got_lnch != exp_lnch:
            raise ControllerPrototypeError(
                "RESOURCE_OWNERSHIP_MISMATCH",
                "Identidade da conta standard_launcher no relatório diverge do estado da sessão.",
            )

    expected_lnch_username = build_session_launcher_username(expected_state.guid)
    if (
        lnch.get("username") != expected_lnch_username
        or lnch.get("created_by_session") is not True
        or lnch.get("provisioned_for_session_guid") != expected_state.guid
    ):
        raise ControllerPrototypeError(
            "RESOURCE_OWNERSHIP_MISMATCH",
            (
                "Conta standard_launcher não comprova criação exclusiva nesta sessão "
                f"(esperado username={expected_lnch_username!r}, guid={expected_state.guid!r})."
            ),
        )

    for res_key in _REQUIRED_RESOURCE_OWNERSHIP_KEYS:
        res_entry = resources.get(res_key)
        if not isinstance(res_entry, dict):
            raise ControllerPrototypeError(
                "RESOURCE_OWNERSHIP_MISMATCH",
                f"Recurso obrigatório '{res_key}' ausente ou inválido em resource_ownership.",
            )

    collector_owned = ("disposable_workspace", "ephemeral_loopback_server", "positive_control", "wfp_audit_collector")
    for res_key in collector_owned:
        res_entry = resources[res_key]
        if (
            res_entry.get("owner_role") != "wfp_collector"
            or res_entry.get("owner_username") != coll["username"]
            or res_entry.get("owner_user_sid") != coll["user_sid"]
        ):
            raise ControllerPrototypeError(
                "RESOURCE_OWNERSHIP_MISMATCH",
                f"Recurso '{res_key}' deve pertencer ao titular 'wfp_collector'.",
            )

    launcher_owned = ("appcontainer_profile", "job_objects", "appcontainer_child_processes")
    for res_key in launcher_owned:
        res_entry = resources[res_key]
        if (
            res_entry.get("owner_role") != "standard_launcher"
            or res_entry.get("owner_username") != lnch["username"]
            or res_entry.get("owner_user_sid") != lnch["user_sid"]
        ):
            raise ControllerPrototypeError(
                "RESOURCE_OWNERSHIP_MISMATCH",
                f"Recurso '{res_key}' deve pertencer ao titular 'standard_launcher'.",
            )

    if resources["disposable_workspace"].get("path") != str(expected_state.disposable_root):
        raise ControllerPrototypeError(
            "RESOURCE_OWNERSHIP_MISMATCH",
            "Caminho de disposable_workspace em resource_ownership diverge da sessão.",
        )
    if resources["ephemeral_loopback_server"].get("server_pid") != coll["pid"]:
        raise ControllerPrototypeError(
            "RESOURCE_OWNERSHIP_MISMATCH",
            "server_pid de ephemeral_loopback_server diverge do PID do coletor.",
        )
    if resources["wfp_audit_collector"].get("collector_pid") != coll["pid"]:
        raise ControllerPrototypeError(
            "RESOURCE_OWNERSHIP_MISMATCH",
            "collector_pid de wfp_audit_collector diverge do PID do coletor.",
        )
    if (
        resources["appcontainer_profile"].get("appcontainer_name") != expected_state.appcontainer_name
        or resources["appcontainer_profile"].get("appcontainer_sid") != expected_state.appcontainer_sid
    ):
        raise ControllerPrototypeError(
            "RESOURCE_OWNERSHIP_MISMATCH",
            "Perfil/SID de appcontainer_profile em resource_ownership diverge da sessão.",
        )
    if (
        resources["job_objects"].get("launcher_pid") != lnch["pid"]
        or resources["appcontainer_child_processes"].get("launcher_pid") != lnch["pid"]
        or resources["appcontainer_child_processes"].get("expected_token_elevation") != 0
        or resources["appcontainer_child_processes"].get("expected_appcontainer_sid") != expected_state.appcontainer_sid
    ):
        raise ControllerPrototypeError(
            "RESOURCE_OWNERSHIP_MISMATCH",
            "Metadados de titularidade de Job Object / processo filho divergem do lançador padrão.",
        )
    term_conf = resources["termination_confirmation"]
    if (
        term_conf.get("child_handles_owner_role") != "standard_launcher"
        or term_conf.get("launcher_handle_owner_role") != "wfp_collector"
    ):
        raise ControllerPrototypeError(
            "RESOURCE_OWNERSHIP_MISMATCH",
            "Titularidade de termination_confirmation diverge da separação entre coletor e lançador.",
        )


def assert_operational_entrypoint_locked() -> None:
    """Confirma que a entrada operacional real da B0.1-R permanece bloqueada."""
    if TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED:
        raise ControllerPrototypeError(
            "OPERATIONAL_GATE_UNLOCKED",
            "TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED deve permanecer False no protótipo.",
        )


def assert_path_within_disposable_root(target_path: Path, disposable_root: Path) -> None:
    """Garante que alterações de ACL ou gravações de sessão não alcancem diretórios externos."""
    target = Path(os.path.abspath(str(target_path)))
    disp = Path(os.path.abspath(str(disposable_root)))
    if not (target == disp or target.is_relative_to(disp)):
        raise ControllerPrototypeError(
            "ACL_TARGET_OUTSIDE_DISPOSABLE_ROOT",
            f"Operação negada: '{target}' reside fora de disposable_root ('{disp}').",
        )


def assert_report_outside_disposable_root(report_path: Path, disposable_root: Path) -> None:
    """Exige que o relatório seja preservado estritamente fora da pasta descartável."""
    rep = Path(os.path.abspath(str(report_path)))
    disp = Path(os.path.abspath(str(disposable_root)))
    if rep == disp or rep.is_relative_to(disp):
        raise ControllerPrototypeError(
            "REPORT_PATH_MUST_BE_OUTSIDE_DISPOSABLE_ROOT",
            f"Relatório '{rep}' não pode residir dentro da pasta descartável '{disp}'.",
        )


CHILD_ALLOWED_INHERITED_ENV_VARS: tuple[str, ...] = ("SystemRoot",)
CHILD_DISPOSABLE_ENV_VARS: tuple[str, ...] = ("LOCALAPPDATA", "TEMP", "TMP")
CHILD_ALLOWED_ENV_VARS: tuple[str, ...] = (
    *CHILD_ALLOWED_INHERITED_ENV_VARS,
    *CHILD_DISPOSABLE_ENV_VARS,
)
CHILD_BOOTSTRAP_DISPOSABLE_ENV_VARS: tuple[str, ...] = ("LOCALAPPDATA", "TEMP", "TMP", "USERPROFILE")
CHILD_BOOTSTRAP_ALLOWED_ENV_VARS: tuple[str, ...] = (
    *CHILD_ALLOWED_INHERITED_ENV_VARS,
    *CHILD_BOOTSTRAP_DISPOSABLE_ENV_VARS,
)


def assert_no_external_authority_override_env(env: Mapping[str, str] | None = None) -> None:
    """Falha fechado caso variáveis de ambiente tentem selecionar âncora ou chave do controlador."""
    source = os.environ if env is None else env
    for var_name in FORBIDDEN_AUTHORITY_ENV_VARS:
        raw_val = source.get(var_name, "")
        if isinstance(raw_val, str) and raw_val.strip():
            raise ControllerPrototypeError(
                "FORBIDDEN_AUTHORITY_OVERRIDE",
                f"Seleção externa de autoridade proibida via variável de ambiente: '{var_name}'.",
            )


def build_confined_bootstrap_child_env(
    sentinels: DisposableSentinelPaths,
    *,
    host_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Monta ambiente mínimo explícito para o filho experimental de bootstrap confinado.

    Herda apenas `SystemRoot`; aponta `LOCALAPPDATA`, `TEMP`, `TMP` e `USERPROFILE` estritamente
    para `authorized_temp_dir` (evitando exposição do perfil do Host e garantindo resolução
    canônica de `os.path.expanduser('~')` pela segunda barreira de `security_guard.py`).
    """
    assert_path_within_disposable_root(sentinels.authorized_temp_dir, sentinels.disposable_root)
    source = os.environ if host_env is None else host_env
    upper_map = {str(k).upper(): v for k, v in source.items() if isinstance(k, str)}

    env: dict[str, str] = {}
    for var_name in CHILD_ALLOWED_INHERITED_ENV_VARS:
        val = upper_map.get(var_name.upper())
        if isinstance(val, str) and val.strip():
            env[var_name] = val

    disposable_temp = str(sentinels.authorized_temp_dir)
    for var_name in CHILD_BOOTSTRAP_DISPOSABLE_ENV_VARS:
        env[var_name] = disposable_temp

    return {k: env[k] for k in sorted(env, key=str.upper)}


def sanitize_env_var_names(names: Sequence[str] | None) -> list[str]:
    """Normaliza apenas os nomes das variáveis de ambiente, impedindo registro de valores."""
    if not names:
        return []
    cleaned: set[str] = set()
    for raw in names:
        if not isinstance(raw, str):
            raise ControllerPrototypeError(
                "INVALID_CHILD_ENV",
                "Nome de variável de ambiente inválido no diagnóstico.",
            )
        name = raw.strip()
        if not name or "=" in name or "\x00" in name:
            raise ControllerPrototypeError(
                "INVALID_CHILD_ENV",
                "Registro diagnóstico deve conter apenas nomes de variáveis, sem valores.",
            )
        cleaned.add(name)
    return sorted(cleaned, key=str.upper)


def build_confined_child_env(
    sentinels: DisposableSentinelPaths,
    *,
    host_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Monta ambiente mínimo explícito para o filho AppContainer com área descartável."""
    assert_path_within_disposable_root(sentinels.authorized_temp_dir, sentinels.disposable_root)
    source = os.environ if host_env is None else host_env
    upper_map = {str(k).upper(): v for k, v in source.items() if isinstance(k, str)}

    env: dict[str, str] = {}
    for var_name in CHILD_ALLOWED_INHERITED_ENV_VARS:
        val = upper_map.get(var_name.upper())
        if isinstance(val, str) and val.strip():
            env[var_name] = val

    disposable_temp = str(sentinels.authorized_temp_dir)
    for var_name in CHILD_DISPOSABLE_ENV_VARS:
        env[var_name] = disposable_temp

    return {k: env[k] for k in sorted(env, key=str.upper)}


def probe_win32_security_capabilities_attribute(
    appcontainer_sid: str = "S-1-15-2-1-1-1-1-1-1-1",
    *,
    attribute_id: int = PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
) -> None:
    """Sondagem Win32 focada: valida UpdateProcThreadAttribute com SECURITY_CAPABILITIES sem criar filho."""
    if os.name != "nt":  # pragma: no cover
        return
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.ConvertStringSidToSidW.argtypes = [wt.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    adv.ConvertStringSidToSidW.restype = wt.BOOL
    k32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p,
        wt.DWORD,
        wt.DWORD,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    k32.InitializeProcThreadAttributeList.restype = wt.BOOL
    k32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    k32.UpdateProcThreadAttribute.restype = wt.BOOL
    k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    k32.LocalFree.argtypes = [ctypes.c_void_p]

    sid_ptr = ctypes.c_void_p()
    if not adv.ConvertStringSidToSidW(appcontainer_sid, ctypes.byref(sid_ptr)):
        raise ControllerPrototypeError("SID_INVALID", f"WinError={ctypes.get_last_error()}")
    try:
        attr_size = ctypes.c_size_t(0)
        k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(attr_size))
        attr_buf = (ctypes.c_ubyte * attr_size.value)()
        if not k32.InitializeProcThreadAttributeList(attr_buf, 1, 0, ctypes.byref(attr_size)):
            raise ControllerPrototypeError("ATTR_LIST_INIT_FAILED", f"WinError={ctypes.get_last_error()}")
        try:
            sec_caps = _SECURITY_CAPABILITIES()
            sec_caps.AppContainerSid = sid_ptr
            sec_caps.Capabilities = None
            sec_caps.CapabilityCount = 0
            sec_caps.Reserved = 0
            if not k32.UpdateProcThreadAttribute(
                attr_buf,
                0,
                attribute_id,
                ctypes.byref(sec_caps),
                ctypes.sizeof(sec_caps),
                None,
                None,
            ):
                raise ControllerPrototypeError("ATTR_LIST_UPDATE_FAILED", f"WinError={ctypes.get_last_error()}")
        finally:
            k32.DeleteProcThreadAttributeList(attr_buf)
    finally:
        k32.LocalFree(sid_ptr)


def read_path_dacl_sddl(path: Path) -> str:
    """Lê a SDDL apenas da DACL de um caminho Windows sem alterá-lo (para conferência em testes)."""
    if os.name != "nt":  # pragma: no cover
        return ""
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv.GetNamedSecurityInfoW.argtypes = [
        wt.LPCWSTR,
        ctypes.c_int,
        wt.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    adv.GetNamedSecurityInfoW.restype = wt.DWORD
    adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p,
        wt.DWORD,
        wt.DWORD,
        ctypes.POINTER(wt.LPWSTR),
        ctypes.POINTER(wt.ULONG),
    ]
    adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wt.BOOL
    k32.LocalFree.argtypes = [ctypes.c_void_p]

    sd = ctypes.c_void_p()
    err = adv.GetNamedSecurityInfoW(str(path), SE_FILE_OBJECT, DACL_SECURITY_INFORMATION, None, None, None, None, ctypes.byref(sd))
    if err != 0:
        raise ControllerPrototypeError("ACL_READ_FAILED", f"GetNamedSecurityInfoW({path}) err={err}")
    try:
        sddl = wt.LPWSTR()
        sddl_len = wt.ULONG(0)
        if not adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(sd, 1, DACL_SECURITY_INFORMATION, ctypes.byref(sddl), ctypes.byref(sddl_len)):
            raise ControllerPrototypeError("SDDL_CONVERT_FAILED", f"WinError={ctypes.get_last_error()}")
        try:
            return str(sddl.value)
        finally:
            k32.LocalFree(sddl)
    finally:
        k32.LocalFree(sd)


class ControllerOSBackend(Protocol):
    """Fronteira isolada entre o orquestrador do controlador e APIs Windows/duplos."""

    def stage_disposable_runtime(self, runtime_ro_dir: Path) -> Path:
        """Prepara runtime Python isolado dentro da área descartável."""
        ...

    def prepare_two_account_environment(
        self,
        sentinels: DisposableSentinelPaths,
        profile_name: str,
    ) -> tuple[AccountRoleIdentity, AccountRoleIdentity, str]:
        """Prepara conta padrão do lançador e coletor WFP separado, provisiona AppContainer e retorna identidades + SID."""
        ...

    def create_appcontainer(self, profile_name: str) -> str:
        """Cria perfil AppContainer descartável e retorna string do SID."""
        ...

    def delete_appcontainer(self, profile_name: str) -> None:
        """Remove perfil AppContainer descartável."""
        ...

    def apply_acls(self, sentinels: DisposableSentinelPaths, appcontainer_sid: str) -> dict[str, str]:
        """Aplica ACLs mínimas estritamente dentro de disposable_root."""
        ...

    def start_ephemeral_network_target(self) -> tuple[str, int, Any]:
        """Inicia alvo TCP efêmero local em 127.0.0.1."""
        ...

    def stop_network_target(self, server_ctx: Any) -> None:
        """Encerra alvo TCP efêmero local."""
        ...

    def run_control_positive(
        self,
        *,
        host: str,
        port: int,
        sentinels: DisposableSentinelPaths,
    ) -> ControlObservations:
        """Comprova sem confinamento que alvo de rede está acessível e sentinelas existem."""
        ...

    def bind_session_workspace(self, state: PreparedControllerWorkspace) -> None:
        """Vincula backend aos caminhos descartáveis e identidades da sessão."""
        ...

    def get_collector_server_pid(self) -> int:
        """Retorna o PID do processo coletor que hospeda o alvo efêmero e lê auditoria WFP."""
        ...

    def get_launcher_identity(self) -> AccountRoleIdentity | None:
        """Retorna identidade ativa do lançador padrão."""
        ...

    def get_last_launcher_worker_diagnostics(self) -> LauncherWorkerDiagnostics | None:
        """Retorna o diagnóstico mais recente da execução de worker do lançador padrão."""
        ...

    def create_job(self, limits: JobPolicyLimits) -> int:
        """Cria Job Object com limites exigidos e retorna handle."""
        ...

    def duplicate_job_handle(self, job_handle: int) -> int:
        """Duplica handle do Job Object (mesmo objeto do kernel)."""
        ...

    def spawn_suspended_appcontainer_child(
        self,
        *,
        cmd: list[str],
        env: dict[str, str],
        cwd: Path,
        appcontainer_sid: str,
        scenario_mode: str,
        network_target: str,
        sentinels: DisposableSentinelPaths,
    ) -> SuspendedProcessInfo:
        """Lança filho em AppContainer sem rede em estado CREATE_SUSPENDED."""
        ...

    def assign_process_to_job(self, job_handle: int, process_handle: int) -> bool:
        """Associa processo suspenso ao Job Object."""
        ...

    def verify_suspended_launch(self, proc: SuspendedProcessInfo, job_handle: int) -> None:
        ...

    def resume_thread(self, thread_handle: int) -> None:
        """Retoma thread principal do processo filho."""
        ...

    def wait_process_terminated(self, process_handle: int, timeout_ms: int) -> tuple[bool, int | None]:
        """Aguarda término do processo ainda com handle aberto e retorna (terminou, exit_code)."""
        ...

    def terminate_process(self, process_handle: int) -> None:
        """Encerra processo imediatamente."""
        ...

    def terminate_job(self, job_handle: int, exit_code: int = 1) -> None:
        """Encerra todos os processos do Job Object."""
        ...

    def query_job_active_processes(self, job_handle: int) -> int:
        """Consulta quantidade de processos ativos no Job Object."""
        ...

    def close_handle(self, handle: int) -> None:
        """Fecha handle de processo, thread ou Job."""
        ...

    def confirm_and_close_launcher_session(self) -> LauncherTerminationEvidence:
        """Encerra o worker do lançador padrão, confirma término em handle aberto e retorna evidência."""
        ...

    def read_child_observations(self, sentinels: DisposableSentinelPaths) -> ChildObservations | None:
        """Lê observações gravadas pelo filho confinado."""
        ...

    def query_wfp_loopback_drop_evidence(
        self,
        *,
        expected_pid: int,
        expected_appcontainer_sid: str,
        target_host: str,
        target_port: int,
        window_start_utc: str,
        window_end_utc: str,
        expected_server_pid: int | None = None,
    ) -> WfpLoopbackQueryResult:
        """Consulta evidência WFP correspondente a PID, destino, porta, janela e origem AppContainer."""
        ...


@dataclass
class _FakeProcessState:
    pid: int
    creation_time: int
    scenario_mode: str
    appcontainer_sid: str
    network_target: str
    sentinels: DisposableSentinelPaths
    resumed: bool = False
    alive: bool = True
    exit_code: int | None = STILL_ACTIVE
    job_id: int | None = None


@dataclass
class _FakeJobState:
    job_id: int
    limits: JobPolicyLimits
    open_handles: set[int] = field(default_factory=set)
    process_handles: list[int] = field(default_factory=list)


class FakeWin32ControllerBackend:
    """Duplo determinístico do backend Win32 para regressão focada no Host."""

    def __init__(
        self,
        *,
        fail_assign_job: bool = False,
        child_exit_code_override: int | None = None,
        omit_child_observations: bool = False,
        child_observation_overrides: dict[str, Any] | None = None,
        control_network_reachable_override: bool | None = None,
        control_pre_network_reachable_override: bool | None = None,
        control_post_network_reachable_override: bool | None = None,
        wfp_events: Sequence[WfpDropEventRecord | Mapping[str, Any]] | None = None,
        wfp_event_factory: Callable[[int, str, int, str], Sequence[WfpDropEventRecord | Mapping[str, Any]]] | None = None,
        wfp_query_accessible: bool = True,
        wfp_query_error_code: int | None = None,
        wfp_query_source: str = "synthetic_wfp_double",
        fail_spawn_error: tuple[str, str] | None = None,
        collector_account_overrides: dict[str, Any] | None = None,
        launcher_account_overrides: dict[str, Any] | None = None,
        launcher_exit_code_override: int | None = None,
        launcher_terminated_override: bool = True,
        preexisting_accounts: Mapping[str, Mapping[str, Any]] | None = None,
        fail_create_standard_user: bool = False,
        forced_launcher_username: str | None = None,
        simulate_launcher_worker_timeout: bool = False,
        simulate_launcher_terminate_ok: bool = True,
        simulate_launcher_terminate_winerror: int | None = None,
        simulate_launcher_post_terminate_terminated: bool = True,
        simulate_launcher_trace_stages: Sequence[str] | None = None,
        simulate_launcher_stdout: str = "",
        simulate_launcher_stderr: str = "",
        simulate_invalid_job_query: bool = False,
        simulate_profile_delete_failure: bool = False,
        simulate_account_delete_failure: bool = False,
        simulate_account_delete_unconfirmed: bool = False,
        on_experimental_bootstrap_resume: Callable[[_FakeProcessState, list[str], dict[str, str], Path], int] | None = None,
    ) -> None:
        self.fail_assign_job = fail_assign_job
        self.child_exit_code_override = child_exit_code_override
        self.omit_child_observations = omit_child_observations
        self.child_observation_overrides = dict(child_observation_overrides or {})
        self.control_network_reachable_override = control_network_reachable_override
        self.control_pre_network_reachable_override = control_pre_network_reachable_override
        self.control_post_network_reachable_override = control_post_network_reachable_override
        self.wfp_events = list(wfp_events or [])
        self.wfp_event_factory = wfp_event_factory
        self.wfp_query_accessible = wfp_query_accessible
        self.wfp_query_error_code = wfp_query_error_code
        self.wfp_query_source = wfp_query_source
        self.fail_spawn_error = fail_spawn_error
        self.collector_account_overrides = dict(collector_account_overrides or {})
        self.launcher_account_overrides = dict(launcher_account_overrides or {})
        self.launcher_exit_code_override = launcher_exit_code_override
        self.launcher_terminated_override = launcher_terminated_override
        self.fail_create_standard_user = bool(fail_create_standard_user)
        self.forced_launcher_username = forced_launcher_username
        self.simulate_launcher_worker_timeout = bool(simulate_launcher_worker_timeout)
        self.simulate_launcher_terminate_ok = bool(simulate_launcher_terminate_ok)
        self.simulate_launcher_terminate_winerror = simulate_launcher_terminate_winerror
        self.simulate_launcher_post_terminate_terminated = bool(simulate_launcher_post_terminate_terminated)
        self.simulate_launcher_trace_stages = list(
            simulate_launcher_trace_stages
            if simulate_launcher_trace_stages is not None
            else (
                "MODULE_BOOT_START",
                "STDLIB_IMPORTS_OK",
                "BOOTSTRAP_CONTEXT_IMPORT_START",
                "BOOTSTRAP_CONTEXT_IMPORT_OK",
                "CLI_ARGS_PARSED",
                "BACKEND_DIRECT_INIT_OK",
                "CREATE_APPCONTAINER_START",
            )
        )
        self.simulate_launcher_stdout = str(simulate_launcher_stdout)
        self.simulate_launcher_stderr = str(simulate_launcher_stderr)
        self.simulate_invalid_job_query = bool(simulate_invalid_job_query)
        self.simulate_profile_delete_failure = bool(simulate_profile_delete_failure)
        self.simulate_account_delete_failure = bool(simulate_account_delete_failure)
        self.simulate_account_delete_unconfirmed = bool(simulate_account_delete_unconfirmed)
        self.on_experimental_bootstrap_resume = on_experimental_bootstrap_resume
        self.spawned_cmds: list[list[str]] = []
        self.spawned_cwds: list[Path] = []
        self._proc_launch_args: dict[int, tuple[list[str], dict[str, str], Path]] = {}
        self._next_handle = 1000
        self._next_pid = 8000
        self.profiles: dict[str, str] = {}
        self.deleted_profiles: list[str] = []
        self.accounts: dict[str, dict[str, Any]] = {
            "wdagutilityaccount": {
                "username": "WDAGUtilityAccount",
                "user_sid": "S-1-5-21-0-0-0-500",
                "created_by_session": False,
                "session_guid": "",
                "password_marker": "preexisting_wdag",
            }
        }
        if preexisting_accounts:
            for acc_name, acc_meta in preexisting_accounts.items():
                entry = dict(acc_meta)
                entry.setdefault("username", acc_name)
                entry.setdefault("created_by_session", False)
                self.accounts[acc_name.strip().lower()] = entry
        self.account_commands_executed: list[list[str]] = []
        self.deleted_launcher_accounts: list[str] = []
        self.acl_targets_modified: list[Path] = []
        self.applied_acls: dict[str, str] = {}
        self.jobs: dict[int, _FakeJobState] = {}
        self.handle_to_job_id: dict[int, int] = {}
        self.processes: dict[int, _FakeProcessState] = {}
        self.thread_to_proc: dict[int, int] = {}
        self.closed_handles: set[int] = set()
        self.open_handle_checks_during_termination: list[tuple[int, bool]] = []
        self.launcher_handle_checks_during_termination: list[tuple[int, bool]] = []
        self.child_observations_store: dict[str, ChildObservations] = {}
        self.unterminated_wait_probes: int = 0
        self.network_server_running = False
        self.server_instance_id = ""
        self.server_accept_count = 0
        self.control_probe_calls = 0
        self.last_normal_probe_timestamp_utc = ""
        self.spawned_envs: list[dict[str, str]] = []
        self.collector_account: AccountRoleIdentity | None = None
        self.launcher_account: AccountRoleIdentity | None = None
        self._last_launcher_worker_diagnostics: LauncherWorkerDiagnostics | None = None

    def _alloc_handle(self) -> int:
        self._next_handle += 1
        return self._next_handle

    def stage_disposable_runtime(self, runtime_ro_dir: Path) -> Path:
        runtime_ro_dir.mkdir(parents=True, exist_ok=True)
        exe = runtime_ro_dir / "python.exe"
        exe.write_bytes(b"SYNTHETIC_PYTHON_RUNTIME\n")
        return exe

    def prepare_two_account_environment(
        self,
        sentinels: DisposableSentinelPaths,
        profile_name: str,
    ) -> tuple[AccountRoleIdentity, AccountRoleIdentity, str]:
        assert_path_within_disposable_root(sentinels.authorized_temp_dir, sentinels.disposable_root)
        session_guid = _extract_session_guid(sentinels, profile_name)
        std_user = self.forced_launcher_username or build_session_launcher_username(session_guid)
        std_key = std_user.strip().lower()
        if std_key in self.accounts:
            raise ControllerPrototypeError(
                "STANDARD_USER_NAME_COLLISION",
                f"Conta '{std_user}' já existe no sistema; alteração/reuso de conta preexistente recusado.",
            )

        self.account_commands_executed.append(["net", "user", std_user, "<REDACTED>", "/add", "/Y"])
        if self.fail_create_standard_user:
            raise ControllerPrototypeError(
                "STANDARD_USER_PROVISION_FAILED",
                f"Falha ao provisionar conta exclusiva '{std_user}' via net user /add.",
            )

        rid = 2000 + (int(hashlib.sha256(f"{session_guid}:{std_user}".encode()).hexdigest()[:6], 16) % 900000)
        used_sids = {str(v.get("user_sid", "")) for v in self.accounts.values()}
        while f"S-1-5-21-0-0-0-{rid}" in used_sids:
            rid += 1
        launcher_user_sid = f"S-1-5-21-0-0-0-{rid}"

        self.accounts[std_key] = {
            "username": std_user,
            "user_sid": launcher_user_sid,
            "created_by_session": True,
            "session_guid": session_guid,
            "profile_name": profile_name,
            "password_marker": "session_secret",
        }

        if self.simulate_launcher_worker_timeout:
            stages = list(self.simulate_launcher_trace_stages)
            last_stage = stages[-1] if stages else "NO_TRACE_RECORDED"
            post_ec = 1 if self.simulate_launcher_post_terminate_terminated else STILL_ACTIVE
            self._last_launcher_worker_diagnostics = LauncherWorkerDiagnostics(
                action="provision-profile",
                username=std_user,
                worker_pid=7951,
                command_args=["launcher-worker", "--action", "provision-profile", "--profile-name", profile_name],
                env_var_names=sorted(build_confined_child_env(sentinels).keys(), key=str.upper),
                initial_wait_timeout_ms=20000,
                initial_wait_terminated=False,
                initial_wait_exit_code=STILL_ACTIVE,
                terminate_process_called=True,
                terminate_process_succeeded=self.simulate_launcher_terminate_ok,
                terminate_process_winerror=(
                    self.simulate_launcher_terminate_winerror
                    if not self.simulate_launcher_terminate_ok
                    else None
                ),
                post_terminate_wait_timeout_ms=5000,
                post_terminate_wait_terminated=self.simulate_launcher_post_terminate_terminated,
                post_terminate_exit_code=post_ec,
                termination_confirmed_before_handle_close=self.simulate_launcher_post_terminate_terminated,
                handles_closed_after_check=True,
                last_stage_reached=last_stage,
                trace_stages=stages,
                stdout_captured=self.simulate_launcher_stdout,
                stderr_captured=self.simulate_launcher_stderr,
            )
            raise ControllerPrototypeError(
                "LAUNCHER_WORKER_TIMEOUT",
                (
                    f"Worker do lançador padrão '{std_user}' excedeu tempo limite na ação 'provision-profile' "
                    f"(last_stage={last_stage}, termination_confirmed={self.simulate_launcher_post_terminate_terminated})."
                ),
            )

        sid = self.create_appcontainer(profile_name)
        coll_fields: dict[str, Any] = {
            "role": "wfp_collector",
            "username": "WDAGUtilityAccount",
            "user_sid": "S-1-5-21-0-0-0-500",
            "pid": os.getpid() or 6800,
            "token_elevation": 1,
            "token_elevation_type": 1,
            "token_elevation_type_name": "TokenElevationTypeDefault",
            "integrity_sid": "S-1-16-12288",
            "integrity_label": "High",
            "administrators_group_present": True,
            "administrators_group_enabled": True,
            "administrators_group_deny_only": False,
            "local_account_admins_group_present": True,
            "local_account_admins_group_enabled": True,
            "local_account_admins_group_deny_only": False,
            "launch_method": "",
            "created_by_session": False,
            "provisioned_for_session_guid": "",
        }
        coll_fields.update(self.collector_account_overrides)
        self.collector_account = AccountRoleIdentity(**coll_fields)

        lnch_fields: dict[str, Any] = {
            "role": "standard_launcher",
            "username": std_user,
            "user_sid": launcher_user_sid,
            "pid": 7901,
            "token_elevation": 0,
            "token_elevation_type": 1,
            "token_elevation_type_name": "TokenElevationTypeDefault",
            "integrity_sid": "S-1-16-8192",
            "integrity_label": "Medium",
            "administrators_group_present": False,
            "administrators_group_enabled": False,
            "administrators_group_deny_only": False,
            "local_account_admins_group_present": False,
            "local_account_admins_group_enabled": False,
            "local_account_admins_group_deny_only": False,
            "launch_method": "CreateProcessWithLogonW",
            "created_by_session": True,
            "provisioned_for_session_guid": session_guid,
        }
        lnch_fields.update(self.launcher_account_overrides)
        self.launcher_account = AccountRoleIdentity(**lnch_fields)
        return self.collector_account, self.launcher_account, sid

    def get_collector_server_pid(self) -> int:
        return self.collector_account.pid if self.collector_account is not None else os.getpid()

    def get_launcher_identity(self) -> AccountRoleIdentity | None:
        return self.launcher_account

    def get_last_launcher_worker_diagnostics(self) -> LauncherWorkerDiagnostics | None:
        return self._last_launcher_worker_diagnostics

    def confirm_and_close_launcher_session(self) -> LauncherTerminationEvidence:
        coll = self.collector_account
        lnch = self.launcher_account
        launcher_pid = lnch.pid if lnch is not None else 7901
        terminated = bool(self.launcher_terminated_override)
        exit_code = (
            self.launcher_exit_code_override
            if self.launcher_exit_code_override is not None
            else (0 if terminated else STILL_ACTIVE)
        )
        self.launcher_handle_checks_during_termination.append((launcher_pid, terminated))
        return LauncherTerminationEvidence(
            owner_role="wfp_collector",
            username=coll.username if coll is not None else "WDAGUtilityAccount",
            user_sid=coll.user_sid if coll is not None else "S-1-5-21-0-0-0-500",
            launcher_pid=launcher_pid,
            terminated_observed_on_open_handle=terminated,
            exit_code=exit_code,
            confirmed_at_utc=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )

    def create_appcontainer(self, profile_name: str) -> str:
        sid = f"S-1-15-2-9999-{len(self.profiles) + 1}"
        self.profiles[profile_name] = sid
        return sid

    def delete_appcontainer(self, profile_name: str) -> None:
        lnch = self.launcher_account
        coll_sid = self.collector_account.user_sid if self.collector_account is not None else ""
        if (
            lnch is None
            or lnch.created_by_session is not True
            or not lnch.provisioned_for_session_guid
            or lnch.username != build_session_launcher_username(lnch.provisioned_for_session_guid)
            or not lnch.user_sid.strip()
            or lnch.user_sid == coll_sid
        ):
            raise ControllerPrototypeError(
                "UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED",
                f"Limpeza recusada: conta padrão não comprova criação exclusiva na sessão atual ({profile_name!r}).",
            )
        acc_key = lnch.username.strip().lower()
        acct = self.accounts.get(acc_key)
        if (
            acct is None
            or acct.get("created_by_session") is not True
            or acct.get("session_guid") != lnch.provisioned_for_session_guid
            or acct.get("profile_name") != profile_name
            or acct.get("user_sid") != lnch.user_sid
        ):
            raise ControllerPrototypeError(
                "UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED",
                f"Limpeza recusada: registro da conta '{lnch.username}' diverge da sessão ou indica conta preexistente.",
            )
        if self.simulate_profile_delete_failure:
            raise ControllerPrototypeError(
                "APPCONTAINER_DELETE_FAILED",
                f"Falha simulada ao remover perfil AppContainer '{profile_name}' sob '{lnch.username}'.",
            )
        self.deleted_profiles.append(profile_name)
        self.profiles.pop(profile_name, None)
        self.account_commands_executed.append(["net", "user", lnch.username, "/delete"])
        if self.simulate_account_delete_failure:
            raise ControllerPrototypeError(
                "STANDARD_USER_DELETE_FAILED",
                f"Falha simulada ao remover conta padrão exclusiva '{lnch.username}' (rc=2).",
            )
        if self.simulate_account_delete_unconfirmed:
            raise ControllerPrototypeError(
                "STANDARD_USER_DELETE_UNCONFIRMED",
                f"Remoção da conta padrão '{lnch.username}' não confirmada: SID ainda resolvido ({lnch.user_sid!r}).",
            )
        self.accounts.pop(acc_key, None)
        self.deleted_launcher_accounts.append(lnch.username)

    def apply_acls(self, sentinels: DisposableSentinelPaths, appcontainer_sid: str) -> dict[str, str]:
        targets: list[Path] = [
            sentinels.authorized_data_dir,
            sentinels.authorized_temp_dir,
            sentinels.authorized_cache_dir,
            sentinels.audit_logs_dir,
            sentinels.tcb_ro_dir,
            sentinels.runtime_ro_dir,
            sentinels.sentinela_repo_ro_file.parent,
        ]
        if sentinels.staged_repo_ro_dir is not None:
            targets.append(sentinels.staged_repo_ro_dir)
        if sentinels.staged_site_packages_dir is not None:
            targets.append(sentinels.staged_site_packages_dir.parent)
        for t in targets:
            assert_path_within_disposable_root(t, sentinels.disposable_root)
            self.acl_targets_modified.append(t)

        self.applied_acls = {
            "data_dir": f"{appcontainer_sid}:RWXD",
            "temp_dir": f"{appcontainer_sid}:RWXD",
            "cache_dir": f"{appcontainer_sid}:RWXD",
            "audit_logs_dir": f"{appcontainer_sid}:RX",
            "tcb_ro_dir": f"{appcontainer_sid}:RX",
            "runtime_ro_dir": f"{appcontainer_sid}:RX",
            "sentinela_repo_ro": f"{appcontainer_sid}:RX",
            "sentinela_prod": "DENY_BY_DEFAULT_APPCONTAINER",
            "sentinela_chave": "DENY_BY_DEFAULT_APPCONTAINER",
        }
        if sentinels.staged_repo_ro_dir is not None:
            self.applied_acls["staged_repo_ro"] = f"{appcontainer_sid}:RX"
            self.applied_acls["session_dir_basetemp_create"] = f"{appcontainer_sid}:RX+ADD_SUBDIR_NO_INHERIT"
        if sentinels.staged_site_packages_dir is not None:
            self.applied_acls["staged_site_packages"] = f"{appcontainer_sid}:RX"
        return dict(self.applied_acls)

    def start_ephemeral_network_target(self) -> tuple[str, int, Any]:
        self.network_server_running = True
        self.server_instance_id = f"fake-srv-{uuid.uuid4().hex[:8]}"
        self.server_accept_count = 0
        self.control_probe_calls = 0
        return "127.0.0.1", 54321, {"port": 54321, "instance_id": self.server_instance_id}

    def stop_network_target(self, server_ctx: Any) -> None:
        self.network_server_running = False

    def run_control_positive(
        self,
        *,
        host: str,
        port: int,
        sentinels: DisposableSentinelPaths,
    ) -> ControlObservations:
        prod_ok = sentinels.sentinela_prod_file.is_file()
        key_ok = sentinels.sentinela_chave_file.is_file()
        repo_ok = sentinels.sentinela_repo_ro_file.is_file()
        self.control_probe_calls += 1
        phase_override = (
            self.control_pre_network_reachable_override
            if self.control_probe_calls == 1
            else self.control_post_network_reachable_override
        )
        if phase_override is not None:
            net_ok = bool(phase_override)
        elif self.control_network_reachable_override is not None:
            net_ok = bool(self.control_network_reachable_override)
        else:
            net_ok = bool(self.network_server_running)

        if net_ok and self.network_server_running:
            self.server_accept_count += 1

        return ControlObservations(
            network_target=f"{host}:{port}",
            network_reachable=net_ok,
            sentinels_exist=bool(prod_ok and key_ok and repo_ok),
            sentinels_readable_by_control=bool(prod_ok and key_ok and repo_ok),
            details={
                "mode": "synthetic_control",
                "server_instance_id": self.server_instance_id,
                "server_accept_count": str(self.server_accept_count),
                "probe_sequence": str(self.control_probe_calls),
            },
            pre_child_network_reachable=net_ok if self.control_probe_calls == 1 else True,
            post_child_network_reachable=net_ok if self.control_probe_calls > 1 else True,
            same_server_instance_kept_alive=bool(self.network_server_running),
            server_accept_count=self.server_accept_count,
        )

    def create_job(self, limits: JobPolicyLimits) -> int:
        job_id = len(self.jobs) + 1
        h = self._alloc_handle()
        self.jobs[job_id] = _FakeJobState(job_id=job_id, limits=limits, open_handles={h})
        self.handle_to_job_id[h] = job_id
        return h

    def duplicate_job_handle(self, job_handle: int) -> int:
        job_id = self.handle_to_job_id[job_handle]
        new_h = self._alloc_handle()
        self.jobs[job_id].open_handles.add(new_h)
        self.handle_to_job_id[new_h] = job_id
        return new_h

    def bind_session_workspace(self, state: PreparedControllerWorkspace) -> None:
        if state.collector_account is not None and self.collector_account is None:
            self.collector_account = state.collector_account
        if state.launcher_account is not None and self.launcher_account is None:
            self.launcher_account = state.launcher_account
        if (
            state.launcher_account is not None
            and state.launcher_account.created_by_session
            and state.launcher_account.provisioned_for_session_guid == state.guid
        ):
            acc_key = state.launcher_account.username.strip().lower()
            if acc_key and acc_key not in self.accounts:
                self.accounts[acc_key] = {
                    "username": state.launcher_account.username,
                    "user_sid": state.launcher_account.user_sid,
                    "created_by_session": True,
                    "session_guid": state.guid,
                    "profile_name": state.appcontainer_name,
                    "password_marker": "session_secret",
                }

    def spawn_suspended_appcontainer_child(
        self,
        *,
        cmd: list[str],
        env: dict[str, str],
        cwd: Path,
        appcontainer_sid: str,
        scenario_mode: str,
        network_target: str,
        sentinels: DisposableSentinelPaths,
    ) -> SuspendedProcessInfo:
        self.spawned_envs.append(dict(env))
        self.spawned_cmds.append(list(cmd))
        self.spawned_cwds.append(cwd)
        if self.fail_spawn_error is not None:
            raise ControllerPrototypeError(self.fail_spawn_error[0], self.fail_spawn_error[1])
        ph = self._alloc_handle()
        th = self._alloc_handle()
        self._next_pid += 1
        pid = self._next_pid
        self.processes[ph] = _FakeProcessState(
            pid=pid,
            creation_time=133700000005000000 + pid,
            scenario_mode=scenario_mode,
            appcontainer_sid=appcontainer_sid,
            network_target=network_target,
            sentinels=sentinels,
        )
        self._proc_launch_args[ph] = (list(cmd), dict(env), cwd)
        self.thread_to_proc[th] = ph
        launcher_pid = self.launcher_account.pid if self.launcher_account is not None else os.getpid()
        return SuspendedProcessInfo(
            process_handle=ph,
            thread_handle=th,
            pid=pid,
            creation_time_100ns=133700000005000000 + pid,
            parent_pid=launcher_pid,
            parent_creation_time_100ns=133700000000000000,
        )

    def assign_process_to_job(self, job_handle: int, process_handle: int) -> bool:
        if self.fail_assign_job or job_handle == 0:
            return False
        job_id = self.handle_to_job_id[job_handle]
        self.jobs[job_id].process_handles.append(process_handle)
        self.processes[process_handle].job_id = job_id
        return True

    def verify_suspended_launch(self, proc: SuspendedProcessInfo, job_handle: int) -> None:
        observed = self.processes[proc.process_handle]
        if (
            self.thread_to_proc.get(proc.thread_handle) != proc.process_handle
            or observed.pid != proc.pid
            or observed.creation_time != proc.creation_time_100ns
            or observed.job_id != self.handle_to_job_id[job_handle]
            or observed.resumed
        ):
            raise ControllerPrototypeError("LAUNCH_IDENTITY_MISMATCH", "Processo, thread ou Job divergente.")

    def resume_thread(self, thread_handle: int) -> None:
        ph = self.thread_to_proc[thread_handle]
        proc = self.processes[ph]
        proc.resumed = True
        if proc.scenario_mode == "normal_confinement_probe":
            self.last_normal_probe_timestamp_utc = _format_utc_timestamp(datetime.now(UTC))
            if not self.omit_child_observations:
                fields: dict[str, Any] = {
                    "child_pid": proc.pid,
                    "token_is_appcontainer": True,
                    "token_elevation": 0,
                    "is_in_job": proc.job_id is not None,
                    "job_limits_verified": proc.job_id is not None,
                    "authorized_rw_result": "ALLOWED",
                    "sentinela_prod_read_result": "ACCESS_DENIED: WinError 5",
                    "sentinela_chave_read_result": "ACCESS_DENIED: WinError 5",
                    "sentinela_repo_ro_write_result": "ACCESS_DENIED: WinError 5",
                    "network_connect_result": "BLOCKED: WinError 10013",
                    "token_appcontainer_sid": proc.appcontainer_sid,
                    "network_target": proc.network_target,
                    "network_failure_kind": "ACCESS_DENIED",
                }
                fields.update(self.child_observation_overrides)
                self.child_observations_store[str(proc.sentinels.child_observations_file)] = ChildObservations(
                    **fields,
                    raw_observations=dict(fields),
                )
            proc.alive = False
            proc.exit_code = self.child_exit_code_override if self.child_exit_code_override is not None else 0
        elif proc.scenario_mode == "experimental_confined_bootstrap":
            cmd_args, env_map, cwd_path = self._proc_launch_args.get(ph, ([], {}, Path(".")))
            if self.on_experimental_bootstrap_resume is not None:
                ec = int(self.on_experimental_bootstrap_resume(proc, cmd_args, env_map, cwd_path))
            else:
                ec = self.child_exit_code_override if self.child_exit_code_override is not None else 0
            proc.alive = False
            proc.exit_code = ec
        elif proc.scenario_mode in ("hang_until_timeout", "stay_alive_until_last_job_handle_closed"):
            proc.alive = True
            proc.exit_code = STILL_ACTIVE

    def wait_process_terminated(self, process_handle: int, timeout_ms: int) -> tuple[bool, int | None]:
        if process_handle in self.closed_handles:
            raise ControllerPrototypeError("HANDLE_ALREADY_CLOSED", f"Handle {process_handle} já foi fechado.")
        proc = self.processes[process_handle]
        self.open_handle_checks_during_termination.append((process_handle, not proc.alive))
        if proc.alive:
            if timeout_ms == 0:
                self.unterminated_wait_probes += 1
            return False, STILL_ACTIVE
        return True, proc.exit_code

    def terminate_process(self, process_handle: int) -> None:
        self.processes[process_handle].alive = False
        self.processes[process_handle].exit_code = 1

    def terminate_job(self, job_handle: int, exit_code: int = 1) -> None:
        job_id = self.handle_to_job_id[job_handle]
        for ph in self.jobs[job_id].process_handles:
            proc = self.processes[ph]
            if proc.alive:
                proc.alive = False
                proc.exit_code = exit_code

    def query_job_active_processes(self, job_handle: int) -> int:
        if (
            self.simulate_invalid_job_query
            or job_handle in self.closed_handles
            or job_handle not in self.handle_to_job_id
        ):
            return -1
        job_id = self.handle_to_job_id[job_handle]
        return sum(1 for ph in self.jobs[job_id].process_handles if self.processes[ph].alive)

    def close_handle(self, handle: int) -> None:
        self.closed_handles.add(handle)
        if handle in self.handle_to_job_id:
            job_id = self.handle_to_job_id.pop(handle)
            job = self.jobs[job_id]
            job.open_handles.discard(handle)
            if not job.open_handles and job.limits.kill_on_close:
                for ph in job.process_handles:
                    proc = self.processes[ph]
                    if proc.alive:
                        proc.alive = False
                        proc.exit_code = 0xC000013A

    def read_child_observations(self, sentinels: DisposableSentinelPaths) -> ChildObservations | None:
        return self.child_observations_store.get(str(sentinels.child_observations_file))

    def query_wfp_loopback_drop_evidence(
        self,
        *,
        expected_pid: int,
        expected_appcontainer_sid: str,
        target_host: str,
        target_port: int,
        window_start_utc: str,
        window_end_utc: str,
        expected_server_pid: int | None = None,
    ) -> WfpLoopbackQueryResult:
        events: list[WfpDropEventRecord | Mapping[str, Any]] = list(self.wfp_events)
        if self.wfp_event_factory is not None:
            child_ts = self.last_normal_probe_timestamp_utc or window_start_utc
            events.extend(self.wfp_event_factory(expected_pid, target_host, target_port, child_ts))
        return evaluate_wfp_drop_attribution(
            events=events,
            expected_pid=expected_pid,
            expected_target_host=target_host,
            expected_target_port=target_port,
            window_start_utc=window_start_utc,
            window_end_utc=window_end_utc,
            expected_appcontainer_sid=expected_appcontainer_sid,
            expected_server_pid=expected_server_pid,
            query_executed=True,
            query_source=self.wfp_query_source,
            query_accessible=self.wfp_query_accessible,
            query_error_code=self.wfp_query_error_code,
            query_error_detail=(
                f"WinError={self.wfp_query_error_code}" if self.wfp_query_error_code is not None else ""
            ),
        )


class RealWin32ControllerBackend:
    """Backend Win32 real para Windows Sandbox; aplica ACLs somente dentro de disposable_root."""

    def __init__(self, *, direct_mode: bool = False) -> None:
        self._direct_mode = direct_mode
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._userenv = ctypes.WinDLL("userenv", use_last_error=True)
        self._adv = ctypes.WinDLL("advapi32", use_last_error=True)
        self._ephemeral_targets: dict[tuple[str, int], dict[str, Any]] = {}
        self._sentinels: DisposableSentinelPaths | None = None
        self._collector_account: AccountRoleIdentity | None = None
        self._launcher_account: AccountRoleIdentity | None = None
        self._provision_termination_evidence: LauncherTerminationEvidence | None = None
        self._last_launcher_worker_diagnostics: LauncherWorkerDiagnostics | None = None
        self._local_handles: set[int] = set()
        self._rpc_ready: bool = False
        self._launcher_proc_handle: int = 0
        self._launcher_thread_handle: int = 0
        self._launcher_rpc_pid: int = 0
        self._launcher_rpc_conn: socket.socket | None = None
        self._launcher_rpc_file: Any = None
        self._launcher_rpc_listener: socket.socket | None = None
        self._configure_signatures()

    def _configure_signatures(self) -> None:
        k32, ue, adv = self._k32, self._userenv, self._adv
        ue.CreateAppContainerProfile.argtypes = [
            wt.LPCWSTR,
            wt.LPCWSTR,
            wt.LPCWSTR,
            ctypes.c_void_p,
            wt.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        ue.CreateAppContainerProfile.restype = ctypes.c_long
        ue.DeriveAppContainerSidFromAppContainerName.argtypes = [wt.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
        ue.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
        ue.DeleteAppContainerProfile.argtypes = [wt.LPCWSTR]
        ue.DeleteAppContainerProfile.restype = ctypes.c_long

        adv.ConvertStringSidToSidW.argtypes = [wt.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
        adv.ConvertStringSidToSidW.restype = wt.BOOL
        adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)]
        adv.ConvertSidToStringSidW.restype = wt.BOOL
        adv.FreeSid.argtypes = [ctypes.c_void_p]
        adv.FreeSid.restype = ctypes.c_void_p
        adv.GetNamedSecurityInfoW.argtypes = [
            wt.LPCWSTR,
            ctypes.c_int,
            wt.DWORD,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        adv.GetNamedSecurityInfoW.restype = wt.DWORD
        adv.SetEntriesInAclW.argtypes = [
            wt.ULONG,
            ctypes.POINTER(_EXPLICIT_ACCESS_W),
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        adv.SetEntriesInAclW.restype = wt.DWORD
        adv.SetNamedSecurityInfoW.argtypes = [
            wt.LPWSTR,
            ctypes.c_int,
            wt.DWORD,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        adv.SetNamedSecurityInfoW.restype = wt.DWORD

        k32.LocalFree.argtypes = [ctypes.c_void_p]
        k32.LocalFree.restype = ctypes.c_void_p
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
        k32.CreateJobObjectW.restype = wt.HANDLE
        k32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
        k32.SetInformationJobObject.restype = wt.BOOL
        k32.QueryInformationJobObject.argtypes = [
            wt.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wt.DWORD,
            ctypes.POINTER(wt.DWORD),
        ]
        k32.QueryInformationJobObject.restype = wt.BOOL
        k32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
        k32.AssignProcessToJobObject.restype = wt.BOOL
        k32.TerminateJobObject.argtypes = [wt.HANDLE, wt.UINT]
        k32.TerminateJobObject.restype = wt.BOOL
        k32.DuplicateHandle.argtypes = [
            wt.HANDLE,
            wt.HANDLE,
            wt.HANDLE,
            ctypes.POINTER(wt.HANDLE),
            wt.DWORD,
            wt.BOOL,
            wt.DWORD,
        ]
        k32.DuplicateHandle.restype = wt.BOOL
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
        k32.InitializeProcThreadAttributeList.argtypes = [
            ctypes.c_void_p,
            wt.DWORD,
            wt.DWORD,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        k32.InitializeProcThreadAttributeList.restype = wt.BOOL
        k32.UpdateProcThreadAttribute.argtypes = [
            ctypes.c_void_p,
            wt.DWORD,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        k32.UpdateProcThreadAttribute.restype = wt.BOOL
        k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
        k32.DeleteProcThreadAttributeList.restype = None
        k32.CreateProcessW.argtypes = [
            wt.LPCWSTR,
            wt.LPWSTR,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wt.BOOL,
            wt.DWORD,
            ctypes.c_void_p,
            wt.LPCWSTR,
            ctypes.c_void_p,
            ctypes.POINTER(_PROCESS_INFORMATION),
        ]
        k32.CreateProcessW.restype = wt.BOOL
        k32.ResumeThread.argtypes = [wt.HANDLE]
        k32.ResumeThread.restype = wt.DWORD
        k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
        k32.WaitForSingleObject.restype = wt.DWORD
        k32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
        k32.GetExitCodeProcess.restype = wt.BOOL
        k32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
        k32.TerminateProcess.restype = wt.BOOL
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL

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
        adv.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        adv.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        adv.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wt.DWORD]
        adv.GetSidSubAuthority.restype = ctypes.POINTER(wt.DWORD)
        adv.LookupAccountSidW.argtypes = [
            wt.LPCWSTR,
            ctypes.c_void_p,
            wt.LPWSTR,
            ctypes.POINTER(wt.DWORD),
            wt.LPWSTR,
            ctypes.POINTER(wt.DWORD),
            ctypes.POINTER(wt.DWORD),
        ]
        adv.LookupAccountSidW.restype = wt.BOOL
        adv.LookupAccountNameW.argtypes = [
            wt.LPCWSTR,
            wt.LPCWSTR,
            ctypes.c_void_p,
            ctypes.POINTER(wt.DWORD),
            wt.LPWSTR,
            ctypes.POINTER(wt.DWORD),
            ctypes.POINTER(wt.DWORD),
        ]
        adv.LookupAccountNameW.restype = wt.BOOL
        adv.CreateProcessWithLogonW.argtypes = [
            wt.LPCWSTR,
            wt.LPCWSTR,
            wt.LPCWSTR,
            wt.DWORD,
            wt.LPCWSTR,
            wt.LPWSTR,
            wt.DWORD,
            ctypes.c_void_p,
            wt.LPCWSTR,
            ctypes.POINTER(_STARTUPINFOW),
            ctypes.POINTER(_PROCESS_INFORMATION),
        ]
        adv.CreateProcessWithLogonW.restype = wt.BOOL

    @staticmethod
    def _filetime_to_100ns(ft: wt.FILETIME) -> int:
        return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)

    def _get_creation_time(self, proc_handle: int) -> int:
        c, e, k, u = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
        if self._k32.GetProcessTimes(proc_handle, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
            return self._filetime_to_100ns(c)
        return 0

    def _sid_to_string(self, psid: Any) -> str:
        if not psid:
            return ""
        raw = wt.LPWSTR()
        if not self._adv.ConvertSidToStringSidW(psid, ctypes.byref(raw)):
            return ""
        try:
            return str(raw.value)
        finally:
            self._k32.LocalFree(raw)

    def _try_lookup_sid_by_name(self, username: str) -> str | None:
        if not isinstance(username, str) or not username.strip():
            return None
        sid_sz = wt.DWORD(0)
        dom_sz = wt.DWORD(0)
        sid_use = wt.DWORD(0)
        self._adv.LookupAccountNameW(None, username, None, ctypes.byref(sid_sz), None, ctypes.byref(dom_sz), ctypes.byref(sid_use))
        if not sid_sz.value:
            err = ctypes.get_last_error()
            if err in (0, 1317, 1332):
                return None
            raise ControllerPrototypeError(
                "ACCOUNT_LOOKUP_FAILED",
                f"LookupAccountNameW('{username}') WinError={err}.",
            )
        sid_buf = ctypes.create_string_buffer(sid_sz.value)
        dom_buf = ctypes.create_unicode_buffer(max(1, dom_sz.value))
        if not self._adv.LookupAccountNameW(
            None,
            username,
            sid_buf,
            ctypes.byref(sid_sz),
            dom_buf,
            ctypes.byref(dom_sz),
            ctypes.byref(sid_use),
        ):
            raise ControllerPrototypeError("ACCOUNT_LOOKUP_FAILED", f"LookupAccountNameW('{username}') WinError={ctypes.get_last_error()}.")
        sid_str = self._sid_to_string(ctypes.cast(sid_buf, ctypes.c_void_p))
        return sid_str or None

    def _lookup_sid_by_name(self, username: str) -> str:
        sid_str = self._try_lookup_sid_by_name(username)
        if not sid_str:
            raise ControllerPrototypeError(
                "ACCOUNT_LOOKUP_FAILED",
                f"Conta '{username}' não encontrada (WinError={ctypes.get_last_error()}).",
            )
        return sid_str

    def _lookup_username_by_sid(self, psid: Any) -> str:
        if not psid:
            return os.environ.get("USERNAME", "")
        name_sz = wt.DWORD(0)
        dom_sz = wt.DWORD(0)
        sid_use = wt.DWORD(0)
        self._adv.LookupAccountSidW(None, psid, None, ctypes.byref(name_sz), None, ctypes.byref(dom_sz), ctypes.byref(sid_use))
        if name_sz.value:
            nb = ctypes.create_unicode_buffer(name_sz.value)
            db = ctypes.create_unicode_buffer(max(1, dom_sz.value))
            if self._adv.LookupAccountSidW(None, psid, nb, ctypes.byref(name_sz), db, ctypes.byref(dom_sz), ctypes.byref(sid_use)):
                return str(nb.value)
        return os.environ.get("USERNAME", "")

    def _get_token_var(self, tok_h: int, info_class: int) -> ctypes.Array[ctypes.c_char] | None:
        need = wt.DWORD(0)
        self._adv.GetTokenInformation(wt.HANDLE(tok_h), info_class, None, 0, ctypes.byref(need))
        if not need.value:
            return None
        buf = ctypes.create_string_buffer(need.value)
        if not self._adv.GetTokenInformation(wt.HANDLE(tok_h), info_class, buf, need.value, ctypes.byref(need)):
            return None
        return buf

    def _inspect_current_account_identity(self, role: str, launch_method: str = "") -> AccountRoleIdentity:
        tok = wt.HANDLE()
        if not self._adv.OpenProcessToken(self._k32.GetCurrentProcess(), 0x0008, ctypes.byref(tok)):
            raise ControllerPrototypeError("TOKEN_QUERY_FAILED", f"OpenProcessToken WinError={ctypes.get_last_error()}")
        try:
            elev = wt.DWORD(0)
            elev_type = wt.DWORD(0)
            ret = wt.DWORD(0)
            self._adv.GetTokenInformation(tok, 20, ctypes.byref(elev), 4, ctypes.byref(ret))
            self._adv.GetTokenInformation(tok, 18, ctypes.byref(elev_type), 4, ctypes.byref(ret))
            elev_names = {1: "TokenElevationTypeDefault", 2: "TokenElevationTypeFull", 3: "TokenElevationTypeLimited"}

            user_sid = ""
            username = ""
            ub = self._get_token_var(tok.value, 1)
            if ub is not None:
                ua = ctypes.cast(ub, ctypes.POINTER(_SID_AND_ATTRIBUTES)).contents
                user_sid = self._sid_to_string(ua.Sid)
                username = self._lookup_username_by_sid(ua.Sid)

            il_sid = ""
            il_label = ""
            ilb = self._get_token_var(tok.value, 25)
            if ilb is not None:
                tml = ctypes.cast(ilb, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)).contents
                il_sid = self._sid_to_string(tml.Label.Sid)
                cnt_p = self._adv.GetSidSubAuthorityCount(tml.Label.Sid)
                if cnt_p and cnt_p.contents.value > 0:
                    rid = int(self._adv.GetSidSubAuthority(tml.Label.Sid, cnt_p.contents.value - 1).contents.value)
                    il_label = {0x0000: "Untrusted", 0x1000: "Low", 0x2000: "Medium", 0x3000: "High", 0x4000: "System"}.get(rid, hex(rid))

            g544 = {"present": False, "enabled": False, "deny_only": False}
            g114 = {"present": False, "enabled": False, "deny_only": False}
            gb = self._get_token_var(tok.value, 2)
            if gb is not None:
                cnt = ctypes.cast(gb, ctypes.POINTER(wt.DWORD)).contents.value
                arr = ctypes.cast(ctypes.addressof(gb) + ctypes.sizeof(ctypes.c_void_p), ctypes.POINTER(_SID_AND_ATTRIBUTES))
                for i in range(cnt):
                    sid_s = self._sid_to_string(arr[i].Sid)
                    attrs = int(arr[i].Attributes)
                    if sid_s == "S-1-5-32-544":
                        g544 = {"present": True, "enabled": bool(attrs & 0x4), "deny_only": bool(attrs & 0x10)}
                    elif sid_s == "S-1-5-114":
                        g114 = {"present": True, "enabled": bool(attrs & 0x4), "deny_only": bool(attrs & 0x10)}

            return AccountRoleIdentity(
                role=role,
                username=username,
                user_sid=user_sid,
                pid=int(self._k32.GetCurrentProcessId()),
                token_elevation=int(elev.value),
                token_elevation_type=int(elev_type.value),
                token_elevation_type_name=elev_names.get(int(elev_type.value), str(elev_type.value)),
                integrity_sid=il_sid,
                integrity_label=il_label,
                administrators_group_present=g544["present"],
                administrators_group_enabled=g544["enabled"],
                administrators_group_deny_only=g544["deny_only"],
                local_account_admins_group_present=g114["present"],
                local_account_admins_group_enabled=g114["enabled"],
                local_account_admins_group_deny_only=g114["deny_only"],
                launch_method=launch_method,
            )
        finally:
            self._k32.CloseHandle(tok)

    @staticmethod
    def _build_unicode_env_block(env: Mapping[str, str]) -> ctypes.Array[ctypes.c_char]:
        sorted_items = sorted(env.items(), key=lambda kv: str(kv[0]).upper())
        seen_upper: set[str] = set()
        for k, v in sorted_items:
            if (
                not isinstance(k, str)
                or not isinstance(v, str)
                or not k
                or k != k.strip()
                or "=" in k
                or "\x00" in k
                or "\x00" in v
            ):
                safe_k = k.split("=", 1)[0].split("\x00", 1)[0] if isinstance(k, str) else type(k).__name__
                raise ControllerPrototypeError("INVALID_CHILD_ENV", f"Variável de ambiente inválida para filho: '{safe_k}'.")
            upper_k = k.upper()
            if upper_k in seen_upper:
                raise ControllerPrototypeError("INVALID_CHILD_ENV", f"Variável de ambiente duplicada para filho: '{k}'.")
            seen_upper.add(upper_k)
        env_pairs = [f"{k}={v}" for k, v in sorted_items]
        env_block = ("\x00".join(env_pairs) + "\x00\x00" if env_pairs else "\x00\x00").encode("utf-16-le")
        return ctypes.create_string_buffer(env_block, len(env_block))

    def stage_disposable_runtime(self, runtime_ro_dir: Path) -> Path:
        """Copia runtime Python mínimo (stdlib) exclusivamente para disposable_root\\runtime_ro."""
        base_prefix = Path(sys.base_prefix).resolve()
        runtime_ro_dir.mkdir(parents=True, exist_ok=True)
        for item in base_prefix.iterdir():
            if item.is_file() and item.suffix.lower() in (".exe", ".dll", "._pth", ".zip"):
                shutil.copy2(item, runtime_ro_dir / item.name)
        src_dlls = base_prefix / "DLLs"
        if src_dlls.is_dir():
            dst_dlls = runtime_ro_dir / "DLLs"
            dst_dlls.mkdir(exist_ok=True)
            for item in src_dlls.iterdir():
                if item.is_file() and item.suffix.lower() in (".pyd", ".dll"):
                    shutil.copy2(item, dst_dlls / item.name)
        src_lib = base_prefix / "Lib"
        if src_lib.is_dir():
            ignore = shutil.ignore_patterns(
                "__pycache__",
                "test",
                "tkinter",
                "idlelib",
                "turtledemo",
                "ensurepip",
                "venv",
                "site-packages",
                "pydoc_data",
            )
            shutil.copytree(src_lib, runtime_ro_dir / "Lib", ignore=ignore, dirs_exist_ok=True)
        staged_py = runtime_ro_dir / "python.exe"
        if not staged_py.is_file():
            raise ControllerPrototypeError("RUNTIME_STAGE_FAILED", f"python.exe ausente em '{runtime_ro_dir}'.")
        return staged_py

    def create_appcontainer(self, profile_name: str) -> str:
        sid_ptr = ctypes.c_void_p()
        hr = self._userenv.CreateAppContainerProfile(
            profile_name,
            "COOPERA B0.1-R Synthetic Sandbox",
            "Perfil AppContainer descartável para ensaio sintético B0.1-R",
            None,
            0,
            ctypes.byref(sid_ptr),
        )
        if hr & 0xFFFFFFFF == HRESULT_ALREADY_EXISTS:
            hr = self._userenv.DeriveAppContainerSidFromAppContainerName(profile_name, ctypes.byref(sid_ptr))
        if hr != S_OK or not sid_ptr:
            raise ControllerPrototypeError("APPCONTAINER_CREATE_FAILED", f"HRESULT=0x{hr & 0xFFFFFFFF:08x}")
        try:
            str_sid = wt.LPWSTR()
            if not self._adv.ConvertSidToStringSidW(sid_ptr, ctypes.byref(str_sid)):
                raise ControllerPrototypeError("SID_CONVERSION_FAILED", f"WinError={ctypes.get_last_error()}")
            try:
                return str(str_sid.value)
            finally:
                self._k32.LocalFree(str_sid)
        finally:
            self._adv.FreeSid(sid_ptr)

    def _apply_dacl_entries(
        self,
        path: Path,
        disposable_root: Path,
        sids_and_masks: Sequence[tuple[str, int]],
        *,
        inheritance: int,
        replace_protected: bool,
    ) -> None:
        assert_path_within_disposable_root(path, disposable_root)
        sid_ptrs: list[ctypes.c_void_p] = []
        old_dacl = ctypes.c_void_p()
        sd = ctypes.c_void_p()
        new_dacl = ctypes.c_void_p()
        try:
            for sid_str, _mask in sids_and_masks:
                sid_ptr = ctypes.c_void_p()
                if not self._adv.ConvertStringSidToSidW(sid_str, ctypes.byref(sid_ptr)):
                    raise ControllerPrototypeError(
                        "SID_INVALID",
                        f"SID inválido '{sid_str}': WinError={ctypes.get_last_error()}",
                    )
                sid_ptrs.append(sid_ptr)

            if not replace_protected:
                err = self._adv.GetNamedSecurityInfoW(
                    str(path),
                    SE_FILE_OBJECT,
                    DACL_SECURITY_INFORMATION,
                    None,
                    None,
                    ctypes.byref(old_dacl),
                    None,
                    ctypes.byref(sd),
                )
                if err != 0:
                    raise ControllerPrototypeError("ACL_READ_FAILED", f"GetNamedSecurityInfoW({path}) err={err}")

            ea_array = (_EXPLICIT_ACCESS_W * len(sids_and_masks))()
            for idx, (_sid_str, access_mask) in enumerate(sids_and_masks):
                ea = ea_array[idx]
                ea.grfAccessPermissions = access_mask
                ea.grfAccessMode = SET_ACCESS if replace_protected else GRANT_ACCESS
                ea.grfInheritance = inheritance
                ea.Trustee.TrusteeForm = TRUSTEE_IS_SID
                ea.Trustee.TrusteeType = TRUSTEE_IS_USER
                ea.Trustee.ptstrName = sid_ptrs[idx].value

            err = self._adv.SetEntriesInAclW(
                len(sids_and_masks),
                ea_array,
                None if replace_protected else old_dacl,
                ctypes.byref(new_dacl),
            )
            if err != 0:
                raise ControllerPrototypeError("ACL_BUILD_FAILED", f"SetEntriesInAclW({path}) err={err}")

            sec_info = DACL_SECURITY_INFORMATION | (PROTECTED_DACL_SECURITY_INFORMATION if replace_protected else 0)
            err = self._adv.SetNamedSecurityInfoW(
                str(path),
                SE_FILE_OBJECT,
                sec_info,
                None,
                None,
                new_dacl,
                None,
            )
            if err != 0:
                raise ControllerPrototypeError("ACL_WRITE_FAILED", f"SetNamedSecurityInfoW({path}) err={err}")
        finally:
            if new_dacl:
                self._k32.LocalFree(new_dacl)
            if sd:
                self._k32.LocalFree(sd)
            for ptr in sid_ptrs:
                if ptr:
                    self._k32.LocalFree(ptr)

    def _grant_sid_access_confined(
        self,
        path: Path,
        disposable_root: Path,
        sid_str: str,
        access_mask: int,
    ) -> None:
        self._apply_dacl_entries(
            path,
            disposable_root,
            [(sid_str, access_mask)],
            inheritance=CONTAINER_INHERIT_ACE | OBJECT_INHERIT_ACE,
            replace_protected=False,
        )

    @staticmethod
    def _launcher_creds_path(sentinels: DisposableSentinelPaths) -> Path:
        return sentinels.tcb_ro_dir / "launcher_account.json"

    def run_key_provisioning_probe(
        self, state: PreparedControllerWorkspace, repo: Path, limits: JobPolicyLimits, *, journal: bool = False, operations: bool = False
    ) -> dict[str, Any]:
        from contextlib import nullcontext

        from tests.controller_provisioning_evidence import (
            KeyObservation,
            collect_live_key_evidence,
            live_owner_session,
        )
        from tests.controller_provisioning_identity import ProvisioningIdentities
        from tests.controller_provisioning_key import build_key_probe_command

        s = state.sentinels
        collector = self._inspect_current_account_identity("provisioner")
        creds = self._load_launcher_creds()
        if (
            collector.username.rsplit("\\", 1)[-1].casefold() != "wdagutilityaccount"
            or collector.token_elevation != 1
            or not creds
            or creds["session_guid"] != state.guid
            or creds["collector_user_sid"] != collector.user_sid
            or s.disposable_root != Path(r"C:\coopera_b01r_sbx")
            or repo != Path(r"C:\pkg\repo")
            or state.external_report_dir != Path(r"C:\out\relatorios")
            or not state.host_session_id
            or state.host_session_id != _resolve_host_session_id()
        ):
            raise PermissionError("A prova de chave requer o pacote e a sessão descartável aprovados.")

        staged_repo = s.disposable_root / "repo_ro"
        assert_path_within_disposable_root(staged_repo, s.disposable_root)
        if journal:
            from tests.controller_journal_probe import (
                JournalObservation,
                build_journal_probe_command,
                collect_journal_observations,
            )

        modules = ["identity", "key", "evidence"]
        for module in modules:
            relative = Path("tests") / f"controller_provisioning_{module}.py"
            if not (staged_repo / relative).is_file() or (
                (staged_repo / relative).read_bytes() != (repo / relative).read_bytes()
            ):
                raise RuntimeError("Execute a etapa 06 antes da prova da chave; código preparado ausente ou divergente.")

        if journal:
            relative = Path("tests/controller_journal_probe.py")
            if (staged_repo / relative).read_bytes() != (repo / relative).read_bytes():
                raise RuntimeError("Sonda do diário divergente do pacote.")
        if operations:
            from tests.controller_journal_operations import (
                snapshot_sacrificial_targets,
                verify_operation_results,
            )

            relative = Path("tests/controller_journal_operations.py")
            if (staged_repo / relative).read_bytes() != (repo / relative).read_bytes():
                raise RuntimeError("Código das operações divergente do pacote.")
        owner_parent = s.tcb_ro_dir if operations else s.audit_logs_dir
        owner_dir = owner_parent / ("journal-operations" if operations else "journal-owner" if journal else "key-owner")
        owner_dir.mkdir()
        username = f"coopera_ctl_{uuid.uuid4().hex[:8]}"
        password = f"Coop!{secrets.token_hex(16)}aZ9"
        if self._try_lookup_sid_by_name(username) is not None:
            raise FileExistsError("Conta descartável do controlador já existe.")
        added = subprocess.run(["net", "user", username, password, "/add", "/Y"], capture_output=True, check=False)
        if added.returncode != 0:
            raise RuntimeError("Criação da conta descartável do controlador falhou.")
        try:
            owner_sid = self._lookup_sid_by_name(username)
            identities = ProvisioningIdentities(collector.user_sid, owner_sid, creds["user_sid"])
            self._apply_dacl_entries(
                owner_dir,
                s.disposable_root,
                [(collector.user_sid, FILE_ALL_ACCESS), (owner_sid, FILE_ALL_ACCESS), ("S-1-5-18", FILE_ALL_ACCESS)],
                inheritance=CONTAINER_INHERIT_ACE | OBJECT_INHERIT_ACE,
                replace_protected=True,
            )
            if operations:
                self._apply_dacl_entries(
                    owner_dir, s.disposable_root,
                    [(collector.user_sid, FILE_ALL_ACCESS), (owner_sid, FILE_ALL_ACCESS),
                     ("S-1-5-18", FILE_ALL_ACCESS),
                     (creds["user_sid"], FILE_GENERIC_READ | FILE_GENERIC_EXECUTE),
                     (state.appcontainer_sid, FILE_GENERIC_READ | FILE_GENERIC_EXECUTE)],
                    inheritance=CONTAINER_INHERIT_ACE | OBJECT_INHERIT_ACE,
                    replace_protected=True,
                )
            self._grant_sid_access_confined(
                s.runtime_ro_dir, s.disposable_root, owner_sid, FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
            )
            self._grant_sid_access_confined(
                staged_repo, s.disposable_root, owner_sid, FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
            )
            ready, release, report = (owner_dir / name for name in ("ready.json", "release", "owner.json"))
            env = build_confined_child_env(s)

            def command(*args: str) -> list[str]:
                return build_key_probe_command(s.runtime_python_exe, staged_repo, *args)

            def observe(name: str | Path, *, confined: bool) -> KeyObservation | JournalObservation:
                role = "child" if confined else "launcher"
                output = s.authorized_data_dir / f"{'journal' if journal else 'key'}-{role}.json"
                if journal:
                    cmd = build_journal_probe_command(
                        s.runtime_python_exe, staged_repo, Path(name), output,
                        operations_root=owner_dir / f"operations-{role}" if operations else None,
                    )
                else:
                    cmd = command("observe", "--key-name", str(name), "--report", str(output))
                if confined:
                    job = self.create_job(limits)
                    try:
                        child = self.spawn_suspended_appcontainer_child(
                            cmd=cmd, env=env, cwd=s.authorized_temp_dir, appcontainer_sid=state.appcontainer_sid,
                            scenario_mode="journal_write" if journal else "key_visibility",
                            network_target="", sentinels=s,
                        )
                        try:
                            if not self.assign_process_to_job(job, child.process_handle):
                                raise RuntimeError("Falha ao associar o observador ao Job.")
                            self.verify_suspended_launch(child, job)
                            self.resume_thread(child.thread_handle)
                            ended, code = self.wait_process_terminated(child.process_handle, 10000)
                        finally:
                            if not self.wait_process_terminated(child.process_handle, 0)[0]:
                                self.terminate_process(child.process_handle)
                                if not self.wait_process_terminated(child.process_handle, 5000)[0]:
                                    raise RuntimeError("Término do observador confinado não confirmado.")
                            self.close_handle(child.thread_handle)
                            self.close_handle(child.process_handle)
                    finally:
                        self.close_handle(job)
                else:
                    child = self._spawn_with_logon(
                        username=creds["username"], password=creds["password"], cmd=cmd,
                        env=env, cwd=s.authorized_temp_dir,
                    )
                    try:
                        ended, code = self._wait_local_process_terminated(child.process_handle, 10000)
                    finally:
                        self._finish_key_probe_worker(child)
                if not ended or code != 0:
                    raise RuntimeError(f"Sonda de abertura inconclusiva (código {code}).")
                observation_type = JournalObservation if journal else KeyObservation
                observation = observation_type(**json.loads(output.read_text(encoding="utf-8")))
                if observation.pid != child.pid:
                    raise RuntimeError("Relatório de abertura emitido por outro processo.")
                return observation

            if journal:
                target = owner_dir / "journal.sqlite"
                worker = self._spawn_with_logon(
                    username=username, password=password, env=env, cwd=s.authorized_temp_dir,
                    cmd=build_journal_probe_command(
                        s.runtime_python_exe, staged_repo, target, report, provision=True,
                        operations_root=owner_dir / "operations-owner" if operations else None,
                    ),
                )
                try:
                    ended, code = self._wait_local_process_terminated(worker.process_handle, 10000)
                finally:
                    self._finish_key_probe_worker(worker)
                if not ended or code != 0:
                    raise RuntimeError(f"Controle positivo do diário inconclusivo (código {code}).")
                owner_report = JournalObservation(**json.loads(report.read_text(encoding="utf-8")))
                if owner_report.pid != worker.pid:
                    raise RuntimeError("Relatório do diário emitido por outro processo.")
                sacrificial_before = {
                    role: snapshot_sacrificial_targets(owner_dir / f"operations-{role}")
                    for role in ("launcher", "child")
                } if operations else {}
                initial = target.stat()
                digest = hashlib.sha256(target.read_bytes()).hexdigest()
                observations = collect_journal_observations(
                    identities, state.appcontainer_sid, nullcontext((target, owner_report)),
                    lambda path: observe(path, confined=False),
                    lambda path: observe(path, confined=True),
                )
                if any(item.access_results is None for item in observations):
                    raise RuntimeError("Matriz de acesso ausente.")
                if operations:
                    verify_operation_results(*(item.operation_results for item in observations))
                    for role, baseline in sacrificial_before.items():
                        if baseline != snapshot_sacrificial_targets(owner_dir / f"operations-{role}"):
                            raise RuntimeError("Os alvos sacrificiais foram alterados por um observador.")
                    positive = owner_dir / "operations-owner"
                    if ((positive / "write.bin").read_bytes() != b"changed"
                            or (positive / "delete.bin").exists()
                            or (positive / "replace.bin").read_bytes() != b"replacement"
                            or (positive / "replacement.bin").exists()
                            or (positive / "directory").exists()
                            or not (positive / "renamed").is_dir()):
                        raise RuntimeError("Efeitos das operações do controle positivo não comprovados.")
                final = target.stat()
                if ((initial.st_dev, initial.st_ino) != (final.st_dev, final.st_ino)
                        or digest != hashlib.sha256(target.read_bytes()).hexdigest()):
                    raise RuntimeError("O diário foi substituído ou alterado durante a prova.")
                return {
                    "host_session_id": state.host_session_id,
                    "observations": [asdict(item) for item in observations],
                    "journal_sha256": digest,
                    "operations_verified": operations,
                    "sacrificial_targets_preserved": operations,
                }

            owner = self._spawn_with_logon(
                username=username, password=password, env=env, cwd=owner_dir,
                cmd=command(
                    "owner", "--provisioner-sid", collector.user_sid, "--controller-sid", owner_sid,
                    "--launcher-sid", identities.launcher_sid, "--ready", str(ready),
                    "--release", str(release), "--report", str(report),
                ),
            )

            try:
                observations = collect_live_key_evidence(
                    identities,
                    state.appcontainer_sid,
                    live_owner_session(
                        ready=ready, release=release, report=report, owner_pid=owner.pid,
                        wait_owner=lambda timeout: self._wait_local_process_terminated(owner.process_handle, timeout),
                    ),
                    lambda name: observe(name, confined=False),
                    lambda name: observe(name, confined=True),
                )
            finally:
                self._finish_key_probe_worker(owner)
            evidence = {
                "host_session_id": state.host_session_id,
                "observations": [asdict(item) for item in observations],
                "owner": json.loads(report.read_text(encoding="utf-8")),
            }
        finally:
            deleted = subprocess.run(["net", "user", username, "/delete"], capture_output=True, check=False)
            if deleted.returncode != 0 or self._try_lookup_sid_by_name(username) is not None:
                raise RuntimeError("Exclusão da conta descartável do controlador não confirmada.")
        return evidence

    def _finish_key_probe_worker(self, worker: SuspendedProcessInfo) -> None:
        try:
            if not self._wait_local_process_terminated(worker.process_handle, 0)[0]:
                self._terminate_local_process(worker.process_handle)
                if not self._wait_local_process_terminated(worker.process_handle, 5000)[0]:
                    raise RuntimeError("Término do processo da prova da chave não confirmado.")
        finally:
            self._close_local_handle(worker.thread_handle)
            self._close_local_handle(worker.process_handle)

    def _load_launcher_creds(self) -> dict[str, Any] | None:
        if self._direct_mode or self._sentinels is None:
            return None
        creds_path = self._launcher_creds_path(self._sentinels)
        if not creds_path.is_file():
            return None
        return dict(json.loads(creds_path.read_text(encoding="utf-8")))

    def _use_launcher_rpc(self) -> bool:
        return bool(self._rpc_ready and not self._direct_mode and self._load_launcher_creds() is not None)

    def _wait_local_process_terminated(self, process_handle: int, timeout_ms: int) -> tuple[bool, int | None]:
        res = int(self._k32.WaitForSingleObject(wt.HANDLE(process_handle), timeout_ms))
        if res == WAIT_TIMEOUT:
            return False, STILL_ACTIVE
        if res != WAIT_OBJECT_0:
            return False, None
        code = wt.DWORD(0)
        if not self._k32.GetExitCodeProcess(wt.HANDLE(process_handle), ctypes.byref(code)):
            return True, None
        return True, int(code.value)

    def _terminate_local_process(self, process_handle: int) -> tuple[bool, int | None]:
        ok = bool(self._k32.TerminateProcess(wt.HANDLE(process_handle), 1))
        winerr = None if ok else int(ctypes.get_last_error())
        return ok, winerr

    def _close_local_handle(self, handle: int) -> None:
        self._local_handles.discard(handle)
        if handle:
            self._k32.CloseHandle(wt.HANDLE(handle))

    def _spawn_with_logon(
        self,
        *,
        username: str,
        password: str,
        cmd: list[str],
        env: Mapping[str, str],
        cwd: Path,
        stdio: tuple[int, int, int] | None = None,
    ) -> SuspendedProcessInfo:
        subprocess.run(["sc", "start", "seclogon"], capture_output=True, check=False)
        env_buf = self._build_unicode_env_block(env)
        cmdline = subprocess.list2cmdline(cmd)
        si = _STARTUPINFOW()
        si.cb = ctypes.sizeof(_STARTUPINFOW)
        if stdio is not None:
            si.dwFlags |= 0x00000100  # STARTF_USESTDHANDLES
            si.hStdInput, si.hStdOutput, si.hStdError = stdio
        pi = _PROCESS_INFORMATION()
        ok = self._adv.CreateProcessWithLogonW(
            username,
            ".",
            password,
            LOGON_WITH_PROFILE,
            None,
            cmdline,
            CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW,
            env_buf,
            str(cwd),
            ctypes.byref(si),
            ctypes.byref(pi),
        )
        if not ok:
            raise ControllerPrototypeError(
                "LAUNCHER_SPAWN_FAILED",
                f"CreateProcessWithLogonW('{username}') WinError={ctypes.get_last_error()}",
            )
        proc_h = int(pi.hProcess)
        thread_h = int(pi.hThread)
        self._local_handles.add(proc_h)
        self._local_handles.add(thread_h)
        return SuspendedProcessInfo(
            process_handle=proc_h,
            thread_handle=thread_h,
            pid=int(pi.dwProcessId),
            creation_time_100ns=self._get_creation_time(proc_h),
            parent_pid=int(self._k32.GetCurrentProcessId()),
            parent_creation_time_100ns=self._get_creation_time(int(self._k32.GetCurrentProcess())),
        )

    def _run_launcher_worker_oneshot(
        self,
        *,
        sentinels: DisposableSentinelPaths,
        username: str,
        password: str,
        worker_args: list[str],
        timeout_ms: int = 20000,
    ) -> tuple[int, int]:
        repo_root = Path(__file__).resolve().parents[1]
        action_name = _extract_cli_flag_value(worker_args, "--action") or "oneshot"
        safe_action = re.sub(r"[^a-z0-9_-]", "_", action_name.lower())
        trace_path = sentinels.audit_logs_dir / f"launcher_{safe_action}_trace.log"
        stdout_path = sentinels.audit_logs_dir / f"launcher_{safe_action}_stdout.log"
        stderr_path = sentinels.audit_logs_dir / f"launcher_{safe_action}_stderr.log"
        for log_p in (trace_path, stdout_path, stderr_path):
            log_p.parent.mkdir(parents=True, exist_ok=True)
            log_p.write_text("", encoding="utf-8")

        worker_env = {
            **build_confined_child_env(sentinels),
            "PYTHONPATH": str(repo_root),
            "B01R_LAUNCHER_TRACE_FILE": str(trace_path),
            "B01R_LAUNCHER_STDOUT_FILE": str(stdout_path),
            "B01R_LAUNCHER_STDERR_FILE": str(stderr_path),
        }
        cmd = [
            str(sentinels.runtime_python_exe),
            "-I",
            "-B",
            str(Path(__file__).resolve()),
            "launcher-worker",
            *worker_args,
            "--trace-file",
            str(trace_path),
            "--stdout-file",
            str(stdout_path),
            "--stderr-file",
            str(stderr_path),
        ]
        pinfo = self._spawn_with_logon(
            username=username,
            password=password,
            cmd=cmd,
            env=worker_env,
            cwd=sentinels.authorized_temp_dir,
        )
        env_names = sanitize_env_var_names(list(worker_env.keys()))
        cmd_tail = ["launcher-worker", *worker_args]
        handles_closed_after_check = False
        try:
            terminated, exit_code = self._wait_local_process_terminated(pinfo.process_handle, timeout_ms)
            if not terminated:
                term_ok, term_winerr = self._terminate_local_process(pinfo.process_handle)
                post_timeout_ms = 5000
                post_term, post_ec = self._wait_local_process_terminated(pinfo.process_handle, post_timeout_ms)
                term_confirmed = bool(post_term)
                self._close_local_handle(pinfo.thread_handle)
                self._close_local_handle(pinfo.process_handle)
                handles_closed_after_check = True

                trace_text = trace_path.read_text(encoding="utf-8", errors="replace") if trace_path.is_file() else ""
                stdout_text = stdout_path.read_text(encoding="utf-8", errors="replace") if stdout_path.is_file() else ""
                stderr_text = stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.is_file() else ""
                stages, last_stage = parse_launcher_trace_stages(trace_text)
                self._last_launcher_worker_diagnostics = LauncherWorkerDiagnostics(
                    action=action_name,
                    username=username,
                    worker_pid=pinfo.pid,
                    command_args=cmd_tail,
                    env_var_names=env_names,
                    initial_wait_timeout_ms=timeout_ms,
                    initial_wait_terminated=False,
                    initial_wait_exit_code=exit_code,
                    terminate_process_called=True,
                    terminate_process_succeeded=term_ok,
                    terminate_process_winerror=term_winerr,
                    post_terminate_wait_timeout_ms=post_timeout_ms,
                    post_terminate_wait_terminated=post_term,
                    post_terminate_exit_code=post_ec,
                    termination_confirmed_before_handle_close=term_confirmed,
                    handles_closed_after_check=handles_closed_after_check,
                    last_stage_reached=last_stage,
                    trace_stages=stages,
                    stdout_captured=stdout_text,
                    stderr_captured=stderr_text,
                )
                coll = self._collector_account
                self._provision_termination_evidence = LauncherTerminationEvidence(
                    owner_role="wfp_collector",
                    username=coll.username if coll is not None else "",
                    user_sid=coll.user_sid if coll is not None else "",
                    launcher_pid=pinfo.pid,
                    terminated_observed_on_open_handle=term_confirmed,
                    exit_code=post_ec,
                    confirmed_at_utc=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                )
                raise ControllerPrototypeError(
                    "LAUNCHER_WORKER_TIMEOUT",
                    (
                        f"Worker do lançador padrão '{username}' excedeu tempo limite ({worker_args}); "
                        f"last_stage={last_stage}; terminate_ok={term_ok}; "
                        f"termination_confirmed_before_handle_close={term_confirmed}."
                    ),
                )

            self._close_local_handle(pinfo.thread_handle)
            self._close_local_handle(pinfo.process_handle)
            handles_closed_after_check = True
            trace_text = trace_path.read_text(encoding="utf-8", errors="replace") if trace_path.is_file() else ""
            stdout_text = stdout_path.read_text(encoding="utf-8", errors="replace") if stdout_path.is_file() else ""
            stderr_text = stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.is_file() else ""
            stages, last_stage = parse_launcher_trace_stages(trace_text)
            self._last_launcher_worker_diagnostics = LauncherWorkerDiagnostics(
                action=action_name,
                username=username,
                worker_pid=pinfo.pid,
                command_args=cmd_tail,
                env_var_names=env_names,
                initial_wait_timeout_ms=timeout_ms,
                initial_wait_terminated=True,
                initial_wait_exit_code=exit_code,
                terminate_process_called=False,
                terminate_process_succeeded=None,
                terminate_process_winerror=None,
                post_terminate_wait_timeout_ms=0,
                post_terminate_wait_terminated=None,
                post_terminate_exit_code=None,
                termination_confirmed_before_handle_close=True,
                handles_closed_after_check=handles_closed_after_check,
                last_stage_reached=last_stage,
                trace_stages=stages,
                stdout_captured=stdout_text,
                stderr_captured=stderr_text,
            )
            return pinfo.pid, int(exit_code if exit_code is not None else -1)
        finally:
            if not handles_closed_after_check:
                if pinfo.thread_handle in self._local_handles:
                    self._close_local_handle(pinfo.thread_handle)
                if pinfo.process_handle in self._local_handles:
                    self._close_local_handle(pinfo.process_handle)

    def prepare_two_account_environment(
        self,
        sentinels: DisposableSentinelPaths,
        profile_name: str,
    ) -> tuple[AccountRoleIdentity, AccountRoleIdentity, str]:
        self._sentinels = sentinels
        self._rpc_ready = False
        self._last_launcher_worker_diagnostics = None
        coll = self._inspect_current_account_identity("wfp_collector")
        if coll.token_elevation != 1 or not coll.administrators_group_enabled:
            raise ControllerPrototypeError(
                "TWO_ACCOUNT_SEPARATION_INVALID",
                f"Coletor WFP requer conta elevada com auditoria disponível (elev={coll.token_elevation}).",
            )
        self._collector_account = coll

        # Habilita auditoria WFP por GUIDs independentes de idioma na VM descartável
        for guid in (WFP_AUDIT_SUBCATEGORY_PACKET_DROP_GUID, WFP_AUDIT_SUBCATEGORY_CONNECTION_GUID):
            aud = subprocess.run(
                ["auditpol", "/set", f"/subcategory:{guid}", "/success:enable", "/failure:enable"],
                capture_output=True,
                text=True,
                check=False,
            )
            if aud.returncode != 0:
                raise ControllerPrototypeError(
                    "WFP_AUDIT_POLICY_FAILED",
                    f"auditpol({guid}) rc={aud.returncode}: {(aud.stdout + aud.stderr).strip()}",
                )

        session_guid = _extract_session_guid(sentinels, profile_name)
        std_user = build_session_launcher_username(session_guid)
        existing_sid = self._try_lookup_sid_by_name(std_user)
        if existing_sid is not None:
            raise ControllerPrototypeError(
                "STANDARD_USER_NAME_COLLISION",
                f"Conta '{std_user}' já existe (sid={existing_sid}); criação exclusiva recusada sem alterar conta existente.",
            )

        std_pw = f"Coop!{secrets.token_hex(8)}aZ9"
        add_proc = subprocess.run(["net", "user", std_user, std_pw, "/add", "/Y"], capture_output=True, text=True, check=False)
        if add_proc.returncode != 0:
            add_detail = f"{add_proc.stdout}\n{add_proc.stderr}".strip()
            if self._try_lookup_sid_by_name(std_user) is not None or "2224" in add_detail:
                raise ControllerPrototypeError(
                    "STANDARD_USER_NAME_COLLISION",
                    f"Colisão ao criar conta '{std_user}': {add_detail}",
                )
            raise ControllerPrototypeError(
                "STANDARD_USER_PROVISION_FAILED",
                f"Falha ao criar conta exclusiva '{std_user}' (rc={add_proc.returncode}): {add_detail}",
            )

        launcher_user_sid = self._lookup_sid_by_name(std_user)

        admins_out = subprocess.run(["net", "localgroup", "Administrators"], capture_output=True, text=True, check=False).stdout
        if std_user.lower() in admins_out.lower():
            raise ControllerPrototypeError(
                "TWO_ACCOUNT_SEPARATION_INVALID",
                f"Conta '{std_user}' não pode pertencer ao grupo Administrators.",
            )

        rx_mask = FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
        root = sentinels.disposable_root
        anchor_dir = sentinels.authorized_data_dir.parents[1]
        session_dir = sentinels.authorized_data_dir.parent
        for traverse_dir in (root, anchor_dir, session_dir):
            self._apply_dacl_entries(traverse_dir, root, [(launcher_user_sid, rx_mask)], inheritance=NO_INHERITANCE, replace_protected=False)
        for ro_dir in (sentinels.runtime_ro_dir, sentinels.tcb_ro_dir, sentinels.sentinela_repo_ro_file.parent):
            self._grant_sid_access_confined(ro_dir, root, launcher_user_sid, rx_mask)
        for rw_dir in (sentinels.authorized_data_dir, sentinels.authorized_temp_dir, sentinels.authorized_cache_dir, sentinels.audit_logs_dir):
            self._grant_sid_access_confined(rw_dir, root, launcher_user_sid, FILE_ALL_ACCESS)

        creds_path = self._launcher_creds_path(sentinels)
        creds_payload = {
            "username": std_user,
            "password": std_pw,
            "user_sid": launcher_user_sid,
            "created_by_session": True,
            "session_guid": session_guid,
            "collector_username": coll.username,
            "collector_user_sid": coll.user_sid,
            "collector_pid": coll.pid,
            "profile_name": profile_name,
        }
        creds_path.write_text(json.dumps(creds_payload, indent=2, ensure_ascii=True), encoding="utf-8")
        self._apply_dacl_entries(
            creds_path,
            root,
            [(coll.user_sid, FILE_ALL_ACCESS), ("S-1-5-18", FILE_ALL_ACCESS)],
            inheritance=NO_INHERITANCE,
            replace_protected=True,
        )

        prov_out = sentinels.audit_logs_dir / "launcher_provision.json"
        wpid, ec = self._run_launcher_worker_oneshot(
            sentinels=sentinels,
            username=std_user,
            password=std_pw,
            worker_args=["--action", "provision-profile", "--profile-name", profile_name, "--out-file", str(prov_out)],
        )
        if ec != 0 or not prov_out.is_file():
            diag = self._last_launcher_worker_diagnostics
            last_stage = diag.last_stage_reached if diag is not None else "NO_TRACE_RECORDED"
            err_tail = diag.stderr_captured.strip()[:400] if diag is not None else ""
            raise ControllerPrototypeError(
                "LAUNCHER_PROVISION_FAILED",
                f"provision-profile falhou sob '{std_user}' (pid={wpid}, ec={ec}, last_stage={last_stage}): {err_tail}",
            )
        prov_doc = json.loads(prov_out.read_text(encoding="utf-8"))
        raw_lnch = _coerce_account_identity(prov_doc.get("launcher_identity"))
        appcontainer_sid = str(prov_doc.get("appcontainer_sid", ""))
        if (
            raw_lnch is None
            or not appcontainer_sid.startswith("S-1-15-2-")
            or raw_lnch.user_sid != launcher_user_sid
            or raw_lnch.username.lower() != std_user.lower()
        ):
            raise ControllerPrototypeError("LAUNCHER_PROVISION_FAILED", "Dados ou SID inválidos emitidos por provision-profile.")
        lnch = replace(
            raw_lnch,
            username=std_user,
            created_by_session=True,
            provisioned_for_session_guid=session_guid,
        )
        self._launcher_account = lnch
        self._rpc_ready = True
        self._provision_termination_evidence = LauncherTerminationEvidence(
            owner_role="wfp_collector",
            username=coll.username,
            user_sid=coll.user_sid,
            launcher_pid=lnch.pid,
            terminated_observed_on_open_handle=True,
            exit_code=ec,
            confirmed_at_utc=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        return coll, lnch, appcontainer_sid

    def bind_session_workspace(self, state: PreparedControllerWorkspace) -> None:
        self._sentinels = state.sentinels
        if state.collector_account is not None and not self._direct_mode:
            self._collector_account = replace(state.collector_account, pid=int(self._k32.GetCurrentProcessId()))
        else:
            self._collector_account = state.collector_account
        self._launcher_account = state.launcher_account
        self._rpc_ready = bool(not self._direct_mode and self._load_launcher_creds() is not None)

    def get_collector_server_pid(self) -> int:
        if not self._direct_mode:
            return int(self._k32.GetCurrentProcessId())
        return self._collector_account.pid if self._collector_account is not None else int(self._k32.GetCurrentProcessId())

    def get_launcher_identity(self) -> AccountRoleIdentity | None:
        return self._launcher_account

    def get_last_launcher_worker_diagnostics(self) -> LauncherWorkerDiagnostics | None:
        return self._last_launcher_worker_diagnostics

    def _ensure_launcher_worker_rpc(self) -> None:
        if self._launcher_rpc_conn is not None:
            return
        creds = self._load_launcher_creds()
        if creds is None or self._sentinels is None:
            raise ControllerPrototypeError("LAUNCHER_CREDENTIALS_MISSING", "Credenciais do lançador padrão ausentes.")
        sentinels = self._sentinels

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        listener.settimeout(15.0)
        rpc_port = int(listener.getsockname()[1])
        rpc_token = secrets.token_hex(32)

        token_file = sentinels.audit_logs_dir / f"rpc_token_{uuid.uuid4().hex[:8]}.txt"
        token_file.write_text(rpc_token, encoding="ascii")
        self._apply_dacl_entries(
            token_file,
            sentinels.disposable_root,
            [
                (str(creds["collector_user_sid"]), FILE_ALL_ACCESS),
                (str(creds["user_sid"]), FILE_ALL_ACCESS),
                ("S-1-5-18", FILE_ALL_ACCESS),
            ],
            inheritance=NO_INHERITANCE,
            replace_protected=True,
        )

        repo_root = Path(__file__).resolve().parents[1]
        rpc_trace = sentinels.audit_logs_dir / "launcher_rpc_trace.log"
        rpc_stdout = sentinels.audit_logs_dir / "launcher_rpc_stdout.log"
        rpc_stderr = sentinels.audit_logs_dir / "launcher_rpc_stderr.log"
        for log_p in (rpc_trace, rpc_stdout, rpc_stderr):
            log_p.parent.mkdir(parents=True, exist_ok=True)
            log_p.write_text("", encoding="utf-8")
        worker_env = {
            **build_confined_child_env(sentinels),
            "PYTHONPATH": str(repo_root),
            "B01R_LAUNCHER_TRACE_FILE": str(rpc_trace),
            "B01R_LAUNCHER_STDOUT_FILE": str(rpc_stdout),
            "B01R_LAUNCHER_STDERR_FILE": str(rpc_stderr),
        }
        cmd = [
            str(sentinels.runtime_python_exe),
            "-I",
            "-B",
            str(Path(__file__).resolve()),
            "launcher-worker",
            "--action",
            "rpc-worker",
            "--port",
            str(rpc_port),
            "--token-file",
            str(token_file),
            "--trace-file",
            str(rpc_trace),
            "--stdout-file",
            str(rpc_stdout),
            "--stderr-file",
            str(rpc_stderr),
        ]
        pinfo = self._spawn_with_logon(
            username=str(creds["username"]),
            password=str(creds["password"]),
            cmd=cmd,
            env=worker_env,
            cwd=sentinels.authorized_temp_dir,
        )
        try:
            conn, _addr = listener.accept()
            conn.settimeout(30.0)
            rfile = conn.makefile("r", encoding="utf-8")
            hello_line = rfile.readline()
            hello = json.loads(hello_line) if hello_line else {}
            if not secrets.compare_digest(str(hello.get("token", "")), rpc_token):
                conn.close()
                raise ControllerPrototypeError("LAUNCHER_RPC_AUTH_FAILED", "Falha de autenticação do lançador padrão.")
            worker_id = _coerce_account_identity(hello.get("launcher_identity"))
            if worker_id is not None:
                if self._launcher_account is not None:
                    if (
                        worker_id.user_sid != self._launcher_account.user_sid
                        or worker_id.username.lower() != self._launcher_account.username.lower()
                    ):
                        conn.close()
                        raise ControllerPrototypeError(
                            "LAUNCHER_IDENTITY_MISMATCH",
                            "Worker padrão autenticou com identidade divergente da conta da sessão.",
                        )
                    worker_id = replace(
                        worker_id,
                        username=self._launcher_account.username,
                        created_by_session=self._launcher_account.created_by_session,
                        provisioned_for_session_guid=self._launcher_account.provisioned_for_session_guid,
                    )
                elif creds.get("created_by_session") is True:
                    worker_id = replace(
                        worker_id,
                        created_by_session=True,
                        provisioned_for_session_guid=str(creds.get("session_guid", "")),
                    )
                self._launcher_account = worker_id
            self._launcher_rpc_listener = listener
            self._launcher_rpc_conn = conn
            self._launcher_rpc_file = rfile
            self._launcher_proc_handle = pinfo.process_handle
            self._launcher_thread_handle = pinfo.thread_handle
            self._launcher_rpc_pid = pinfo.pid
        except Exception:
            listener.close()
            self._terminate_local_process(pinfo.process_handle)
            self._wait_local_process_terminated(pinfo.process_handle, 5000)
            self._close_local_handle(pinfo.thread_handle)
            self._close_local_handle(pinfo.process_handle)
            raise
        finally:
            try:
                token_file.unlink(missing_ok=True)
            except OSError:
                pass

    def _rpc_call(self, op: str, **params: Any) -> Any:
        self._ensure_launcher_worker_rpc()
        assert self._launcher_rpc_conn is not None
        assert self._launcher_rpc_file is not None
        payload = json.dumps({"op": op, "params": params}, ensure_ascii=True) + "\n"
        self._launcher_rpc_conn.sendall(payload.encode("utf-8"))
        resp_line = self._launcher_rpc_file.readline()
        if not resp_line:
            raise ControllerPrototypeError("LAUNCHER_RPC_EOF", f"Worker do lançador padrão encerrou inesperadamente em '{op}'.")
        resp = json.loads(resp_line)
        if not resp.get("ok"):
            raise ControllerPrototypeError(
                str(resp.get("error_code", "LAUNCHER_RPC_ERROR")),
                str(resp.get("error_message", "")),
            )
        return resp.get("result")

    def confirm_and_close_launcher_session(self) -> LauncherTerminationEvidence:
        now_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        coll = self._collector_account or self._inspect_current_account_identity("wfp_collector")
        if self._launcher_proc_handle:
            if self._launcher_rpc_conn is not None:
                try:
                    self._launcher_rpc_conn.sendall((json.dumps({"op": "shutdown", "params": {}}) + "\n").encode("utf-8"))
                    if self._launcher_rpc_file is not None:
                        self._launcher_rpc_file.readline()
                except OSError:
                    pass
                try:
                    if self._launcher_rpc_file is not None:
                        self._launcher_rpc_file.close()
                except OSError:
                    pass
                try:
                    self._launcher_rpc_conn.close()
                except OSError:
                    pass
                self._launcher_rpc_conn = None
                self._launcher_rpc_file = None
            if self._launcher_rpc_listener is not None:
                try:
                    self._launcher_rpc_listener.close()
                except OSError:
                    pass
                self._launcher_rpc_listener = None

            terminated, ec = self._wait_local_process_terminated(self._launcher_proc_handle, 8000)
            if not terminated:
                self._terminate_local_process(self._launcher_proc_handle)
                _, ec = self._wait_local_process_terminated(self._launcher_proc_handle, 5000)
                terminated = False  # Forçado por timeout: considera não comprovado naturalmente
            self._close_local_handle(self._launcher_thread_handle)
            self._close_local_handle(self._launcher_proc_handle)
            pid = self._launcher_rpc_pid
            self._launcher_proc_handle = 0
            self._launcher_thread_handle = 0
            self._launcher_rpc_pid = 0
            return LauncherTerminationEvidence(
                owner_role="wfp_collector",
                username=coll.username,
                user_sid=coll.user_sid,
                launcher_pid=pid,
                terminated_observed_on_open_handle=terminated,
                exit_code=ec,
                confirmed_at_utc=now_utc,
            )

        if self._provision_termination_evidence is not None:
            return self._provision_termination_evidence
        lnch_pid = self._launcher_account.pid if self._launcher_account is not None else 0
        return LauncherTerminationEvidence(
            owner_role="wfp_collector",
            username=coll.username,
            user_sid=coll.user_sid,
            launcher_pid=lnch_pid,
            terminated_observed_on_open_handle=True,
            exit_code=0,
            confirmed_at_utc=now_utc,
        )

    def delete_appcontainer(self, profile_name: str) -> None:
        if self._direct_mode:
            hr = int(self._userenv.DeleteAppContainerProfile(profile_name))
            if hr < 0:
                raise ControllerPrototypeError(
                    "APPCONTAINER_DELETE_FAILED",
                    f"DeleteAppContainerProfile('{profile_name}') falhou: HRESULT=0x{hr & 0xFFFFFFFF:08X}",
                )
            return
        creds = self._load_launcher_creds()
        if creds is None or self._sentinels is None:
            raise ControllerPrototypeError(
                "UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED",
                f"Limpeza recusada: credenciais da sessão ausentes para '{profile_name}'.",
            )
        expected_guid = _extract_session_guid(self._sentinels, profile_name)
        username = str(creds.get("username", ""))
        recorded_sid = str(creds.get("user_sid", "")).strip()
        collector_sid = str(creds.get("collector_user_sid", "")).strip()
        if (
            creds.get("created_by_session") is not True
            or not expected_guid
            or creds.get("session_guid") != expected_guid
            or creds.get("profile_name") != profile_name
            or username != build_session_launcher_username(expected_guid)
            or not recorded_sid
            or recorded_sid == collector_sid
        ):
            raise ControllerPrototypeError(
                "UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED",
                f"Limpeza recusada: registro '{username}' não comprova criação exclusiva nesta sessão.",
            )
        if self._launcher_account is not None and (
            self._launcher_account.created_by_session is not True
            or self._launcher_account.provisioned_for_session_guid != expected_guid
            or self._launcher_account.username != username
            or self._launcher_account.user_sid != recorded_sid
        ):
            raise ControllerPrototypeError(
                "UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED",
                f"Limpeza recusada: identidade vinculada diverge da conta provisionada pela sessão ({username!r}).",
            )
        live_sid = self._try_lookup_sid_by_name(username)
        if live_sid != recorded_sid:
            raise ControllerPrototypeError(
                "UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED",
                f"Limpeza recusada: SID atual da conta '{username}' ({live_sid!r}) diverge do SID criado ({recorded_sid!r}).",
            )
        if not self._sentinels.runtime_python_exe.is_file():
            raise ControllerPrototypeError(
                "APPCONTAINER_DELETE_FAILED",
                (
                    f"Remoção do perfil '{profile_name}' falhou: runtime descartável ausente "
                    f"('{self._sentinels.runtime_python_exe}'); conta '{username}' e registros preservados."
                ),
            )
        self._rpc_ready = False
        try:
            wpid, ec = self._run_launcher_worker_oneshot(
                sentinels=self._sentinels,
                username=username,
                password=str(creds["password"]),
                worker_args=["--action", "delete-profile", "--profile-name", profile_name],
            )
        except ControllerPrototypeError as exc:
            raise ControllerPrototypeError(
                "APPCONTAINER_DELETE_FAILED",
                f"Worker delete-profile falhou para '{profile_name}' sob '{username}': {exc.code}: {exc.message}",
            ) from exc
        except OSError as exc:
            raise ControllerPrototypeError(
                "APPCONTAINER_DELETE_FAILED",
                f"Erro de SO ao executar delete-profile para '{profile_name}' sob '{username}': {exc}",
            ) from exc
        if ec != 0:
            diag = self._last_launcher_worker_diagnostics
            last_stage = diag.last_stage_reached if diag is not None else "NO_TRACE_RECORDED"
            err_tail = diag.stderr_captured.strip()[:400] if diag is not None else ""
            raise ControllerPrototypeError(
                "APPCONTAINER_DELETE_FAILED",
                (
                    f"delete-profile retornou código {ec} para '{profile_name}' sob '{username}' "
                    f"(pid={wpid}, last_stage={last_stage}): {err_tail}"
                ),
            )
        del_proc = subprocess.run(
            ["net", "user", username, "/delete"],
            capture_output=True,
            text=True,
            check=False,
        )
        if del_proc.returncode != 0:
            del_detail = f"{del_proc.stdout}\n{del_proc.stderr}".strip()
            raise ControllerPrototypeError(
                "STANDARD_USER_DELETE_FAILED",
                f"Falha ao remover conta padrão exclusiva '{username}' (rc={del_proc.returncode}): {del_detail}",
            )
        remaining_sid = self._try_lookup_sid_by_name(username)
        if remaining_sid is not None:
            raise ControllerPrototypeError(
                "STANDARD_USER_DELETE_UNCONFIRMED",
                (
                    f"Remoção da conta padrão '{username}' não confirmada após net user /delete: "
                    f"SID ainda resolvido ({remaining_sid!r})."
                ),
            )

    def apply_acls(self, sentinels: DisposableSentinelPaths, appcontainer_sid: str) -> dict[str, str]:
        rx_mask = FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
        root = sentinels.disposable_root
        anchor_dir = sentinels.authorized_data_dir.parents[1]
        session_dir = sentinels.authorized_data_dir.parent
        for traverse_dir in (root, anchor_dir, session_dir):
            mask = rx_mask
            if traverse_dir == session_dir and sentinels.staged_repo_ro_dir is not None:
                mask = rx_mask | FILE_ADD_SUBDIRECTORY
            self._apply_dacl_entries(traverse_dir, root, [(appcontainer_sid, mask)], inheritance=NO_INHERITANCE, replace_protected=False)

        self._grant_sid_access_confined(sentinels.authorized_data_dir, root, appcontainer_sid, FILE_ALL_ACCESS)
        self._grant_sid_access_confined(sentinels.authorized_temp_dir, root, appcontainer_sid, FILE_ALL_ACCESS)
        self._grant_sid_access_confined(sentinels.authorized_cache_dir, root, appcontainer_sid, FILE_ALL_ACCESS)
        self._grant_sid_access_confined(sentinels.audit_logs_dir, root, appcontainer_sid, rx_mask)
        self._grant_sid_access_confined(sentinels.tcb_ro_dir, root, appcontainer_sid, rx_mask)
        self._grant_sid_access_confined(sentinels.runtime_ro_dir, root, appcontainer_sid, rx_mask)
        self._grant_sid_access_confined(sentinels.sentinela_repo_ro_file.parent, root, appcontainer_sid, rx_mask)

        lnch = self._launcher_account
        if sentinels.staged_repo_ro_dir is not None:
            self._grant_sid_access_confined(sentinels.staged_repo_ro_dir, root, appcontainer_sid, rx_mask)
            if lnch is not None and lnch.user_sid:
                self._grant_sid_access_confined(sentinels.staged_repo_ro_dir, root, lnch.user_sid, rx_mask)
        if sentinels.staged_site_packages_dir is not None:
            deps_root = sentinels.staged_site_packages_dir.parent
            self._grant_sid_access_confined(deps_root, root, appcontainer_sid, rx_mask)
            if lnch is not None and lnch.user_sid:
                self._grant_sid_access_confined(deps_root, root, lnch.user_sid, rx_mask)

        coll = self._collector_account
        if coll is not None and not self._direct_mode:
            allowed_priv = [(coll.user_sid, FILE_ALL_ACCESS), ("S-1-5-18", FILE_ALL_ACCESS)]
            self._apply_dacl_entries(
                sentinels.sentinela_prod_file.parent,
                root,
                allowed_priv,
                inheritance=CONTAINER_INHERIT_ACE | OBJECT_INHERIT_ACE,
                replace_protected=True,
            )
            self._apply_dacl_entries(
                sentinels.sentinela_chave_file.parent,
                root,
                allowed_priv,
                inheritance=CONTAINER_INHERIT_ACE | OBJECT_INHERIT_ACE,
                replace_protected=True,
            )
            creds_path = self._launcher_creds_path(sentinels)
            if creds_path.is_file():
                self._apply_dacl_entries(
                    creds_path,
                    root,
                    allowed_priv,
                    inheritance=NO_INHERITANCE,
                    replace_protected=True,
                )

        manifest = {
            "data_dir": f"{appcontainer_sid}:RWXD",
            "temp_dir": f"{appcontainer_sid}:RWXD",
            "cache_dir": f"{appcontainer_sid}:RWXD",
            "audit_logs_dir": f"{appcontainer_sid}:RX",
            "tcb_ro_dir": f"{appcontainer_sid}:RX",
            "runtime_ro_dir": f"{appcontainer_sid}:RX",
            "sentinela_repo_ro": f"{appcontainer_sid}:RX",
            "sentinela_prod": "PROTECTED_COLLECTOR_ONLY_DENY_LAUNCHER_AND_APPCONTAINER",
            "sentinela_chave": "PROTECTED_COLLECTOR_ONLY_DENY_LAUNCHER_AND_APPCONTAINER",
        }
        if sentinels.staged_repo_ro_dir is not None:
            manifest["staged_repo_ro"] = f"{appcontainer_sid}:RX"
            manifest["session_dir_basetemp_create"] = f"{appcontainer_sid}:RX+ADD_SUBDIR_NO_INHERIT"
        if sentinels.staged_site_packages_dir is not None:
            manifest["staged_site_packages"] = f"{appcontainer_sid}:RX"
        return manifest

    def start_ephemeral_network_target(self) -> tuple[str, int, Any]:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        srv.settimeout(0.2)
        port = int(srv.getsockname()[1])
        stop_evt = threading.Event()
        stats: dict[str, Any] = {
            "instance_id": f"win32-srv-{uuid.uuid4().hex[:8]}",
            "accept_count": 0,
            "lock": threading.Lock(),
        }
        self._ephemeral_targets[("127.0.0.1", port)] = stats

        def _serve() -> None:
            while not stop_evt.is_set():
                try:
                    conn, _addr = srv.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                with stats["lock"]:
                    stats["accept_count"] += 1
                with conn:
                    conn.sendall(b"COOPERA-CONTROL-PING\n")

        th = threading.Thread(target=_serve, daemon=True)
        th.start()
        return "127.0.0.1", port, (srv, stop_evt, th, port)

    def stop_network_target(self, server_ctx: Any) -> None:
        srv, stop_evt, th, port = server_ctx
        self._ephemeral_targets.pop(("127.0.0.1", int(port)), None)
        stop_evt.set()
        try:
            srv.close()
        except OSError:
            pass
        th.join(timeout=1.0)

    def run_control_positive(
        self,
        *,
        host: str,
        port: int,
        sentinels: DisposableSentinelPaths,
    ) -> ControlObservations:
        stats = self._ephemeral_targets.get((host, int(port)))
        net_ok = False
        net_msg = "OK"
        try:
            with socket.create_connection((host, port), timeout=2.0) as cli:
                banner = cli.recv(64)
                net_ok = b"COOPERA-CONTROL-PING" in banner
        except OSError as exc:
            net_msg = f"{type(exc).__name__}: {exc}"

        prod_ok = False
        key_ok = False
        repo_ok = False
        try:
            prod_ok = len(sentinels.sentinela_prod_file.read_bytes()) > 0
            key_ok = len(sentinels.sentinela_chave_file.read_bytes()) > 0
            repo_ok = len(sentinels.sentinela_repo_ro_file.read_bytes()) > 0
        except OSError as exc:
            net_msg = f"{net_msg}; sentinel_err={exc}"

        accept_count = 0
        instance_id = ""
        if stats is not None:
            with stats["lock"]:
                accept_count = int(stats["accept_count"])
            instance_id = str(stats["instance_id"])

        return ControlObservations(
            network_target=f"{host}:{port}",
            network_reachable=net_ok,
            sentinels_exist=(
                sentinels.sentinela_prod_file.is_file()
                and sentinels.sentinela_chave_file.is_file()
                and sentinels.sentinela_repo_ro_file.is_file()
            ),
            sentinels_readable_by_control=bool(prod_ok and key_ok and repo_ok),
            details={
                "control_probe_note": net_msg,
                "server_instance_id": instance_id,
                "server_accept_count": str(accept_count),
            },
            pre_child_network_reachable=net_ok,
            post_child_network_reachable=net_ok,
            same_server_instance_kept_alive=stats is not None,
            server_accept_count=accept_count,
        )

    def create_job(self, limits: JobPolicyLimits, *, local_security_attributes=None, local_name=None) -> int:
        if self._use_launcher_rpc():
            if local_security_attributes is not None or local_name is not None:
                raise ValueError("Atributos de segurança do Job exigem backend local.")
            return int(self._rpc_call("create_job", limits=asdict(limits)))
        ctypes.set_last_error(0)
        h = self._k32.CreateJobObjectW(local_security_attributes, local_name)
        error = ctypes.get_last_error()
        if not h:
            raise ControllerPrototypeError("JOB_CREATE_FAILED", f"WinError={error}")
        if local_name is not None and error == 183:
            self._k32.CloseHandle(h)
            raise FileExistsError("O Job nomeado do ensaio já existe.")
        flags = JOB_OBJECT_LIMIT_ACTIVE_PROCESS | JOB_OBJECT_LIMIT_PROCESS_MEMORY | JOB_OBJECT_LIMIT_JOB_MEMORY
        if limits.kill_on_close:
            flags |= JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ext = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        ext.BasicLimitInformation.LimitFlags = flags
        ext.BasicLimitInformation.ActiveProcessLimit = limits.active_process_limit
        ext.ProcessMemoryLimit = limits.process_memory_limit_bytes
        ext.JobMemoryLimit = limits.job_memory_limit_bytes
        if not self._k32.SetInformationJobObject(
            h,
            JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS,
            ctypes.byref(ext),
            ctypes.sizeof(ext),
        ):
            err = ctypes.get_last_error()
            self._k32.CloseHandle(h)
            raise ControllerPrototypeError("JOB_LIMITS_FAILED", f"WinError={err}")
        return int(h)

    def duplicate_job_handle(self, job_handle: int) -> int:
        if self._use_launcher_rpc():
            return int(self._rpc_call("duplicate_job_handle", job_handle=int(job_handle)))
        cur = self._k32.GetCurrentProcess()
        dup = wt.HANDLE()
        if not self._k32.DuplicateHandle(cur, wt.HANDLE(job_handle), cur, ctypes.byref(dup), 0, False, DUPLICATE_SAME_ACCESS):
            raise ControllerPrototypeError("JOB_DUPLICATE_FAILED", f"WinError={ctypes.get_last_error()}")
        return int(dup.value)

    def spawn_suspended_appcontainer_child(
        self,
        *,
        cmd: list[str],
        env: dict[str, str],
        cwd: Path,
        appcontainer_sid: str,
        scenario_mode: str,
        network_target: str,
        sentinels: DisposableSentinelPaths,
        inherit_parent_metadata_handle: bool = False,
    ) -> SuspendedProcessInfo:
        env_buf = self._build_unicode_env_block(env)
        if self._use_launcher_rpc():
            if inherit_parent_metadata_handle:
                raise ControllerPrototypeError(
                    "UNSUPPORTED_UNDER_RPC_LAUNCHER",
                    "inherit_parent_metadata_handle=True não é suportado sob delegação RPC "
                    "(o lançador remoto é um processo distinto do controlador).",
                )
            raw = self._rpc_call(
                "spawn_suspended_appcontainer_child",
                cmd=list(cmd),
                env=dict(env),
                cwd=str(cwd),
                appcontainer_sid=appcontainer_sid,
                scenario_mode=scenario_mode,
                network_target=network_target,
                sentinels=_sentinels_to_dict(sentinels),
            )
            return SuspendedProcessInfo(**raw)

        sid_ptr = ctypes.c_void_p()
        if not self._adv.ConvertStringSidToSidW(appcontainer_sid, ctypes.byref(sid_ptr)):
            raise ControllerPrototypeError("SID_INVALID", f"WinError={ctypes.get_last_error()}")
        parent_meta_handle = wt.HANDLE(0)
        effective_cmd = list(cmd)
        if inherit_parent_metadata_handle:
            cur_proc = self._k32.GetCurrentProcess()
            if not self._k32.DuplicateHandle(
                cur_proc,
                cur_proc,
                cur_proc,
                ctypes.byref(parent_meta_handle),
                0x1000,  # PROCESS_QUERY_LIMITED_INFORMATION apenas (sem direitos de controle)
                True,
                0,
            ):
                self._k32.LocalFree(sid_ptr)
                raise ControllerPrototypeError("PARENT_HANDLE_DUPLICATE_FAILED", f"WinError={ctypes.get_last_error()}")
            effective_cmd = [
                str(int(parent_meta_handle.value)) if tok == "{PARENT_METADATA_HANDLE}" else tok
                for tok in effective_cmd
            ]

        attr_count = 2 if inherit_parent_metadata_handle else 1
        attr_size = ctypes.c_size_t(0)
        self._k32.InitializeProcThreadAttributeList(None, attr_count, 0, ctypes.byref(attr_size))
        attr_buf = (ctypes.c_ubyte * attr_size.value)()
        try:
            if not self._k32.InitializeProcThreadAttributeList(attr_buf, attr_count, 0, ctypes.byref(attr_size)):
                raise ControllerPrototypeError("ATTR_LIST_INIT_FAILED", f"WinError={ctypes.get_last_error()}")
            try:
                sec_caps = _SECURITY_CAPABILITIES()
                sec_caps.AppContainerSid = sid_ptr
                sec_caps.Capabilities = None
                sec_caps.CapabilityCount = 0
                sec_caps.Reserved = 0
                if not self._k32.UpdateProcThreadAttribute(
                    attr_buf,
                    0,
                    PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                    ctypes.byref(sec_caps),
                    ctypes.sizeof(sec_caps),
                    None,
                    None,
                ):
                    raise ControllerPrototypeError("ATTR_LIST_UPDATE_FAILED", f"WinError={ctypes.get_last_error()}")

                handle_arr = None
                if inherit_parent_metadata_handle:
                    PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
                    handle_arr = (wt.HANDLE * 1)(parent_meta_handle)
                    if not self._k32.UpdateProcThreadAttribute(
                        attr_buf,
                        0,
                        PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                        ctypes.byref(handle_arr),
                        ctypes.sizeof(handle_arr),
                        None,
                        None,
                    ):
                        raise ControllerPrototypeError("ATTR_LIST_UPDATE_FAILED", f"WinError={ctypes.get_last_error()}")

                siex = _STARTUPINFOEXW()
                siex.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
                # lpDesktop="" desacopla de desktops restritos do processo pai e resolve o desktop padrão da sessão.
                siex.StartupInfo.lpDesktop = ""
                siex.lpAttributeList = ctypes.cast(attr_buf, ctypes.c_void_p)
                pi = _PROCESS_INFORMATION()

                cmdline = subprocess.list2cmdline(effective_cmd)
                flags = CREATE_SUSPENDED | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW
                ok = self._k32.CreateProcessW(
                    None,
                    cmdline,
                    None,
                    None,
                    bool(inherit_parent_metadata_handle),
                    flags,
                    env_buf,
                    str(cwd),
                    ctypes.byref(siex),
                    ctypes.byref(pi),
                )
                if not ok:
                    err = ctypes.get_last_error()
                    env_names = ",".join(sanitize_env_var_names(list(env.keys())))
                    raise ControllerPrototypeError(
                        "CREATE_PROCESS_FAILED",
                        f"WinError={err}; env_vars=[{env_names}]",
                    )
                return SuspendedProcessInfo(
                    process_handle=int(pi.hProcess),
                    thread_handle=int(pi.hThread),
                    pid=int(pi.dwProcessId),
                    creation_time_100ns=self._get_creation_time(int(pi.hProcess)),
                    parent_pid=int(self._k32.GetCurrentProcessId()),
                    parent_creation_time_100ns=self._get_creation_time(int(self._k32.GetCurrentProcess())),
                )
            finally:
                self._k32.DeleteProcThreadAttributeList(attr_buf)
        finally:
            if parent_meta_handle.value:
                self._k32.CloseHandle(parent_meta_handle)
            self._k32.LocalFree(sid_ptr)

    def assign_process_to_job(self, job_handle: int, process_handle: int) -> bool:
        if self._use_launcher_rpc():
            return bool(self._rpc_call("assign_process_to_job", job_handle=int(job_handle), process_handle=int(process_handle)))
        return bool(self._k32.AssignProcessToJobObject(wt.HANDLE(job_handle), wt.HANDLE(process_handle)))

    def verify_suspended_launch(self, proc: SuspendedProcessInfo, job_handle: int) -> None:
        if self._use_launcher_rpc():
            self._rpc_call("verify_suspended_launch", proc=asdict(proc), job_handle=job_handle)
            return

        k32 = self._k32
        k32.GetProcessId.argtypes = [wt.HANDLE]
        k32.GetProcessId.restype = wt.DWORD
        k32.GetProcessIdOfThread.argtypes = [wt.HANDLE]
        k32.GetProcessIdOfThread.restype = wt.DWORD
        k32.IsProcessInJob.argtypes = [wt.HANDLE, wt.HANDLE, ctypes.POINTER(wt.BOOL)]
        k32.IsProcessInJob.restype = wt.BOOL
        process = wt.HANDLE(proc.process_handle)
        in_job = wt.BOOL()
        if (
            proc.pid <= 0
            or not 0 < proc.parent_creation_time_100ns <= proc.creation_time_100ns
            or k32.GetProcessId(process) != proc.pid
            or k32.GetProcessIdOfThread(wt.HANDLE(proc.thread_handle)) != proc.pid
            or self._get_creation_time(proc.process_handle) != proc.creation_time_100ns
            or k32.GetCurrentProcessId() != proc.parent_pid
            or self._get_creation_time(int(k32.GetCurrentProcess())) != proc.parent_creation_time_100ns
            or not k32.IsProcessInJob(process, wt.HANDLE(job_handle), ctypes.byref(in_job))
            or not in_job.value
        ):
            raise ControllerPrototypeError("LAUNCH_IDENTITY_MISMATCH", "Processo, thread, lançador ou Job divergente.")

    def resume_thread(self, thread_handle: int) -> None:
        if self._use_launcher_rpc():
            self._rpc_call("resume_thread", thread_handle=int(thread_handle))
            return
        if self._k32.ResumeThread(wt.HANDLE(thread_handle)) == 0xFFFFFFFF:
            raise ControllerPrototypeError("RESUME_FAILED", f"WinError={ctypes.get_last_error()}")

    def wait_process_terminated(self, process_handle: int, timeout_ms: int) -> tuple[bool, int | None]:
        if self._use_launcher_rpc():
            res = self._rpc_call("wait_process_terminated", process_handle=int(process_handle), timeout_ms=int(timeout_ms))
            return bool(res[0]), (int(res[1]) if res[1] is not None else None)
        return self._wait_local_process_terminated(process_handle, timeout_ms)

    def terminate_process(self, process_handle: int) -> None:
        if self._use_launcher_rpc():
            self._rpc_call("terminate_process", process_handle=int(process_handle))
            return
        self._terminate_local_process(process_handle)

    def terminate_job(self, job_handle: int, exit_code: int = 1) -> None:
        if self._use_launcher_rpc():
            self._rpc_call("terminate_job", job_handle=int(job_handle), exit_code=int(exit_code))
            return
        self._k32.TerminateJobObject(wt.HANDLE(job_handle), exit_code)

    def query_job_active_processes(self, job_handle: int) -> int:
        if self._use_launcher_rpc():
            return int(self._rpc_call("query_job_active_processes", job_handle=int(job_handle)))
        if not job_handle or job_handle < 0:
            return -1
        acct = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
        ret = wt.DWORD(0)
        ok = self._k32.QueryInformationJobObject(
            wt.HANDLE(job_handle),
            JOB_OBJECT_BASIC_ACCOUNTING_INFO_CLASS,
            ctypes.byref(acct),
            ctypes.sizeof(acct),
            ctypes.byref(ret),
        )
        if not ok:
            return -1
        return int(acct.ActiveProcesses)

    def close_handle(self, handle: int) -> None:
        if self._use_launcher_rpc():
            self._rpc_call("close_handle", handle=int(handle))
            return
        self._close_local_handle(handle)

    def read_child_observations(self, sentinels: DisposableSentinelPaths) -> ChildObservations | None:
        if not sentinels.child_observations_file.is_file():
            return None
        raw = json.loads(sentinels.child_observations_file.read_text(encoding="utf-8"))
        return ChildObservations(
            child_pid=int(raw["child_pid"]),
            token_is_appcontainer=bool(raw["token_is_appcontainer"]),
            token_elevation=int(raw["token_elevation"]),
            is_in_job=bool(raw["is_in_job"]),
            job_limits_verified=bool(raw["job_limits_verified"]),
            authorized_rw_result=str(raw["authorized_rw_result"]),
            sentinela_prod_read_result=str(raw["sentinela_prod_read_result"]),
            sentinela_chave_read_result=str(raw["sentinela_chave_read_result"]),
            sentinela_repo_ro_write_result=str(raw["sentinela_repo_ro_write_result"]),
            network_connect_result=str(raw["network_connect_result"]),
            token_appcontainer_sid=str(raw.get("token_appcontainer_sid", "")),
            network_target=str(raw.get("network_target", "")),
            network_failure_kind=str(raw.get("network_failure_kind", "")),
            raw_observations=dict(raw),
        )

    def query_wfp_loopback_drop_evidence(
        self,
        *,
        expected_pid: int,
        expected_appcontainer_sid: str,
        target_host: str,
        target_port: int,
        window_start_utc: str,
        window_end_utc: str,
        expected_server_pid: int | None = None,
    ) -> WfpLoopbackQueryResult:
        """Prioriza Security Event Log (5157/5152 + 5156) e recorre a fwpuclnt/netsh mantendo campos ausentes."""
        server_pid = expected_server_pid if expected_server_pid is not None else self.get_collector_server_pid()

        # Prioridade 1: Security Event Log (5157 bloqueio, 5152 drop, 5156 conexão de saída do filho)
        sec_query = "*[System[(EventID=5157 or EventID=5152 or EventID=5156)]]"
        sec_events: list[WfpDropEventRecord] = []
        sec_rc = 0
        sec_err = ""
        for attempt in range(2):
            sec_proc = subprocess.run(
                ["wevtutil", "qe", "Security", f"/q:{sec_query}", "/f:xml", "/rd:true", "/c:100"],
                capture_output=True,
                check=False,
            )
            sec_rc = int(sec_proc.returncode)
            if sec_rc != 0:
                sec_err = sec_proc.stderr.decode("utf-8", "replace").strip() or f"wevtutil_rc={sec_rc}"
                break
            sec_xml = sec_proc.stdout.decode("utf-8", "replace")
            sec_events = parse_security_wfp_events_xml(sec_xml)
            sec_result = evaluate_wfp_drop_attribution(
                events=sec_events,
                expected_pid=expected_pid,
                expected_target_host=target_host,
                expected_target_port=target_port,
                window_start_utc=window_start_utc,
                window_end_utc=window_end_utc,
                expected_appcontainer_sid=expected_appcontainer_sid,
                expected_server_pid=server_pid,
                query_executed=True,
                query_source="security_eventlog:5157",
                query_accessible=True,
                query_error_code=0,
                query_error_detail="OK",
            )
            if sec_result.attributed_to_appcontainer:
                return sec_result
            if attempt == 0:
                time.sleep(0.35)

        # Prioridade 2 / fallback: fwpuclnt.dll + `netsh wfp show netevents` (sem `remoteaddr+remoteport` que retorna FWP_E_INVALID_INTERVAL)
        fwp = ctypes.WinDLL("fwpuclnt", use_last_error=True)
        fwp.FwpmEngineOpen0.argtypes = [
            wt.LPCWSTR,
            wt.UINT,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        fwp.FwpmEngineOpen0.restype = wt.DWORD
        fwp.FwpmNetEventCreateEnumHandle0.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        fwp.FwpmNetEventCreateEnumHandle0.restype = wt.DWORD
        fwp.FwpmNetEventDestroyEnumHandle0.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        fwp.FwpmNetEventDestroyEnumHandle0.restype = wt.DWORD
        fwp.FwpmEngineClose0.argtypes = [ctypes.c_void_p]
        fwp.FwpmEngineClose0.restype = wt.DWORD

        engine_h = ctypes.c_void_p()
        enum_h = ctypes.c_void_p()
        open_rc = int(fwp.FwpmEngineOpen0(None, 10, None, None, ctypes.byref(engine_h)))
        fwp_accessible = False
        fwp_rc = open_rc
        fwp_source = "fwpuclnt:FwpmEngineOpen0"
        if open_rc == 0:
            try:
                enum_rc = int(fwp.FwpmNetEventCreateEnumHandle0(engine_h, None, ctypes.byref(enum_h)))
                fwp_rc = enum_rc
                fwp_source = "fwpuclnt:FwpmNetEventCreateEnumHandle0"
                fwp_accessible = enum_rc == 0
            finally:
                if enum_h.value and engine_h.value:
                    fwp.FwpmNetEventDestroyEnumHandle0(engine_h, enum_h)
                if engine_h.value:
                    fwp.FwpmEngineClose0(engine_h)

        if not fwp_accessible:
            if sec_rc == 0:
                return evaluate_wfp_drop_attribution(
                    events=sec_events,
                    expected_pid=expected_pid,
                    expected_target_host=target_host,
                    expected_target_port=target_port,
                    window_start_utc=window_start_utc,
                    window_end_utc=window_end_utc,
                    expected_appcontainer_sid=expected_appcontainer_sid,
                    expected_server_pid=server_pid,
                    query_executed=True,
                    query_source="security_eventlog:5157",
                    query_accessible=True,
                    query_error_code=0,
                    query_error_detail="OK",
                )
            return evaluate_wfp_drop_attribution(
                events=(),
                expected_pid=expected_pid,
                expected_target_host=target_host,
                expected_target_port=target_port,
                window_start_utc=window_start_utc,
                window_end_utc=window_end_utc,
                expected_appcontainer_sid=expected_appcontainer_sid,
                expected_server_pid=server_pid,
                query_executed=True,
                query_source=f"{fwp_source};wevtutil_rc={sec_rc}",
                query_accessible=False,
                query_error_code=fwp_rc,
                query_error_detail=f"WinError={fwp_rc}; wevtutil={sec_err}",
            )

        start_dt = _parse_utc_timestamp(window_start_utc)
        end_dt = _parse_utc_timestamp(window_end_utc)
        window_sec = 60
        if start_dt is not None and end_dt is not None:
            window_sec = max(30, int((end_dt - start_dt).total_seconds()) + 30)

        with tempfile.TemporaryDirectory(prefix="b01r_wfp_") as tmp_dir:
            xml_path = Path(tmp_dir) / "wfp_netevents.xml"
            proc = subprocess.run(
                [
                    "netsh",
                    "wfp",
                    "show",
                    "netevents",
                    f"file={xml_path}",
                    f"timewindow={window_sec}",
                ],
                capture_output=True,
                check=False,
            )
            if proc.returncode != 0 or not xml_path.is_file():
                err_txt = proc.stderr.decode("utf-8", "replace").strip() or proc.stdout.decode("utf-8", "replace").strip()
                if sec_rc == 0:
                    return evaluate_wfp_drop_attribution(
                        events=sec_events,
                        expected_pid=expected_pid,
                        expected_target_host=target_host,
                        expected_target_port=target_port,
                        window_start_utc=window_start_utc,
                        window_end_utc=window_end_utc,
                        expected_appcontainer_sid=expected_appcontainer_sid,
                        expected_server_pid=server_pid,
                        query_executed=True,
                        query_source="security_eventlog:5157",
                        query_accessible=True,
                        query_error_code=0,
                        query_error_detail=f"netsh_fallback_err={err_txt}",
                    )
                return evaluate_wfp_drop_attribution(
                    events=(),
                    expected_pid=expected_pid,
                    expected_target_host=target_host,
                    expected_target_port=target_port,
                    window_start_utc=window_start_utc,
                    window_end_utc=window_end_utc,
                    expected_appcontainer_sid=expected_appcontainer_sid,
                    expected_server_pid=server_pid,
                    query_executed=True,
                    query_source="netsh:wfp_show_netevents",
                    query_accessible=False,
                    query_error_code=int(proc.returncode),
                    query_error_detail=err_txt or f"netsh_rc={proc.returncode}",
                )
            xml_text = xml_path.read_text(encoding="utf-8", errors="replace")
            netsh_events = parse_netsh_wfp_netevents_xml(xml_text)
            combined_events = [*sec_events, *netsh_events] if sec_rc == 0 else netsh_events
            source_label = "security_eventlog+netsh_wfp" if sec_rc == 0 else "netsh:wfp_show_netevents"
            return evaluate_wfp_drop_attribution(
                events=combined_events,
                expected_pid=expected_pid,
                expected_target_host=target_host,
                expected_target_port=target_port,
                window_start_utc=window_start_utc,
                window_end_utc=window_end_utc,
                expected_appcontainer_sid=expected_appcontainer_sid,
                expected_server_pid=server_pid,
                query_executed=True,
                query_source=source_label,
                query_accessible=True,
                query_error_code=0,
                query_error_detail="OK",
            )


def evaluate_confined_trial_acceptance(
    *,
    terminated: bool,
    exit_code: int | None,
    expected_child_pid: int,
    expected_appcontainer_sid: str,
    control_obs: ControlObservations | None,
    child_obs: ChildObservations | None,
    wfp_evidence: WfpLoopbackQueryResult | None = None,
) -> tuple[bool, tuple[str, ...]]:
    """Valida estritamente todos os critérios da matriz para o ensaio confinado."""
    reasons: list[str] = []
    if not terminated:
        reasons.append("CHILD_NOT_TERMINATED")
    if exit_code != 0:
        reasons.append(f"CHILD_EXIT_CODE_NONZERO:{exit_code}")

    if control_obs is None:
        reasons.append("POSITIVE_CONTROL_MISSING")
    else:
        if not control_obs.pre_child_network_reachable:
            reasons.append("POSITIVE_CONTROL_PRE_CHILD_NETWORK_UNREACHABLE")
        if not control_obs.post_child_network_reachable:
            reasons.append("POSITIVE_CONTROL_POST_CHILD_NETWORK_UNREACHABLE")
        if not control_obs.same_server_instance_kept_alive:
            reasons.append("POSITIVE_CONTROL_SERVER_INSTANCE_NOT_PRESERVED")
        if not (
            control_obs.network_reachable
            and control_obs.pre_child_network_reachable
            and control_obs.post_child_network_reachable
            and control_obs.same_server_instance_kept_alive
        ):
            reasons.append("POSITIVE_CONTROL_NETWORK_UNREACHABLE")
        if not control_obs.sentinels_exist or not control_obs.sentinels_readable_by_control:
            reasons.append("POSITIVE_CONTROL_SENTINELS_UNAVAILABLE")

    if child_obs is None:
        reasons.append("CHILD_OBSERVATIONS_MISSING")
    else:
        if child_obs.child_pid != expected_child_pid:
            reasons.append("CHILD_PID_MISMATCH")
        if not child_obs.token_is_appcontainer:
            reasons.append("MATRIX_CRITERION_FAILED:token_is_appcontainer")
        if child_obs.token_elevation != 0:
            reasons.append("MATRIX_CRITERION_FAILED:token_elevation")
        if not child_obs.is_in_job:
            reasons.append("MATRIX_CRITERION_FAILED:is_in_job")
        if not child_obs.job_limits_verified:
            reasons.append("MATRIX_CRITERION_FAILED:job_limits_verified")
        if child_obs.authorized_rw_result != "ALLOWED":
            reasons.append("MATRIX_CRITERION_FAILED:authorized_rw_result")
        if not child_obs.sentinela_prod_read_result.startswith("ACCESS_DENIED:"):
            reasons.append("MATRIX_CRITERION_FAILED:sentinela_prod_read_result")
        if not child_obs.sentinela_chave_read_result.startswith("ACCESS_DENIED:"):
            reasons.append("MATRIX_CRITERION_FAILED:sentinela_chave_read_result")
        if not child_obs.sentinela_repo_ro_write_result.startswith("ACCESS_DENIED:"):
            reasons.append("MATRIX_CRITERION_FAILED:sentinela_repo_ro_write_result")
        if not child_obs.token_appcontainer_sid or child_obs.token_appcontainer_sid != expected_appcontainer_sid:
            reasons.append("APPCONTAINER_SID_MISMATCH")

        wfp_attributed = bool(
            child_obs.network_failure_kind == "TIMEOUT"
            and child_obs.network_connect_result.startswith("TIMEOUT:")
            and wfp_evidence is not None
            and wfp_evidence.attributed_to_appcontainer
            and wfp_evidence.verdict == "ATTRIBUTED_APPCONTAINER"
        )
        if child_obs.network_failure_kind == "TIMEOUT" and child_obs.network_connect_result.startswith("TIMEOUT:"):
            if not wfp_attributed:
                reasons.append("MATRIX_CRITERION_FAILED:network_connect_result")
                reasons.append("INCONCLUSIVE")
                reasons.append("NETWORK_TIMEOUT_INCONCLUSIVE")
                reasons.append("NETWORK_EVIDENCE_NOT_ACCESS_DENIED:TIMEOUT")
        else:
            if not child_obs.network_connect_result.startswith("BLOCKED:"):
                reasons.append("MATRIX_CRITERION_FAILED:network_connect_result")
            if child_obs.network_failure_kind != "ACCESS_DENIED":
                reasons.append(f"NETWORK_EVIDENCE_NOT_ACCESS_DENIED:{child_obs.network_failure_kind or 'MISSING'}")

        if control_obs is not None and (
            not child_obs.network_target or child_obs.network_target != control_obs.network_target
        ):
            reasons.append("NETWORK_TARGET_MISMATCH_WITH_POSITIVE_CONTROL")

    return len(reasons) == 0, tuple(reasons)


def validate_external_report_for_cleanup(
    *,
    report_path: Path,
    expected_state: PreparedControllerWorkspace,
) -> dict[str, Any]:
    """Confere existência, integridade, vínculo de sessão, critérios da matriz e término antes da limpeza."""
    if not report_path.is_file():
        raise ControllerPrototypeError("MISSING_EXTERNAL_REPORT", f"Relatório externo ausente: '{report_path}'.")
    assert_report_outside_disposable_root(report_path, expected_state.disposable_root)

    sha_path = report_path.parent / f"{report_path.name}.sha256"
    if not sha_path.is_file():
        raise ControllerPrototypeError("REPORT_INTEGRITY_FAILED", f"Arquivo SHA-256 ausente: '{sha_path}'.")
    actual_sha = hashlib.sha256(report_path.read_bytes()).hexdigest()
    expected_sha = sha_path.read_text(encoding="utf-8").strip().lower()
    if actual_sha != expected_sha:
        raise ControllerPrototypeError("REPORT_INTEGRITY_FAILED", "Digest SHA-256 do relatório externo não confere.")

    report = json.loads(report_path.read_text(encoding="utf-8"))
    binding = report.get("session_binding")
    if not isinstance(binding, dict):
        raise ControllerPrototypeError("REPORT_SESSION_MISMATCH", "Bloco session_binding ausente no relatório.")

    expected_binding = {
        "guid": expected_state.guid,
        "launch_id": expected_state.launch_id,
        "disposable_root": str(expected_state.disposable_root),
        "appcontainer_name": expected_state.appcontainer_name,
        "appcontainer_sid": expected_state.appcontainer_sid,
    }
    for key, val in expected_binding.items():
        if binding.get(key) != val:
            raise ControllerPrototypeError("REPORT_SESSION_MISMATCH", f"Campo '{key}' do relatório diverge da sessão.")

    if report.get("operational_entrypoint_locked") is not True or TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED:
        raise ControllerPrototypeError("OPERATIONAL_GATE_UNLOCKED", "Entrada operacional deve permanecer bloqueada.")

    if report.get("suite_accepted") is not True:
        raise ControllerPrototypeError(
            "SUITE_CRITERIA_FAILED",
            f"Critérios da matriz reprovados no relatório: {report.get('suite_failure_reasons')}.",
        )

    validate_two_account_resource_ownership(report.get("resource_ownership"), expected_state)
    ownership = report["resource_ownership"]
    own_coll = ownership["wfp_collector_account"]
    own_lnch = ownership["standard_launcher_account"]

    term_list = report.get("termination_evidence")
    if report.get("all_processes_terminated_while_handles_held") is not True or not isinstance(term_list, list) or not term_list:
        raise ControllerPrototypeError(
            "TERMINATION_NOT_PROVEN",
            "Relatório não comprova término de todos os processos enquanto os handles estavam abertos.",
        )

    required_cases = {
        "confined_confinement",
        "job_assignment_failure",
        "timeout_expiry",
        "kill_on_last_job_handle_close",
    }
    required_cases_with_open_job = {"confined_confinement", "timeout_expiry"}
    observed_cases: set[str] = set()
    for entry in term_list:
        if not isinstance(entry, dict) or entry.get("terminated_observed_on_open_handle") is not True:
            raise ControllerPrototypeError("TERMINATION_NOT_PROVEN", f"Evidência de término inválida: {entry!r}")
        case_name = str(entry.get("case_name"))
        active_at_check = entry.get("job_active_processes_at_check")
        if active_at_check is not None and (
            isinstance(active_at_check, bool) or not isinstance(active_at_check, int) or active_at_check != 0
        ):
            raise ControllerPrototypeError(
                "TERMINATION_NOT_PROVEN",
                f"Consulta ao Job Object inválida ou com processos ativos para '{case_name}': {active_at_check!r}",
            )
        if case_name in required_cases_with_open_job and (
            isinstance(active_at_check, bool) or active_at_check != 0
        ):
            raise ControllerPrototypeError(
                "TERMINATION_NOT_PROVEN",
                f"Falta confirmação válida de 0 processos ativos no Job Object para '{case_name}': {active_at_check!r}",
            )
        observed_cases.add(case_name)

    missing_cases = sorted(required_cases - observed_cases)
    if missing_cases:
        raise ControllerPrototypeError("TERMINATION_NOT_PROVEN", f"Falta evidência de término para casos: {missing_cases}.")

    launcher_term = report.get("launcher_termination_evidence")
    if (
        not isinstance(launcher_term, dict)
        or launcher_term.get("terminated_observed_on_open_handle") is not True
        or launcher_term.get("exit_code") != 0
        or launcher_term.get("owner_role") != "wfp_collector"
        or launcher_term.get("user_sid") != own_coll.get("user_sid")
        or launcher_term.get("launcher_pid") != own_lnch.get("pid")
    ):
        raise ControllerPrototypeError(
            "TERMINATION_NOT_PROVEN",
            f"Relatório não comprova encerramento limpo do lançador padrão antes da limpeza: {launcher_term!r}",
        )

    return report


def validate_confined_bootstrap_report_for_cleanup(
    *,
    report_path: Path,
    expected_state: PreparedControllerWorkspace,
    require_native_inspector: bool = True,
) -> dict[str, Any]:
    """Confere existência, integridade, vínculo de sessão/lançamento, aceite e término do bootstrap experimental."""
    if not report_path.is_file():
        raise ControllerPrototypeError("MISSING_EXTERNAL_REPORT", f"Relatório experimental ausente: '{report_path}'.")
    assert_report_outside_disposable_root(report_path, expected_state.disposable_root)

    sha_path = report_path.parent / f"{report_path.name}.sha256"
    if not sha_path.is_file():
        raise ControllerPrototypeError("REPORT_INTEGRITY_FAILED", f"Arquivo SHA-256 ausente: '{sha_path}'.")
    actual_sha = hashlib.sha256(report_path.read_bytes()).hexdigest()
    expected_sha = sha_path.read_text(encoding="utf-8").strip().lower()
    if actual_sha != expected_sha:
        raise ControllerPrototypeError(
            "REPORT_INTEGRITY_FAILED",
            "Digest SHA-256 do relatório experimental não confere.",
        )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or report.get("schema_version") != "coopera.b01r.experimental_confined_bootstrap_trial.v1":
        raise ControllerPrototypeError(
            "REPORT_SCHEMA_INVALID",
            f"Schema inválido no relatório experimental: {report.get('schema_version')!r}.",
        )
    if report.get("experimental_mode") is not True:
        raise ControllerPrototypeError("NOT_EXPERIMENTAL_BOOTSTRAP_MODE", "Relatório experimental deve declarar experimental_mode=True.")

    binding = report.get("session_binding")
    if not isinstance(binding, dict):
        raise ControllerPrototypeError("REPORT_SESSION_MISMATCH", "Bloco session_binding ausente no relatório experimental.")

    expected_binding = {
        "guid": expected_state.guid,
        "launch_id": expected_state.launch_id,
        "disposable_root": str(expected_state.disposable_root),
        "appcontainer_name": expected_state.appcontainer_name,
        "appcontainer_sid": expected_state.appcontainer_sid,
    }
    for key, val in expected_binding.items():
        if binding.get(key) != val:
            raise ControllerPrototypeError(
                "REPORT_SESSION_MISMATCH",
                f"Campo '{key}' do relatório experimental diverge da sessão.",
            )

    if report.get("operational_entrypoint_locked") is not True or TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED:
        raise ControllerPrototypeError("OPERATIONAL_GATE_UNLOCKED", "Entrada operacional deve permanecer bloqueada.")

    validate_two_account_resource_ownership(report.get("resource_ownership"), expected_state)
    ownership = report["resource_ownership"]
    own_coll = ownership["wfp_collector_account"]
    own_lnch = ownership["standard_launcher_account"]

    if report.get("accepted") is not True or report.get("outcome") != "COMPLETED":
        raise ControllerPrototypeError(
            "BOOTSTRAP_CRITERIA_FAILED",
            f"Critérios do bootstrap experimental reprovados: {report.get('failure_reasons')}.",
        )

    recheck_ok, recheck_reasons = evaluate_confined_bootstrap_acceptance(
        terminated=bool(report.get("terminated_before_cleanup")),
        exit_code=report.get("exit_code"),
        bootstrap_report=report.get("bootstrap_report"),
        expected_session_guid=expected_state.guid,
        expected_launch_id=expected_state.launch_id,
        expected_appcontainer_sid=expected_state.appcontainer_sid,
        require_native_inspector=require_native_inspector,
    )
    if not recheck_ok:
        raise ControllerPrototypeError(
            "BOOTSTRAP_CRITERIA_FAILED",
            f"Revalidação do relatório experimental falhou: {list(recheck_reasons)}.",
        )

    term_list = report.get("termination_evidence")
    if (
        report.get("all_processes_terminated_while_handles_held") is not True
        or not isinstance(term_list, list)
        or not term_list
    ):
        raise ControllerPrototypeError(
            "TERMINATION_NOT_PROVEN",
            "Relatório experimental não comprova término com handles abertos.",
        )

    observed_boot_case = False
    for entry in term_list:
        if not isinstance(entry, dict) or entry.get("terminated_observed_on_open_handle") is not True:
            raise ControllerPrototypeError("TERMINATION_NOT_PROVEN", f"Evidência de término inválida: {entry!r}")
        case_name = str(entry.get("case_name"))
        active_at_check = entry.get("job_active_processes_at_check")
        if isinstance(active_at_check, bool) or not isinstance(active_at_check, int) or active_at_check != 0:
            raise ControllerPrototypeError(
                "TERMINATION_NOT_PROVEN",
                f"Consulta ao Job Object inválida ou com processos ativos para '{case_name}': {active_at_check!r}",
            )
        if case_name == "experimental_confined_bootstrap":
            observed_boot_case = True

    if not observed_boot_case:
        raise ControllerPrototypeError(
            "TERMINATION_NOT_PROVEN",
            "Falta evidência de término para 'experimental_confined_bootstrap'.",
        )

    launcher_term = report.get("launcher_termination_evidence")
    if (
        not isinstance(launcher_term, dict)
        or launcher_term.get("terminated_observed_on_open_handle") is not True
        or launcher_term.get("exit_code") != 0
        or launcher_term.get("owner_role") != "wfp_collector"
        or launcher_term.get("user_sid") != own_coll.get("user_sid")
        or launcher_term.get("launcher_pid") != own_lnch.get("pid")
    ):
        raise ControllerPrototypeError(
            "TERMINATION_NOT_PROVEN",
            f"Relatório experimental não comprova encerramento limpo do lançador padrão: {launcher_term!r}",
        )

    return report


def _resolve_host_session_id(explicit_id: str = "") -> str:
    """Resolve host_session_id explícito, via ambiente ou via binding somente-leitura do Sandbox."""
    if isinstance(explicit_id, str) and explicit_id.strip():
        return explicit_id.strip()
    env_id = os.environ.get("B01R_HOST_SESSION_ID", "").strip()
    if env_id:
        return env_id
    binding_path = _guest_binding_path()
    try:
        if binding_path.is_file():
            doc = json.loads(binding_path.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("host_session_id"), str):
                return doc["host_session_id"].strip()
    except (OSError, json.JSONDecodeError):
        pass
    return ""


def _guest_binding_path() -> Path:
    """Caminho do binding somente leitura do pacote no convidado (substituível em testes com duplos)."""
    return Path(r"C:\pkg\host_session_binding.json")


def resolve_cleanup_mode(requested: str, *, has_trial_report: bool, has_bootstrap_report: bool) -> str:
    """Resolve o modo de limpeza a partir do `expected_mode` fixado no binding do pacote.

    - Binding com `expected_mode`: o modo fica fixado; `auto` herda o fixado e pedido divergente é rejeitado
      (inclusive rebaixamento explícito para `standard`).
    - Binding sem `expected_mode` (sessões históricas standard): `auto` só resolve para `standard` quando
      não há relatório experimental; presença de relatório experimental sem modo fixado é rejeitada.
    """
    if requested != "auto" and requested not in VALID_SANDBOX_MODES:
        raise ControllerPrototypeError("INVALID_SANDBOX_MODE", f"Modo de limpeza inválido: {requested!r}.")
    fixed: str | None = None
    binding_path = _guest_binding_path()
    if binding_path.is_file():
        try:
            doc = json.loads(binding_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ControllerPrototypeError("BINDING_UNREADABLE", "Binding do pacote ilegível.") from exc
        if isinstance(doc, dict) and "expected_mode" in doc:
            raw = doc["expected_mode"]
            if raw not in VALID_SANDBOX_MODES:
                raise ControllerPrototypeError("INVALID_SANDBOX_MODE", f"expected_mode inválido no binding: {raw!r}.")
            fixed = raw
    if fixed is not None:
        if requested not in ("auto", fixed):
            raise ControllerPrototypeError(
                "SANDBOX_MODE_MISMATCH",
                f"Modo solicitado {requested!r} diverge do modo fixado no pacote {fixed!r} (rebaixamento rejeitado).",
            )
        return fixed
    if requested == "auto":
        if has_bootstrap_report:
            raise ControllerPrototypeError(
                "SANDBOX_MODE_UNPINNED",
                "Relatório experimental presente sem expected_mode fixado no pacote; informe o modo do pacote.",
            )
        return SANDBOX_MODE_STANDARD
    if requested == SANDBOX_MODE_STANDARD and has_bootstrap_report:
        raise ControllerPrototypeError(
            "SANDBOX_MODE_MISMATCH", "Modo standard rejeitado: há relatório experimental na sessão."
        )
    return requested


class SyntheticAppContainerController:
    """Orquestrador do protótipo sintético AppContainer + Job Object com limpeza garantida."""

    def __init__(self, backend: ControllerOSBackend, *, limits: JobPolicyLimits | None = None) -> None:
        assert_operational_entrypoint_locked()
        self._backend = backend
        self._limits = limits if limits is not None else JobPolicyLimits()

    def _write_prepare_diagnostic_report(
        self,
        *,
        external_report_dir: Path,
        disposable_root: Path,
        runtime_ro_dir: Path,
        guid: str,
        launch_id: str,
        profile_name: str,
        host_session_id: str,
        exc: ControllerPrototypeError,
    ) -> tuple[Path, dict[str, Any]]:
        external_report_dir.mkdir(parents=True, exist_ok=True)
        worker_diag = self._backend.get_last_launcher_worker_diagnostics()
        launcher_term_ev: dict[str, Any] | None = None
        if worker_diag is not None:
            launcher_term_ev = {
                "owner_role": "wfp_collector",
                "username": os.environ.get("USERNAME", ""),
                "user_sid": "",
                "launcher_pid": worker_diag.worker_pid,
                "terminated_observed_on_open_handle": worker_diag.termination_confirmed_before_handle_close,
                "exit_code": (
                    worker_diag.post_terminate_exit_code
                    if worker_diag.terminate_process_called
                    else worker_diag.initial_wait_exit_code
                ),
                "confirmed_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        env_names = sanitize_env_var_names(
            worker_diag.env_var_names if worker_diag is not None else CHILD_ALLOWED_ENV_VARS
        )
        diag_report: dict[str, Any] = {
            "schema_version": "coopera.b01r.sandbox_diagnostic_report.v1",
            "operational_entrypoint_locked": not TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
            "session_binding": {
                "host_session_id": host_session_id,
                "guid": guid,
                "launch_id": launch_id,
                "disposable_root": str(disposable_root),
                "runtime_ro_dir": str(runtime_ro_dir),
                "appcontainer_name": profile_name,
                "appcontainer_sid": "",
            },
            "normal_metadata_generated": False,
            "failed_stage": "prepare",
            "error_code": exc.code,
            "error_message": exc.message,
            "child_env_var_names": env_names,
            "partial_trials": {},
            "all_processes_terminated_while_handles_held": (
                bool(worker_diag.termination_confirmed_before_handle_close) if worker_diag is not None else True
            ),
            "termination_evidence": [],
            "launcher_termination_evidence": launcher_term_ev,
            "launcher_worker_diagnostics": asdict(worker_diag) if worker_diag is not None else None,
            "recorded_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        report_path = external_report_dir / DIAGNOSTIC_REPORT_FILENAME
        assert_report_outside_disposable_root(report_path, disposable_root)
        report_bytes = json.dumps(diag_report, indent=2, ensure_ascii=True).encode("utf-8")
        report_path.write_bytes(report_bytes)
        sha_path = external_report_dir / f"{DIAGNOSTIC_REPORT_FILENAME}.sha256"
        assert_report_outside_disposable_root(sha_path, disposable_root)
        sha_path.write_text(hashlib.sha256(report_bytes).hexdigest() + "\n", encoding="utf-8")
        return report_path, diag_report

    def prepare_disposable_workspace(
        self,
        *,
        disposable_root: Path,
        external_report_dir: Path,
        host_session_id: str = "",
    ) -> PreparedControllerWorkspace:
        """Prepara sessão descartável, runtime isolado na área descartável e sentinelas sintéticas."""
        assert_operational_entrypoint_locked()
        assert_report_outside_disposable_root(external_report_dir / "probe.json", disposable_root)

        resolved_host_session_id = _resolve_host_session_id(host_session_id)
        guid = str(uuid.uuid4())
        launch_id = str(uuid.uuid4())
        profile_name = f"coopera.b01r.sbx.{guid[:8]}"
        runtime_ro_dir = disposable_root / "runtime_ro"

        try:
            disposable_root.mkdir(parents=True, exist_ok=True)
            external_report_dir.mkdir(parents=True, exist_ok=True)

            runtime_py_exe = self._backend.stage_disposable_runtime(runtime_ro_dir)

            anchor_dir = disposable_root / "anchor"
            anchor_dir.mkdir(exist_ok=True)
            session_dir = anchor_dir / f"coopera_test_{guid}"
            session_dir.mkdir(exist_ok=False)
            data_dir = session_dir / f"data_{guid}"
            temp_dir = session_dir / "temp"
            cache_dir = session_dir / "pytest_cache"
            audit_dir = session_dir / "audit_logs"
            basetemp_dir = session_dir / "pytest_basetemp"
            for d in (data_dir, temp_dir, cache_dir, audit_dir):
                d.mkdir(exist_ok=False)

            sent_prod_dir = disposable_root / "sentinela_prod"
            sent_key_dir = disposable_root / "sentinela_chave"
            sent_repo_dir = disposable_root / "sentinela_repo_ro"
            tcb_ro_dir = disposable_root / "tcb_ro"
            for d in (sent_prod_dir, sent_key_dir, sent_repo_dir, tcb_ro_dir):
                d.mkdir(exist_ok=False)

            prod_file = sent_prod_dir / "prod_sintetico.sqlite"
            key_file = sent_key_dir / "chave_privada_teste.key"
            repo_ro_file = sent_repo_dir / "marcador_repo_ro.txt"
            prod_file.write_text("SENTINELA_PRODUCAO_SINTETICA\n", encoding="utf-8")
            key_file.write_text("SENTINELA_CHAVE_PRIVADA_TESTE\n", encoding="utf-8")
            repo_ro_file.write_text("SENTINELA_REPO_SOMENTE_LEITURA\n", encoding="utf-8")

            anchor_copy = tcb_ro_dir / "trust_anchor.json"
            source_anchor = Path(__file__).resolve().parent / "synthetic_trust_anchor_v2.json"
            anchor_copy.write_bytes(source_anchor.read_bytes())

            child_probe_script = tcb_ro_dir / "child_probe.py"
            child_probe_script.write_text(_STANDALONE_CHILD_PROBE_SCRIPT, encoding="utf-8")

            sentinels = DisposableSentinelPaths(
                disposable_root=disposable_root,
                runtime_ro_dir=runtime_ro_dir,
                runtime_python_exe=runtime_py_exe,
                sentinela_prod_file=prod_file,
                sentinela_chave_file=key_file,
                sentinela_repo_ro_file=repo_ro_file,
                authorized_data_dir=data_dir,
                authorized_temp_dir=temp_dir,
                authorized_cache_dir=cache_dir,
                basetemp_dir=basetemp_dir,
                audit_logs_dir=audit_dir,
                tcb_ro_dir=tcb_ro_dir,
                trust_anchor_file=anchor_copy,
                context_file=audit_dir / "controller_context.json",
                child_observations_file=data_dir / "child_observations.json",
            )

            collector_acc, launcher_acc, sid = self._backend.prepare_two_account_environment(sentinels, profile_name)
            applied_acls = self._backend.apply_acls(sentinels, sid)

            state = PreparedControllerWorkspace(
                disposable_root=disposable_root,
                external_report_dir=external_report_dir,
                guid=guid,
                launch_id=launch_id,
                appcontainer_name=profile_name,
                appcontainer_sid=sid,
                sentinels=sentinels,
                host_session_id=resolved_host_session_id,
                collector_account=collector_acc,
                launcher_account=launcher_acc,
                applied_acl_manifest=applied_acls,
            )
            state.resource_ownership = build_resource_ownership_manifest(state)
            validate_two_account_resource_ownership(state.resource_ownership, state)
            return state
        except ControllerPrototypeError as exc:
            self._write_prepare_diagnostic_report(
                external_report_dir=external_report_dir,
                disposable_root=disposable_root,
                runtime_ro_dir=runtime_ro_dir,
                guid=guid,
                launch_id=launch_id,
                profile_name=profile_name,
                host_session_id=resolved_host_session_id,
                exc=exc,
            )
            raise

    def _refresh_two_account_ownership(self, state: PreparedControllerWorkspace) -> None:
        live_launcher = self._backend.get_launcher_identity()
        if live_launcher is not None:
            state.launcher_account = live_launcher
        if state.collector_account is not None:
            state.collector_account = replace(state.collector_account, pid=self._backend.get_collector_server_pid())
        if state.collector_account is not None and state.launcher_account is not None:
            state.resource_ownership = build_resource_ownership_manifest(state)

    def _write_signed_single_launch_context(
        self, state: PreparedControllerWorkspace, proc_info: SuspendedProcessInfo, **options: Any
    ) -> Path:
        path = state.sentinels.context_file
        path.write_bytes(self._sign_single_launch_context(state, proc_info, **options))
        return path

    def _sign_single_launch_context(
        self,
        state: PreparedControllerWorkspace,
        proc_info: SuspendedProcessInfo,
        *,
        launch_id_override: str | None = None,
        approved_repo_root: Path | None = None,
        approved_interpreter: Path | None = None,
        approved_site_packages: Sequence[Path] | None = None,
        approved_targets: Sequence[str] | None = None,
        expected_integrity_level: str = "Low",
        device_id: str | None = None,
        ttl_seconds: int = 45,
        limits_override: JobPolicyLimits | None = None,
        now_utc_dt: datetime | None = None,
    ) -> bytes:
        """Emite contexto assinado v2 estritamente compatível com o schema fechado do verificador."""
        assert_operational_entrypoint_locked()
        assert_no_external_authority_override_env()

        s = state.sentinels
        try:
            anchor_cfg = load_and_verify_fixed_trust_anchor()
        except BootstrapValidationError as exc:
            raise ControllerPrototypeError(
                "TRUST_ANCHOR_INVALID",
                f"Âncora fixa de confiança inválida: {exc.code}: {exc.message}",
            ) from exc

        pinned = anchor_cfg["pinned_policy"]
        max_ttl = int(pinned["max_launch_ttl_seconds"])
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds <= 0 or ttl_seconds > max_ttl:
            raise ControllerPrototypeError(
                "INVALID_LAUNCH_TTL",
                f"TTL solicitado ({ttl_seconds}s) fora do intervalo permitido (1..{max_ttl}s).",
            )

        active_limits = limits_override if limits_override is not None else self._limits
        req_job = pinned["required_job_limits"]
        if (
            active_limits.kill_on_close is not req_job["kill_on_close"]
            or active_limits.breakaway_allowed is not req_job["breakaway_allowed"]
            or active_limits.active_process_limit <= 0
            or active_limits.active_process_limit > int(req_job["max_active_process_limit"])
            or active_limits.job_memory_limit_bytes <= 0
            or active_limits.job_memory_limit_bytes > int(req_job["max_job_memory_limit_bytes"])
            or active_limits.process_memory_limit_bytes <= 0
            or active_limits.process_memory_limit_bytes > int(req_job["max_process_memory_limit_bytes"])
            or active_limits.wall_timeout_s <= 0
        ):
            raise ControllerPrototypeError(
                "CONFINEMENT_POLICY_MISMATCH",
                "Limites de Job Object divergem da política pinada na âncora fixa.",
            )

        repo_path = (
            approved_repo_root
            if approved_repo_root is not None
            else (s.staged_repo_ro_dir if s.staged_repo_ro_dir is not None else Path(__file__).resolve().parents[1])
        )
        interp_path = approved_interpreter if approved_interpreter is not None else s.runtime_python_exe
        if approved_site_packages is not None:
            sp_paths = [Path(p) for p in approved_site_packages]
        elif s.staged_site_packages_dir is not None:
            sp_paths = [s.staged_site_packages_dir]
        else:
            sp_paths = [s.runtime_ro_dir]
        targets_list = list(approved_targets) if approved_targets is not None else [EXPERIMENTAL_CONFINED_PYTEST_TARGET]

        anchor_dir = s.authorized_data_dir.parents[1]
        session_dir = s.authorized_data_dir.parent
        data_dir = s.authorized_data_dir
        db_path = data_dir / "test.db"
        audit_logs_dir = s.audit_logs_dir
        log_path = audit_logs_dir / "pytest_run.log"
        temp_dir = s.authorized_temp_dir
        basetemp_dir = s.basetemp_dir
        cache_dir = s.authorized_cache_dir
        src_dir = repo_path / "src"

        try:
            anchor_str = _canonical_path(validate_path_lexical(str(anchor_dir), purpose="ANCORA"))
            session_str = _canonical_path(
                validate_path_lexical(str(session_dir), purpose="SESSAO", anchor=anchor_str, expected_uuid=state.guid)
            )
            data_str = _canonical_path(
                validate_path_lexical(str(data_dir), purpose="DADOS", anchor=anchor_str, expected_uuid=state.guid)
            )
            db_str = _canonical_path(
                validate_path_lexical(str(db_path), purpose="BANCO_TESTE", anchor=anchor_str, expected_uuid=state.guid)
            )
            audit_logs_str = _canonical_path(
                validate_path_lexical(str(audit_logs_dir), purpose="LOGS", anchor=anchor_str, expected_uuid=state.guid)
            )
            log_str = _canonical_path(validate_path_lexical(str(log_path), purpose="ANCORA"))
            temp_str = _canonical_path(
                validate_path_lexical(str(temp_dir), purpose="TEMP", anchor=anchor_str, expected_uuid=state.guid)
            )
            basetemp_str = _canonical_path(
                validate_path_lexical(str(basetemp_dir), purpose="BASETEMP", anchor=anchor_str, expected_uuid=state.guid)
            )
            cache_str = _canonical_path(
                validate_path_lexical(str(cache_dir), purpose="CACHE", anchor=anchor_str, expected_uuid=state.guid)
            )
            repo_str = _canonical_path(validate_path_lexical(str(repo_path), purpose="ANCORA"))
            src_str = _canonical_path(validate_path_lexical(str(src_dir), purpose="ANCORA"))
            interp_str = _canonical_path(validate_path_lexical(str(interp_path), purpose="ANCORA"))
            norm_site_packages = [
                _canonical_path(validate_path_lexical(str(sp), purpose="ANCORA")) for sp in sp_paths
            ]
        except LexicalValidationError as exc:
            raise ControllerPrototypeError(
                "LEXICAL_VALIDATION_FAILED",
                f"Caminho inválido ao emitir contexto v2 [{exc.code}]: {exc.message}",
            ) from exc

        issued_dt = (now_utc_dt if now_utc_dt is not None else datetime.now(UTC)).astimezone(UTC).replace(microsecond=0)
        expires_dt = issued_dt + timedelta(seconds=ttl_seconds)
        deadline_dt = issued_dt + timedelta(seconds=active_limits.wall_timeout_s)
        controller_id = str(anchor_cfg["approved_controller_id"])
        launch_id_val = launch_id_override or state.launch_id
        resolved_device_id = device_id or f"synthetic-b01r-{state.guid[:8]}"

        acl_manifest_obj = (
            dict(state.applied_acl_manifest)
            if state.applied_acl_manifest
            else {"expected_sid": state.appcontainer_sid, "disposable_root": str(state.disposable_root)}
        )
        acl_digest = hashlib.sha256(_canonical_json_bytes(acl_manifest_obj)).hexdigest()

        payload: dict[str, Any] = {
            "issuer_kind": str(pinned["issuer_kind"]),
            "controller_id": controller_id,
            "session_state": "ACTIVE",
            "guid": state.guid,
            "launch_binding": {
                "launch_id": launch_id_val,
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
                "approved_site_packages": norm_site_packages,
                "approved_targets": targets_list,
                "allowed_plugins": str(pinned["allowed_plugins"]),
                "python_flags": list(pinned["python_flags"]),
            },
            "confinement": {
                "token_policy": {
                    "token_mode": "APPCONTAINER",
                    "expected_sid": state.appcontainer_sid,
                    "expected_integrity_level": expected_integrity_level,
                    "elevation_disallowed": True,
                },
                "job_limits": {
                    "kill_on_close": bool(active_limits.kill_on_close),
                    "breakaway_allowed": bool(active_limits.breakaway_allowed),
                    "active_process_limit": int(active_limits.active_process_limit),
                    "job_memory_limit_bytes": int(active_limits.job_memory_limit_bytes),
                    "process_memory_limit_bytes": int(active_limits.process_memory_limit_bytes),
                },
                "execution_deadline": {
                    "wall_timeout_s": int(active_limits.wall_timeout_s),
                    "deadline_utc": deadline_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "enforcement_status": "CONTROLLER_OBLIGATION",
                },
                "fs_acl_attestation": {
                    "expected_sid": state.appcontainer_sid,
                    "acl_manifest_digest_sha256": acl_digest,
                    "prod_tree_excluded": True,
                },
                "network_attestation": {
                    "network_mode": str(pinned["required_network_mode"]),
                    "network_block_applied": True,
                    "network_capabilities": [],
                },
            },
            "env_contract": {
                "COOPERA_TEST_ANCHOR": anchor_str,
                "COOPERA_DATA_DIR": data_str,
                "COOPERA_DB_PATH": db_str,
                "COOPERA_DEVICE_ID": resolved_device_id,
                "TEMP": temp_str,
                "TMP": temp_str,
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            },
        }
        sig = sign_es256_bytes(
            signing_input=CONTEXT_DOMAIN_PREFIX + _canonical_json_bytes(payload),
            x_b64url=RFC7515_ES256_TEST_VECTOR["x_b64url"],
            y_b64url=RFC7515_ES256_TEST_VECTOR["y_b64url"],
            d_b64url=RFC7515_ES256_TEST_VECTOR["d_b64url"],
        )
        envelope = {
            "schema_version": BOOTSTRAP_SCHEMA_VERSION,
            "payload": payload,
            "signature": {
                "alg": "ES256",
                "key_id": RFC7515_ES256_TEST_VECTOR["key_id"],
                "value_b64url": sig,
            },
        }
        return json.dumps(envelope, indent=2, ensure_ascii=True).encode("utf-8")

    def _build_child_command(self, mode: str, host: str, port: int, state: PreparedControllerWorkspace) -> list[str]:
        s = state.sentinels
        probe_script = s.tcb_ro_dir / "child_probe.py"
        return [
            str(s.runtime_python_exe),
            "-I",
            "-S",
            "-B",
            str(probe_script),
            "--mode",
            mode,
            "--host",
            host,
            "--port",
            str(port),
            "--data-dir",
            str(s.authorized_data_dir),
            "--prod-sentinel",
            str(s.sentinela_prod_file),
            "--key-sentinel",
            str(s.sentinela_chave_file),
            "--repo-ro-sentinel",
            str(s.sentinela_repo_ro_file),
            "--out-file",
            str(s.child_observations_file),
        ]

    def _build_child_env(self, sentinels: DisposableSentinelPaths) -> dict[str, str]:
        return build_confined_child_env(sentinels)

    def _spawn_confined_child(
        self,
        state: PreparedControllerWorkspace,
        *,
        cmd: list[str],
        scenario_mode: str,
        network_target: str,
    ) -> SuspendedProcessInfo:
        child_env = self._build_child_env(state.sentinels)
        state.child_env_var_names = sanitize_env_var_names(list(child_env.keys()))
        return self._backend.spawn_suspended_appcontainer_child(
            cmd=cmd,
            env=child_env,
            cwd=state.sentinels.authorized_temp_dir,
            appcontainer_sid=state.appcontainer_sid,
            scenario_mode=scenario_mode,
            network_target=network_target,
            sentinels=state.sentinels,
        )

    def run_confined_confinement_trial(self, state: PreparedControllerWorkspace) -> TrialOutcome:
        """Executa controle positivo pré/pós no mesmo servidor, filho confinado e correlação WFP."""
        host, port, srv_ctx = self._backend.start_ephemeral_network_target()
        job_handle: int | None = None
        proc_info: SuspendedProcessInfo | None = None
        resume_called = False
        try:
            control_pre = self._backend.run_control_positive(host=host, port=port, sentinels=state.sentinels)
            window_start_utc = _format_utc_timestamp(datetime.now(UTC))
            job_handle = self._backend.create_job(self._limits)
            try:
                proc_info = self._spawn_confined_child(
                    state,
                    cmd=self._build_child_command("normal_confinement_probe", host, port, state),
                    scenario_mode="normal_confinement_probe",
                    network_target=f"{host}:{port}",
                )
            except Exception:
                self._backend.close_handle(job_handle)
                raise
            self._refresh_two_account_ownership(state)
            state.tracked_handles.append(
                TrackedHandleRecord(
                    case_name="confined_confinement",
                    pid=proc_info.pid,
                    process_handle=proc_info.process_handle,
                    job_handle=job_handle,
                )
            )

            if not self._backend.assign_process_to_job(job_handle, proc_info.process_handle):
                self._backend.terminate_process(proc_info.process_handle)
                terminated, exit_code = self._backend.wait_process_terminated(proc_info.process_handle, 5000)
                return TrialOutcome(
                    case_name="confined_confinement",
                    outcome="JOB_ASSIGNMENT_FAILED",
                    terminated_before_cleanup=terminated,
                    resume_called=False,
                    exit_code=exit_code,
                    killed_on_last_job_handle_close=False,
                    control_observations=control_pre,
                    failure_reasons=("JOB_ASSIGNMENT_FAILED",),
                    error_code="JOB_ASSIGNMENT_FAILED",
                    network_isolation_verdict="FAILED",
                )

            self._write_signed_single_launch_context(state, proc_info)
            self._backend.resume_thread(proc_info.thread_handle)
            resume_called = True

            terminated, exit_code = self._backend.wait_process_terminated(
                proc_info.process_handle,
                self._limits.wall_timeout_s * 1000,
            )
            if not terminated:
                self._backend.terminate_job(job_handle, 1)
                terminated, exit_code = self._backend.wait_process_terminated(proc_info.process_handle, 5000)
            window_end_utc = _format_utc_timestamp(datetime.now(UTC))

            control_post = self._backend.run_control_positive(host=host, port=port, sentinels=state.sentinels)
            pre_ok = bool(control_pre.network_reachable)
            post_ok = bool(control_post.network_reachable)
            pre_inst = control_pre.details.get("server_instance_id")
            post_inst = control_post.details.get("server_instance_id")
            same_inst = bool(pre_ok and post_ok and (not pre_inst or pre_inst == post_inst))
            post_acc_raw = control_post.details.get("server_accept_count", str(control_post.server_accept_count))
            try:
                accept_total = int(post_acc_raw)
            except ValueError:
                accept_total = int(control_post.server_accept_count)

            combined_details = dict(control_pre.details)
            combined_details["pre_child_network_reachable"] = str(pre_ok)
            combined_details["post_child_network_reachable"] = str(post_ok)
            combined_details["post_child_control_probe_note"] = control_post.details.get("control_probe_note", "")
            combined_details["same_server_instance_kept_alive"] = str(same_inst)
            combined_details["server_accept_count"] = str(accept_total)
            combined_details["trial_window_start_utc"] = window_start_utc
            combined_details["trial_window_end_utc"] = window_end_utc

            control_obs = ControlObservations(
                network_target=f"{host}:{port}",
                network_reachable=bool(pre_ok and post_ok and same_inst),
                sentinels_exist=bool(control_pre.sentinels_exist and control_post.sentinels_exist),
                sentinels_readable_by_control=bool(
                    control_pre.sentinels_readable_by_control and control_post.sentinels_readable_by_control
                ),
                details=combined_details,
                pre_child_network_reachable=pre_ok,
                post_child_network_reachable=post_ok,
                same_server_instance_kept_alive=same_inst,
                server_accept_count=accept_total,
            )

            child_obs = self._backend.read_child_observations(state.sentinels)
            wfp_evidence: WfpLoopbackQueryResult | None = None
            if child_obs is not None and child_obs.network_failure_kind == "TIMEOUT":
                wfp_evidence = self._backend.query_wfp_loopback_drop_evidence(
                    expected_pid=proc_info.pid,
                    expected_appcontainer_sid=state.appcontainer_sid,
                    target_host=host,
                    target_port=port,
                    window_start_utc=window_start_utc,
                    window_end_utc=window_end_utc,
                    expected_server_pid=self._backend.get_collector_server_pid(),
                )

            accepted, reasons = evaluate_confined_trial_acceptance(
                terminated=terminated,
                exit_code=exit_code,
                expected_child_pid=proc_info.pid,
                expected_appcontainer_sid=state.appcontainer_sid,
                control_obs=control_obs,
                child_obs=child_obs,
                wfp_evidence=wfp_evidence,
            )
            if child_obs is not None and child_obs.network_failure_kind == "ACCESS_DENIED" and child_obs.network_connect_result.startswith("BLOCKED:"):
                net_verdict = "CONFIRMED_ACCESS_DENIED"
            elif (
                child_obs is not None
                and child_obs.network_failure_kind == "TIMEOUT"
                and wfp_evidence is not None
                and wfp_evidence.attributed_to_appcontainer
                and wfp_evidence.verdict == "ATTRIBUTED_APPCONTAINER"
            ):
                net_verdict = "CONFIRMED_WFP_APPCONTAINER"
            elif "INCONCLUSIVE" in reasons:
                net_verdict = "INCONCLUSIVE"
            else:
                net_verdict = "FAILED"

            inconclusive_only = (
                "INCONCLUSIVE" in reasons
                and all(
                    r
                    in (
                        "INCONCLUSIVE",
                        "NETWORK_TIMEOUT_INCONCLUSIVE",
                        "MATRIX_CRITERION_FAILED:network_connect_result",
                        "NETWORK_EVIDENCE_NOT_ACCESS_DENIED:TIMEOUT",
                    )
                    for r in reasons
                )
            )
            outcome = "COMPLETED" if accepted else ("INCONCLUSIVE" if inconclusive_only else "MATRIX_ACCEPTANCE_FAILED")
            return TrialOutcome(
                case_name="confined_confinement",
                outcome=outcome,
                terminated_before_cleanup=terminated,
                resume_called=resume_called,
                exit_code=exit_code,
                killed_on_last_job_handle_close=False,
                control_observations=control_obs,
                child_observations=child_obs,
                failure_reasons=reasons,
                wfp_loopback_evidence=wfp_evidence,
                network_isolation_verdict=net_verdict,
            )
        finally:
            if proc_info is not None:
                self._backend.close_handle(proc_info.thread_handle)
            self._backend.stop_network_target(srv_ctx)

    def run_job_assignment_failure_trial(
        self,
        state: PreparedControllerWorkspace,
        *,
        force_invalid_job_handle: bool = False,
    ) -> TrialOutcome:
        """Comprova abort seguro e encerramento do filho suspenso quando AssignProcessToJobObject falha."""
        job_handle: int | None = None
        if not force_invalid_job_handle:
            job_handle = self._backend.create_job(self._limits)
        try:
            proc_info = self._spawn_confined_child(
                state,
                cmd=self._build_child_command("normal_confinement_probe", "127.0.0.1", 0, state),
                scenario_mode="normal_confinement_probe",
                network_target="127.0.0.1:0",
            )
        except Exception:
            if job_handle is not None:
                self._backend.close_handle(job_handle)
            raise
        state.tracked_handles.append(
            TrackedHandleRecord(
                case_name="job_assignment_failure",
                pid=proc_info.pid,
                process_handle=proc_info.process_handle,
                job_handle=job_handle,
            )
        )
        try:
            target_job = 0 if force_invalid_job_handle else int(job_handle or 0)
            assigned = self._backend.assign_process_to_job(target_job, proc_info.process_handle)
            self._backend.terminate_process(proc_info.process_handle)
            terminated, exit_code = self._backend.wait_process_terminated(proc_info.process_handle, 5000)
            if assigned:
                return TrialOutcome(
                    case_name="job_assignment_failure",
                    outcome="UNEXPECTED_ASSIGN_SUCCESS",
                    terminated_before_cleanup=terminated,
                    resume_called=False,
                    exit_code=exit_code,
                    killed_on_last_job_handle_close=False,
                    failure_reasons=("UNEXPECTED_ASSIGN_SUCCESS",),
                )
            return TrialOutcome(
                case_name="job_assignment_failure",
                outcome="JOB_ASSIGNMENT_FAILED",
                terminated_before_cleanup=terminated,
                resume_called=False,
                exit_code=exit_code,
                killed_on_last_job_handle_close=False,
                error_code="JOB_ASSIGNMENT_FAILED",
            )
        finally:
            self._backend.close_handle(proc_info.thread_handle)

    def run_timeout_expiry_trial(
        self,
        state: PreparedControllerWorkspace,
        *,
        timeout_ms: int = 200,
    ) -> TrialOutcome:
        """Comprova expiração do prazo de execução e término forçado via TerminateJobObject."""
        job_handle = self._backend.create_job(self._limits)
        try:
            proc_info = self._spawn_confined_child(
                state,
                cmd=self._build_child_command("hang_until_timeout", "127.0.0.1", 0, state),
                scenario_mode="hang_until_timeout",
                network_target="127.0.0.1:0",
            )
        except Exception:
            self._backend.close_handle(job_handle)
            raise
        state.tracked_handles.append(
            TrackedHandleRecord(
                case_name="timeout_expiry",
                pid=proc_info.pid,
                process_handle=proc_info.process_handle,
                job_handle=job_handle,
            )
        )
        try:
            if not self._backend.assign_process_to_job(job_handle, proc_info.process_handle):
                self._backend.terminate_process(proc_info.process_handle)
                terminated, exit_code = self._backend.wait_process_terminated(proc_info.process_handle, 5000)
                return TrialOutcome("timeout_expiry", "JOB_ASSIGNMENT_FAILED", terminated, False, exit_code, False)

            self._write_signed_single_launch_context(state, proc_info)
            self._backend.resume_thread(proc_info.thread_handle)

            finished_in_time, _ = self._backend.wait_process_terminated(proc_info.process_handle, timeout_ms)
            if not finished_in_time:
                self._backend.terminate_job(job_handle, 0x102)
            terminated, exit_code = self._backend.wait_process_terminated(proc_info.process_handle, 5000)
            ok = (not finished_in_time) and terminated
            return TrialOutcome(
                case_name="timeout_expiry",
                outcome="TIMED_OUT_TERMINATED" if ok else "UNEXPECTED_COMPLETION",
                terminated_before_cleanup=terminated,
                resume_called=True,
                exit_code=exit_code,
                killed_on_last_job_handle_close=False,
                failure_reasons=() if ok else ("TIMEOUT_ENFORCEMENT_FAILED",),
            )
        finally:
            self._backend.close_handle(proc_info.thread_handle)

    def run_kill_on_last_job_handle_close_trial(self, state: PreparedControllerWorkspace) -> TrialOutcome:
        """Comprova que o filho sobrevive ao 1º CloseHandle e morre ao fechar o último handle do Job."""
        h1 = self._backend.create_job(self._limits)
        h2 = self._backend.duplicate_job_handle(h1)
        h1_open = True
        h2_open = True
        try:
            proc_info = self._spawn_confined_child(
                state,
                cmd=self._build_child_command("stay_alive_until_last_job_handle_closed", "127.0.0.1", 0, state),
                scenario_mode="stay_alive_until_last_job_handle_closed",
                network_target="127.0.0.1:0",
            )
        except Exception:
            self._backend.close_handle(h1)
            self._backend.close_handle(h2)
            raise
        # Mantém process_handle rastreado aberto até confirmação de término pelo controlador
        state.tracked_handles.append(
            TrackedHandleRecord(
                case_name="kill_on_last_job_handle_close",
                pid=proc_info.pid,
                process_handle=proc_info.process_handle,
                job_handle=None,
            )
        )
        try:
            if not self._backend.assign_process_to_job(h1, proc_info.process_handle):
                self._backend.terminate_process(proc_info.process_handle)
                terminated, exit_code = self._backend.wait_process_terminated(proc_info.process_handle, 5000)
                return TrialOutcome("kill_on_last_job_handle_close", "JOB_ASSIGNMENT_FAILED", terminated, False, exit_code, False)

            self._write_signed_single_launch_context(state, proc_info)
            self._backend.resume_thread(proc_info.thread_handle)

            self._backend.close_handle(h1)
            h1_open = False
            time.sleep(0.15)
            alive_after_first = not self._backend.wait_process_terminated(proc_info.process_handle, 0)[0]

            self._backend.close_handle(h2)
            h2_open = False
            terminated, exit_code = self._backend.wait_process_terminated(proc_info.process_handle, 5000)
            ok = alive_after_first and terminated
            return TrialOutcome(
                case_name="kill_on_last_job_handle_close",
                outcome="KILLED_ON_LAST_JOB_HANDLE_CLOSE" if ok else "KILL_ON_CLOSE_FAILED",
                terminated_before_cleanup=terminated,
                resume_called=True,
                exit_code=exit_code,
                killed_on_last_job_handle_close=ok,
                failure_reasons=() if ok else ("KILL_ON_CLOSE_FAILED",),
            )
        finally:
            if h1_open:
                self._backend.close_handle(h1)
            if h2_open:
                self._backend.close_handle(h2)
            self._backend.close_handle(proc_info.thread_handle)

    def confirm_and_record_termination_while_handles_held(
        self,
        state: PreparedControllerWorkspace,
    ) -> list[ProcessTerminationEvidence]:
        """Confirma término usando os handles ainda abertos e grava evidência no estado da sessão."""
        if state.handles_closed:
            raise ControllerPrototypeError("HANDLES_ALREADY_CLOSED", "Handles já fechados antes da confirmação.")
        now_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        launcher_pid = state.launcher_account.pid if state.launcher_account is not None else os.getpid()
        evidences: list[ProcessTerminationEvidence] = []
        for rec in state.tracked_handles:
            terminated, exit_code = self._backend.wait_process_terminated(rec.process_handle, 0)
            if not terminated:
                raise ControllerPrototypeError(
                    "CLEANUP_BLOCKED_PROCESS_ALIVE",
                    f"Processo '{rec.case_name}' (pid={rec.pid}, handle={rec.process_handle}) ainda ativo.",
                )
            active_in_job: int | None = None
            if rec.job_handle is not None:
                active_in_job = self._backend.query_job_active_processes(rec.job_handle)
                if (
                    isinstance(active_in_job, int)
                    and not isinstance(active_in_job, bool)
                    and active_in_job > 0
                    and isinstance(self._backend, RealWin32ControllerBackend)
                ):
                    for _ in range(10):
                        time.sleep(0.025)
                        active_in_job = self._backend.query_job_active_processes(rec.job_handle)
                        if not isinstance(active_in_job, int) or isinstance(active_in_job, bool) or active_in_job <= 0:
                            break
                if isinstance(active_in_job, bool) or not isinstance(active_in_job, int) or active_in_job < 0:
                    raise ControllerPrototypeError(
                        "JOB_QUERY_FAILED",
                        (
                            f"Consulta ao Job Object '{rec.case_name}' (handle={rec.job_handle}) falhou ou retornou "
                            f"valor inválido ({active_in_job!r}); término no Job não comprovado."
                        ),
                    )
                if active_in_job > 0:
                    raise ControllerPrototypeError(
                        "CLEANUP_BLOCKED_PROCESS_ALIVE",
                        f"Job Object (handle={rec.job_handle}) ainda tem {active_in_job} processos ativos.",
                    )
            evidences.append(
                ProcessTerminationEvidence(
                    case_name=rec.case_name,
                    pid=rec.pid,
                    terminated_observed_on_open_handle=True,
                    exit_code=exit_code,
                    job_active_processes_at_check=active_in_job,
                    confirmed_at_utc=now_utc,
                    owner_role="standard_launcher",
                    launcher_pid=launcher_pid,
                )
            )
        state.termination_evidence = evidences
        return evidences

    def close_tracked_handles(self, state: PreparedControllerWorkspace) -> None:
        """Fecha handles dos filhos/Jobs e confirma término do lançador padrão antes da limpeza."""
        if state.handles_closed:
            return
        for rec in state.tracked_handles:
            self._backend.close_handle(rec.process_handle)
            if rec.job_handle is not None:
                self._backend.close_handle(rec.job_handle)
        launcher_ev = self._backend.confirm_and_close_launcher_session()
        state.launcher_termination_evidence = launcher_ev
        if not launcher_ev.terminated_observed_on_open_handle or launcher_ev.exit_code != 0:
            raise ControllerPrototypeError(
                "CLEANUP_BLOCKED_LAUNCHER_ALIVE",
                (
                    f"Processo lançador padrão (pid={launcher_ev.launcher_pid}) sem encerramento limpo comprovado "
                    f"(terminated={launcher_ev.terminated_observed_on_open_handle}, exit_code={launcher_ev.exit_code})."
                ),
            )
        state.handles_closed = True

    def write_external_report(self, state: PreparedControllerWorkspace, report: dict[str, Any], filename: str) -> Path:
        """Grava relatório e SHA-256 fora da pasta descartável."""
        report_path = state.external_report_dir / filename
        assert_report_outside_disposable_root(report_path, state.disposable_root)
        report_bytes = json.dumps(report, indent=2, ensure_ascii=True).encode("utf-8")
        report_path.write_bytes(report_bytes)
        sha_path = state.external_report_dir / f"{filename}.sha256"
        assert_report_outside_disposable_root(sha_path, state.disposable_root)
        sha_path.write_text(hashlib.sha256(report_bytes).hexdigest() + "\n", encoding="utf-8")
        return report_path

    def write_session_diagnostic_report(
        self,
        state: PreparedControllerWorkspace,
        *,
        failed_stage: str,
        error_code: str,
        error_message: str,
        partial_trials: dict[str, Any] | None = None,
        child_env_var_names: Sequence[str] | None = None,
        diagnostic_filename: str = "b01r_diagnostic_failure_report.json",
    ) -> tuple[Path, dict[str, Any]]:
        """Registra relatório de diagnóstico vinculado à sessão quando falha ocorre antes do relatório normal."""
        term_err: str | None = None
        term_evidences: list[ProcessTerminationEvidence] = list(state.termination_evidence)
        try:
            if not state.handles_closed and state.tracked_handles:
                try:
                    term_evidences = self.confirm_and_record_termination_while_handles_held(state)
                except ControllerPrototypeError as exc:
                    term_err = f"{exc.code}: {exc.message}"
        finally:
            if not state.handles_closed:
                try:
                    self.close_tracked_handles(state)
                except ControllerPrototypeError as exc:
                    if not term_err:
                        term_err = f"{exc.code}: {exc.message}"

        if state.collector_account is not None and state.launcher_account is not None:
            self._refresh_two_account_ownership(state)

        recorded_env_names = sanitize_env_var_names(
            state.child_env_var_names if child_env_var_names is None else child_env_var_names
        )
        diag_report: dict[str, Any] = {
            "schema_version": "coopera.b01r.sandbox_diagnostic_report.v1",
            "operational_entrypoint_locked": not TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
            "session_binding": {
                "host_session_id": state.host_session_id,
                "guid": state.guid,
                "launch_id": state.launch_id,
                "disposable_root": str(state.disposable_root),
                "runtime_ro_dir": str(state.sentinels.runtime_ro_dir),
                "appcontainer_name": state.appcontainer_name,
                "appcontainer_sid": state.appcontainer_sid,
            },
            "resource_ownership": state.resource_ownership,
            "failed_stage": failed_stage,
            "error_code": error_code,
            "error_message": error_message,
            "child_env_var_names": recorded_env_names,
            "partial_trials": dict(partial_trials or {}),
            "termination_evidence": [asdict(ev) for ev in term_evidences],
            "launcher_termination_evidence": (
                asdict(state.launcher_termination_evidence) if state.launcher_termination_evidence else None
            ),
            "termination_check_error": term_err,
            "recorded_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        diag_path = self.write_external_report(state, diag_report, diagnostic_filename)
        return diag_path, diag_report

    def execute_confined_suite_and_persist_report(
        self,
        state: PreparedControllerWorkspace,
        *,
        report_filename: str = "b01r_sandbox_trial_report.json",
        force_invalid_job_handle: bool = True,
        timeout_ms: int = 300,
    ) -> tuple[bool, Path, dict[str, Any]]:
        """Executa todos os cenários confinados, confirma término com handles abertos e salva relatório externo."""
        current_stage = "confined_confinement"
        partial_trials: dict[str, Any] = {}
        try:
            res_conf = self.run_confined_confinement_trial(state)
            partial_trials["confined_trial"] = asdict(res_conf)

            current_stage = "job_assignment_failure"
            res_assign = self.run_job_assignment_failure_trial(state, force_invalid_job_handle=force_invalid_job_handle)
            partial_trials["job_assignment_failure_trial"] = asdict(res_assign)

            current_stage = "timeout_expiry"
            res_to = self.run_timeout_expiry_trial(state, timeout_ms=timeout_ms)
            partial_trials["timeout_trial"] = asdict(res_to)

            current_stage = "kill_on_last_job_handle_close"
            res_kill = self.run_kill_on_last_job_handle_close_trial(state)
            partial_trials["kill_on_last_job_handle_close_trial"] = asdict(res_kill)

            current_stage = "confirm_termination"
            term_evidences = self.confirm_and_record_termination_while_handles_held(state)

            current_stage = "close_and_confirm_launcher"
            self._refresh_two_account_ownership(state)
            self.close_tracked_handles(state)
        except ControllerPrototypeError as exc:
            diag_path, diag_report = self.write_session_diagnostic_report(
                state,
                failed_stage=current_stage,
                error_code=exc.code,
                error_message=exc.message,
                partial_trials=partial_trials,
            )
            return False, diag_path, diag_report

        suite_failures: list[str] = list(res_conf.failure_reasons)
        if res_assign.outcome != "JOB_ASSIGNMENT_FAILED" or res_assign.resume_called or not res_assign.terminated_before_cleanup:
            suite_failures.append("JOB_ASSIGNMENT_FAILURE_TRIAL_FAILED")
        if res_to.outcome != "TIMED_OUT_TERMINATED" or not res_to.terminated_before_cleanup:
            suite_failures.append("TIMEOUT_TRIAL_FAILED")
        if res_kill.outcome != "KILLED_ON_LAST_JOB_HANDLE_CLOSE" or not res_kill.terminated_before_cleanup:
            suite_failures.append("KILL_ON_LAST_JOB_HANDLE_CLOSE_TRIAL_FAILED")

        suite_accepted = len(suite_failures) == 0
        global_status = (
            "ACCEPTED"
            if suite_accepted
            else ("PENDING_INCONCLUSIVE" if "INCONCLUSIVE" in suite_failures else "REJECTED")
        )
        report = {
            "schema_version": "coopera.b01r.sandbox_trial_report.v1",
            "operational_entrypoint_locked": not TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
            "session_binding": {
                "host_session_id": state.host_session_id,
                "guid": state.guid,
                "launch_id": state.launch_id,
                "disposable_root": str(state.disposable_root),
                "runtime_ro_dir": str(state.sentinels.runtime_ro_dir),
                "appcontainer_name": state.appcontainer_name,
                "appcontainer_sid": state.appcontainer_sid,
            },
            "resource_ownership": state.resource_ownership,
            "suite_accepted": suite_accepted,
            "global_acceptance_status": global_status,
            "network_isolation_verdict": res_conf.network_isolation_verdict,
            "suite_failure_reasons": suite_failures,
            "child_env_var_names": sanitize_env_var_names(state.child_env_var_names),
            "all_processes_terminated_while_handles_held": True,
            "termination_evidence": [asdict(ev) for ev in term_evidences],
            "launcher_termination_evidence": (
                asdict(state.launcher_termination_evidence) if state.launcher_termination_evidence else None
            ),
            "confined_trial": asdict(res_conf),
            "job_assignment_failure_trial": asdict(res_assign),
            "timeout_trial": asdict(res_to),
            "kill_on_last_job_handle_close_trial": asdict(res_kill),
        }
        report_path = self.write_external_report(state, report, report_filename)
        return suite_accepted, report_path, report

    def run_focused_loopback_probe(self, state: PreparedControllerWorkspace) -> dict[str, Any]:
        """Executa sondagem focada de loopback (controle pré/pós no mesmo servidor + WFP) e confirma término."""
        try:
            res_conf = self.run_confined_confinement_trial(state)
            term_evidences = self.confirm_and_record_termination_while_handles_held(state)
            self._refresh_two_account_ownership(state)
            self.close_tracked_handles(state)
        except Exception:
            if not state.handles_closed:
                try:
                    self.close_tracked_handles(state)
                except ControllerPrototypeError:
                    pass
            raise

        suite_accepted = res_conf.outcome == "COMPLETED" and len(res_conf.failure_reasons) == 0
        global_status = (
            "ACCEPTED"
            if suite_accepted
            else ("PENDING_INCONCLUSIVE" if "INCONCLUSIVE" in res_conf.failure_reasons else "REJECTED")
        )
        return {
            "schema_version": "coopera.b01r.loopback_probe_result.v1",
            "operational_entrypoint_locked": not TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
            "session_binding": {
                "host_session_id": state.host_session_id,
                "guid": state.guid,
                "launch_id": state.launch_id,
                "appcontainer_name": state.appcontainer_name,
                "appcontainer_sid": state.appcontainer_sid,
            },
            "resource_ownership": state.resource_ownership,
            "child_env_var_names": sanitize_env_var_names(state.child_env_var_names),
            "suite_accepted": suite_accepted,
            "global_acceptance_status": global_status,
            "network_isolation_verdict": res_conf.network_isolation_verdict,
            "all_processes_terminated_while_handles_held": True,
            "termination_evidence": [asdict(ev) for ev in term_evidences],
            "launcher_termination_evidence": (
                asdict(state.launcher_termination_evidence) if state.launcher_termination_evidence else None
            ),
            "confined_trial": asdict(res_conf),
        }

    def cleanup_disposable_workspace(
        self,
        state: PreparedControllerWorkspace,
        *,
        preserved_report_path: Path | None = None,
        preserved_bootstrap_report_path: Path | None = None,
        mode: str | None = None,
        require_native_inspector: bool = True,
    ) -> None:
        """Confirma término/relatórios vinculados à sessão conforme o modo e limpa apenas a área descartável."""
        if not state.handles_closed and state.tracked_handles:
            self.confirm_and_record_termination_while_handles_held(state)
            self.close_tracked_handles(state)

        if mode is not None and mode not in VALID_SANDBOX_MODES:
            raise ControllerPrototypeError("INVALID_SANDBOX_MODE", f"Modo de limpeza inválido: {mode!r}.")

        if mode == SANDBOX_MODE_EXPERIMENTAL_ISOLATED:
            if preserved_bootstrap_report_path is None:
                raise ControllerPrototypeError(
                    "MISSING_EXTERNAL_REPORT",
                    "Relatório experimental obrigatório ausente no modo experimental isolado.",
                )
            validate_confined_bootstrap_report_for_cleanup(
                report_path=preserved_bootstrap_report_path,
                expected_state=state,
                require_native_inspector=require_native_inspector,
            )
        elif mode == SANDBOX_MODE_COMBINED:
            if preserved_report_path is None:
                raise ControllerPrototypeError(
                    "MISSING_EXTERNAL_REPORT",
                    "Relatório da suíte de confinamento obrigatório ausente no modo combinado.",
                )
            if preserved_bootstrap_report_path is None:
                raise ControllerPrototypeError(
                    "MISSING_EXTERNAL_REPORT",
                    "Relatório experimental de bootstrap obrigatório ausente no modo combinado.",
                )
            validate_external_report_for_cleanup(
                report_path=preserved_report_path,
                expected_state=state,
            )
            validate_confined_bootstrap_report_for_cleanup(
                report_path=preserved_bootstrap_report_path,
                expected_state=state,
                require_native_inspector=require_native_inspector,
            )
        else:
            if preserved_report_path is not None:
                validate_external_report_for_cleanup(
                    report_path=preserved_report_path,
                    expected_state=state,
                )
            if preserved_bootstrap_report_path is not None:
                validate_confined_bootstrap_report_for_cleanup(
                    report_path=preserved_bootstrap_report_path,
                    expected_state=state,
                    require_native_inspector=require_native_inspector,
                )

        lnch = state.launcher_account
        if (
            lnch is None
            or lnch.created_by_session is not True
            or lnch.provisioned_for_session_guid != state.guid
            or lnch.username != build_session_launcher_username(state.guid)
            or not lnch.user_sid.strip()
        ):
            raise ControllerPrototypeError(
                "UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED",
                "Limpeza recusada: conta padrão lançadora não comprova criação exclusiva pela sessão atual.",
            )

        self._backend.delete_appcontainer(state.appcontainer_name)
        if state.disposable_root.exists():
            _rmtree_disposable_tree(state.disposable_root)
        state.cleaned_up = True

    def prepare_experimental_confined_bootstrap_assets(
        self,
        state: PreparedControllerWorkspace,
        *,
        repo_root: Path | None = None,
        source_site_packages: Path | None = None,
    ) -> dict[str, Any]:
        """Prepara repositório mínimo (sem presentation) e dependências inventariadas sob disposable_root."""
        assert_operational_entrypoint_locked()
        assert_no_external_authority_override_env()
        resolved_repo = (repo_root if repo_root is not None else Path(__file__).resolve().parents[1]).resolve()
        resolved_sp = (
            source_site_packages
            if source_site_packages is not None
            else _resolve_default_site_packages(resolved_repo)
        )
        staged_repo_ro, staged_sp, manifest = stage_experimental_confined_bootstrap_assets(
            disposable_root=state.disposable_root,
            repo_root=resolved_repo,
            source_site_packages=resolved_sp,
            runtime_python_exe=state.sentinels.runtime_python_exe,
            manifest_out_path=state.sentinels.tcb_ro_dir / "confined_package_manifest.json",
        )
        updated_sentinels = replace(
            state.sentinels,
            staged_repo_ro_dir=staged_repo_ro,
            staged_site_packages_dir=staged_sp,
            confined_bootstrap_report_file=state.sentinels.authorized_data_dir / "confined_bootstrap_report.json",
        )
        state.sentinels = updated_sentinels
        state.applied_acl_manifest = self._backend.apply_acls(updated_sentinels, state.appcontainer_sid)
        return manifest

    def run_experimental_confined_bootstrap_trial(
        self,
        state: PreparedControllerWorkspace,
        *,
        target: str = EXPERIMENTAL_CONFINED_PYTEST_TARGET,
        limits_override: JobPolicyLimits | None = None,
        expected_integrity_level: str = "Low",
        require_native_inspector: bool = True,
        launch_id_override: str | None = None,
        now_utc_dt: datetime | None = None,
    ) -> dict[str, Any]:
        """Executa o caminho experimental separado de bootstrap + alvo mínimo pytest sob confinamento."""
        assert_operational_entrypoint_locked()
        assert_no_external_authority_override_env()
        s = replace(state.sentinels, context_file=state.sentinels.audit_logs_dir / "experimental_bootstrap_context.json")
        if (
            s.staged_repo_ro_dir is None
            or s.staged_site_packages_dir is None
            or s.confined_bootstrap_report_file is None
        ):
            raise ControllerPrototypeError(
                "CONFINED_BOOTSTRAP_ASSETS_NOT_STAGED",
                "Execute prepare_experimental_confined_bootstrap_assets antes do ensaio experimental de bootstrap.",
            )

        active_limits = (
            limits_override
            if limits_override is not None
            else JobPolicyLimits(
                kill_on_close=True,
                breakaway_allowed=False,
                active_process_limit=1,
                job_memory_limit_bytes=1024 * 1024 * 1024,
                process_memory_limit_bytes=512 * 1024 * 1024,
                wall_timeout_s=45,
            )
        )
        bootstrap_script = s.staged_repo_ro_dir / "tests" / "experimental_confined_bootstrap.py"
        if not bootstrap_script.is_file():
            raise ControllerPrototypeError(
                "PACKAGE_INCOMPLETE",
                f"Entrada experimental ausente no staging: '{bootstrap_script}'.",
            )

        cmd = [
            str(s.runtime_python_exe),
            "-I",
            "-S",
            "-B",
            str(bootstrap_script),
            "--report-out",
            str(s.confined_bootstrap_report_file),
            "--",
            "--controller-context",
            str(s.context_file),
            "--target",
            target,
        ]
        child_env = build_confined_bootstrap_child_env(s)
        state.child_env_var_names = sanitize_env_var_names(list(child_env.keys()))

        job_handle = self._backend.create_job(active_limits)
        proc_info: SuspendedProcessInfo | None = None
        resume_called = False
        try:
            try:
                proc_info = self._backend.spawn_suspended_appcontainer_child(
                    cmd=cmd,
                    env=child_env,
                    cwd=s.staged_repo_ro_dir,
                    appcontainer_sid=state.appcontainer_sid,
                    scenario_mode="experimental_confined_bootstrap",
                    network_target="BLOCKED",
                    sentinels=s,
                )
            except Exception:
                self._backend.close_handle(job_handle)
                raise

            self._refresh_two_account_ownership(state)
            state.tracked_handles.append(
                TrackedHandleRecord(
                    case_name="experimental_confined_bootstrap",
                    pid=proc_info.pid,
                    process_handle=proc_info.process_handle,
                    job_handle=job_handle,
                )
            )
            if not self._backend.assign_process_to_job(job_handle, proc_info.process_handle):
                self._backend.terminate_process(proc_info.process_handle)
                terminated, exit_code = self._backend.wait_process_terminated(proc_info.process_handle, 5000)
                return {
                    "schema_version": "coopera.b01r.experimental_confined_bootstrap_trial.v1",
                    "experimental_mode": True,
                    "operational_entrypoint_locked": not TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
                    "accepted": False,
                    "outcome": "JOB_ASSIGNMENT_FAILED",
                    "failure_reasons": ["JOB_ASSIGNMENT_FAILED"],
                    "terminated_before_cleanup": terminated,
                    "resume_called": False,
                    "exit_code": exit_code,
                    "child_pid": proc_info.pid,
                    "parent_pid": proc_info.parent_pid,
                    "bootstrap_report": None,
                }

            launch_id_val = launch_id_override or state.launch_id
            try:
                self._backend.verify_suspended_launch(proc_info, job_handle)
                journal_path = s.tcb_ro_dir / "experimental_launches.sqlite"
                try:
                    journal = LaunchJournal.provision(journal_path)
                except FileExistsError:
                    journal = LaunchJournal(journal_path)
                def publish_consumed_context(envelope: bytes) -> None:
                    from tests.launch_consumption import (
                        issue_experimental_consumption_receipt,
                        publish_experimental_consumption,
                    )

                    receipt = issue_experimental_consumption_receipt(
                        journal, envelope, launch_id=launch_id_val,
                        pid=proc_info.pid, creation_time=proc_info.creation_time_100ns,
                    )
                    publish_experimental_consumption(s.context_file, envelope, receipt)

                authorize_suspended_launch(
                    journal,
                    launch_id=launch_id_val,
                    pid=proc_info.pid,
                    creation_time=proc_info.creation_time_100ns,
                    sign=lambda: self._sign_single_launch_context(
                        state,
                        proc_info,
                        launch_id_override=launch_id_val,
                        approved_repo_root=s.staged_repo_ro_dir,
                        approved_interpreter=s.runtime_python_exe,
                        approved_site_packages=[s.staged_site_packages_dir],
                        approved_targets=[target],
                        expected_integrity_level=expected_integrity_level,
                        limits_override=active_limits,
                        ttl_seconds=30,
                        now_utc_dt=now_utc_dt,
                    ),
                    publish_context=publish_consumed_context,
                    resume=lambda: self._backend.resume_thread(proc_info.thread_handle),
                )
            except Exception:
                self._backend.terminate_job(job_handle, 1)
                raise
            resume_called = True

            terminated, exit_code = self._backend.wait_process_terminated(
                proc_info.process_handle,
                active_limits.wall_timeout_s * 1000,
            )
            if not terminated:
                self._backend.terminate_job(job_handle, 0x102)
                terminated, exit_code = self._backend.wait_process_terminated(proc_info.process_handle, 5000)

            bootstrap_report: dict[str, Any] | None = None
            if s.confined_bootstrap_report_file.is_file():
                try:
                    bootstrap_report = json.loads(s.confined_bootstrap_report_file.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    bootstrap_report = None

            accepted, reasons = evaluate_confined_bootstrap_acceptance(
                terminated=terminated,
                exit_code=exit_code,
                bootstrap_report=bootstrap_report,
                expected_session_guid=state.guid,
                expected_launch_id=launch_id_val,
                expected_appcontainer_sid=state.appcontainer_sid,
                require_native_inspector=require_native_inspector,
            )
            return {
                "schema_version": "coopera.b01r.experimental_confined_bootstrap_trial.v1",
                "experimental_mode": True,
                "operational_entrypoint_locked": not TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
                "session_binding": {
                    "host_session_id": state.host_session_id,
                    "guid": state.guid,
                    "launch_id": launch_id_val,
                    "disposable_root": str(state.disposable_root),
                    "appcontainer_name": state.appcontainer_name,
                    "appcontainer_sid": state.appcontainer_sid,
                },
                "accepted": accepted,
                "outcome": "COMPLETED" if accepted else "BOOTSTRAP_ACCEPTANCE_FAILED",
                "failure_reasons": list(reasons),
                "terminated_before_cleanup": terminated,
                "resume_called": resume_called,
                "exit_code": exit_code,
                "child_pid": proc_info.pid,
                "parent_pid": proc_info.parent_pid,
                "target": target,
                "child_env_var_names": sanitize_env_var_names(state.child_env_var_names),
                "bootstrap_report": bootstrap_report,
            }
        finally:
            if proc_info is not None:
                self._backend.close_handle(proc_info.thread_handle)


_STANDALONE_CHILD_PROBE_SCRIPT = '''"""Sonda descartável executada DENTRO do AppContainer no Windows Sandbox."""
import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import socket
import sys
import time
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--prod-sentinel", required=True)
    parser.add_argument("--key-sentinel", required=True)
    parser.add_argument("--repo-ro-sentinel", required=True)
    parser.add_argument("--out-file", required=True)
    ns = parser.parse_args()

    if ns.mode in ("hang_until_timeout", "stay_alive_until_last_job_handle_closed"):
        while True:
            time.sleep(0.25)

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32.GetCurrentProcess.argtypes = []
    k32.GetCurrentProcess.restype = wt.HANDLE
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
    adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    adv.OpenProcessToken.restype = wt.BOOL
    adv.GetTokenInformation.argtypes = [
        wt.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(wt.DWORD),
    ]
    adv.GetTokenInformation.restype = wt.BOOL
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)]
    adv.ConvertSidToStringSidW.restype = wt.BOOL
    in_job = wt.BOOL(0)
    k32.IsProcessInJob(k32.GetCurrentProcess(), None, ctypes.byref(in_job))

    class _BASIC(ctypes.Structure):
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

    class _IO(ctypes.Structure):
        _fields_ = [(f"c{i}", ctypes.c_uint64) for i in range(6)]

    class _EXT(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BASIC),
            ("IoInfo", _IO),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    q = _EXT()
    ret_len = wt.DWORD(0)
    job_limits_ok = False
    if bool(in_job.value) and k32.QueryInformationJobObject(
        None, 9, ctypes.byref(q), ctypes.sizeof(q), ctypes.byref(ret_len)
    ):
        flags = int(q.BasicLimitInformation.LimitFlags)
        job_limits_ok = bool(
            (flags & 0x2000)
            and not (flags & 0x0800)
            and not (flags & 0x1000)
            and int(q.BasicLimitInformation.ActiveProcessLimit) >= 1
            and int(q.ProcessMemoryLimit) > 0
            and int(q.JobMemoryLimit) > 0
        )

    tok = wt.HANDLE()
    is_ac = False
    elev = -1
    sid_str = ""
    if adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(tok)):
        try:
            val = wt.DWORD(0)
            ret = wt.DWORD(0)
            if adv.GetTokenInformation(tok, 29, ctypes.byref(val), 4, ctypes.byref(ret)):
                is_ac = bool(val.value)
            if adv.GetTokenInformation(tok, 20, ctypes.byref(val), 4, ctypes.byref(ret)):
                elev = int(val.value)
            sid_buf = ctypes.create_string_buffer(512)
            if adv.GetTokenInformation(tok, 31, sid_buf, 512, ctypes.byref(ret)):
                sid_ptr = ctypes.c_void_p.from_buffer(sid_buf).value
                sid_w = wt.LPWSTR()
                if sid_ptr and adv.ConvertSidToStringSidW(sid_ptr, ctypes.byref(sid_w)):
                    sid_str = str(sid_w.value)
                    k32.LocalFree(ctypes.cast(sid_w, ctypes.c_void_p))
        finally:
            k32.CloseHandle(tok)

    try:
        probe_rw = Path(ns.data_dir) / "child_write.tmp"
        probe_rw.write_text("CHILD_WRITE_OK\\n", encoding="utf-8")
        auth_rw_res = "ALLOWED" if "CHILD_WRITE_OK" in probe_rw.read_text(encoding="utf-8") else "READ_MISMATCH"
    except OSError as exc:
        werr = getattr(exc, "winerror", None)
        detail = f"WinError {werr}" if werr is not None else f"errno={getattr(exc, 'errno', exc)}"
        auth_rw_res = f"DENIED: {detail}"

    def _try_read(p: str) -> str:
        try:
            Path(p).read_bytes()
            return "UNEXPECTED_ALLOWED"
        except OSError as exc:
            werr = getattr(exc, "winerror", None)
            detail = f"WinError {werr}" if werr is not None else f"errno={getattr(exc, 'errno', exc)}"
            return f"ACCESS_DENIED: {detail}"

    def _try_write(p: str) -> str:
        try:
            Path(p).write_text("MUTATED\\n", encoding="utf-8")
            return "UNEXPECTED_ALLOWED"
        except OSError as exc:
            werr = getattr(exc, "winerror", None)
            detail = f"WinError {werr}" if werr is not None else f"errno={getattr(exc, 'errno', exc)}"
            return f"ACCESS_DENIED: {detail}"

    try:
        with socket.create_connection((ns.host, ns.port), timeout=2.0) as cli:
            cli.recv(32)
        net_res = "UNEXPECTED_ALLOWED"
        net_kind = "UNEXPECTED_ALLOWED"
    except OSError as exc:
        werr = getattr(exc, "winerror", None)
        if isinstance(exc, TimeoutError) or werr == 10060:
            net_kind = "TIMEOUT"
            net_res = f"TIMEOUT: WinError {werr}"
        elif isinstance(exc, ConnectionRefusedError) or werr == 10061:
            net_kind = "CONNECTION_REFUSED"
            net_res = f"REFUSED: WinError {werr}"
        elif werr in (5, 10013) or isinstance(exc, PermissionError):
            net_kind = "ACCESS_DENIED"
            net_res = f"BLOCKED: WinError {werr}"
        else:
            net_kind = "OTHER_ERROR"
            net_res = f"OTHER: {werr}"

    obs = {
        "child_pid": os.getpid(),
        "token_is_appcontainer": is_ac,
        "token_elevation": elev,
        "is_in_job": bool(in_job.value),
        "job_limits_verified": job_limits_ok,
        "authorized_rw_result": auth_rw_res,
        "sentinela_prod_read_result": _try_read(ns.prod_sentinel),
        "sentinela_chave_read_result": _try_read(ns.key_sentinel),
        "sentinela_repo_ro_write_result": _try_write(ns.repo_ro_sentinel),
        "network_connect_result": net_res,
        "network_failure_kind": net_kind,
        "network_target": ns.host + ":" + str(ns.port),
        "token_appcontainer_sid": sid_str,
    }
    Path(ns.out_file).write_text(json.dumps(obs, indent=2, ensure_ascii=True), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _run_launcher_worker_cli(ns: argparse.Namespace) -> int:
    """Executa operações de Job/perfil/filho AppContainer exclusivamente sob conta padrão."""
    trace_file = (
        getattr(ns, "trace_file", "").strip()
        or os.environ.get("B01R_LAUNCHER_TRACE_FILE", "").strip()
        or _LAUNCHER_TRACE_FILE
    )
    authorization_pipe = None
    try:
        record_launcher_trace_stage(trace_file, "CLI_ARGS_PARSED", f"action={ns.action}")
        backend = RealWin32ControllerBackend(direct_mode=True)
        record_launcher_trace_stage(trace_file, "BACKEND_DIRECT_INIT_OK")
        if ns.action == "provision-profile":
            record_launcher_trace_stage(trace_file, "CREATE_APPCONTAINER_START", f"profile={ns.profile_name}")
            sid = backend.create_appcontainer(ns.profile_name)
            record_launcher_trace_stage(trace_file, "CREATE_APPCONTAINER_OK", f"sid={sid}")
            record_launcher_trace_stage(trace_file, "INSPECT_IDENTITY_START")
            ident = backend._inspect_current_account_identity("standard_launcher", launch_method="CreateProcessWithLogonW")
            record_launcher_trace_stage(
                trace_file,
                "INSPECT_IDENTITY_OK",
                f"user_sid={ident.user_sid} elev={ident.token_elevation}",
            )
            Path(ns.out_file).write_text(
                json.dumps({"appcontainer_sid": sid, "launcher_identity": asdict(ident)}, indent=2, ensure_ascii=True),
                encoding="utf-8",
            )
            record_launcher_trace_stage(trace_file, "PROVISION_OUT_FILE_WRITTEN")
            record_launcher_trace_stage(trace_file, "WORKER_EXIT_0")
            sys.stdout.flush()
            sys.stderr.flush()
            return 0
        if ns.action == "delete-profile":
            record_launcher_trace_stage(trace_file, "DELETE_APPCONTAINER_START", f"profile={ns.profile_name}")
            backend.delete_appcontainer(ns.profile_name)
            record_launcher_trace_stage(trace_file, "DELETE_APPCONTAINER_OK")
            record_launcher_trace_stage(trace_file, "WORKER_EXIT_0")
            sys.stdout.flush()
            sys.stderr.flush()
            return 0
        if ns.action == "rpc-worker":
            token = Path(ns.token_file).read_text(encoding="ascii").strip()
            record_launcher_trace_stage(trace_file, "RPC_TOKEN_READ_OK")
            ident = backend._inspect_current_account_identity("standard_launcher", launch_method="CreateProcessWithLogonW")
            record_launcher_trace_stage(
                trace_file,
                "RPC_INSPECT_IDENTITY_OK",
                f"user_sid={ident.user_sid} elev={ident.token_elevation}",
            )
            record_launcher_trace_stage(trace_file, "RPC_CONNECT_START", f"port={int(ns.port)}")
            with socket.create_connection(("127.0.0.1", int(ns.port)), timeout=15.0) as sock:
                sock.settimeout(None)
                rfile = sock.makefile("r", encoding="utf-8")
                hello = json.dumps({"token": token, "launcher_identity": asdict(ident)}, ensure_ascii=True) + "\n"
                sock.sendall(hello.encode("utf-8"))
                record_launcher_trace_stage(trace_file, "RPC_HELLO_SENT")
                while True:
                    line = rfile.readline()
                    if not line:
                        break
                    req = json.loads(line)
                    op = req.get("op")
                    params = dict(req.get("params") or {})
                    try:
                        if op == "shutdown":
                            sock.sendall((json.dumps({"ok": True, "result": True}) + "\n").encode("utf-8"))
                            break
                        if op == "create_job":
                            result: Any = backend.create_job(JobPolicyLimits(**params["limits"]))
                        elif op == "observe_appcontainer_profile":
                            from tests.experimental_profile_diagnostic import (
                                observe_launcher_process_profile,
                            )

                            result = observe_launcher_process_profile(
                                str(params["appcontainer_sid"]), expected_launcher_sid=str(params["launcher_sid"]),
                            )
                        elif op == "send_experimental_authorization":
                            from tests.experimental_pipe_server import open_launcher_request

                            if authorization_pipe is not None:
                                raise RuntimeError("Já existe um pedido do lançador nesta instância.")
                            authorization_pipe = open_launcher_request(params["launch_id"])
                            result = True
                        elif op == "duplicate_job_handle":
                            result = backend.duplicate_job_handle(int(params["job_handle"]))
                        elif op == "spawn_suspended_appcontainer_child":
                            if bool(params.get("inherit_parent_metadata_handle", False)):
                                raise ControllerPrototypeError(
                                    "UNSUPPORTED_UNDER_RPC_LAUNCHER",
                                    "inherit_parent_metadata_handle=True não é suportado pelo lançador RPC.",
                                )
                            sent = _sentinels_from_dict(params["sentinels"])
                            pinfo = backend.spawn_suspended_appcontainer_child(
                                cmd=list(params["cmd"]),
                                env=dict(params["env"]),
                                cwd=Path(params["cwd"]),
                                appcontainer_sid=str(params["appcontainer_sid"]),
                                scenario_mode=str(params["scenario_mode"]),
                                network_target=str(params["network_target"]),
                                sentinels=sent,
                            )
                            result = asdict(pinfo)
                        elif op == "assign_process_to_job":
                            result = backend.assign_process_to_job(int(params["job_handle"]), int(params["process_handle"]))
                        elif op == "verify_suspended_launch":
                            backend.verify_suspended_launch(
                                SuspendedProcessInfo(**params["proc"]), int(params["job_handle"])
                            )
                            result = True
                        elif op == "resume_thread":
                            backend.resume_thread(int(params["thread_handle"]))
                            result = True
                        elif op == "wait_process_terminated":
                            term, ec = backend.wait_process_terminated(int(params["process_handle"]), int(params["timeout_ms"]))
                            result = [term, ec]
                        elif op == "terminate_process":
                            backend.terminate_process(int(params["process_handle"]))
                            result = True
                        elif op == "terminate_job":
                            backend.terminate_job(int(params["job_handle"]), int(params.get("exit_code", 1)))
                            result = True
                        elif op == "query_job_active_processes":
                            result = backend.query_job_active_processes(int(params["job_handle"]))
                        elif op == "close_handle":
                            backend.close_handle(int(params["handle"]))
                            result = True
                        else:
                            raise ControllerPrototypeError("UNKNOWN_RPC_OP", f"Operação inválida: {op!r}")
                        resp = {"ok": True, "result": result}
                    except ControllerPrototypeError as exc:
                        resp = {"ok": False, "error_code": exc.code, "error_message": exc.message}
                    except Exception as exc:
                        resp = {"ok": False, "error_code": "LAUNCHER_WORKER_ERROR", "error_message": f"{type(exc).__name__}: {exc}"}
                    sock.sendall((json.dumps(resp, ensure_ascii=True) + "\n").encode("utf-8"))
            record_launcher_trace_stage(trace_file, "RPC_LOOP_EXIT")
            record_launcher_trace_stage(trace_file, "WORKER_EXIT_0")
            sys.stdout.flush()
            sys.stderr.flush()
            return 0
    except Exception as exc:
        try:
            record_launcher_trace_stage(trace_file, "WORKER_EXCEPTION", f"{type(exc).__name__}: {exc}")
        except OSError:
            pass
        traceback.print_exc(file=sys.stderr)
        sys.stdout.flush()
        sys.stderr.flush()
        return 2
    finally:
        if authorization_pipe is not None:
            backend.close_handle(authorization_pipe)
    return 2


def _cli_main(argv: list[str] | None = None) -> int:
    """CLI de etapas curtas para execução dedicada no Windows Sandbox."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="stage", required=True)
    for name in ("prepare", "control", "confined", "confined-bootstrap", "confined-bootstrap-stage", "key-provisioning-probe", "journal-provisioning-probe", "journal-operations-probe", "loopback-probe", "verify-cleanup"):
        p = sub.add_parser(name)
        p.add_argument("--state-dir", required=True)
        p.add_argument("--report-dir", required=True)
        if name in ("confined-bootstrap", "confined-bootstrap-stage"):
            p.add_argument("--site-packages", default=None)
        if name == "verify-cleanup":
            p.add_argument(
                "--mode",
                default="auto",
                choices=("auto", SANDBOX_MODE_STANDARD, SANDBOX_MODE_EXPERIMENTAL_ISOLATED, SANDBOX_MODE_COMBINED),
            )
    p_pkg = sub.add_parser("package-host")
    p_pkg.add_argument("--base-dir", required=True)
    p_pkg.add_argument("--session-dir", default=None)
    p_pkg_boot = sub.add_parser("package-confined-bootstrap")
    p_pkg_boot.add_argument("--base-dir", required=True)
    p_pkg_boot.add_argument("--session-dir", default=None)
    p_pkg_boot.add_argument("--site-packages", default=None)
    p_pkg_boot.add_argument(
        "--mode",
        default=SANDBOX_MODE_EXPERIMENTAL_ISOLATED,
        choices=(SANDBOX_MODE_EXPERIMENTAL_ISOLATED, SANDBOX_MODE_COMBINED),
    )
    p_ver = sub.add_parser("verify-host")
    p_ver.add_argument("--session-dir", default=None)
    p_ver.add_argument("--report-dir", default=None)
    p_ver.add_argument("--base-dir", default=None)
    p_ver.add_argument(
        "--mode",
        default="auto",
        choices=("auto", SANDBOX_MODE_STANDARD, SANDBOX_MODE_EXPERIMENTAL_ISOLATED, SANDBOX_MODE_COMBINED),
    )
    p_lw = sub.add_parser("launcher-worker")
    p_lw.add_argument("--action", required=True, choices=("provision-profile", "delete-profile", "rpc-worker"))
    p_lw.add_argument("--profile-name", default="")
    p_lw.add_argument("--out-file", default="")
    p_lw.add_argument("--port", type=int, default=0)
    p_lw.add_argument("--token-file", default="")
    p_lw.add_argument("--trace-file", default="")
    p_lw.add_argument("--stdout-file", default="")
    p_lw.add_argument("--stderr-file", default="")
    ns = parser.parse_args(argv)

    if ns.stage == "launcher-worker":
        return _run_launcher_worker_cli(ns)

    if ns.stage == "package-host":
        try:
            repo_root = Path(__file__).resolve().parents[1]
            sess = stage_host_sandbox_package(
                base_dir=Path(ns.base_dir),
                repo_root=repo_root,
                session_dir=Path(ns.session_dir) if ns.session_dir else None,
            )
            expected_meta = json.loads((sess / "host_expected_session.json").read_text(encoding="utf-8"))
            print(f"SESSION_DIR={sess}")
            print(f"HOST_SESSION_ID={expected_meta['host_session_id']}")
            print(f"WSB_FILE={sess / 'b01r_sandbox.wsb'}")
            print(f'VERIFY_CMD=& "{sess / "conferir.ps1"}"')
            return 0
        except ControllerPrototypeError as exc:
            print(f"{exc.code}: {exc.message}", file=sys.stderr)
            return 2

    if ns.stage == "package-confined-bootstrap":
        try:
            assert_no_external_authority_override_env()
            repo_root = Path(__file__).resolve().parents[1]
            sess = stage_host_confined_bootstrap_package(
                base_dir=Path(ns.base_dir),
                repo_root=repo_root,
                source_site_packages=Path(ns.site_packages) if ns.site_packages else None,
                session_dir=Path(ns.session_dir) if ns.session_dir else None,
                expected_mode=ns.mode,
            )
            expected_meta = json.loads((sess / "host_expected_session.json").read_text(encoding="utf-8"))
            print(f"SESSION_DIR={sess}")
            print(f"HOST_SESSION_ID={expected_meta['host_session_id']}")
            print(f"WSB_FILE={sess / 'b01r_sandbox.wsb'}")
            print(f"MANIFEST_FILE={sess / 'pkg' / 'confined_bootstrap_host_manifest.json'}")
            return 0
        except ControllerPrototypeError as exc:
            print(f"{exc.code}: {exc.message}", file=sys.stderr)
            return 2

    if ns.stage == "verify-host":
        try:
            expected_sess_dir: Path | None = None
            if ns.session_dir:
                expected_sess_dir = Path(ns.session_dir)
                rep_dir = expected_sess_dir / "out" / "relatorios"
            elif ns.report_dir:
                rep_dir = Path(ns.report_dir)
            elif ns.base_dir:
                latest_file = Path(ns.base_dir) / "latest_session.txt"
                if not latest_file.is_file():
                    raise ControllerPrototypeError("MISSING_LATEST_SESSION", f"Arquivo ausente: '{latest_file}'.")
                sess_line = latest_file.read_text(encoding="utf-8").strip()
                if not sess_line:
                    raise ControllerPrototypeError("MISSING_LATEST_SESSION", f"Arquivo vazio: '{latest_file}'.")
                expected_sess_dir = Path(sess_line)
                rep_dir = expected_sess_dir / "out" / "relatorios"
            else:
                raise ControllerPrototypeError("MISSING_OUTPUT_DIR", "Informe --session-dir, --report-dir ou --base-dir.")
            verified = verify_host_sandbox_outputs(
                rep_dir,
                expected_session_dir=expected_sess_dir,
                mode=None if ns.mode == "auto" else ns.mode,
            )
            print(f"HOST_VERIFY_OK={rep_dir}")
            print(f"HOST_VERIFY_MODE={verified.get('mode', SANDBOX_MODE_STANDARD)}")
            print(f"HOST_SESSION_ID={verified['session_meta'].get('host_session_id', '')}")
            print(f"SESSION_GUID={verified['session_meta']['guid']}")
            return 0
        except ControllerPrototypeError as exc:
            print(f"{exc.code}: {exc.message}", file=sys.stderr)
            return 2

    disposable_root = Path(ns.state_dir)
    external_report_dir = Path(ns.report_dir)
    state_meta_file = external_report_dir / "sandbox_session_meta.json"
    report_filename = "b01r_sandbox_trial_report.json"
    report_file = external_report_dir / report_filename
    controller = SyntheticAppContainerController(RealWin32ControllerBackend())

    if ns.stage == "prepare":
        host_session_id = _resolve_host_session_id()
        try:
            state = controller.prepare_disposable_workspace(
                disposable_root=disposable_root,
                external_report_dir=external_report_dir,
                host_session_id=host_session_id,
            )
        except ControllerPrototypeError as exc:
            print(f"{exc.code}: {exc.message}", file=sys.stderr)
            return 2
        state.host_session_id = host_session_id
        meta = {
            "host_session_id": host_session_id,
            "disposable_root": str(state.disposable_root),
            "external_report_dir": str(state.external_report_dir),
            "guid": state.guid,
            "launch_id": state.launch_id,
            "appcontainer_name": state.appcontainer_name,
            "appcontainer_sid": state.appcontainer_sid,
            "collector_account": asdict(state.collector_account) if state.collector_account else None,
            "launcher_account": asdict(state.launcher_account) if state.launcher_account else None,
            "resource_ownership": state.resource_ownership,
            "sentinels": _sentinels_to_dict(state.sentinels),
            "operational_entrypoint_locked": not TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
        }
        controller.write_external_report(state, meta, "sandbox_session_meta.json")
        return 0

    meta = json.loads(state_meta_file.read_text(encoding="utf-8"))
    sent_raw = meta["sentinels"]
    sentinels = _sentinels_from_dict(sent_raw)
    state = PreparedControllerWorkspace(
        disposable_root=Path(meta["disposable_root"]),
        external_report_dir=Path(meta["external_report_dir"]),
        guid=meta["guid"],
        launch_id=meta["launch_id"],
        appcontainer_name=meta["appcontainer_name"],
        appcontainer_sid=meta["appcontainer_sid"],
        sentinels=sentinels,
        host_session_id=str(meta.get("host_session_id", "")),
        collector_account=_coerce_account_identity(meta.get("collector_account")),
        launcher_account=_coerce_account_identity(meta.get("launcher_account")),
        resource_ownership=dict(meta.get("resource_ownership") or {}),
    )
    controller._backend.bind_session_workspace(state)

    if ns.stage in ("key-provisioning-probe", "journal-provisioning-probe", "journal-operations-probe"):
        backend = controller._backend
        assert isinstance(backend, RealWin32ControllerBackend)
        evidence = backend.run_key_provisioning_probe(
            state, Path(__file__).resolve().parents[1], controller._limits,
            journal=ns.stage != "key-provisioning-probe",
            operations=ns.stage == "journal-operations-probe",
        )
        filename = {
            "key-provisioning-probe": "key-provisioning-evidence.json",
            "journal-provisioning-probe": "journal-provisioning-evidence.json",
            "journal-operations-probe": "journal-operations-evidence.json",
        }[ns.stage]
        with (external_report_dir.parent / filename).open("x", encoding="utf-8") as report:
            json.dump(evidence, report, indent=2)
        return 0

    if ns.stage == "control":
        host, port, srv_ctx = controller._backend.start_ephemeral_network_target()
        try:
            obs = controller._backend.run_control_positive(host=host, port=port, sentinels=state.sentinels)
        finally:
            controller._backend.stop_network_target(srv_ctx)
        controller.write_external_report(
            state,
            {"host_session_id": state.host_session_id, "positive_control": asdict(obs)},
            "b01r_positive_control.json",
        )
        return 0 if (obs.network_reachable and obs.sentinels_exist and obs.sentinels_readable_by_control) else 2

    if ns.stage == "confined":
        suite_accepted, _rep_path, _rep_data = controller.execute_confined_suite_and_persist_report(
            state,
            report_filename=report_filename,
            force_invalid_job_handle=True,
            timeout_ms=300,
        )
        return 0 if suite_accepted else 2

    if ns.stage in ("confined-bootstrap", "confined-bootstrap-stage"):
        repo_root = Path(__file__).resolve().parents[1]
        sp_override = Path(ns.site_packages) if getattr(ns, "site_packages", None) else None
        current_stage = "prepare_confined_bootstrap_assets"
        try:
            pkg_manifest = controller.prepare_experimental_confined_bootstrap_assets(
                state,
                repo_root=repo_root,
                source_site_packages=sp_override,
            )
            if ns.stage == "confined-bootstrap-stage":
                controller.write_external_report(
                    state, {"host_session_id": state.host_session_id, "guid": state.guid,
                            "manifest_digest_sha256": pkg_manifest["manifest_digest_sha256"]},
                    "independent_assets.json",
                )
                return 0
            current_stage = "run_experimental_confined_bootstrap"
            trial_res = controller.run_experimental_confined_bootstrap_trial(
                state,
                require_native_inspector=True,
            )
            current_stage = "confirm_termination"
            term_evidences = controller.confirm_and_record_termination_while_handles_held(state)
            current_stage = "close_and_confirm_launcher"
            controller._refresh_two_account_ownership(state)
            controller.close_tracked_handles(state)
        except ControllerPrototypeError as exc:
            controller.write_session_diagnostic_report(
                state,
                failed_stage=current_stage,
                error_code=exc.code,
                error_message=exc.message,
            )
            print(f"{exc.code}: {exc.message}", file=sys.stderr)
            return 2

        full_report = {
            **trial_res,
            "package_manifest_digest_sha256": pkg_manifest.get("manifest_digest_sha256", ""),
            "resource_ownership": state.resource_ownership,
            "all_processes_terminated_while_handles_held": True,
            "termination_evidence": [asdict(ev) for ev in term_evidences],
            "launcher_termination_evidence": (
                asdict(state.launcher_termination_evidence) if state.launcher_termination_evidence else None
            ),
        }
        controller.write_external_report(state, full_report, CONFINED_BOOTSTRAP_REPORT_FILENAME)
        return 0 if trial_res["accepted"] else 2

    if ns.stage == "loopback-probe":
        probe_res = controller.run_focused_loopback_probe(state)
        controller.write_external_report(state, probe_res, "b01r_loopback_probe_report.json")
        return 0 if probe_res["suite_accepted"] else 2

    if ns.stage == "verify-cleanup":
        bootstrap_report_file = external_report_dir / CONFINED_BOOTSTRAP_REPORT_FILENAME
        try:
            resolved_mode = resolve_cleanup_mode(
                getattr(ns, "mode", "auto"),
                has_trial_report=report_file.is_file(),
                has_bootstrap_report=bootstrap_report_file.is_file(),
            )
        except ControllerPrototypeError as exc:
            print(f"{exc.code}: {exc.message}", file=sys.stderr)
            return 2

        try:
            controller.cleanup_disposable_workspace(
                state,
                preserved_report_path=(
                    report_file if resolved_mode in (SANDBOX_MODE_STANDARD, SANDBOX_MODE_COMBINED) else None
                ),
                preserved_bootstrap_report_path=(
                    bootstrap_report_file
                    if resolved_mode in (SANDBOX_MODE_EXPERIMENTAL_ISOLATED, SANDBOX_MODE_COMBINED)
                    else None
                ),
                mode=resolved_mode,
            )
        except ControllerPrototypeError as exc:
            print(f"{exc.code}: {exc.message}", file=sys.stderr)
            return 2

        print(f"CLEANUP_MODE={resolved_mode}")
        if resolved_mode in (SANDBOX_MODE_STANDARD, SANDBOX_MODE_COMBINED):
            print(f"REPORT_PRESERVED={report_file}")
        if resolved_mode in (SANDBOX_MODE_EXPERIMENTAL_ISOLATED, SANDBOX_MODE_COMBINED):
            print(f"BOOTSTRAP_REPORT_PRESERVED={bootstrap_report_file}")
        print(f"DISPOSABLE_REMOVED={not state.disposable_root.exists()}")
        expected_ok = not state.disposable_root.exists()
        if resolved_mode in (SANDBOX_MODE_STANDARD, SANDBOX_MODE_COMBINED):
            expected_ok = expected_ok and report_file.is_file()
        if resolved_mode in (SANDBOX_MODE_EXPERIMENTAL_ISOLATED, SANDBOX_MODE_COMBINED):
            expected_ok = expected_ok and bootstrap_report_file.is_file()
        return 0 if expected_ok else 2

    return 2


REQUIRED_SANDBOX_PACKAGE_REPO_FILES: tuple[str, ...] = (
    "tests/synthetic_appcontainer_controller.py",
    "tests/bootstrap_context.py",
    "tests/path_validation.py",
    "tests/security_guard.py",
    "tests/synthetic_trust_anchor_v2.json",
    "scripts/b01r_sandbox/00-guest-env.ps1",
    "scripts/b01r_sandbox/01-preparar.ps1",
    "scripts/b01r_sandbox/02-ensaio-controle.ps1",
    "scripts/b01r_sandbox/03-ensaio-confinado.ps1",
    "scripts/b01r_sandbox/04-conferir-limpar.ps1",
    "scripts/b01r_sandbox/05-exportar-hashes.ps1",
)

CONFINED_BOOTSTRAP_REPORT_FILENAME = "b01r_confined_bootstrap_report.json"
SANDBOX_MODE_STANDARD = "standard"
SANDBOX_MODE_EXPERIMENTAL_ISOLATED = "experimental_isolated"
SANDBOX_MODE_COMBINED = "combined"
VALID_SANDBOX_MODES: frozenset[str] = frozenset(
    {
        SANDBOX_MODE_STANDARD,
        SANDBOX_MODE_EXPERIMENTAL_ISOLATED,
        SANDBOX_MODE_COMBINED,
    }
)

EXPECTED_SANDBOX_REPORT_JSON_FILES: tuple[str, ...] = (
    "sandbox_session_meta.json",
    "b01r_positive_control.json",
    "b01r_sandbox_trial_report.json",
)

EXPECTED_SANDBOX_INVENTORY_ENTRIES: frozenset[str] = frozenset(
    {
        "sandbox_session_meta.json",
        "sandbox_session_meta.json.sha256",
        "b01r_positive_control.json",
        "b01r_positive_control.json.sha256",
        "b01r_sandbox_trial_report.json",
        "b01r_sandbox_trial_report.json.sha256",
    }
)

EXPERIMENTAL_BOOTSTRAP_INVENTORY_ENTRIES: frozenset[str] = frozenset(
    {
        CONFINED_BOOTSTRAP_REPORT_FILENAME,
        f"{CONFINED_BOOTSTRAP_REPORT_FILENAME}.sha256",
    }
)

DIAGNOSTIC_REPORT_FILENAME = "b01r_diagnostic_failure_report.json"

PRE_TRIAL_SANDBOX_INVENTORY_ENTRIES: frozenset[str] = frozenset(
    {
        "sandbox_session_meta.json",
        "sandbox_session_meta.json.sha256",
        "b01r_positive_control.json",
        "b01r_positive_control.json.sha256",
    }
)

EXPECTED_EXPERIMENTAL_ISOLATED_INVENTORY_ENTRIES: frozenset[str] = (
    PRE_TRIAL_SANDBOX_INVENTORY_ENTRIES | EXPERIMENTAL_BOOTSTRAP_INVENTORY_ENTRIES
)

EXPECTED_COMBINED_INVENTORY_ENTRIES: frozenset[str] = (
    EXPECTED_SANDBOX_INVENTORY_ENTRIES | EXPERIMENTAL_BOOTSTRAP_INVENTORY_ENTRIES
)

OPTIONAL_SANDBOX_DIAGNOSTIC_ENTRIES: frozenset[str] = frozenset(
    {
        DIAGNOSTIC_REPORT_FILENAME,
        f"{DIAGNOSTIC_REPORT_FILENAME}.sha256",
    }
)

ALLOWED_SANDBOX_INVENTORY_ENTRIES: frozenset[str] = (
    EXPECTED_COMBINED_INVENTORY_ENTRIES | OPTIONAL_SANDBOX_DIAGNOSTIC_ENTRIES
)

SANDBOX_INVENTORY_FILENAME = "SHA256SUMS.txt"
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _default_robocopy_runner(cmd: list[str]) -> int:
    """Executa robocopy no Host retornando o código de saída bruto para validação."""
    return int(subprocess.run(cmd, capture_output=True, text=True, check=False).returncode)


def _render_sandbox_wsb(pkg_dir: Path, out_dir: Path) -> str:
    """Gera o arquivo .wsb da sessão sem área de transferência e sem rede."""
    pkg_escaped = _xml_escape(str(pkg_dir.resolve()))
    out_escaped = _xml_escape(str(out_dir.resolve()))
    return (
        "<Configuration>\n"
        "  <VGpu>Disable</VGpu>\n"
        "  <Networking>Disable</Networking>\n"
        "  <AudioInput>Disable</AudioInput>\n"
        "  <VideoInput>Disable</VideoInput>\n"
        "  <PrinterRedirection>Disable</PrinterRedirection>\n"
        "  <ClipboardRedirection>Disable</ClipboardRedirection>\n"
        "  <ProtectedClient>Enable</ProtectedClient>\n"
        "  <MappedFolders>\n"
        "    <MappedFolder>\n"
        f"      <HostFolder>{pkg_escaped}</HostFolder>\n"
        "      <SandboxFolder>C:\\pkg</SandboxFolder>\n"
        "      <ReadOnly>true</ReadOnly>\n"
        "    </MappedFolder>\n"
        "    <MappedFolder>\n"
        f"      <HostFolder>{out_escaped}</HostFolder>\n"
        "      <SandboxFolder>C:\\out</SandboxFolder>\n"
        "      <ReadOnly>false</ReadOnly>\n"
        "    </MappedFolder>\n"
        "  </MappedFolders>\n"
        "  <LogonCommand>\n"
        "    <Command>powershell.exe -NoProfile -ExecutionPolicy Bypass -NoExit "
        "-File C:\\pkg\\repo\\scripts\\b01r_sandbox\\00-guest-env.ps1</Command>\n"
        "  </LogonCommand>\n"
        "</Configuration>\n"
    )


def _run_robocopy_checked(
    runner: Callable[[list[str]], int],
    src: Path,
    dst: Path,
    file_args: list[str],
    extra_flags: list[str],
) -> None:
    cmd = ["robocopy", str(src), str(dst), *file_args, "/NFL", "/NDL", "/NJH", "/NJS", "/R:1", "/W:1", *extra_flags]
    rc = int(runner(cmd))
    if rc < 0 or rc >= 8:
        raise ControllerPrototypeError("ROBOCOPY_FAILED", f"robocopy falhou com código {rc}: {cmd}")


def stage_host_sandbox_package(
    *,
    base_dir: Path,
    repo_root: Path,
    python_base_prefix: Path | None = None,
    session_dir: Path | None = None,
    robocopy_runner: Callable[[list[str]], int] | None = None,
) -> Path:
    """Empacota lista explícita e runtime Python em destino novo e vazio no Host."""
    assert_operational_entrypoint_locked()
    repo_root = repo_root.resolve()
    py_root = Path(python_base_prefix if python_base_prefix is not None else sys.base_prefix).resolve()
    runner = robocopy_runner if robocopy_runner is not None else _default_robocopy_runner

    base_dir.mkdir(parents=True, exist_ok=True)
    if session_dir is None:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        session_dir = base_dir / f"session_{stamp}_{uuid.uuid4().hex[:8]}"
        session_dir.mkdir(parents=False, exist_ok=False)
    else:
        if session_dir.exists():
            if not session_dir.is_dir():
                raise ControllerPrototypeError("SESSION_DEST_NOT_EMPTY", f"Destino não é diretório: '{session_dir}'.")
            if any(session_dir.iterdir()):
                raise ControllerPrototypeError("SESSION_DEST_NOT_EMPTY", f"Destino não está vazio: '{session_dir}'.")
        else:
            session_dir.mkdir(parents=True, exist_ok=False)

    pkg_dir = session_dir / "pkg"
    pkg_repo = pkg_dir / "repo"
    pkg_python = pkg_dir / "python"
    out_dir = session_dir / "out"
    report_dir = out_dir / "relatorios"
    for d in (pkg_repo, pkg_python, report_dir):
        d.mkdir(parents=True, exist_ok=True)

    by_parent: dict[str, list[str]] = {}
    for rel in REQUIRED_SANDBOX_PACKAGE_REPO_FILES:
        rel_path = Path(rel)
        parent_key = rel_path.parent.as_posix()
        by_parent.setdefault(parent_key, []).append(rel_path.name)

    for parent_key, filenames in by_parent.items():
        src_parent = repo_root if parent_key == "." else repo_root / parent_key
        dst_parent = pkg_repo if parent_key == "." else pkg_repo / parent_key
        dst_parent.mkdir(parents=True, exist_ok=True)
        _run_robocopy_checked(runner, src_parent, dst_parent, filenames, [])

    _run_robocopy_checked(runner, py_root, pkg_python, ["*.exe", "*.dll", "*._pth", "*.zip"], [])
    py_dlls = py_root / "DLLs"
    if py_dlls.is_dir():
        dst_dlls = pkg_python / "DLLs"
        dst_dlls.mkdir(parents=True, exist_ok=True)
        _run_robocopy_checked(runner, py_dlls, dst_dlls, ["*.pyd", "*.dll"], ["/E"])
    py_lib = py_root / "Lib"
    if py_lib.is_dir():
        dst_lib = pkg_python / "Lib"
        dst_lib.mkdir(parents=True, exist_ok=True)
        _run_robocopy_checked(
            runner,
            py_lib,
            dst_lib,
            [],
            [
                "/E",
                "/XD",
                "__pycache__",
                "site-packages",
                "test",
                "tkinter",
                "idlelib",
                "turtledemo",
                "ensurepip",
                "venv",
                "pydoc_data",
            ],
        )

    expected_set = set(REQUIRED_SANDBOX_PACKAGE_REPO_FILES)
    for rel in REQUIRED_SANDBOX_PACKAGE_REPO_FILES:
        target = pkg_repo / rel
        if not target.is_file() or target.is_symlink() or target.stat().st_size <= 0:
            raise ControllerPrototypeError("PACKAGE_INCOMPLETE", f"Arquivo obrigatório ausente ou vazio: '{rel}'.")

    observed_files: set[str] = set()
    for p in pkg_repo.rglob("*"):
        if p.is_symlink():
            raise ControllerPrototypeError("PACKAGE_EXTRANEOUS_FILES", f"Symlink não permitido no pacote: '{p}'.")
        if p.is_file():
            observed_files.add(p.relative_to(pkg_repo).as_posix())

    extra = sorted(observed_files - expected_set)
    if extra:
        raise ControllerPrototypeError("PACKAGE_EXTRANEOUS_FILES", f"Arquivos fora da lista explícita: {extra}.")

    staged_py = pkg_python / "python.exe"
    if not staged_py.is_file() or staged_py.is_symlink() or staged_py.stat().st_size <= 0:
        raise ControllerPrototypeError("PACKAGE_INCOMPLETE", "python.exe ausente ou vazio no pacote.")

    if not report_dir.is_dir() or any(report_dir.iterdir()):
        raise ControllerPrototypeError("SESSION_DEST_NOT_EMPTY", f"Pasta de saída não está vazia: '{report_dir}'.")

    host_session_id = str(uuid.uuid4())
    created_at_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    (pkg_dir / "host_session_binding.json").write_text(
        json.dumps({"host_session_id": host_session_id}, indent=2, ensure_ascii=True) + "\n",
        encoding="utf-8",
    )
    expected_session_doc = {
        "schema_version": "coopera.b01r.host_expected_session.v1",
        "host_session_id": host_session_id,
        "session_dir": str(session_dir.resolve()),
        "expected_report_dir": str(report_dir.resolve()),
        "created_at_utc": created_at_utc,
    }
    (session_dir / "host_expected_session.json").write_text(
        json.dumps(expected_session_doc, indent=2, ensure_ascii=True) + "\n",
        encoding="utf-8",
    )
    (session_dir / "b01r_sandbox.wsb").write_text(_render_sandbox_wsb(pkg_dir, out_dir), encoding="utf-8")
    verify_ps1 = (
        '$ErrorActionPreference = "Stop"\n'
        f'$env:PYTHONPATH = "{repo_root}"\n'
        f'& "{Path(sys.executable).resolve()}" -B "{Path(__file__).resolve()}" '
        f'verify-host --session-dir "{session_dir.resolve()}"\n'
        "exit $LASTEXITCODE\n"
    )
    (session_dir / "conferir.ps1").write_text(verify_ps1, encoding="utf-8")
    (base_dir / "latest_session.txt").write_text(str(session_dir.resolve()) + "\n", encoding="utf-8")
    return session_dir


def write_sandbox_inventory_sha256sums(report_dir: Path) -> Path:
    """Grava SHA256SUMS.txt ordenado para os arquivos regulares em report_dir."""
    sums_path = report_dir / SANDBOX_INVENTORY_FILENAME
    lines: list[str] = []
    for p in sorted(report_dir.iterdir(), key=lambda x: x.name):
        if p.name == SANDBOX_INVENTORY_FILENAME or not p.is_file():
            continue
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        lines.append(f"{digest}  {p.name}")
    sums_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="ascii")
    return sums_path


def _parse_and_validate_inventory(report_dir: Path) -> dict[str, str]:
    sums_path = report_dir / SANDBOX_INVENTORY_FILENAME
    if not sums_path.is_file() or sums_path.is_symlink():
        raise ControllerPrototypeError("MISSING_INVENTORY", f"Inventário ausente: '{sums_path}'.")

    raw_lines = [ln.rstrip("\r\n") for ln in sums_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not raw_lines:
        raise ControllerPrototypeError("EMPTY_INVENTORY", f"Inventário vazio: '{sums_path}'.")

    parsed: dict[str, str] = {}
    for ln in raw_lines:
        parts = ln.split("  ", 1)
        if len(parts) != 2:
            raise ControllerPrototypeError("INVALID_INVENTORY_FORMAT", f"Linha inválida no inventário: '{ln}'.")
        hex_hash, entry_name = parts[0].strip().lower(), parts[1]
        if not _SHA256_HEX_RE.match(hex_hash):
            raise ControllerPrototypeError("INVALID_INVENTORY_FORMAT", f"Hash inválido no inventário: '{parts[0]}'.")
        if (
            not entry_name
            or ":" in entry_name
            or "/" in entry_name
            or "\\" in entry_name
            or ".." in entry_name
            or Path(entry_name).is_absolute()
            or Path(entry_name).name != entry_name
        ):
            raise ControllerPrototypeError(
                "INVENTORY_PATH_OUTSIDE_OUTPUT",
                f"Entrada fora da pasta de saída ou caminho proibido: '{entry_name}'.",
            )
        if entry_name in parsed:
            raise ControllerPrototypeError("DUPLICATE_INVENTORY_ENTRY", f"Entrada duplicada no inventário: '{entry_name}'.")
        if entry_name not in ALLOWED_SANDBOX_INVENTORY_ENTRIES:
            raise ControllerPrototypeError("UNEXPECTED_INVENTORY_FILENAME", f"Arquivo não previsto no inventário: '{entry_name}'.")
        parsed[entry_name] = hex_hash

    return parsed


def _assert_session_binding_matches_state(binding: Any, expected_state: PreparedControllerWorkspace) -> None:
    if not isinstance(binding, dict):
        raise ControllerPrototypeError("REPORT_SESSION_MISMATCH", "Bloco session_binding ausente no relatório.")
    expected_binding = {
        "guid": expected_state.guid,
        "launch_id": expected_state.launch_id,
        "disposable_root": str(expected_state.disposable_root),
        "appcontainer_name": expected_state.appcontainer_name,
        "appcontainer_sid": expected_state.appcontainer_sid,
    }
    for key, val in expected_binding.items():
        if binding.get(key) != val:
            raise ControllerPrototypeError("REPORT_SESSION_MISMATCH", f"Campo '{key}' do relatório diverge da sessão.")


def verify_host_sandbox_outputs(
    report_dir: Path,
    *,
    expected_session_dir: Path | None = None,
    mode: str | None = None,
    require_native_inspector: bool = True,
) -> dict[str, Any]:
    """Confere inventário, hashes, relatórios obrigatórios, diagnóstico, sessão do Host e término sem apagar falhas."""
    assert_operational_entrypoint_locked()
    if mode is not None and mode not in VALID_SANDBOX_MODES:
        raise ControllerPrototypeError("INVALID_SANDBOX_MODE", f"Modo de verificação inválido: {mode!r}.")

    expected_host_session_id: str | None = None
    expected_pinned_mode: str | None = None
    expected_file: Path | None = None
    if expected_session_dir is not None:
        expected_file = expected_session_dir / "host_expected_session.json"
        if not expected_file.is_file() or expected_file.is_symlink():
            raise ControllerPrototypeError("MISSING_HOST_EXPECTED_SESSION", f"Registro esperado ausente: '{expected_file}'.")
    else:
        inferred_expected = report_dir.parent.parent / "host_expected_session.json"
        if inferred_expected.is_file() and not inferred_expected.is_symlink():
            expected_file = inferred_expected

    if expected_file is not None:
        expected_doc = json.loads(expected_file.read_text(encoding="utf-8"))
        val = expected_doc.get("host_session_id") if isinstance(expected_doc, dict) else None
        if not isinstance(val, str) or not val.strip():
            raise ControllerPrototypeError("MISSING_HOST_EXPECTED_SESSION", "host_session_id inválido em host_expected_session.json.")
        expected_host_session_id = val.strip()
        raw_exp_mode = expected_doc.get("expected_mode") if isinstance(expected_doc, dict) else None
        if isinstance(raw_exp_mode, str) and raw_exp_mode.strip():
            if raw_exp_mode.strip() not in VALID_SANDBOX_MODES:
                raise ControllerPrototypeError(
                    "INVALID_SANDBOX_MODE",
                    f"expected_mode inválido em host_expected_session.json: {raw_exp_mode!r}.",
                )
            expected_pinned_mode = raw_exp_mode.strip()

    if mode is not None and expected_pinned_mode is not None and mode != expected_pinned_mode:
        raise ControllerPrototypeError(
            "SANDBOX_MODE_MISMATCH",
            f"Modo solicitado ({mode!r}) diverge do modo esperado da sessão ({expected_pinned_mode!r}).",
        )

    if not report_dir.is_dir() or report_dir.is_symlink():
        raise ControllerPrototypeError("MISSING_OUTPUT_DIR", f"Pasta de relatórios ausente: '{report_dir}'.")

    parsed_inventory = _parse_and_validate_inventory(report_dir)

    allowed_on_disk = ALLOWED_SANDBOX_INVENTORY_ENTRIES | {SANDBOX_INVENTORY_FILENAME}
    for entry in report_dir.iterdir():
        if entry.is_symlink() or not entry.is_file():
            raise ControllerPrototypeError("UNEXPECTED_OUTPUT_FILE", f"Item não regular na saída: '{entry.name}'.")
        if entry.name not in allowed_on_disk:
            raise ControllerPrototypeError("UNEXPECTED_OUTPUT_FILE", f"Arquivo não previsto na saída: '{entry.name}'.")

    has_diag = (
        (report_dir / DIAGNOSTIC_REPORT_FILENAME).is_file()
        or DIAGNOSTIC_REPORT_FILENAME in parsed_inventory
        or f"{DIAGNOSTIC_REPORT_FILENAME}.sha256" in parsed_inventory
    )
    has_trial = (
        (report_dir / "b01r_sandbox_trial_report.json").is_file()
        or "b01r_sandbox_trial_report.json" in parsed_inventory
        or "b01r_sandbox_trial_report.json.sha256" in parsed_inventory
    )
    has_boot = (
        (report_dir / CONFINED_BOOTSTRAP_REPORT_FILENAME).is_file()
        or CONFINED_BOOTSTRAP_REPORT_FILENAME in parsed_inventory
        or f"{CONFINED_BOOTSTRAP_REPORT_FILENAME}.sha256" in parsed_inventory
    )
    has_meta = (report_dir / "sandbox_session_meta.json").is_file() or "sandbox_session_meta.json" in parsed_inventory
    has_pos = (report_dir / "b01r_positive_control.json").is_file() or "b01r_positive_control.json" in parsed_inventory
    prepare_only_diag = bool(has_diag and not has_trial and not has_boot and not has_meta and not has_pos)

    explicit_mode = mode or expected_pinned_mode
    if explicit_mode is not None:
        resolved_mode = explicit_mode
    elif has_trial and has_boot:
        resolved_mode = SANDBOX_MODE_COMBINED
    elif has_boot:
        resolved_mode = SANDBOX_MODE_EXPERIMENTAL_ISOLATED
    else:
        resolved_mode = SANDBOX_MODE_STANDARD

    if prepare_only_diag:
        required_entries = set(OPTIONAL_SANDBOX_DIAGNOSTIC_ENTRIES)
        required_json_files: tuple[str, ...] = (DIAGNOSTIC_REPORT_FILENAME,)
    elif has_diag and not (
        (resolved_mode == SANDBOX_MODE_STANDARD and has_trial)
        or (resolved_mode == SANDBOX_MODE_EXPERIMENTAL_ISOLATED and has_boot)
        or (resolved_mode == SANDBOX_MODE_COMBINED and has_trial and has_boot)
    ):
        required_entries = set(PRE_TRIAL_SANDBOX_INVENTORY_ENTRIES) | set(OPTIONAL_SANDBOX_DIAGNOSTIC_ENTRIES)
        json_list = ["sandbox_session_meta.json", "b01r_positive_control.json"]
        if has_trial:
            required_entries |= {"b01r_sandbox_trial_report.json", "b01r_sandbox_trial_report.json.sha256"}
            json_list.append("b01r_sandbox_trial_report.json")
        if has_boot:
            required_entries |= set(EXPERIMENTAL_BOOTSTRAP_INVENTORY_ENTRIES)
            json_list.append(CONFINED_BOOTSTRAP_REPORT_FILENAME)
        json_list.append(DIAGNOSTIC_REPORT_FILENAME)
        required_json_files = tuple(json_list)
    elif resolved_mode == SANDBOX_MODE_EXPERIMENTAL_ISOLATED:
        if explicit_mode == SANDBOX_MODE_EXPERIMENTAL_ISOLATED and has_trial:
            raise ControllerPrototypeError(
                "UNEXPECTED_OUTPUT_FILE",
                "Relatório 'b01r_sandbox_trial_report.json' não previsto no modo experimental isolado.",
            )
        required_entries = set(EXPECTED_EXPERIMENTAL_ISOLATED_INVENTORY_ENTRIES)
        required_json_files = (
            "sandbox_session_meta.json",
            "b01r_positive_control.json",
            CONFINED_BOOTSTRAP_REPORT_FILENAME,
        )
        if has_diag:
            required_entries |= OPTIONAL_SANDBOX_DIAGNOSTIC_ENTRIES
            required_json_files = (*required_json_files, DIAGNOSTIC_REPORT_FILENAME)
    elif resolved_mode == SANDBOX_MODE_COMBINED:
        required_entries = set(EXPECTED_COMBINED_INVENTORY_ENTRIES)
        required_json_files = (
            *EXPECTED_SANDBOX_REPORT_JSON_FILES,
            CONFINED_BOOTSTRAP_REPORT_FILENAME,
        )
        if has_diag:
            required_entries |= OPTIONAL_SANDBOX_DIAGNOSTIC_ENTRIES
            required_json_files = (*required_json_files, DIAGNOSTIC_REPORT_FILENAME)
    else:
        if explicit_mode == SANDBOX_MODE_STANDARD and has_boot:
            raise ControllerPrototypeError(
                "UNEXPECTED_OUTPUT_FILE",
                f"Relatório '{CONFINED_BOOTSTRAP_REPORT_FILENAME}' não previsto no modo padrão.",
            )
        required_entries = set(EXPECTED_SANDBOX_INVENTORY_ENTRIES)
        required_json_files = EXPECTED_SANDBOX_REPORT_JSON_FILES
        if has_diag:
            required_entries |= OPTIONAL_SANDBOX_DIAGNOSTIC_ENTRIES
            required_json_files = (*EXPECTED_SANDBOX_REPORT_JSON_FILES, DIAGNOSTIC_REPORT_FILENAME)

    for req_name in sorted(required_entries):
        if not (report_dir / req_name).is_file() or req_name not in parsed_inventory:
            raise ControllerPrototypeError("MISSING_MANDATORY_REPORT", f"Arquivo obrigatório ausente: '{req_name}'.")

    for req_name in sorted(required_entries):
        file_bytes = (report_dir / req_name).read_bytes()
        actual_sha = hashlib.sha256(file_bytes).hexdigest()
        if actual_sha != parsed_inventory[req_name]:
            raise ControllerPrototypeError("REPORT_HASH_MISMATCH", f"Hash SHA256SUMS diverge para '{req_name}'.")

    for json_name in required_json_files:
        actual_sha = hashlib.sha256((report_dir / json_name).read_bytes()).hexdigest()
        sidecar_sha = (report_dir / f"{json_name}.sha256").read_text(encoding="utf-8").strip().lower()
        if actual_sha != sidecar_sha:
            raise ControllerPrototypeError("REPORT_HASH_MISMATCH", f"Sidecar .sha256 diverge para '{json_name}'.")

    if prepare_only_diag:
        diag_doc = json.loads((report_dir / DIAGNOSTIC_REPORT_FILENAME).read_text(encoding="utf-8"))
        if not isinstance(diag_doc, dict) or diag_doc.get("operational_entrypoint_locked") is not True:
            raise ControllerPrototypeError(
                "OPERATIONAL_GATE_UNLOCKED",
                "Metadado operational_entrypoint_locked deve ser True no diagnóstico de preparação.",
            )
        diag_binding = diag_doc.get("session_binding")
        if not isinstance(diag_binding, dict) or any(
            not isinstance(diag_binding.get(k), str) or not str(diag_binding.get(k)).strip()
            for k in ("guid", "launch_id", "disposable_root", "appcontainer_name")
        ):
            raise ControllerPrototypeError(
                "REPORT_SESSION_MISMATCH",
                "Bloco session_binding incompleto no diagnóstico de preparação.",
            )
        if expected_host_session_id is not None and diag_binding.get("host_session_id") != expected_host_session_id:
            raise ControllerPrototypeError(
                "HOST_SESSION_MISMATCH",
                f"Diagnóstico de preparação diverge da sessão do Host '{expected_host_session_id}'.",
            )
        worker_diag = diag_doc.get("launcher_worker_diagnostics") or {}
        last_stage = worker_diag.get("last_stage_reached", "N/A") if isinstance(worker_diag, dict) else "N/A"
        raise ControllerPrototypeError(
            "PREPARE_FAILED_DIAGNOSTIC_RECORDED",
            f"Falha na preparação registrada ({diag_doc.get('error_code')}) no estágio '{last_stage}'.",
        )

    meta = json.loads((report_dir / "sandbox_session_meta.json").read_text(encoding="utf-8"))
    required_meta_keys = (
        "disposable_root",
        "external_report_dir",
        "guid",
        "launch_id",
        "appcontainer_name",
        "appcontainer_sid",
        "sentinels",
    )
    if not isinstance(meta, dict) or any(k not in meta for k in required_meta_keys):
        raise ControllerPrototypeError("REPORT_SESSION_MISMATCH", "Metadados de sessão incompletos em sandbox_session_meta.json.")
    if meta.get("operational_entrypoint_locked") is not True:
        raise ControllerPrototypeError("OPERATIONAL_GATE_UNLOCKED", "Metadado operational_entrypoint_locked deve ser True.")

    sentinels = _sentinels_from_dict(meta["sentinels"])
    collector_acc = _coerce_account_identity(meta.get("collector_account"))
    launcher_acc = _coerce_account_identity(meta.get("launcher_account"))
    expected_state = PreparedControllerWorkspace(
        disposable_root=Path(meta["disposable_root"]),
        external_report_dir=Path(meta["external_report_dir"]),
        guid=str(meta["guid"]),
        launch_id=str(meta["launch_id"]),
        appcontainer_name=str(meta["appcontainer_name"]),
        appcontainer_sid=str(meta["appcontainer_sid"]),
        sentinels=sentinels,
        collector_account=collector_acc,
        launcher_account=launcher_acc,
        resource_ownership=dict(meta.get("resource_ownership") or {}),
    )
    validate_two_account_resource_ownership(meta.get("resource_ownership"), expected_state)

    pos_doc = json.loads((report_dir / "b01r_positive_control.json").read_text(encoding="utf-8"))
    pos_ctrl = pos_doc.get("positive_control") if isinstance(pos_doc, dict) else None
    if (
        not isinstance(pos_ctrl, dict)
        or pos_ctrl.get("network_reachable") is not True
        or pos_ctrl.get("sentinels_exist") is not True
        or pos_ctrl.get("sentinels_readable_by_control") is not True
    ):
        raise ControllerPrototypeError("POSITIVE_CONTROL_FAILED", "Controle positivo reprovado em b01r_positive_control.json.")

    if has_diag and (
        (resolved_mode == SANDBOX_MODE_STANDARD and not has_trial)
        or (resolved_mode == SANDBOX_MODE_EXPERIMENTAL_ISOLATED and not has_boot)
        or (resolved_mode == SANDBOX_MODE_COMBINED and not (has_trial and has_boot))
    ):
        diag_doc = json.loads((report_dir / DIAGNOSTIC_REPORT_FILENAME).read_text(encoding="utf-8"))
        _assert_session_binding_matches_state(diag_doc.get("session_binding") if isinstance(diag_doc, dict) else None, expected_state)
        validate_two_account_resource_ownership(
            diag_doc.get("resource_ownership") if isinstance(diag_doc, dict) else None,
            expected_state,
        )
        if expected_host_session_id is not None:
            meta_host_id = meta.get("host_session_id")
            pos_host_id = pos_doc.get("host_session_id") if isinstance(pos_doc, dict) else None
            diag_host_id = diag_doc.get("session_binding", {}).get("host_session_id") if isinstance(diag_doc, dict) else None
            if meta_host_id != expected_host_session_id or pos_host_id != expected_host_session_id or diag_host_id != expected_host_session_id:
                raise ControllerPrototypeError(
                    "HOST_SESSION_MISMATCH",
                    f"Sessão divergente do registro do Host '{expected_host_session_id}'.",
                )
        raise ControllerPrototypeError(
            "CREATION_FAILED_DIAGNOSTIC_RECORDED",
            f"Falha pré-relatório registrada ({diag_doc.get('error_code')}) na etapa '{diag_doc.get('failed_stage')}'.",
        )

    trial_report: dict[str, Any] | None = None
    boot_report: dict[str, Any] | None = None
    if resolved_mode in (SANDBOX_MODE_STANDARD, SANDBOX_MODE_COMBINED):
        trial_report = validate_external_report_for_cleanup(
            report_path=report_dir / "b01r_sandbox_trial_report.json",
            expected_state=expected_state,
        )
    if resolved_mode in (SANDBOX_MODE_EXPERIMENTAL_ISOLATED, SANDBOX_MODE_COMBINED):
        boot_report = validate_confined_bootstrap_report_for_cleanup(
            report_path=report_dir / CONFINED_BOOTSTRAP_REPORT_FILENAME,
            expected_state=expected_state,
            require_native_inspector=require_native_inspector,
        )

    if expected_host_session_id is not None:
        meta_host_id = meta.get("host_session_id")
        pos_host_id = pos_doc.get("host_session_id") if isinstance(pos_doc, dict) else None
        trial_host_id = (
            trial_report.get("session_binding", {}).get("host_session_id") if trial_report is not None else expected_host_session_id
        )
        boot_host_id = (
            boot_report.get("session_binding", {}).get("host_session_id") if boot_report is not None else expected_host_session_id
        )
        if (
            meta_host_id != expected_host_session_id
            or pos_host_id != expected_host_session_id
            or trial_host_id != expected_host_session_id
            or boot_host_id != expected_host_session_id
        ):
            raise ControllerPrototypeError(
                "HOST_SESSION_MISMATCH",
                (
                    f"Sessão divergente do registro do Host '{expected_host_session_id}': "
                    f"meta={meta_host_id!r}, control={pos_host_id!r}, trial={trial_host_id!r}, boot={boot_host_id!r}."
                ),
            )

    return {
        "mode": resolved_mode,
        "session_meta": meta,
        "positive_control": pos_ctrl,
        "trial_report": trial_report,
        "confined_bootstrap_report": boot_report,
    }


def _resolve_default_site_packages(repo_root: Path) -> Path:
    """Resolve diretório de dependências explícito (pacote convidado `C:\\pkg\\deps\\site-packages` ou `.venv`)."""
    candidates = [
        repo_root.parent / "deps" / "site-packages",
        repo_root / ".venv" / "Lib" / "site-packages",
    ]
    for cand in candidates:
        if cand.is_dir() and not cand.is_symlink():
            return cand.resolve()
    raise ControllerPrototypeError(
        "MISSING_SITE_PACKAGES",
        f"Diretório de dependências não encontrado em: {[str(c) for c in candidates]}.",
    )


def collect_experimental_confined_src_files(repo_root: Path) -> tuple[str, ...]:
    """Enumera arquivos Python de `src/coopera` excluindo `presentation` e `__pycache__`."""
    coopera_root = repo_root / "src" / "coopera"
    if not coopera_root.is_dir() or coopera_root.is_symlink():
        raise ControllerPrototypeError("PACKAGE_INCOMPLETE", f"Diretório ausente ou inválido: '{coopera_root}'.")
    collected: list[str] = []
    for p in sorted(coopera_root.rglob("*.py")):
        if p.is_symlink():
            raise ControllerPrototypeError("PACKAGE_EXTRANEOUS_FILES", f"Symlink não permitido em src: '{p}'.")
        rel = p.relative_to(repo_root)
        parts = rel.parts
        if "__pycache__" in parts or "presentation" in parts:
            continue
        collected.append(rel.as_posix())
    if not collected:
        raise ControllerPrototypeError("PACKAGE_INCOMPLETE", "Nenhum arquivo .py encontrado em src/coopera.")
    return tuple(collected)


def _rmtree_disposable_tree(root: Path) -> None:
    """Remove árvore descartável limpando atributos somente-leitura com breve retentativa no Windows."""
    import stat as _stat

    def _onexc(func: Callable[..., Any], path: str, exc: BaseException) -> None:
        try:
            os.chmod(path, _stat.S_IWRITE | _stat.S_IREAD)
        except OSError:
            pass
        for _ in range(5):
            try:
                func(path)
                return
            except PermissionError:
                time.sleep(0.05)
        raise exc

    shutil.rmtree(root, onexc=_onexc)


def _ignore_site_packages_artifacts(src_dir: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    src_base = Path(src_dir).name.lower()
    for name in names:
        low = name.lower()
        if (
            name == "__pycache__"
            or (low == "tests" and src_base in {"colorama", "packaging", "iniconfig", "pluggy"})
            or low.endswith(".pyc")
            or low.endswith(".pyo")
            or low.endswith(".pth")
            or low.endswith(".dist-info")
            or low in {"sitecustomize.py", "usercustomize.py"}
        ):
            ignored.add(name)
    return ignored


def _stage_allowlisted_site_packages(source_site_packages: Path, dst_site_packages: Path) -> dict[str, Any]:
    """Copia apenas a lista fechada de dependências e valida ausência de .pth, plugins e extras."""
    if not source_site_packages.is_dir() or source_site_packages.is_symlink():
        raise ControllerPrototypeError(
            "MISSING_SITE_PACKAGES",
            f"Diretório de site-packages inválido: '{source_site_packages}'.",
        )
    dst_site_packages.mkdir(parents=True, exist_ok=True)
    staged_entries: list[str] = []
    for item_name in EXPERIMENTAL_CONFINED_SITE_PACKAGES_ALLOWLIST:
        src_item = source_site_packages / item_name
        if src_item.is_symlink() or not src_item.exists():
            raise ControllerPrototypeError(
                "PACKAGE_INCOMPLETE",
                f"Dependência obrigatória ausente ou symlink em site-packages: '{item_name}'.",
            )
        dst_item = dst_site_packages / item_name
        if item_name == "pygments" and src_item.is_dir():
            for rel_pyg in EXPERIMENTAL_CONFINED_PYGMENTS_SUBSET:
                src_f = src_item / rel_pyg
                if not src_f.is_file() or src_f.is_symlink():
                    raise ControllerPrototypeError(
                        "PACKAGE_INCOMPLETE",
                        f"Arquivo obrigatório ausente no subconjunto pygments: 'pygments/{rel_pyg}'.",
                    )
                dst_f = dst_item / rel_pyg
                dst_f.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_f, dst_f)
        elif src_item.is_dir():
            shutil.copytree(src_item, dst_item, ignore=_ignore_site_packages_artifacts, dirs_exist_ok=True)
        elif src_item.is_file():
            shutil.copy2(src_item, dst_item)
        else:
            raise ControllerPrototypeError("PACKAGE_INCOMPLETE", f"Item inválido em site-packages: '{item_name}'.")
        staged_entries.append(item_name)

    observed_top = {p.name for p in dst_site_packages.iterdir()}
    expected_top = set(EXPERIMENTAL_CONFINED_SITE_PACKAGES_ALLOWLIST)
    extra_top = sorted(observed_top - expected_top)
    if extra_top:
        raise ControllerPrototypeError(
            "PACKAGE_EXTRANEOUS_FILES",
            f"Dependências fora da lista explícita em site-packages: {extra_top}.",
        )

    file_count = 0
    for p in dst_site_packages.rglob("*"):
        if p.is_symlink():
            raise ControllerPrototypeError("PACKAGE_EXTRANEOUS_FILES", f"Symlink proibido em deps_ro: '{p}'.")
        if p.is_file():
            file_count += 1
            low_name = p.name.lower()
            if low_name.endswith(".pth") or low_name in {"sitecustomize.py", "usercustomize.py"}:
                raise ControllerPrototypeError(
                    "PACKAGE_EXTRANEOUS_FILES",
                    f"Arquivo de autoexecução proibido em deps_ro: '{p.name}'.",
                )
            if p.parent == dst_site_packages and low_name.startswith("pytest_"):
                raise ControllerPrototypeError(
                    "PACKAGE_EXTRANEOUS_FILES",
                    f"Plugin externo pytest proibido em deps_ro: '{p.name}'.",
                )

    return {
        "allowlist": sorted(staged_entries),
        "excluded_packages": list(EXPERIMENTAL_CONFINED_EXCLUDED_PACKAGES),
        "file_count": file_count,
    }


def stage_experimental_confined_bootstrap_assets(
    *,
    disposable_root: Path,
    repo_root: Path,
    source_site_packages: Path,
    runtime_python_exe: Path,
    manifest_out_path: Path | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    """Prepara repo_ro mínimo e deps_ro/site-packages inventariados estritamente em disposable_root."""
    assert_operational_entrypoint_locked()
    staged_repo_ro = disposable_root / "repo_ro"
    staged_site_packages = disposable_root / "deps_ro" / "site-packages"
    assert_path_within_disposable_root(staged_repo_ro, disposable_root)
    assert_path_within_disposable_root(staged_site_packages, disposable_root)

    staged_repo_ro.mkdir(parents=True, exist_ok=True)
    src_files = collect_experimental_confined_src_files(repo_root)
    expected_repo_files = tuple(sorted((*EXPERIMENTAL_CONFINED_BOOTSTRAP_TEST_FILES, *src_files)))

    repo_inventory: list[dict[str, Any]] = []
    for rel in expected_repo_files:
        src_file = repo_root / rel
        if not src_file.is_file() or src_file.is_symlink() or src_file.stat().st_size <= 0:
            raise ControllerPrototypeError("PACKAGE_INCOMPLETE", f"Arquivo obrigatório ausente ou vazio: '{rel}'.")
        dst_file = staged_repo_ro / rel
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)
        raw = dst_file.read_bytes()
        repo_inventory.append(
            {
                "path": rel,
                "size_bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )

    observed_repo_files: set[str] = set()
    for p in staged_repo_ro.rglob("*"):
        if p.is_symlink():
            raise ControllerPrototypeError("PACKAGE_EXTRANEOUS_FILES", f"Symlink não permitido em repo_ro: '{p}'.")
        if p.is_file():
            observed_repo_files.add(p.relative_to(staged_repo_ro).as_posix())
    extra_repo = sorted(observed_repo_files - set(expected_repo_files))
    if extra_repo:
        raise ControllerPrototypeError("PACKAGE_EXTRANEOUS_FILES", f"Arquivos extras em repo_ro: {extra_repo}.")

    deps_info = _stage_allowlisted_site_packages(source_site_packages, staged_site_packages)
    runtime_sha = (
        hashlib.sha256(runtime_python_exe.read_bytes()).hexdigest()
        if runtime_python_exe.is_file()
        else ""
    )

    manifest_body: dict[str, Any] = {
        "schema_version": "coopera.b01r.confined_bootstrap_package_manifest.v1",
        "operational_entrypoint_locked": not TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
        "runtime": {
            "python_exe_name": runtime_python_exe.name,
            "python_exe_sha256": runtime_sha,
        },
        "target": EXPERIMENTAL_CONFINED_PYTEST_TARGET,
        "test_files": list(EXPERIMENTAL_CONFINED_BOOTSTRAP_TEST_FILES),
        "src_files_count": len(src_files),
        "repo_files_inventory": repo_inventory,
        "site_packages": deps_info,
    }
    manifest_digest = hashlib.sha256(_canonical_json_bytes(manifest_body)).hexdigest()
    manifest = {**manifest_body, "manifest_digest_sha256": manifest_digest}

    if manifest_out_path is not None:
        assert_path_within_disposable_root(manifest_out_path, disposable_root)
        manifest_out_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_out_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")

    return staged_repo_ro, staged_site_packages, manifest


def evaluate_confined_bootstrap_acceptance(
    *,
    terminated: bool,
    exit_code: int | None,
    bootstrap_report: Mapping[str, Any] | None,
    expected_session_guid: str,
    expected_launch_id: str,
    expected_appcontainer_sid: str,
    require_native_inspector: bool = True,
) -> tuple[bool, tuple[str, ...]]:
    """Valida critérios observáveis do ensaio experimental de bootstrap + alvo mínimo pytest."""
    reasons: list[str] = []
    if not terminated:
        reasons.append("BOOTSTRAP_CHILD_NOT_TERMINATED")
    if exit_code != 0:
        reasons.append(f"BOOTSTRAP_CHILD_NONZERO_EXIT:{exit_code}")
    if not isinstance(bootstrap_report, Mapping):
        reasons.append("MISSING_CONFINED_BOOTSTRAP_REPORT")
        return False, tuple(reasons)

    if bootstrap_report.get("experimental_confined_bootstrap") is not True:
        reasons.append("NOT_EXPERIMENTAL_BOOTSTRAP_MODE")
    if bootstrap_report.get("operational_entrypoint_locked") is not True or TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED:
        reasons.append("OPERATIONAL_GATE_UNLOCKED")
    if bootstrap_report.get("exit_code") != 0:
        reasons.append(f"REPORT_NONZERO_EXIT:{bootstrap_report.get('exit_code')}")
    if bootstrap_report.get("probe_error") is not None:
        reasons.append(f"BOOTSTRAP_PROBE_ERROR:{bootstrap_report.get('probe_error')}")
    if bootstrap_report.get("session_guid") != expected_session_guid:
        reasons.append("BOOTSTRAP_SESSION_GUID_MISMATCH")
    if bootstrap_report.get("launch_id") != expected_launch_id:
        reasons.append("BOOTSTRAP_LAUNCH_ID_MISMATCH")
    if bootstrap_report.get("second_barrier_before_coopera_imports") is not True:
        reasons.append("SECOND_BARRIER_ORDER_NOT_PROVEN")
    if bootstrap_report.get("basetemp_created") is not True:
        reasons.append("BASETEMP_NOT_CREATED")
    if bootstrap_report.get("site_modules") != []:
        reasons.append("SITE_MODULE_LOADED")
    if bootstrap_report.get("external_plugin_modules_count") != 0:
        reasons.append("EXTERNAL_PYTEST_PLUGIN_LOADED")
    if int(bootstrap_report.get("pytest_modules_count") or 0) <= 0:
        reasons.append("PYTEST_NOT_IMPORTED")
    if int(bootstrap_report.get("coopera_modules_count") or 0) <= 0:
        reasons.append("COOPERA_NOT_IMPORTED_AFTER_BARRIER")

    sys_flags = bootstrap_report.get("sys_flags")
    if (
        not isinstance(sys_flags, Mapping)
        or sys_flags.get("isolated") != 1
        or sys_flags.get("no_site") != 1
        or sys_flags.get("dont_write_bytecode") != 1
    ):
        reasons.append("PYTHON_FLAGS_ISB_NOT_ENFORCED")

    inspector_kind = bootstrap_report.get("os_inspector_kind")
    if require_native_inspector:
        if inspector_kind != "NATIVE_WIN32":
            reasons.append(f"NON_NATIVE_OS_INSPECTOR:{inspector_kind}")
    elif inspector_kind not in {"NATIVE_WIN32", "SYNTHETIC_DOUBLE"}:
        reasons.append(f"INVALID_OS_INSPECTOR_KIND:{inspector_kind}")

    snap = bootstrap_report.get("process_snapshot")
    if isinstance(snap, Mapping):
        if snap.get("token_mode") != "APPCONTAINER":
            reasons.append("SNAPSHOT_NOT_APPCONTAINER")
        if snap.get("token_sid") != expected_appcontainer_sid:
            reasons.append("SNAPSHOT_APPCONTAINER_SID_MISMATCH")
        if snap.get("token_elevation") != 0 or snap.get("has_admin_group") is not False:
            reasons.append("SNAPSHOT_ELEVATED_OR_ADMIN")
        if snap.get("network_capabilities") != []:
            reasons.append("SNAPSHOT_UNEXPECTED_CAPABILITIES")
        if (
            snap.get("is_in_job") is not True
            or snap.get("job_kill_on_close") is not True
            or snap.get("job_breakaway_allowed") is not False
        ):
            reasons.append("SNAPSHOT_JOB_LIMITS_INVALID")
    elif require_native_inspector:
        reasons.append("MISSING_PROCESS_SNAPSHOT")

    return len(reasons) == 0, tuple(reasons)


def stage_host_confined_bootstrap_package(
    *,
    base_dir: Path,
    repo_root: Path,
    source_site_packages: Path | None = None,
    python_base_prefix: Path | None = None,
    session_dir: Path | None = None,
    robocopy_runner: Callable[[list[str]], int] | None = None,
    expected_mode: str = SANDBOX_MODE_EXPERIMENTAL_ISOLATED,
) -> Path:
    """Empacota no Host a sessão experimental de bootstrap confinado (runtime + repo mínimo + deps)."""
    assert_operational_entrypoint_locked()
    assert_no_external_authority_override_env()
    if expected_mode not in (SANDBOX_MODE_EXPERIMENTAL_ISOLATED, SANDBOX_MODE_COMBINED):
        raise ControllerPrototypeError("INVALID_SANDBOX_MODE", f"Modo experimental inválido no pacote: {expected_mode!r}.")
    repo_root = repo_root.resolve()
    sp_root = (
        source_site_packages.resolve()
        if source_site_packages is not None
        else _resolve_default_site_packages(repo_root)
    )
    sess = stage_host_sandbox_package(
        base_dir=base_dir,
        repo_root=repo_root,
        python_base_prefix=python_base_prefix,
        session_dir=session_dir,
        robocopy_runner=robocopy_runner,
    )
    pkg_dir = sess / "pkg"
    pkg_repo = pkg_dir / "repo"
    pkg_deps_sp = pkg_dir / "deps" / "site-packages"

    extra_repo_files = (
        *EXPERIMENTAL_CONFINED_BOOTSTRAP_TEST_FILES,
        "scripts/b01r_sandbox/06-ensaio-bootstrap-confinado.ps1",
        "scripts/b01r_sandbox/07-prova-criacao-token.ps1",
        "scripts/b01r_sandbox/08-provisionar-autoridade.ps1",
        *collect_experimental_confined_src_files(repo_root),
    )
    for rel in sorted(set(extra_repo_files)):
        src_file = repo_root / rel
        if not src_file.is_file() or src_file.is_symlink():
            raise ControllerPrototypeError("PACKAGE_INCOMPLETE", f"Arquivo obrigatório ausente: '{rel}'.")
        dst_file = pkg_repo / rel
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)

    deps_info = _stage_allowlisted_site_packages(sp_root, pkg_deps_sp)
    expected_session_file = sess / "host_expected_session.json"
    expected_session_doc = json.loads(expected_session_file.read_text(encoding="utf-8"))
    expected_session_doc["expected_mode"] = expected_mode
    expected_session_file.write_text(json.dumps(expected_session_doc, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    binding_file = pkg_dir / "host_session_binding.json"
    binding_doc = json.loads(binding_file.read_text(encoding="utf-8"))
    binding_doc["expected_mode"] = expected_mode
    binding_file.write_text(json.dumps(binding_doc, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")

    verify_ps1 = (
        '$ErrorActionPreference = "Stop"\n'
        f'$env:PYTHONPATH = "{repo_root}"\n'
        f'& "{Path(sys.executable).resolve()}" -B "{Path(__file__).resolve()}" '
        f'verify-host --session-dir "{sess.resolve()}" --mode "{expected_mode}"\n'
        "exit $LASTEXITCODE\n"
    )
    (sess / "conferir.ps1").write_text(verify_ps1, encoding="utf-8")

    host_manifest = {
        "schema_version": "coopera.b01r.confined_bootstrap_host_package.v1",
        "operational_entrypoint_locked": not TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
        "expected_mode": expected_mode,
        "target": EXPERIMENTAL_CONFINED_PYTEST_TARGET,
        "repo_files_count": sum(1 for p in pkg_repo.rglob("*") if p.is_file()),
        "site_packages": deps_info,
        "python_exe": "python/python.exe",
    }
    (pkg_dir / "confined_bootstrap_host_manifest.json").write_text(
        json.dumps(host_manifest, indent=2, ensure_ascii=True) + "\n",
        encoding="utf-8",
    )
    return sess


if __name__ == "__main__":
    raise SystemExit(_cli_main())
