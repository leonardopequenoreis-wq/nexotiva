# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Validação dos atributos de segurança experimentais para criação controlada."""

import ctypes
import subprocess
import sys
import tempfile
import unittest
from ctypes import wintypes as wt
from pathlib import Path
from types import SimpleNamespace

from tests.controller_provisioning_identity import read_current_windows_identity

# Preserva a identidade do processo observado, evitando o redirecionador da venv.
NATIVE_PYTHON = getattr(sys, "_base_executable", sys.executable)


@unittest.skipUnless(sys.platform == "win32", "Requer descritores Win32")
class ExperimentalProcessSecurityTest(unittest.TestCase):
    def test_attributes_create_a_suspended_disposable_process_owned_by_caller(self):
        from tests.experimental_object_access import measure_dacl_access
        from tests.experimental_process_security import (
            SecurityAttributes,
            controller_object_security,
            verify_controller_object_security,
        )
        from tests.synthetic_appcontainer_controller import (
            _PROCESS_INFORMATION,
            _STARTUPINFOW,
            JobPolicyLimits,
            RealWin32ControllerBackend,
        )

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateProcessW.argtypes = [
            wt.LPCWSTR, wt.LPWSTR, ctypes.POINTER(SecurityAttributes), ctypes.POINTER(SecurityAttributes),
            wt.BOOL, wt.DWORD, wt.LPVOID, wt.LPCWSTR, ctypes.POINTER(_STARTUPINFOW),
            ctypes.POINTER(_PROCESS_INFORMATION),
        ]
        kernel.CreateProcessW.restype = wt.BOOL
        kernel.ResumeThread.argtypes = [wt.HANDLE]
        kernel.ResumeThread.restype = wt.DWORD
        kernel.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
        kernel.WaitForSingleObject.restype = wt.DWORD
        kernel.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
        kernel.CloseHandle.argtypes = [wt.HANDLE]
        sid = read_current_windows_identity()[0]
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "resumed.txt"
            command = ctypes.create_unicode_buffer(subprocess.list2cmdline([
                NATIVE_PYTHON, "-B", "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('ok')",
                str(marker),
            ]))
            startup = _STARTUPINFOW()
            startup.cb = ctypes.sizeof(startup)
            info = _PROCESS_INFORMATION()
            with controller_object_security(controller_sid=sid, launcher_sid="S-1-5-21-1-2-3-1001") as (proc, thread):
                if not kernel.CreateProcessW(
                    NATIVE_PYTHON, command, ctypes.byref(proc), ctypes.byref(thread), False,
                    0x00000004 | 0x08000000, None, tmp, ctypes.byref(startup), ctypes.byref(info),
                ):
                    raise ctypes.WinError(ctypes.get_last_error())
            try:
                self.assertFalse(marker.exists())
                backend = RealWin32ControllerBackend(direct_mode=True)
                with controller_object_security(controller_sid=sid, launcher_sid="S-1-5-21-1-2-3-1001") as (attrs, _):
                    job = backend.create_job(JobPolicyLimits(), local_security_attributes=ctypes.byref(attrs))
                try:
                    child = SimpleNamespace(process_handle=info.hProcess, thread_handle=info.hThread)
                    verify_controller_object_security(child, job, controller_sid=sid)
                    with self.assertRaises(PermissionError):
                        verify_controller_object_security(child, job, controller_sid="S-1-5-21-1-2-3-1001")
                    token = wt.HANDLE()
                    self.assertTrue(backend._adv.OpenProcessToken(backend._k32.GetCurrentProcess(), 0x000A,
                                                                 ctypes.byref(token)))
                    try:
                        observed = {}
                        with self.assertRaisesRegex(PermissionError, "Resultado de acesso"):
                            measure_dacl_access(
                                backend, child, job, launcher_token=token, report=observed, confined=False,
                            )
                        self.assertTrue(observed["controller"]["job"]["terminate"])
                        self.assertTrue(observed["launcher"]["process"]["duplicate_handle"])
                    finally:
                        backend._k32.CloseHandle(token)
                finally:
                    backend.close_handle(job)
                self.assertNotEqual(kernel.ResumeThread(info.hThread), 0xFFFFFFFF)
                self.assertEqual(kernel.WaitForSingleObject(info.hProcess, 5000), 0)
                self.assertTrue(marker.is_file())
            finally:
                if kernel.WaitForSingleObject(info.hProcess, 0) != 0:
                    kernel.TerminateProcess(info.hProcess, 1)
                    kernel.WaitForSingleObject(info.hProcess, 5000)
                kernel.CloseHandle(info.hThread)
                kernel.CloseHandle(info.hProcess)

    def test_process_and_thread_attributes_are_noninheritable_with_protected_dacl(self):
        from tests.experimental_process_security import controller_object_security

        sid = read_current_windows_identity()[0]
        other = "S-1-5-21-1-2-3-1001"
        if sid == other:
            other = "S-1-5-21-1-2-3-1002"
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        adv.IsValidSecurityDescriptor.argtypes = [wt.LPVOID]
        adv.IsValidSecurityDescriptor.restype = wt.BOOL
        adv.GetSecurityDescriptorControl.argtypes = [wt.LPVOID, ctypes.POINTER(wt.WORD), ctypes.POINTER(wt.DWORD)]
        adv.GetSecurityDescriptorControl.restype = wt.BOOL
        adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
            wt.LPVOID, wt.DWORD, wt.DWORD, ctypes.POINTER(wt.LPWSTR), ctypes.POINTER(wt.ULONG),
        ]
        adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wt.BOOL
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.LocalFree.argtypes = [wt.LPVOID]
        kernel.LocalFree.restype = wt.LPVOID
        with controller_object_security(controller_sid=sid, launcher_sid=other) as (process, thread):
            for attrs in (process, thread):
                self.assertEqual(attrs.bInheritHandle, 0)
                self.assertTrue(adv.IsValidSecurityDescriptor(attrs.lpSecurityDescriptor))
                control, revision = wt.WORD(), wt.DWORD()
                self.assertTrue(adv.GetSecurityDescriptorControl(
                    attrs.lpSecurityDescriptor, ctypes.byref(control), ctypes.byref(revision),
                ))
                self.assertTrue(control.value & 0x1000)  # SE_DACL_PROTECTED
                rendered = wt.LPWSTR()
                self.assertTrue(adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                    attrs.lpSecurityDescriptor, 1, 0x5, ctypes.byref(rendered), None,
                ))
                try:
                    self.assertIn(sid, rendered.value)
                    self.assertNotIn(other, rendered.value)
                    self.assertNotIn(";;;WD)", rendered.value)
                finally:
                    kernel.LocalFree(rendered)

    def test_rejects_identical_or_invalid_identities(self):
        from tests.experimental_process_security import controller_object_security

        sid = read_current_windows_identity()[0]
        for controller, launcher in ((sid, sid), ("bad-sid", sid), (sid, "S-1-5-18;D:(A;;GA;;;WD)")):
            with self.subTest(controller=controller, launcher=launcher), self.assertRaises(ValueError):
                with controller_object_security(controller_sid=controller, launcher_sid=launcher):
                    self.fail("identidade inválida aceita")
