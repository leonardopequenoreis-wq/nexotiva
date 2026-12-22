# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Autenticação Win32 do lançador para um servidor local de instância exclusiva."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes as wt

from tests.bootstrap_context import (
    _SID_AND_ATTRIBUTES,
    TOKEN_QUERY,
    TOKEN_USER_CLASS,
    Win32OSProcessInspector,
    _win32_process_inspection_dlls,
)

_WAIT_TIMEOUT = 258
_ERROR_NO_TOKEN = 1008


class LauncherChannelError(PermissionError):
    """O pedido não pertence ao lançador retido pelo controlador."""


class LauncherChannel:
    """Vincula mensagens a um handle de processo retido desde a criação do lançador.

    O servidor local lê uma mensagem completa e chama a autenticação na mesma
    seção de atendimento exclusiva, antes de agir sobre a mensagem. O servidor
    mantém ambos os handles abertos e impede leituras ou trocas de conexão
    concorrentes. O SID esperado vem do provisionamento.
    """

    def __init__(self, launcher_handle: int, expected_sid: str):
        self._kernel, self._advapi, _ = _win32_process_inspection_dlls()
        self._kernel.GetProcessId.argtypes = [wt.HANDLE]
        self._kernel.GetProcessId.restype = wt.DWORD
        self._kernel.GetNamedPipeClientProcessId.argtypes = [wt.HANDLE, ctypes.POINTER(wt.ULONG)]
        self._kernel.GetNamedPipeClientProcessId.restype = wt.BOOL
        self._kernel.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
        self._kernel.WaitForSingleObject.restype = wt.DWORD
        self._kernel.GetCurrentThread.argtypes = []
        self._kernel.GetCurrentThread.restype = wt.HANDLE
        self._advapi.OpenThreadToken.argtypes = [wt.HANDLE, wt.DWORD, wt.BOOL, ctypes.POINTER(wt.HANDLE)]
        self._advapi.OpenThreadToken.restype = wt.BOOL
        self._advapi.ImpersonateNamedPipeClient.argtypes = [wt.HANDLE]
        self._advapi.ImpersonateNamedPipeClient.restype = wt.BOOL
        self._advapi.RevertToSelf.argtypes = []
        self._advapi.RevertToSelf.restype = wt.BOOL

        self._launcher_handle = launcher_handle
        self._expected_sid = expected_sid
        self._inspector = Win32OSProcessInspector()
        self._launcher_instance = self._live_launcher_instance()

    def _live_launcher_instance(self) -> tuple[int, int]:
        if self._kernel.WaitForSingleObject(self._launcher_handle, 0) != _WAIT_TIMEOUT:
            raise LauncherChannelError("Handle do lançador inválido ou processo indisponível.")
        pid = self._kernel.GetProcessId(self._launcher_handle)
        if not pid:
            raise LauncherChannelError("PID do lançador retido indisponível.")
        created = self._inspector._get_process_creation_time(
            self._kernel, self._launcher_handle, label="lançador retido"
        )
        return pid, created

    def _client_pid(self, pipe_handle: int) -> int:
        pid = wt.ULONG()
        if not self._kernel.GetNamedPipeClientProcessId(pipe_handle, ctypes.byref(pid)) or not pid.value:
            raise LauncherChannelError("PID do cliente do canal indisponível.")
        return pid.value

    def _client_sid(self, pipe_handle: int) -> str:
        thread = self._kernel.GetCurrentThread()
        token = wt.HANDLE()
        if self._advapi.OpenThreadToken(thread, TOKEN_QUERY, True, ctypes.byref(token)):
            self._kernel.CloseHandle(token)
            raise LauncherChannelError("A thread do controlador já está sob impersonação.")
        if ctypes.get_last_error() != _ERROR_NO_TOKEN:
            raise LauncherChannelError("Não foi possível verificar a identidade da thread.")

        if not self._advapi.ImpersonateNamedPipeClient(pipe_handle):
            raise LauncherChannelError("Token da última mensagem do canal indisponível.")
        try:
            if not self._advapi.OpenThreadToken(thread, TOKEN_QUERY, True, ctypes.byref(token)):
                raise LauncherChannelError("Não foi possível abrir o token do cliente do canal.")
            try:
                user = self._inspector._get_token_var(self._advapi, token, TOKEN_USER_CLASS, label="TokenUser")
                if len(user) < ctypes.sizeof(_SID_AND_ATTRIBUTES):
                    raise LauncherChannelError("Token do cliente sem TokenUser completo.")
                sid = ctypes.cast(user, ctypes.POINTER(_SID_AND_ATTRIBUTES)).contents.Sid
                return self._inspector._sid_to_string(self._kernel, self._advapi, sid, label="TokenUser")
            finally:
                self._kernel.CloseHandle(token)
        finally:
            if not self._advapi.RevertToSelf():
                # A thread continua com o token do cliente. Encerrar o controlador.
                os._exit(1)

    def authenticate_read_message(self, pipe_handle: int) -> None:
        """Recusa a mensagem se a instância e o SID do cliente não coincidirem."""
        if self._live_launcher_instance() != self._launcher_instance:
            raise LauncherChannelError("A instância do lançador retido diverge da registrada.")
        if self._client_pid(pipe_handle) != self._launcher_instance[0]:
            raise LauncherChannelError("O cliente do canal não é o lançador retido.")
        if self._client_sid(pipe_handle) != self._expected_sid:
            raise LauncherChannelError("SID do cliente do canal divergente do provisionado.")
        if (
            self._client_pid(pipe_handle) != self._launcher_instance[0]
            or self._live_launcher_instance() != self._launcher_instance
        ):
            raise LauncherChannelError("O vínculo do canal mudou durante a autenticação.")
