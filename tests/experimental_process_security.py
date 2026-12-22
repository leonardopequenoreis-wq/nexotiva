# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Atributos Win32 experimentais para objetos de processo e thread do controlador.

Não cria processos, não avalia grupos ou acesso efetivo e não habilita produção.
"""

import ctypes
import re
from contextlib import contextmanager
from ctypes import wintypes as wt

from tests.bootstrap_context import _read_owner_and_dacl_sddl


class SecurityAttributes(ctypes.Structure):
    _fields_ = [("nLength", wt.DWORD), ("lpSecurityDescriptor", wt.LPVOID), ("bInheritHandle", wt.BOOL)]


def require_controller_descriptor(sddl: str, *, controller_sid: str, full_access: tuple[int, ...]) -> None:
    """Exige DACL protegida com somente as duas ACEs explícitas esperadas."""
    prefix = f"O:{controller_sid}D:P"
    if sddl.startswith(prefix):
        aces = re.findall(r"\(A;;(GA|0x[0-9a-fA-F]+);;;([^)]+)\)", sddl[len(prefix):])
        if sddl == prefix + "".join(f"(A;;{mask};;;{sid})" for mask, sid in aces):
            subjects = {sid for mask, sid in aces if mask == "GA" or int(mask, 16) in full_access}
            if len(aces) == 2 and subjects == {controller_sid, "SY"}:
                return
    raise PermissionError("Proprietário ou DACL do objeto divergente da política do controlador.")


def verify_controller_object_security(child, job: int, *, controller_sid: str) -> None:
    """Mede DACL e herança com os handles originais. Recusas reais exigem observadores."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetHandleInformation.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    kernel.GetHandleInformation.restype = wt.BOOL
    for handle, full_access in (
        (child.process_handle, (0x1FFFFF,)),
        (child.thread_handle, (0x1FFFFF,)),
        (job, (0x1F001F, 0x1F003F)),  # Máscara clássica e expansão de GENERIC_ALL observada no Windows 11.
    ):
        handle = wt.HANDLE(handle)
        flags = wt.DWORD()
        if not kernel.GetHandleInformation(handle, ctypes.byref(flags)):
            raise ctypes.WinError(ctypes.get_last_error())
        if flags.value & 1:
            raise PermissionError("Handle herdável na prova de criação.")
        require_controller_descriptor(
            _read_owner_and_dacl_sddl(handle, object_type=6),
            controller_sid=controller_sid,
            full_access=full_access,
        )


@contextmanager
def controller_object_security(*, controller_sid: str, launcher_sid: str):
    """Cria descritor protegido e não herdável válido durante o bloco chamador.

    A separação por grupos, DACL efetiva e capacidade de acesso exigem prova
    externa com os tokens reais de controlador, lançador e filho.
    """
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    adv.ConvertStringSidToSidW.argtypes = [wt.LPCWSTR, ctypes.POINTER(wt.LPVOID)]
    adv.ConvertStringSidToSidW.restype = wt.BOOL
    adv.ConvertSidToStringSidW.argtypes = [wt.LPVOID, ctypes.POINTER(wt.LPWSTR)]
    adv.ConvertSidToStringSidW.restype = wt.BOOL
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wt.LPCWSTR, wt.DWORD, ctypes.POINTER(wt.LPVOID), ctypes.POINTER(wt.ULONG),
    ]
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wt.BOOL
    kernel.LocalFree.argtypes = [wt.LPVOID]
    kernel.LocalFree.restype = wt.LPVOID

    def canonical_sid(value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("SID inválido.")
        raw, text = wt.LPVOID(), wt.LPWSTR()
        if not adv.ConvertStringSidToSidW(value, ctypes.byref(raw)):
            raise ValueError("SID inválido.")
        try:
            if not adv.ConvertSidToStringSidW(raw, ctypes.byref(text)):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                return text.value
            finally:
                kernel.LocalFree(text)
        finally:
            kernel.LocalFree(raw)

    controller = canonical_sid(controller_sid)
    launcher = canonical_sid(launcher_sid)
    if controller == launcher or launcher == "S-1-5-18":
        raise ValueError("Identidades de controlador e lançador inválidas ou iguais.")
    descriptor = wt.LPVOID()
    sddl = f"O:{controller}D:P(A;;GA;;;{controller})(A;;GA;;;SY)"
    if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = ctypes.sizeof(SecurityAttributes)
        yield (SecurityAttributes(size, descriptor, False), SecurityAttributes(size, descriptor, False))
    finally:
        kernel.LocalFree(descriptor)
