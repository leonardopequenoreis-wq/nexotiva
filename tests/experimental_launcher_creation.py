# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Criação experimental suspensa; não é um caminho operacional aprovado."""

import ctypes
import os
import re
import subprocess
from ctypes import wintypes as wt

from tests.bootstrap_context import Win32OSProcessInspector
from tests.controller_provisioning_identity import read_current_windows_identity
from tests.experimental_launcher_token import inspect_primary_token, validate_launcher_identity
from tests.experimental_process_security import controller_object_security
from tests.experimental_profile_diagnostic import record_native_call
from tests.synthetic_appcontainer_controller import (
    _PROCESS_INFORMATION,
    _SECURITY_CAPABILITIES,
    _STARTUPINFOEXW,
    _STARTUPINFOW,
    CREATE_NO_WINDOW,
    CREATE_SUSPENDED,
    CREATE_UNICODE_ENVIRONMENT,
    EXTENDED_STARTUPINFO_PRESENT,
    PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
    RealWin32ControllerBackend,
    SuspendedProcessInfo,
)


class UncontainedSuspendedProcessError(RuntimeError):
    """O filho não foi confirmado encerrado; o chamador deve conter os handles."""

    def __init__(self, process_handle: int, thread_handle: int):
        super().__init__("Falha ao confirmar término do filho suspenso; handles preservados para contenção.")
        self.process_handle = process_handle
        self.thread_handle = thread_handle


def create_suspended_appcontainer_from_token(
    token_handle: int, *, expected_launcher_sid: str, appcontainer_sid: str, executable: str,
    arguments: list[str], working_directory: str, environment: dict[str, str] | None = None, native_calls=None,
) -> SuspendedProcessInfo:
    """Cria um AppContainer suspenso a partir do token primário validado."""
    if not isinstance(appcontainer_sid, str) or not re.fullmatch(r"S-1-15-2-(?:[0-9]+-)*[0-9]+", appcontainer_sid):
        raise ValueError("SID AppContainer inválido.")
    return _create_suspended_from_token(
        token_handle, expected_launcher_sid=expected_launcher_sid, appcontainer_sid=appcontainer_sid,
        executable=executable, arguments=arguments, working_directory=working_directory, environment=environment,
        native_calls=native_calls,
    )


def create_suspended_standard_from_token(
    token_handle: int, *, expected_launcher_sid: str, executable: str, arguments: list[str],
    working_directory: str, environment: dict[str, str] | None = None,
) -> SuspendedProcessInfo:
    """Controle sem AppContainer com a mesma política de criação e custódia."""
    return _create_suspended_from_token(
        token_handle, expected_launcher_sid=expected_launcher_sid, appcontainer_sid=None,
        executable=executable, arguments=arguments, working_directory=working_directory, environment=environment,
        native_calls=None,
    )


