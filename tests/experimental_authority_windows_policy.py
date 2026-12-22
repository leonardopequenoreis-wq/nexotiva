# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Contas locais e direitos LSA limitados à autoridade descartável no convidado."""

import ctypes
import os
import secrets
from contextlib import contextmanager
from ctypes import wintypes as wt
from dataclasses import dataclass, field
from pathlib import Path

from tests.controller_provisioning_identity import read_current_windows_identity
from tests.experimental_authority_provisioner import ASSIGN, QUOTA


class _LsaString(ctypes.Structure):
    _fields_ = [("Length", wt.USHORT), ("MaximumLength", wt.USHORT), ("Buffer", ctypes.POINTER(ctypes.c_wchar))]


class _LsaAttributes(ctypes.Structure):
    _fields_ = [
        ("Length", wt.ULONG), ("RootDirectory", wt.HANDLE), ("ObjectName", ctypes.POINTER(_LsaString)),
        ("Attributes", wt.ULONG), ("SecurityDescriptor", wt.LPVOID), ("SecurityQualityOfService", wt.LPVOID),
    ]


class _UserInfo(ctypes.Structure):
    _fields_ = [
        ("name", wt.LPWSTR), ("password", wt.LPWSTR), ("password_age", wt.DWORD),
        ("privilege", wt.DWORD), ("home", wt.LPWSTR), ("comment", wt.LPWSTR),
        ("flags", wt.DWORD), ("script", wt.LPWSTR),
    ]


@dataclass(frozen=True)
class DisposableAccount:
    username: str
    sid: str
    password: str = field(repr=False)


