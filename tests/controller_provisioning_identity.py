# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Política de identidades do provisionamento descartável do controlador."""

import re
from dataclasses import dataclass

_LOCAL_ACCOUNT_SID = re.compile(r"S-1-5-21(?:-[0-9]{1,10}){4}")


@dataclass(frozen=True)
class ProvisioningIdentities:
    provisioner_sid: str
    controller_sid: str
    launcher_sid: str

    def __post_init__(self) -> None:
        sids = (self.provisioner_sid, self.controller_sid, self.launcher_sid)
        if any(not _LOCAL_ACCOUNT_SID.fullmatch(sid) for sid in sids):
            raise ValueError("O ensaio exige SIDs de contas Windows dedicadas.")
        for sid in sids:
            parts = sid.split("-")[4:]
            if any(str(int(part)) != part or int(part) > 0xFFFFFFFF for part in parts):
                raise ValueError("SID de conta fora do formato canônico.")
        if len(set(sids)) != len(sids):
            raise ValueError("Provisionador, controlador e lançador devem ter identidades distintas.")

    def require_key_owner(self, token_user_sid: str, *, elevated: bool, appcontainer: bool) -> None:
        """Confere o TokenUser medido pelo adaptador Windows antes de criar a chave."""
        if token_user_sid != self.controller_sid or elevated or appcontainer:
            raise PermissionError("A chave de ensaio exige o token padrão da conta do controlador.")

def require_current_windows_key_owner(identities: ProvisioningIdentities) -> None:
    """Exige um token de processo verificável, sem impersonação na thread."""
    sid, elevated, appcontainer, _ = read_current_windows_identity()
    identities.require_key_owner(sid, elevated=elevated, appcontainer=appcontainer)


def read_current_windows_identity() -> tuple[str, bool, bool, str | None]:
    """Mede TokenUser, TokenElevation e TokenIsAppContainer no processo atual."""
    import ctypes
    from ctypes import wintypes as wt

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wt.HANDLE
    kernel.GetCurrentThread.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    adv.OpenThreadToken.argtypes = [wt.HANDLE, wt.DWORD, wt.BOOL, ctypes.POINTER(wt.HANDLE)]
    adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    adv.GetTokenInformation.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)]

    token_query = 0x0008
    token = wt.HANDLE()
    if adv.OpenThreadToken(kernel.GetCurrentThread(), token_query, True, ctypes.byref(token)):
        kernel.CloseHandle(token)
        raise PermissionError("Provisionamento sob impersonação é proibido.")
    if ctypes.get_last_error() != 1008:  # ERROR_NO_TOKEN
        raise ctypes.WinError(ctypes.get_last_error())
    if not adv.OpenProcessToken(kernel.GetCurrentProcess(), token_query, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        needed = wt.DWORD()

        def query_sid_buffer(info_class: int) -> ctypes.Array:
            if (
                adv.GetTokenInformation(token, info_class, None, 0, ctypes.byref(needed))
                or ctypes.get_last_error() != 122  # ERROR_INSUFFICIENT_BUFFER
                or not ctypes.sizeof(ctypes.c_void_p) <= needed.value <= 4096
            ):
                raise PermissionError("SID do token indisponível.")
            buffer = ctypes.create_string_buffer(needed.value)
            if not adv.GetTokenInformation(token, info_class, buffer, len(buffer), ctypes.byref(needed)):
                raise ctypes.WinError(ctypes.get_last_error())
            return buffer

        user = query_sid_buffer(1)  # TokenUser
        flags = []
        for info_class in (20, 29):  # TokenElevation, TokenIsAppContainer
            value = wt.DWORD()
            if not adv.GetTokenInformation(token, info_class, ctypes.byref(value), 4, ctypes.byref(needed)):
                raise ctypes.WinError(ctypes.get_last_error())
            flags.append(bool(value.value))

        def sid_to_text(sid: ctypes.c_void_p) -> str:
            if not sid:
                raise PermissionError("Token sem SID.")
            sid_text = wt.LPWSTR()
            if not adv.ConvertSidToStringSidW(sid, ctypes.byref(sid_text)):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                if not sid_text.value:
                    raise PermissionError("Token sem SID.")
                return sid_text.value
            finally:
                kernel.LocalFree(ctypes.cast(sid_text, ctypes.c_void_p))

        user_sid = sid_to_text(ctypes.cast(user, ctypes.POINTER(ctypes.c_void_p)).contents)
        appcontainer_sid = None
        if flags[1]:
            package = query_sid_buffer(31)  # TokenAppContainerSid
            appcontainer_sid = sid_to_text(ctypes.cast(package, ctypes.POINTER(ctypes.c_void_p)).contents)
        return user_sid, flags[0], flags[1], appcontainer_sid
    finally:
        kernel.CloseHandle(token)