def _create_suspended_from_token(
    token_handle: int, *, expected_launcher_sid: str, appcontainer_sid: str | None, executable: str,
    arguments: list[str], working_directory: str, environment: dict[str, str] | None, native_calls,
) -> SuspendedProcessInfo:
    """Cria filho suspenso com handles locais ao chamador, sem autorizar retomada.

    O chamador confiável deve obter o token de uma instância autenticada, validar
    runtime, caminho, ACLs e ambiente, atribuir Job, medir pai e conter falhas.
    Nenhum parâmetro pode vir diretamente de um pedido não confiável.
    """
    identity = inspect_primary_token(token_handle)
    controller_sid = read_current_windows_identity()[0]
    validate_launcher_identity(identity, expected_sid=expected_launcher_sid, controller_sid=controller_sid)
    if (
        not os.path.isabs(executable) or not os.path.isfile(executable)
        or not os.path.isabs(working_directory) or not os.path.isdir(working_directory)
        or not isinstance(arguments, list) or any(not isinstance(arg, str) or "\x00" in arg for arg in arguments)
    ):
        raise ValueError("Parâmetros de criação experimental inválidos.")

    backend = RealWin32ControllerBackend(direct_mode=True)
    kernel = backend._k32
    adv = backend._adv
    adv.CreateProcessAsUserW.argtypes = [
        wt.HANDLE, wt.LPCWSTR, wt.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wt.BOOL,
        wt.DWORD, ctypes.c_void_p, wt.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    adv.CreateProcessAsUserW.restype = wt.BOOL
    sid_ptr = ctypes.c_void_p()
    attribute_ready = False
    try:
        flags = CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW
        if appcontainer_sid is None:
            startup = _STARTUPINFOW()
            startup.cb = ctypes.sizeof(startup)
        else:
            record_native_call(native_calls, "ConvertStringSidToSidW",
                               lambda: adv.ConvertStringSidToSidW(appcontainer_sid, ctypes.byref(sid_ptr)))
            attr_size = ctypes.c_size_t()
            record_native_call(native_calls, "InitializeProcThreadAttributeList.size",
                               lambda: kernel.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(attr_size)),
                               require_success=False)
            if not attr_size.value:
                raise ctypes.WinError(ctypes.get_last_error())
            attr_buffer = (ctypes.c_ubyte * attr_size.value)()
            record_native_call(native_calls, "InitializeProcThreadAttributeList.initialize",
                               lambda: kernel.InitializeProcThreadAttributeList(attr_buffer, 1, 0,
                                                                                ctypes.byref(attr_size)))
            attribute_ready = True
            caps = _SECURITY_CAPABILITIES()
            caps.AppContainerSid = sid_ptr
            record_native_call(native_calls, "UpdateProcThreadAttribute", lambda: kernel.UpdateProcThreadAttribute(
                attr_buffer, 0, PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES, ctypes.byref(caps),
                ctypes.sizeof(caps), None, None,
            ))
            startup = _STARTUPINFOEXW()
            startup.StartupInfo.cb = ctypes.sizeof(startup)
            startup.lpAttributeList = ctypes.cast(attr_buffer, ctypes.c_void_p)
            flags |= EXTENDED_STARTUPINFO_PRESENT
        env_block = backend._build_unicode_env_block(environment or {})
        cmdline = ctypes.create_unicode_buffer(subprocess.list2cmdline([executable, *arguments]))
        info = _PROCESS_INFORMATION()
        with controller_object_security(controller_sid=controller_sid, launcher_sid=expected_launcher_sid) as (proc, thread):
            record_native_call(native_calls, "CreateProcessAsUserW", lambda: adv.CreateProcessAsUserW(
                token_handle, executable, cmdline, ctypes.byref(proc), ctypes.byref(thread), False,
                flags, env_block, working_directory, ctypes.byref(startup), ctypes.byref(info),
            ))
        try:
            child_token = wt.HANDLE()
            if not adv.OpenProcessToken(info.hProcess, 0x0008, ctypes.byref(child_token)):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                child = inspect_primary_token(child_token.value)
                if appcontainer_sid is None:
                    validate_launcher_identity(child, expected_sid=expected_launcher_sid, controller_sid=controller_sid)
                else:
                    mode, sid, integrity, elevated, admin, caps = Win32OSProcessInspector()._inspect_token(
                        kernel, adv, info.hProcess,
                    )
                    if (
                        child.user_sid != expected_launcher_sid or mode != "APPCONTAINER" or sid != appcontainer_sid
                        or integrity != "Low" or elevated or admin or caps
                    ):
                        raise ValueError("Token do filho não corresponde à política experimental.")
            finally:
                kernel.CloseHandle(child_token)
            creation_time = backend._get_creation_time(int(info.hProcess))
            parent_creation = backend._get_creation_time(int(kernel.GetCurrentProcess()))
            if not info.dwProcessId or not creation_time or not parent_creation or parent_creation > creation_time:
                raise ValueError("Horário de criação de processo indisponível.")
            return SuspendedProcessInfo(
                process_handle=int(info.hProcess), thread_handle=int(info.hThread), pid=int(info.dwProcessId),
                creation_time_100ns=creation_time,
                parent_pid=int(kernel.GetCurrentProcessId()),
                parent_creation_time_100ns=parent_creation,
            )
        except BaseException as exc:
            kernel.TerminateProcess(info.hProcess, 1)
            if kernel.WaitForSingleObject(info.hProcess, 5000) != 0:
                raise UncontainedSuspendedProcessError(int(info.hProcess), int(info.hThread)) from exc
            kernel.CloseHandle(info.hThread)
            kernel.CloseHandle(info.hProcess)
            raise
    finally:
        if attribute_ready:
            kernel.DeleteProcThreadAttributeList(attr_buffer)
        if sid_ptr:
            kernel.LocalFree(sid_ptr)