class WindowsDisposableAccounts:
    """Adaptador para sessão previamente validada e coordenada pelo provisionador WFP."""

    def __init__(self, state, win32, session_runner):
        expected_module = Path("C:/pkg/repo/tests/experimental_authority_windows_policy.py")
        if (
            os.name != "nt" or Path(__file__).absolute() != expected_module
            or os.environ.get("USERNAME", "").lower() != "wdagutilityaccount"
            or state.disposable_root != Path("C:/coopera_b01r_sbx")
        ):
            raise PermissionError("O provisionamento exige o pacote fixo do convidado.")
        sid, elevated, confined, _ = read_current_windows_identity()
        if sid != state.collector_account.user_sid or not elevated or confined:
            raise PermissionError("O processo atual não corresponde ao provisionador elevado da sessão.")
        self._username = f"coopera_ctl_{state.guid[:8]}"
        self._lookup = win32._try_lookup_sid_by_name
        self._session_runner = session_runner
        self._account = None
        self._net = ctypes.WinDLL("netapi32")
        self._net.NetUserAdd.argtypes = [wt.LPCWSTR, wt.DWORD, wt.LPVOID, ctypes.POINTER(wt.DWORD)]
        self._net.NetUserAdd.restype = wt.DWORD
        self._net.NetUserDel.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
        self._net.NetUserDel.restype = wt.DWORD
        self._adv = ctypes.WinDLL("advapi32", use_last_error=True)
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel.LocalFree.argtypes = [wt.LPVOID]
        self._kernel.LocalFree.restype = wt.LPVOID

    def create_controller(self, username):
        if username != self._username or self._account is not None or self._lookup(username) is not None:
            raise PermissionError("O nome de controlador deve ser novo e pertencer à sessão.")
        password = f"Coop!{secrets.token_hex(16)}z9"
        info = _UserInfo(username, password, 0, 1, None, "COOPERA B0.1-R", 0x0201, None)
        parm = wt.DWORD()
        status = self._net.NetUserAdd(None, 1, ctypes.byref(info), ctypes.byref(parm))
        if status:
            raise ctypes.WinError(status)
        sid = self._lookup(username)
        if not sid:
            # NetUserAdd confirmou que este nome exclusivo foi criado nesta chamada.
            if status := self._net.NetUserDel(None, username):
                raise ctypes.WinError(status)
            raise RuntimeError("Criação do controlador sem SID confirmável. Conta removida.")
        self._account = DisposableAccount(username, sid, password)
        return self._account

    def _require_session_sid(self, sid):
        if self._account is None or self._account.sid != sid or self._lookup(self._username) != sid:
            raise PermissionError("O SID não corresponde à conta descartável criada nesta sessão.")

    @contextmanager
    def _policy(self, sid):
        self._require_session_sid(sid)
        adv = self._adv
        p = ctypes.POINTER
        adv.ConvertStringSidToSidW.argtypes = [wt.LPCWSTR, p(wt.LPVOID)]
        adv.ConvertStringSidToSidW.restype = wt.BOOL
        adv.LsaOpenPolicy.argtypes = [p(_LsaString), p(_LsaAttributes), wt.DWORD, p(wt.HANDLE)]
        adv.LsaEnumerateAccountRights.argtypes = [wt.HANDLE, wt.LPVOID, p(p(_LsaString)), p(wt.ULONG)]
        adv.LsaAddAccountRights.argtypes = [wt.HANDLE, wt.LPVOID, p(_LsaString), wt.ULONG]
        adv.LsaRemoveAccountRights.argtypes = [wt.HANDLE, wt.LPVOID, ctypes.c_ubyte, p(_LsaString), wt.ULONG]
        adv.LsaClose.argtypes = [wt.HANDLE]
        adv.LsaFreeMemory.argtypes = [wt.LPVOID]
        adv.LsaNtStatusToWinError.argtypes = [ctypes.c_int32]
        adv.LsaNtStatusToWinError.restype = wt.ULONG
        raw, handle = wt.LPVOID(), wt.HANDLE()
        if not adv.ConvertStringSidToSidW(sid, ctypes.byref(raw)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            attrs = _LsaAttributes()
            attrs.Length = ctypes.sizeof(attrs)
            # POLICY_LOOKUP_NAMES | POLICY_CREATE_ACCOUNT.
            self._check(adv.LsaOpenPolicy(None, ctypes.byref(attrs), 0x810, ctypes.byref(handle)))
            yield handle, raw
        finally:
            if handle:
                adv.LsaClose(handle)
            self._kernel.LocalFree(raw)

    def _check(self, status):
        if status:
            raise ctypes.WinError(self._adv.LsaNtStatusToWinError(status))

    def list_rights(self, sid):
        with self._policy(sid) as (handle, raw):
            entries, count = ctypes.POINTER(_LsaString)(), wt.ULONG()
            status = self._adv.LsaEnumerateAccountRights(handle, raw, ctypes.byref(entries), ctypes.byref(count))
            try:
                if status & 0xFFFFFFFF == 0xC0000034:  # STATUS_OBJECT_NAME_NOT_FOUND
                    return set()
                self._check(status)
                return {ctypes.wstring_at(entries[i].Buffer, entries[i].Length // 2) for i in range(count.value)}
            finally:
                if entries:
                    self._adv.LsaFreeMemory(entries)

    def _mutate_rights(self, sid, rights, *, remove):
        if not rights or not set(rights) <= {QUOTA, ASSIGN}:
            raise PermissionError("O adaptador aceita somente os direitos da matriz revisada.")
        names = sorted(rights)
        buffers = [ctypes.create_unicode_buffer(name) for name in names]
        strings = (_LsaString * len(rights))(
            *(_LsaString(len(name) * 2, (len(name) + 1) * 2, buffer)
              for name, buffer in zip(names, buffers, strict=True))
        )
        with self._policy(sid) as (handle, raw):
            if remove:
                status = self._adv.LsaRemoveAccountRights(handle, raw, False, strings, len(strings))
            else:
                status = self._adv.LsaAddAccountRights(handle, raw, strings, len(strings))
            self._check(status)

    def add_rights(self, sid, rights):
        self._mutate_rights(sid, rights, remove=False)

    def remove_rights(self, sid, rights):
        self._mutate_rights(sid, rights, remove=True)

    def run_case(self, account, *, case, report):
        self._require_session_sid(account.sid)
        self._session_runner.run_case(account, case=case, report=report)

    def confirm_stopped(self):
        return self._session_runner.confirm_stopped()

    def delete_controller(self, account):
        import winreg

        self._require_session_sid(account.sid)
        profile_key = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList" + "\\" + account.sid

        def profile_exists():
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, profile_key):
                    return True
            except FileNotFoundError:
                return False

        if profile_exists():
            userenv = ctypes.WinDLL("userenv", use_last_error=True)
            userenv.DeleteProfileW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR]
            userenv.DeleteProfileW.restype = wt.BOOL
            if not userenv.DeleteProfileW(account.sid, None, None):
                raise ctypes.WinError(ctypes.get_last_error())
            if profile_exists():
                raise RuntimeError("Exclusão do perfil descartável não confirmada.")
        self._require_session_sid(account.sid)
        if status := self._net.NetUserDel(None, account.username):
            raise ctypes.WinError(status)
        if self._lookup(account.username) is not None:
            raise RuntimeError("Exclusão da conta descartável não confirmada.")
        self._account = None
