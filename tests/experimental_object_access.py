# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Observação da DACL Win32 com tokens reais, sem executar o filho suspenso."""

import ctypes
import inspect
from contextlib import ExitStack
from ctypes import wintypes as wt

_RIGHTS = {
    "process": {"terminate": 0x0001, "vm_write": 0x0020, "duplicate_handle": 0x0040, "suspend_resume": 0x0800},
    "thread": {"terminate": 0x0001, "suspend_resume": 0x0002, "set_context": 0x0010},
    "job": {"assign_process": 0x0001, "set_attributes": 0x0002, "terminate": 0x0008},
}
_CONTROL = {"write_dacl": 0x00040000, "write_owner": 0x00080000}
_LIVE_RIGHTS = {name: rights | _CONTROL for name, rights in _RIGHTS.items()}
_LIVE_BASE = 0x18000000
_LIVE_DIGITS = sum(map(len, _LIVE_RIGHTS.values()))


def _open_fixture_objects(pid, tid, job_name):
    """Tenta apenas abrir e fechar handles dos objetos retidos pelo ensaio."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    kernel.CloseHandle.restype = wt.BOOL
    encoded = 0
    place = 1
    for name, api, value, arg_type in (
        ("process", kernel.OpenProcess, pid, wt.DWORD),
        ("thread", kernel.OpenThread, tid, wt.DWORD),
        ("job", kernel.OpenJobObjectW, job_name, wt.LPCWSTR),
    ):
        api.argtypes = [wt.DWORD, wt.BOOL, arg_type]
        api.restype = wt.HANDLE
        for mask in _LIVE_RIGHTS[name].values():
            handle = api(mask, False, value)
            if handle:
                if not kernel.CloseHandle(handle):
                    return 1
                result = 1
            else:
                error = ctypes.get_last_error()
                if error == 5:
                    result = 0
                elif name == "job" and error == 2:
                    result = 2
                else:
                    return 1
            encoded += place * result
            place *= 3
    return _LIVE_BASE + encoded


def live_access_arguments(pid, tid, job_name):
    code = (
        "import ctypes, sys\nfrom ctypes import wintypes as wt\n"
        f"_LIVE_RIGHTS = {_LIVE_RIGHTS!r}\n_LIVE_BASE = {_LIVE_BASE}\n"
        + inspect.getsource(_open_fixture_objects)
        + f"\nsys.exit(_open_fixture_objects({pid!r}, {tid!r}, {job_name!r}))\n"
    )
    return ["-I", "-S", "-B", "-c", code]


def decode_live_access(exit_code):
    if exit_code is None or not _LIVE_BASE <= exit_code < _LIVE_BASE + 3 ** _LIVE_DIGITS:
        return None
    encoded = exit_code - _LIVE_BASE
    report = {}
    for name, rights in _LIVE_RIGHTS.items():
        report[name] = {}
        for right in rights:
            encoded, digit = divmod(encoded, 3)
            report[name][right] = ("DENIED", "GRANTED", "NOT_FOUND")[digit]
    return report


def verify_live_access_roles(report, *, confined):
    roles = {"controller", "launcher", "appcontainer"} if confined else {"controller", "launcher"}
    if set(report) != roles:
        raise ValueError("Observadores de acesso incompletos.")
    for role, objects in report.items():
        if not isinstance(objects, dict) or set(objects) != set(_LIVE_RIGHTS):
            raise ValueError("Abertura de objetos inconclusiva.")
        wanted = "GRANTED" if role == "controller" else "DENIED"
        for name, rights in objects.items():
            if set(rights) != set(_LIVE_RIGHTS[name]) or any(value != wanted for value in rights.values()):
                raise PermissionError("Abertura real dos objetos diverge da política ou ficou inconclusiva.")


def observe_object_access(*, process, thread, job, check, report, confined):
    """Registra direitos discretos. Uma falha da API não conta como recusa."""
    roles = ["controller", "launcher"]
    if confined:
        roles.append("suspended_appcontainer")
    for role in roles:
        report[role] = {}
        for name, handle in (("process", process), ("thread", thread), ("job", job)):
            observed = report[role][name] = {}
            for label, right in (_RIGHTS[name] | _CONTROL).items():
                observed[label] = check(handle, role, right)
    if any(
        value is not (role == "controller")
        for role, objects in report.items()
        for rights in objects.values()
        for value in rights.values()
    ):
        raise PermissionError("Resultado de acesso aos objetos diverge da política do controlador.")


class _GenericMapping(ctypes.Structure):
    _fields_ = [(name, wt.DWORD) for name in ("read", "write", "execute", "all")]


def measure_dacl_access(backend, child, job, *, launcher_token, report, confined):
    """Executa AccessCheck sobre os descritores medidos pelos handles originais."""
    adv = backend._adv
    kernel = backend._k32
    pointer = ctypes.c_void_p
    dword_out = ctypes.POINTER(wt.DWORD)
    adv.GetKernelObjectSecurity.argtypes = [wt.HANDLE, wt.DWORD, pointer, wt.DWORD, dword_out]
    adv.GetKernelObjectSecurity.restype = wt.BOOL
    adv.DuplicateToken.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.POINTER(wt.HANDLE)]
    adv.DuplicateToken.restype = wt.BOOL
    adv.AccessCheck.argtypes = [
        pointer, wt.HANDLE, wt.DWORD, ctypes.POINTER(_GenericMapping), pointer,
        dword_out, dword_out, ctypes.POINTER(wt.BOOL),
    ]
    adv.AccessCheck.restype = wt.BOOL
    owner_group_dacl = 0x07
    process, thread = child.process_handle, child.thread_handle
    descriptors = {}
    for handle in (process, thread, job):
        size = wt.DWORD()
        ok = adv.GetKernelObjectSecurity(handle, owner_group_dacl, None, 0, ctypes.byref(size))
        if ok or ctypes.get_last_error() != 122 or not 0 < size.value <= 65536:
            raise RuntimeError("O tamanho do descritor de segurança ficou inconclusivo.")
        raw = ctypes.create_string_buffer(size.value)
        if not adv.GetKernelObjectSecurity(handle, owner_group_dacl, raw, len(raw), ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        descriptors[handle] = raw
    # Os direitos solicitados são específicos. As ACEs medidas já usam máscaras de objeto.
    mappings = {
        process: _GenericMapping(0x20410, 0x203EB, 0x120000, 0x1FFFFF),
        thread: _GenericMapping(0x20048, 0x20037, 0x120000, 0x1FFFFF),
        job: _GenericMapping(0x20004, 0x2000B, 0x120000, 0x1F003F),
    }
    with ExitStack() as cleanup:
        tokens = {}

        def open_token(handle):
            token = wt.HANDLE()
            if not adv.OpenProcessToken(handle, 0x000A, ctypes.byref(token)):  # QUERY | DUPLICATE
                raise ctypes.WinError(ctypes.get_last_error())
            cleanup.callback(kernel.CloseHandle, token)
            return token

        sources = {"controller": open_token(kernel.GetCurrentProcess()), "launcher": launcher_token}
        if confined:
            sources["suspended_appcontainer"] = open_token(process)
        for role, token in sources.items():
            duplicate = wt.HANDLE()
            if not adv.DuplicateToken(token, 1, ctypes.byref(duplicate)):  # SecurityIdentification
                raise ctypes.WinError(ctypes.get_last_error())
            cleanup.callback(kernel.CloseHandle, duplicate)
            tokens[role] = duplicate

        def check(handle, role, right):
            privileges = ctypes.create_string_buffer(1024)
            size = wt.DWORD(len(privileges))
            granted, access = wt.DWORD(), wt.BOOL()
            if not adv.AccessCheck(
                descriptors[handle], tokens[role], right, ctypes.byref(mappings[handle]), privileges,
                ctypes.byref(size), ctypes.byref(granted), ctypes.byref(access),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            if access and granted.value & right != right:
                raise RuntimeError("Máscara retornada por AccessCheck inconsistente.")
            return bool(access)

        observe_object_access(process=process, thread=thread, job=job, check=check, report=report, confined=confined)
