# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Coleta de perfil e retorno nativo para a prova descartável."""

import ctypes
import os
import re
import sys
import threading
import time
import uuid
from ctypes import wintypes as wt
from pathlib import Path

from tests.bootstrap_context import _SID_AND_ATTRIBUTES, Win32OSProcessInspector
from tests.controller_provisioning_identity import read_current_windows_identity
from tests.experimental_launcher_token import inspect_primary_token


def trace_controls():
    """Realiza leituras conhecidas com nomes únicos para validar a captura."""
    import winreg

    marker = f"coopera_trace_missing_{uuid.uuid4().hex}"
    report = {"pid": os.getpid(), "start_utc_ns": time.time_ns(), "marker": marker, "controls": {}}

    def measure(name, operation):
        try:
            operation()
            report["controls"][name] = {"winerror": 0}
        except OSError as exc:
            report["controls"][name] = {"winerror": exc.winerror, "errno": exc.errno}

    def read_file(path):
        with open(path, "rb") as handle:
            handle.read(1)

    def open_key(path):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ):
            pass

    measure("file_exists", lambda: read_file(sys.executable))
    measure("file_missing", lambda: read_file(str(Path(sys.executable).parent / marker)))
    measure("registry_exists", lambda: open_key("Software"))
    measure("registry_missing", lambda: open_key("Software\\" + marker))
    report["end_utc_ns"] = time.time_ns()
    return report


