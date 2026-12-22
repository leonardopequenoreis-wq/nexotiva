# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Falhas na criação experimental após obtenção dos handles do filho."""

import ctypes
import sys
import unittest
from contextlib import nullcontext
from ctypes import wintypes as wt
from unittest.mock import patch

from tests.experimental_launcher_token import TokenIdentity
from tests.experimental_process_security import SecurityAttributes
from tests.synthetic_appcontainer_controller import _PROCESS_INFORMATION


class _Function:
    def __init__(self, fn):
        self.fn = fn

    def __call__(self, *args):
        return self.fn(*args)


@unittest.skipUnless(sys.platform == "win32", "Requer estruturas Win32")
class LauncherCreationFailureTest(unittest.TestCase):
    def test_creation_uses_validated_token_attributes_and_retains_handles(self):
        self._run_creation_success(confined=True)

    def test_ordinary_control_uses_same_security_without_extended_attributes(self):
        self._run_creation_success(confined=False)

    def _run_creation_success(self, *, confined):
        from tests.experimental_launcher_creation import (
            create_suspended_appcontainer_from_token,
            create_suspended_standard_from_token,
        )

        calls = []
        launcher = "S-1-5-21-1-2-3-1001"
        controller = "S-1-5-21-1-2-3-1002"
        app_sid = "S-1-15-2-1"

        def initialize(_buffer, _count, _flags, size):
            ctypes.cast(size, ctypes.POINTER(ctypes.c_size_t)).contents.value = 128
            return True

        def convert_sid(_sid, out):
            ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p)).contents.value = 123
            return True

        def create(*args):
            self.assertEqual(args[0], 55)
            self.assertFalse(args[5])
            self.assertTrue(args[3] and args[4])
            self.assertTrue(args[6] & 0x4)
            self.assertEqual(bool(args[6] & 0x80000), confined)
            info = ctypes.cast(args[-1], ctypes.POINTER(_PROCESS_INFORMATION)).contents
            info.hProcess, info.hThread, info.dwProcessId = 101, 102, 103
            calls.append("created")
            return True

        def open_token(_process, _access, out):
            ctypes.cast(out, ctypes.POINTER(wt.HANDLE)).contents.value = 104
            return True

        class Kernel:
            InitializeProcThreadAttributeList = _Function(initialize)
            UpdateProcThreadAttribute = _Function(lambda *_: True)
            DeleteProcThreadAttributeList = _Function(lambda *_: calls.append("delete_attributes"))
            LocalFree = _Function(lambda *_: calls.append("free_sid"))
            CloseHandle = _Function(lambda handle: calls.append(("close", getattr(handle, "value", handle))))
            GetCurrentProcessId = _Function(lambda: 112)
            GetCurrentProcess = _Function(lambda: 111)

        class Advapi:
            ConvertStringSidToSidW = _Function(convert_sid)
            CreateProcessAsUserW = _Function(create)
            OpenProcessToken = _Function(open_token)

        class Backend:
            def __init__(self, **_):
                self._k32, self._adv = Kernel(), Advapi()

            @staticmethod
            def _build_unicode_env_block(_):
                return ctypes.create_string_buffer(4)

            @staticmethod
            def _get_creation_time(handle):
                return {101: 300, 111: 200}[handle]

        class Inspector:
            def _inspect_token(self, *_):
                return "APPCONTAINER", app_sid, "Low", 0, False, ()

        attrs = SecurityAttributes(ctypes.sizeof(SecurityAttributes), None, False)
        identities = [TokenIdentity(launcher, True, False, False, False),
                      TokenIdentity(launcher, True, False, False, confined, "Low" if confined else "Medium")]
        with (
            patch("tests.experimental_launcher_creation.inspect_primary_token", side_effect=identities),
            patch("tests.experimental_launcher_creation.read_current_windows_identity", return_value=(controller,)),
            patch("tests.experimental_launcher_creation.RealWin32ControllerBackend", Backend),
            patch("tests.experimental_launcher_creation.Win32OSProcessInspector", Inspector),
            patch("tests.experimental_launcher_creation.controller_object_security", return_value=nullcontext((attrs, attrs))),
        ):
            create_fn = create_suspended_appcontainer_from_token if confined else create_suspended_standard_from_token
            extra = {"appcontainer_sid": app_sid} if confined else {}
            result = create_fn(
                55, expected_launcher_sid=launcher,
                executable=sys.executable, arguments=[], working_directory=sys.prefix,
                **extra,
            )
        self.assertEqual((result.process_handle, result.thread_handle, result.pid), (101, 102, 103))
        self.assertEqual((result.creation_time_100ns, result.parent_pid), (300, 112))
        self.assertIn(("close", 104), calls)
        self.assertEqual("delete_attributes" in calls, confined)
        self.assertNotIn(("close", 101), calls)
        self.assertNotIn(("close", 102), calls)

    def _run_child_token_failure(self, wait_result):
        from tests.experimental_launcher_creation import (
            UncontainedSuspendedProcessError,
            create_suspended_appcontainer_from_token,
        )

        calls = []

        def initialize(_buffer, _count, _flags, size):
            ctypes.cast(size, ctypes.POINTER(ctypes.c_size_t)).contents.value = 128
            return True

        def convert_sid(_sid, out):
            ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p)).contents.value = 123
            return True

        def create(*args):
            self.assertEqual(args[0], 55)
            self.assertFalse(args[5])
            self.assertTrue(args[6] & 0x4)  # CREATE_SUSPENDED
            self.assertTrue(args[3] and args[4])
            info = ctypes.cast(args[-1], ctypes.POINTER(_PROCESS_INFORMATION)).contents
            info.hProcess, info.hThread, info.dwProcessId = 101, 102, 103
            calls.append("created")
            return True

        class Kernel:
            InitializeProcThreadAttributeList = _Function(initialize)
            UpdateProcThreadAttribute = _Function(lambda *_: True)
            DeleteProcThreadAttributeList = _Function(lambda *_: calls.append("delete_attributes"))
            LocalFree = _Function(lambda *_: calls.append("free_sid"))
            TerminateProcess = _Function(lambda *_: calls.append("terminate") or True)
            WaitForSingleObject = _Function(lambda *_: wait_result)
            CloseHandle = _Function(lambda handle: calls.append(("close", getattr(handle, "value", handle))))

        class Advapi:
            ConvertStringSidToSidW = _Function(convert_sid)
            CreateProcessAsUserW = _Function(create)
            OpenProcessToken = _Function(lambda *_: False)

        class Backend:
            def __init__(self, **_):
                self._k32, self._adv = Kernel(), Advapi()

            @staticmethod
            def _build_unicode_env_block(_):
                return ctypes.create_string_buffer(4)

        attrs = SecurityAttributes(ctypes.sizeof(SecurityAttributes), None, False)
        launcher = "S-1-5-21-1-2-3-1001"
        token = TokenIdentity(launcher, True, False, False, False)
        with (
            patch("tests.experimental_launcher_creation.inspect_primary_token", return_value=token),
            patch("tests.experimental_launcher_creation.read_current_windows_identity", return_value=("S-1-5-21-1-2-3-1002",)),
            patch("tests.experimental_launcher_creation.RealWin32ControllerBackend", Backend),
            patch("tests.experimental_launcher_creation.controller_object_security", return_value=nullcontext((attrs, attrs))),
        ):
            error_type = OSError if wait_result == 0 else UncontainedSuspendedProcessError
            with self.assertRaises(error_type) as raised:
                create_suspended_appcontainer_from_token(
                    55, expected_launcher_sid=launcher, appcontainer_sid="S-1-15-2-1",
                    executable=sys.executable, arguments=[], working_directory=sys.prefix,
                )
        self.assertIn("terminate", calls)
        self.assertIn("delete_attributes", calls)
        self.assertIn("free_sid", calls)
        if wait_result == 0:
            self.assertIn(("close", 101), calls)
            self.assertIn(("close", 102), calls)
        else:
            self.assertEqual(raised.exception.process_handle, 101)
            self.assertEqual(raised.exception.thread_handle, 102)
            self.assertFalse(any(isinstance(call, tuple) and call[0] == "close" for call in calls))

    def test_token_inspection_failure_contains_child(self):
        self._run_child_token_failure(0)

    def test_unconfirmed_termination_preserves_handles_for_containment(self):
        self._run_child_token_failure(258)
