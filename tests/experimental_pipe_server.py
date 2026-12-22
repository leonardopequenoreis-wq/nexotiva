# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Pipe Win32 experimental, de instância única, para pedido do lançador retido.

Não é ponto de entrada operacional nem cria, mede ou retoma o processo filho.
"""

import ctypes
import re
import time
from collections.abc import Callable
from ctypes import wintypes as wt
from typing import Any
from uuid import UUID

from tests.controller_launcher_channel import LauncherChannel

_FIRST_INSTANCE = 0x00080000
_REJECT_REMOTE = 0x00000008
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_MAX_REQUEST = 64
# FILE_WRITE_DATA | FILE_READ_ATTRIBUTES | SYNCHRONIZE, sem FILE_CREATE_PIPE_INSTANCE.
_CLIENT_ACCESS = 0x00100082


class PipeRequestError(RuntimeError):
    """O pedido não foi recebido e autenticado dentro da política."""


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("nLength", wt.DWORD), ("lpSecurityDescriptor", wt.LPVOID), ("bInheritHandle", wt.BOOL)]


def session_pipe_name(launch_id: str) -> str:
    value = UUID(launch_id)
    if value.version != 4 or str(value) != launch_id:
        raise ValueError("Identificador do pipe não pertence a um lançamento.")
    return rf"\\.\pipe\coopera_test_{value.hex}"


def open_launcher_request(launch_id: str) -> int:
    """Envia o pedido fixo e mantém o cliente aberto até a autenticação."""
    import _winapi

    name = session_pipe_name(launch_id)
    deadline = time.monotonic() + 10
    while True:
        try:
            # SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION.
            client = _winapi.CreateFile(name, _CLIENT_ACCESS, 0, 0, _winapi.OPEN_EXISTING, 0x110000, 0)
            break
        except FileNotFoundError:
            if time.monotonic() >= deadline:
                raise PipeRequestError("O pipe da sessão não ficou disponível.") from None
            time.sleep(0.02)
        except OSError as exc:
            raise PipeRequestError(f"Abertura pelo lançador falhou: WinError={exc.winerror}.") from exc
    try:
        size, error = _winapi.WriteFile(client, b"authorize-v1")
        if error or size != len(b"authorize-v1"):
            raise PipeRequestError("Envio incompleto do pedido do lançador.")
    except BaseException:
        _winapi.CloseHandle(client)
        raise
    return client


def receive_from_retained_launcher(
    name: str, *, controller_sid: str, launcher_sid: str, launcher_handle: int, timeout_ms: int,
) -> bytes:
    """Recebe uma mensagem completa e autentica o cliente antes de retorná-la.

    O chamador retém o processo do lançador e é o único dono da instância.
    Não fornece autenticação do filho nem autorização de retomada.
    """
    return _receive_and_dispatch(
        name, controller_sid=controller_sid, launcher_sid=launcher_sid,
        launcher_handle=launcher_handle, timeout_ms=timeout_ms,
        dispatch=lambda data, _channel, _pipe: data,
    )


def serve_experimental_authorization(
    name: str, *, controller_sid: str, launcher_sid: str, launcher_handle: int, timeout_ms: int,
    journal: Any, launch_id: str, pid: int, creation_time: int, sign: Callable[[], bytes],
    publish: Callable[[bytes, bytes], None], resume: Callable[[], None],
) -> None:
    """Atende uma autorização sintética na mesma conexão autenticada.

    O chamador responde por validar e reter os handles do filho e por contenção.
    """
    from tests.launch_authorization import authorize_authenticated_experimental_consumption

    def dispatch(data: bytes, channel: LauncherChannel, pipe: int) -> None:
        if data != b"authorize-v1":
            raise PipeRequestError("Pedido experimental desconhecido.")
        authorize_authenticated_experimental_consumption(
            journal, channel=channel, pipe_handle=pipe, launch_id=launch_id,
            pid=pid, creation_time=creation_time, sign=sign, publish=publish, resume=resume,
        )

    _receive_and_dispatch(
        name, controller_sid=controller_sid, launcher_sid=launcher_sid,
        launcher_handle=launcher_handle, timeout_ms=timeout_ms, dispatch=dispatch,
    )


def serve_provisioned_authorization(
    name: str,
    *,
    controller_sid: str,
    launcher_sid: str,
    launcher_handle: int,
    timeout_ms: int,
    journal: Any,
    launch_id: str,
    pid: int,
    creation_time: int,
    sign_context: Callable[[], bytes],
    key_id: str,
    sign_bytes: Callable[[bytes], bytes],
    publish: Callable[[bytes, bytes], None],
    resume: Callable[[], None],
) -> None:
    """Atende autorização provisionada no pipe de instância única autenticado por SID/PID/instância."""
    from tests.launch_authorization import authorize_authenticated_provisioned_consumption

    def dispatch(data: bytes, channel: LauncherChannel, pipe: int) -> None:
        if data != b"authorize-v1":
            raise PipeRequestError("Pedido de autorização desconhecido.")
        authorize_authenticated_provisioned_consumption(
            journal,
            channel=channel,
            pipe_handle=pipe,
            launch_id=launch_id,
            pid=pid,
            creation_time=creation_time,
            sign_context=sign_context,
            key_id=key_id,
            sign_bytes=sign_bytes,
            publish=publish,
            resume=resume,
        )

    _receive_and_dispatch(
        name,
        controller_sid=controller_sid,
        launcher_sid=launcher_sid,
        launcher_handle=launcher_handle,
        timeout_ms=timeout_ms,
        dispatch=dispatch,
    )


def _receive_and_dispatch(
    name: str, *, controller_sid: str, launcher_sid: str, launcher_handle: int, timeout_ms: int,
    dispatch: Callable[[bytes, LauncherChannel, int], Any],
) -> Any:
    import _winapi

    if re.fullmatch(r"\\\\\.\\pipe\\coopera_test_[0-9a-f]{32}", name) is None or any(
        re.fullmatch(r"S-1-(?:\d+-)*\d+", sid) is None for sid in (controller_sid, launcher_sid)
    ) or type(timeout_ms) is not int or not 1 <= timeout_ms <= 30000:
        raise ValueError("Parâmetros do pipe experimental inválidos.")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wt.LPCWSTR, wt.DWORD, ctypes.POINTER(wt.LPVOID), ctypes.POINTER(wt.ULONG),
    ]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wt.BOOL
    kernel.LocalFree.argtypes = [wt.HLOCAL]
    kernel.LocalFree.restype = wt.HLOCAL
    kernel.CreateNamedPipeW.argtypes = [
        wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD,
        ctypes.POINTER(_SecurityAttributes),
    ]
    kernel.CreateNamedPipeW.restype = wt.HANDLE
    descriptor = wt.LPVOID()
    sddl = f"D:P(A;;GA;;;{controller_sid})(A;;0x{_CLIENT_ACCESS:x};;;{launcher_sid})"
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    pipe = None
    try:
        attrs = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
        pipe = kernel.CreateNamedPipeW(
            name, _winapi.PIPE_ACCESS_INBOUND | _winapi.FILE_FLAG_OVERLAPPED | _FIRST_INSTANCE,
            _winapi.PIPE_TYPE_MESSAGE | _winapi.PIPE_READMODE_MESSAGE | _REJECT_REMOTE,
            1, 0, _MAX_REQUEST, 0, ctypes.byref(attrs),
        )
        if pipe == _INVALID_HANDLE or pipe is None:
            pipe = None
            raise ctypes.WinError(ctypes.get_last_error())
        channel = LauncherChannel(launcher_handle, launcher_sid)
        deadline = time.monotonic() + timeout_ms / 1000

        def complete(overlapped):
            remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
            result = _winapi.WaitForSingleObject(overlapped.event, remaining_ms)
            if result != _WAIT_OBJECT_0:
                try:
                    overlapped.cancel()
                finally:
                    overlapped.GetOverlappedResult(True)
                raise PipeRequestError("Prazo ou espera do pipe excedido.")
            count, error = overlapped.GetOverlappedResult(False)
            if error:
                raise PipeRequestError(f"Falha de I/O do pipe: {error}")
            return count

        connect = _winapi.ConnectNamedPipe(pipe, overlapped=True)
        complete(connect)
        read, _ = _winapi.ReadFile(pipe, _MAX_REQUEST + 1, overlapped=True)
        length = complete(read)
        data = read.getbuffer()[:length]
        if not data or length > _MAX_REQUEST:
            raise PipeRequestError("Mensagem vazia ou acima do limite.")
        channel.authenticate_read_message(pipe)
        return dispatch(data, channel, pipe)
    finally:
        if pipe is not None:
            _winapi.CloseHandle(pipe)
        kernel.LocalFree(descriptor)