def observe_registry_context():
    """Mede somente os nomes das raízes abertas, sem consultar valores."""
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    native = ctypes.WinDLL("ntdll")
    adv.RegOpenCurrentUser.argtypes = [wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    adv.RegOpenCurrentUser.restype = wt.LONG
    adv.RegOpenKeyExW.argtypes = [wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    adv.RegOpenKeyExW.restype = wt.LONG
    adv.RegCloseKey.argtypes = [wt.HANDLE]
    adv.RegCloseKey.restype = wt.LONG
    native.NtQueryKey.argtypes = [wt.HANDLE, wt.INT, wt.LPVOID, wt.ULONG, ctypes.POINTER(wt.ULONG)]
    native.NtQueryKey.restype = wt.LONG

    def observe(open_key):
        handle = wt.HANDLE()
        status = int(open_key(ctypes.byref(handle)))
        entry = {"status": status, "key_name": None}
        if status:
            return entry
        try:
            length = wt.ULONG()
            result = native.NtQueryKey(handle, 3, None, 0, ctypes.byref(length))
            if result & 0xFFFFFFFF not in (0xC0000023, 0x80000005) or not 4 <= length.value <= 65536:
                entry["ntstatus"] = f"0x{result & 0xffffffff:08X}"
                return entry
            buffer = ctypes.create_string_buffer(length.value)
            result = native.NtQueryKey(handle, 3, buffer, len(buffer), ctypes.byref(length))
            if result:
                entry["ntstatus"] = f"0x{result & 0xffffffff:08X}"
                return entry
            count = ctypes.cast(buffer, ctypes.POINTER(wt.ULONG)).contents.value
            if count % 2 or count > len(buffer) - 4:
                raise ValueError("Nome de chave do registro truncado.")
            entry["key_name"] = bytes(buffer[4:4 + count]).decode("utf-16-le")
            return entry
        finally:
            adv.RegCloseKey(handle)

    hkcu = wt.HANDLE(ctypes.c_ssize_t(-2147483647).value)

    def open_thread_software(out):
        root = wt.HANDLE()
        status = adv.RegOpenCurrentUser(0x0008, ctypes.byref(root))
        if status:
            return status
        try:
            return adv.RegOpenKeyExW(root, "Software", 0, 0x0001, out)
        finally:
            adv.RegCloseKey(root)

    return {
        "cached_hkcu": observe(lambda out: adv.RegOpenKeyExW(hkcu, "Software", 0, 0x0001, out)),
        "thread_current_user": observe(open_thread_software),
    }


def get_profile_folder(appcontainer_sid):
    if not isinstance(appcontainer_sid, str) or not re.fullmatch(r"S-1-15-2-(?:[0-9]+-)*[0-9]+", appcontainer_sid):
        raise ValueError("SID AppContainer inválido.")
    lookup = ctypes.WinDLL("userenv").GetAppContainerFolderPath
    lookup.argtypes = [wt.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    lookup.restype = ctypes.c_long
    free = ctypes.WinDLL("ole32").CoTaskMemFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    folder = ctypes.c_void_p()
    status = lookup(appcontainer_sid, ctypes.byref(folder))
    try:
        return {
            "hresult": f"0x{status & 0xffffffff:08X}",
            "folder_exists": Path(ctypes.wstring_at(folder)).is_dir() if status == 0 and folder.value else None,
        }
    finally:
        if folder.value:
            free(folder)


def observe_launcher_process_profile(appcontainer_sid, *, expected_launcher_sid):
    user_sid, elevated, confined, _ = read_current_windows_identity()
    if user_sid != expected_launcher_sid or elevated or confined:
        raise PermissionError("O processo de consulta não corresponde ao lançador padrão.")
    return {"user_sid": user_sid, "pid": os.getpid(), **get_profile_folder(appcontainer_sid),
            "registry_context": observe_registry_context()}


def trace_boundary(marker):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Software\\" + marker, 0, winreg.KEY_READ):
            pass
    except FileNotFoundError:
        return
    raise RuntimeError("Marcador de rastreamento não era exclusivo.")


def record_native_call(report, api, call, *, get_error=ctypes.get_last_error, require_success=True):
    boundaries = None
    if report is not None and api == "CreateProcessAsUserW":
        marker = "coopera_boundary_" + uuid.uuid4().hex
        boundaries = {"before": marker + "_before", "after": marker + "_after"}
        trace_boundary(boundaries["before"])
    start = time.time_ns() if report is not None else None
    result = call()
    error = 0 if result else get_error()
    boundary_error = None
    if boundaries:
        try:
            trace_boundary(boundaries["after"])
        except Exception as exc:
            boundary_error = type(exc).__name__
    if report is not None:
        entry = {"api": api, "success": bool(result), "winerror": error, "pid": os.getpid(),
                 "start_utc_ns": start, "end_utc_ns": time.time_ns()}
        if boundaries:
            entry["trace_boundaries"] = boundaries
            if boundary_error:
                entry["trace_boundary_error"] = boundary_error
        report.append(entry)
    if require_success and not result:
        raise ctypes.WinError(error)
    return result


def compare_profile_contexts(*, lookup, impersonate, revert, verify, park, report, inspect_thread=None, expected_sid=None):
    report["controller"] = lookup()
    impersonate()
    try:
        if inspect_thread is not None:
            try:
                thread = inspect_thread()
                report["thread_token"] = thread
            except Exception as exc:
                report["thread_token"] = {"status": "UNAVAILABLE", "failure_type": type(exc).__name__,
                                          "winerror": getattr(exc, "winerror", None)}
                thread = {}
            if thread.get("user_sid") != expected_sid or thread.get("impersonation_level") not in (2, 3):
                report["launcher"] = {"status": "INCONCLUSIVE_IMPERSONATION"}
            else:
                report["launcher"] = lookup()
        else:
            report["launcher"] = lookup()
    finally:
        try:
            revert()
            verify()
        except BaseException as exc:
            report["identity_restore"] = "UNCONFIRMED"
            park()
            raise RuntimeError("Identidade não restaurada.") from exc
        report["identity_restore"] = "CONFIRMED"
    report["controller_after_revert"] = lookup()


def inspect_current_thread_token(backend):
    kernel, adv = backend._k32, backend._adv
    kernel.GetCurrentThread.restype = wt.HANDLE
    adv.OpenThreadToken.argtypes = [wt.HANDLE, wt.DWORD, wt.BOOL, ctypes.POINTER(wt.HANDLE)]
    adv.OpenThreadToken.restype = wt.BOOL
    token = wt.HANDLE()
    if not adv.OpenThreadToken(kernel.GetCurrentThread(), 0x0008, True, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        inspector = Win32OSProcessInspector()
        user = inspector._get_token_var(adv, token.value, 1, label="ThreadTokenUser")
        if len(user) < ctypes.sizeof(_SID_AND_ATTRIBUTES):
            raise ValueError("SID de thread truncado.")
        sid = ctypes.cast(user, ctypes.POINTER(_SID_AND_ATTRIBUTES)).contents.Sid
        level = inspector._get_token_var(adv, token.value, 9, label="TokenImpersonationLevel")
        if len(level) < ctypes.sizeof(wt.DWORD):
            raise ValueError("Nível de impersonação truncado.")
        return {
            "user_sid": inspector._sid_to_string(kernel, adv, sid, label="ThreadTokenUser"),
            "impersonation_level": ctypes.cast(level, ctypes.POINTER(wt.DWORD)).contents.value,
        }
    finally:
        kernel.CloseHandle(token)


def collect_profile_contexts(backend, token, *, appcontainer_sid, launcher_sid, controller_sid, report,
                             measure_profile=True):
    adv = backend._adv
    identity = inspect_primary_token(token)
    if identity.user_sid != launcher_sid or not identity.is_primary:
        raise PermissionError("Token de consulta não corresponde ao lançador.")
    adv.ImpersonateLoggedOnUser.argtypes = [wt.HANDLE]
    adv.ImpersonateLoggedOnUser.restype = wt.BOOL
    adv.RevertToSelf.argtypes = []
    adv.RevertToSelf.restype = wt.BOOL
    def call_checked(fn, *args):
        if not fn(*args):
            raise ctypes.WinError(ctypes.get_last_error())

    def verify():
        if read_current_windows_identity()[0] != controller_sid:
            raise PermissionError("Identidade do controlador não foi restaurada.")

    compare_profile_contexts(
        lookup=(lambda: {**get_profile_folder(appcontainer_sid), "registry_context": observe_registry_context()})
        if measure_profile else (lambda: {"status": "NOT_EXECUTED"}),
        impersonate=lambda: call_checked(adv.ImpersonateLoggedOnUser, token),
        revert=lambda: call_checked(adv.RevertToSelf), verify=verify,
        park=lambda: threading.Event().wait(), report=report,
        inspect_thread=lambda: inspect_current_thread_token(backend), expected_sid=launcher_sid,
    )
