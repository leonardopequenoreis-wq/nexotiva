# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ensaios do servidor experimental de pipe entre processos Windows."""

import ctypes
import hashlib
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from tests.controller_provisioning_identity import read_current_windows_identity

# Preserva a identidade do processo observado, evitando o redirecionador da venv.
NATIVE_PYTHON = getattr(sys, "_base_executable", sys.executable)


@unittest.skipUnless(sys.platform == "win32", "Requer Windows")
class ExperimentalPipeServerTest(unittest.TestCase):
    def test_invalid_request_leaves_controller_owned_process_suspended(self):
        import _winapi

        from tests.experimental_pipe_server import (
            PipeRequestError,
            serve_experimental_authorization,
        )
        from tests.launch_journal import LaunchJournal

        sid = read_current_windows_identity()[0]
        script = """
import _winapi, sys, time
deadline = time.monotonic() + 5
while True:
    try:
        h = _winapi.CreateFile(sys.argv[1], _winapi.GENERIC_WRITE, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
        break
    except FileNotFoundError:
        if time.monotonic() > deadline:
            raise
        time.sleep(0.01)
_winapi.WriteFile(h, b'invalid')
time.sleep(1)
_winapi.CloseHandle(h)
"""
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "resumed.txt"
            command = subprocess.list2cmdline([
                NATIVE_PYTHON, "-B", "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('ok')",
                str(marker),
            ])
            process, thread, pid, _ = _winapi.CreateProcess(
                NATIVE_PYTHON, command, None, None, False, 0x00000004, None, None, subprocess.STARTUPINFO(),
            )
            try:
                name = rf"\\.\pipe\coopera_test_{uuid.uuid4().hex}"
                journal = LaunchJournal.provision(Path(tmp) / "journal.sqlite")
                launch_id = str(uuid.uuid4())
                events = []
                with subprocess.Popen([NATIVE_PYTHON, "-B", "-c", script, name]) as launcher:
                    with self.assertRaises(PipeRequestError):
                        serve_experimental_authorization(
                            name, controller_sid=sid, launcher_sid=sid, launcher_handle=int(launcher._handle),
                            timeout_ms=5000, journal=journal, launch_id=launch_id, pid=pid, creation_time=100,
                            sign=lambda: events.append("sign"), publish=lambda *_: events.append("publish"),
                            resume=lambda: events.append("resume"),
                        )
                    self.assertEqual(launcher.wait(timeout=5), 0)
                self.assertEqual(events, [])
                self.assertTrue(journal.reserve(launch_id))
                self.assertEqual(_winapi.WaitForSingleObject(process, 0), 258)
                self.assertFalse(marker.exists())
            finally:
                _winapi.TerminateProcess(process, 1)
                _winapi.WaitForSingleObject(process, 5000)
                _winapi.CloseHandle(thread)
                _winapi.CloseHandle(process)

    def test_pipe_authorization_resumes_controller_owned_suspended_process(self):
        import _winapi
        from ctypes import wintypes as wt

        from tests.experimental_pipe_server import serve_experimental_authorization
        from tests.launch_journal import LaunchJournal

        sid = read_current_windows_identity()[0]
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(wt.FILETIME)] * 4
        kernel.GetProcessTimes.restype = wt.BOOL
        kernel.ResumeThread.argtypes = [wt.HANDLE]
        kernel.ResumeThread.restype = wt.DWORD
        launcher_script = """
import _winapi, sys, time
deadline = time.monotonic() + 5
while True:
    try:
        h = _winapi.CreateFile(sys.argv[1], _winapi.GENERIC_WRITE, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
        break
    except FileNotFoundError:
        if time.monotonic() > deadline:
            raise
        time.sleep(0.01)
_winapi.WriteFile(h, b'authorize-v1')
time.sleep(1)
_winapi.CloseHandle(h)
"""
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "resumed.txt"
            command = subprocess.list2cmdline([
                NATIVE_PYTHON, "-B", "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('ok')",
                str(marker),
            ])
            process, thread, pid, _ = _winapi.CreateProcess(
                NATIVE_PYTHON, command, None, None, False, 0x00000004, None, None, subprocess.STARTUPINFO(),
            )
            try:
                created, exited, kernel_time, user_time = (wt.FILETIME() for _ in range(4))
                self.assertTrue(kernel.GetProcessTimes(
                    process, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel_time),
                    ctypes.byref(user_time),
                ))
                creation_time = (created.dwHighDateTime << 32) | created.dwLowDateTime
                journal = LaunchJournal.provision(Path(tmp) / "journal.sqlite")
                launch_id = str(uuid.uuid4())
                name = rf"\\.\pipe\coopera_test_{uuid.uuid4().hex}"
                self.assertFalse(marker.exists())

                def resume():
                    self.assertTrue(journal.confirmed(launch_id, hashlib.sha256(b"context").hexdigest(), pid, creation_time))
                    self.assertFalse(marker.exists())
                    self.assertNotEqual(kernel.ResumeThread(thread), 0xFFFFFFFF)

                with subprocess.Popen([NATIVE_PYTHON, "-B", "-c", launcher_script, name]) as launcher:
                    serve_experimental_authorization(
                        name, controller_sid=sid, launcher_sid=sid, launcher_handle=int(launcher._handle),
                        timeout_ms=5000, journal=journal, launch_id=launch_id, pid=pid,
                        creation_time=creation_time, sign=lambda: b"context", publish=lambda *_: None,
                        resume=resume,
                    )
                    self.assertEqual(launcher.wait(timeout=5), 0)
                self.assertEqual(_winapi.WaitForSingleObject(process, 5000), 0)
                self.assertTrue(marker.is_file())
            finally:
                if _winapi.WaitForSingleObject(process, 0) != 0:
                    _winapi.TerminateProcess(process, 1)
                    _winapi.WaitForSingleObject(process, 5000)
                _winapi.CloseHandle(thread)
                _winapi.CloseHandle(process)

    def test_real_pipe_authorizes_receipt_and_rejects_unknown_request(self):
        from tests.bootstrap_context import (
            RFC7515_ES256_TEST_VECTOR,
            load_and_verify_fixed_trust_anchor,
        )
        from tests.experimental_pipe_server import (
            PipeRequestError,
            serve_experimental_authorization,
        )
        from tests.launch_consumption import (
            publish_experimental_consumption,
            verify_experimental_consumption_receipt,
        )
        from tests.launch_journal import LaunchJournal

        script = """
import _winapi, sys, time
deadline = time.monotonic() + 5
while True:
    try:
        h = _winapi.CreateFile(sys.argv[1], _winapi.GENERIC_WRITE, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
        break
    except FileNotFoundError:
        if time.monotonic() > deadline:
            raise
        time.sleep(0.01)
_winapi.WriteFile(h, sys.argv[2].encode('ascii'))
time.sleep(1)
_winapi.CloseHandle(h)
"""
        sid = read_current_windows_identity()[0]
        for message, collision in (("authorize-v1", False), ("invalid", False), ("authorize-v1", True)):
            with self.subTest(message=message, collision=collision), tempfile.TemporaryDirectory() as tmp:
                journal = LaunchJournal.provision(Path(tmp) / "journal.sqlite")
                launch_id = str(uuid.uuid4())
                name = rf"\\.\pipe\coopera_test_{uuid.uuid4().hex}"
                events = []
                context_path = Path(tmp) / "context.json"
                receipt_path = Path(tmp) / "context.json.consumed.json"
                if collision:
                    context_path.write_bytes(b"existing")

                def publish(context, receipt, journal=journal, launch_id=launch_id, events=events,
                            context_path=context_path, receipt_path=receipt_path):
                    self.assertTrue(journal.confirmed(launch_id, hashlib.sha256(context).hexdigest(), 42, 100))
                    publish_experimental_consumption(context_path, context, receipt)
                    verify_experimental_consumption_receipt(
                        receipt_path.read_bytes(), context_bytes=context_path.read_bytes(),
                        launch_id=launch_id, pid=42, creation_time=100,
                        anchor=load_and_verify_fixed_trust_anchor(),
                        context_key_id=RFC7515_ES256_TEST_VECTOR["key_id"],
                    )
                    events.append("published")

                with subprocess.Popen([NATIVE_PYTHON, "-B", "-c", script, name, message]) as child:
                    args = {
                        "name": name, "controller_sid": sid, "launcher_sid": sid,
                        "launcher_handle": int(child._handle), "timeout_ms": 5000,
                        "journal": journal, "launch_id": launch_id, "pid": 42, "creation_time": 100,
                        "sign": lambda: b"context", "publish": publish,
                        "resume": lambda events=events: events.append("resumed"),
                    }
                    if message == "invalid":
                        with self.assertRaises(PipeRequestError):
                            serve_experimental_authorization(**args)
                        self.assertEqual(events, [])
                        self.assertTrue(journal.reserve(launch_id))
                    elif collision:
                        with self.assertRaises(FileExistsError):
                            serve_experimental_authorization(**args)
                        self.assertEqual(context_path.read_bytes(), b"existing")
                        self.assertFalse(receipt_path.exists())
                        self.assertEqual(events, [])
                        self.assertTrue(journal.confirmed(launch_id, hashlib.sha256(b"context").hexdigest(), 42, 100))
                        self.assertFalse(journal.reserve(launch_id))
                    else:
                        serve_experimental_authorization(**args)
                        self.assertEqual(events, ["published", "resumed"])
                    self.assertEqual(child.wait(timeout=5), 0)

    def test_connected_client_that_never_writes_is_cancelled(self):
        from tests.experimental_pipe_server import PipeRequestError, receive_from_retained_launcher

        name = rf"\\.\pipe\coopera_test_{uuid.uuid4().hex}"
        sid = read_current_windows_identity()[0]
        script = """
import _winapi, sys, time
deadline = time.monotonic() + 5
while True:
    try:
        h = _winapi.CreateFile(sys.argv[1], _winapi.GENERIC_WRITE, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
        break
    except FileNotFoundError:
        if time.monotonic() > deadline:
            raise
        time.sleep(0.01)
time.sleep(2)
_winapi.CloseHandle(h)
"""
        with subprocess.Popen([NATIVE_PYTHON, "-B", "-c", script, name]) as child:
            started = time.monotonic()
            with self.assertRaises(PipeRequestError):
                receive_from_retained_launcher(
                    name, controller_sid=sid, launcher_sid=sid, launcher_handle=int(child._handle), timeout_ms=500,
                )
            self.assertLess(time.monotonic() - started, 1.8)
            child.terminate()

    def test_connection_timeout_cancels_and_closes_pipe(self):
        from tests.experimental_pipe_server import PipeRequestError, receive_from_retained_launcher

        name = rf"\\.\pipe\coopera_test_{uuid.uuid4().hex}"
        sid = read_current_windows_identity()[0]
        with subprocess.Popen([NATIVE_PYTHON, "-B", "-c", "import time; time.sleep(2)"]) as child:
            started = time.monotonic()
            with self.assertRaises(PipeRequestError):
                receive_from_retained_launcher(
                    name, controller_sid=sid, launcher_sid=sid, launcher_handle=int(child._handle), timeout_ms=150,
                )
            self.assertLess(time.monotonic() - started, 1.5)
            child.terminate()

    def test_distinct_retained_client_sends_bounded_message(self):
        from tests.experimental_pipe_server import receive_from_retained_launcher

        name = rf"\\.\pipe\coopera_test_{uuid.uuid4().hex}"
        sid = read_current_windows_identity()[0]
        script = """
import _winapi, sys, time
deadline = time.monotonic() + 5
while True:
    try:
        h = _winapi.CreateFile(sys.argv[1], _winapi.GENERIC_WRITE, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
        break
    except FileNotFoundError:
        if time.monotonic() > deadline:
            raise
        time.sleep(0.01)
_winapi.WriteFile(h, b'authorize-v1')
time.sleep(1)
_winapi.CloseHandle(h)
"""
        with subprocess.Popen([NATIVE_PYTHON, "-B", "-c", script, name]) as child:
            result = receive_from_retained_launcher(
                name, controller_sid=sid, launcher_sid=sid, launcher_handle=int(child._handle), timeout_ms=5000,
            )
            self.assertEqual(result, b"authorize-v1")
            self.assertEqual(child.wait(timeout=5), 0)

        from tests.controller_launcher_channel import LauncherChannelError

        name = rf"\\.\pipe\coopera_test_{uuid.uuid4().hex}"
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        with subprocess.Popen([NATIVE_PYTHON, "-B", "-c", script, name]) as child:
            with self.assertRaises(LauncherChannelError):
                receive_from_retained_launcher(
                    name, controller_sid=sid, launcher_sid=sid,
                    launcher_handle=int(kernel.GetCurrentProcess()), timeout_ms=5000,
                )
            self.assertEqual(child.wait(timeout=5), 0)

        name = rf"\\.\pipe\coopera_test_{uuid.uuid4().hex}"
        with subprocess.Popen([NATIVE_PYTHON, "-B", "-c", script, name]) as child:
            with self.assertRaises(LauncherChannelError):
                receive_from_retained_launcher(
                    name, controller_sid=sid, launcher_sid="S-1-5-18",
                    launcher_handle=int(child._handle), timeout_ms=5000,
                )
            self.assertEqual(child.wait(timeout=5), 0)

        from tests.experimental_pipe_server import PipeRequestError

        name = rf"\\.\pipe\coopera_test_{uuid.uuid4().hex}"
        oversized = script.replace("b'authorize-v1'", "b'x' * 65")
        with subprocess.Popen([NATIVE_PYTHON, "-B", "-c", oversized, name]) as child:
            with self.assertRaises((PipeRequestError, OSError)):
                receive_from_retained_launcher(
                    name, controller_sid=sid, launcher_sid=sid,
                    launcher_handle=int(child._handle), timeout_ms=5000,
                )
            self.assertEqual(child.wait(timeout=5), 0)
