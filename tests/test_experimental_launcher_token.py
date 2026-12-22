# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Verificação de tokens primários para o ensaio do controlador."""

import ctypes
import os
import sys
import unittest
from ctypes import wintypes as wt

from tests.controller_provisioning_identity import read_current_windows_identity


@unittest.skipUnless(sys.platform == "win32", "Requer tokens Win32")
class ExperimentalLauncherTokenTest(unittest.TestCase):
    def test_same_account_token_is_rejected_before_native_creation(self):
        from tests.experimental_launcher_creation import create_suspended_appcontainer_from_token

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wt.HANDLE
        kernel.CloseHandle.argtypes = [wt.HANDLE]
        adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
        adv.OpenProcessToken.restype = wt.BOOL
        token = wt.HANDLE()
        self.assertTrue(adv.OpenProcessToken(kernel.GetCurrentProcess(), 0x000B, ctypes.byref(token)))
        sid = read_current_windows_identity()[0]
        try:
            with self.assertRaises(ValueError):
                create_suspended_appcontainer_from_token(
                    token.value, expected_launcher_sid=sid, appcontainer_sid="S-1-15-2-1",
                    executable=sys.executable, arguments=["-c", "raise SystemExit(9)"],
                    working_directory=os.getcwd(),
                )
        finally:
            kernel.CloseHandle(token)

    def test_reads_identity_and_type_from_the_retained_token(self):
        from tests.experimental_launcher_token import inspect_primary_token

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wt.HANDLE
        kernel.CloseHandle.argtypes = [wt.HANDLE]
        adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
        adv.OpenProcessToken.restype = wt.BOOL
        token = wt.HANDLE()
        self.assertTrue(adv.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)))
        try:
            identity = inspect_primary_token(token.value)
            self.assertEqual(identity.user_sid, read_current_windows_identity()[0])
            self.assertTrue(identity.is_primary)
        finally:
            kernel.CloseHandle(token)

    def test_policy_rejects_mismatched_same_elevated_or_admin_tokens(self):
        from tests.experimental_launcher_token import TokenIdentity, validate_launcher_identity

        valid = TokenIdentity("S-1-5-21-1-2-3-1001", True, False, False, False)
        validate_launcher_identity(valid, expected_sid=valid.user_sid, controller_sid="S-1-5-21-1-2-3-1002")
        bad = (
            (valid, "S-1-5-21-1-2-3-1009", "S-1-5-21-1-2-3-1002"),
            (valid, valid.user_sid, valid.user_sid),
            (TokenIdentity(valid.user_sid, False, False, False, False), valid.user_sid, "S-1-5-21-1-2-3-1002"),
            (TokenIdentity(valid.user_sid, True, True, False, False), valid.user_sid, "S-1-5-21-1-2-3-1002"),
            (TokenIdentity(valid.user_sid, True, False, True, False), valid.user_sid, "S-1-5-21-1-2-3-1002"),
            (TokenIdentity(valid.user_sid, True, False, False, True), valid.user_sid, "S-1-5-21-1-2-3-1002"),
            (TokenIdentity(valid.user_sid, True, False, False, False, "Low"), valid.user_sid, "S-1-5-21-1-2-3-1002"),
            (TokenIdentity(valid.user_sid, True, False, False, False, "Medium", True), valid.user_sid, "S-1-5-21-1-2-3-1002"),
        )
        for identity, expected, controller in bad:
            with self.subTest(identity=identity, expected=expected, controller=controller):
                with self.assertRaises(ValueError):
                    validate_launcher_identity(identity, expected_sid=expected, controller_sid=controller)
