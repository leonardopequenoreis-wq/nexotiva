# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes do vínculo entre o cliente do pipe e o lançador retido pelo controlador."""

import ctypes
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from ctypes import wintypes as wt
from hashlib import sha256
from multiprocessing.connection import Pipe
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from tests.controller_launcher_channel import LauncherChannel, LauncherChannelError
from tests.controller_provisioning_identity import read_current_windows_identity
from tests.launch_authorization import authorize_authenticated_suspended_launch
from tests.launch_journal import LaunchJournal


@unittest.skipUnless(sys.platform == "win32", "Canal local Win32")
class LauncherChannelTest(unittest.TestCase):
    def setUp(self):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.argtypes = []
        kernel.GetCurrentProcess.restype = wt.HANDLE
        self.launcher_handle = kernel.GetCurrentProcess()
        self.sid = read_current_windows_identity()[0]
        self.receiver, sender = Pipe(duplex=False)
        self.addCleanup(self.receiver.close)
        self.addCleanup(sender.close)
        sender.send_bytes(b"request")
        self.assertEqual(self.receiver.recv_bytes(32), b"request")

    def test_authenticates_the_read_message_and_restores_controller_identity(self):
        launcher = LauncherChannel(self.launcher_handle, self.sid)
        launcher.authenticate_read_message(self.receiver.fileno())
        self.assertEqual(read_current_windows_identity()[0], self.sid)

    def test_rejects_a_different_token_sid_and_restores_controller_identity(self):
        launcher = LauncherChannel(self.launcher_handle, "S-1-5-18")
        with self.assertRaises(LauncherChannelError):
            launcher.authenticate_read_message(self.receiver.fileno())
        self.assertEqual(read_current_windows_identity()[0], self.sid)

    def test_rejects_same_user_with_a_different_process_handle(self):
        with subprocess.Popen([sys.executable, "-B", "-c", "input()"], stdin=subprocess.PIPE) as child:
            try:
                launcher = LauncherChannel(int(child._handle), self.sid)
                with self.assertRaises(LauncherChannelError):
                    launcher.authenticate_read_message(self.receiver.fileno())
            finally:
                child.communicate(input=b"\n", timeout=10)

    def test_rejects_a_retained_launcher_that_has_terminated(self):
        with subprocess.Popen([sys.executable, "-B", "-c", "input()"], stdin=subprocess.PIPE) as child:
            try:
                launcher = LauncherChannel(int(child._handle), self.sid)
            finally:
                child.communicate(input=b"\n", timeout=10)
            with self.assertRaises(LauncherChannelError):
                launcher.authenticate_read_message(self.receiver.fileno())

    def test_rejects_a_closed_channel(self):
        launcher = LauncherChannel(self.launcher_handle, self.sid)
        closed_pipe = self.receiver.fileno()
        self.receiver.close()
        with self.assertRaises(LauncherChannelError):
            launcher.authenticate_read_message(closed_pipe)


    def test_authorization_commits_before_resuming_an_authenticated_request(self):
        self._check_authorization(self.sid, accepted=True)

    def test_authorization_leaves_no_reservation_for_a_rejected_request(self):
        self._check_authorization("S-1-5-18", accepted=False)

    def test_authenticated_consumption_receipt_is_verified_before_resume(self):
        from tests.bootstrap_context import (
            RFC7515_ES256_TEST_VECTOR,
            load_and_verify_fixed_trust_anchor,
        )
        from tests.launch_authorization import authorize_authenticated_experimental_consumption
        from tests.launch_consumption import verify_experimental_consumption_receipt

        with tempfile.TemporaryDirectory() as tmp:
            journal = LaunchJournal.provision(Path(tmp) / "launches.sqlite")
            launcher = LauncherChannel(self.launcher_handle, self.sid)
            launch_id = str(uuid4())
            envelope = b"signed-test-envelope"
            events = []

            def publish(context, receipt):
                self.assertEqual(context, envelope)
                self.assertTrue(journal.confirmed(launch_id, sha256(context).hexdigest(), 99, 100))
                verify_experimental_consumption_receipt(
                    receipt, context_bytes=context, launch_id=launch_id, pid=99, creation_time=100,
                    anchor=load_and_verify_fixed_trust_anchor(),
                    context_key_id=RFC7515_ES256_TEST_VECTOR["key_id"],
                )
                events.append("published")

            authorize_authenticated_experimental_consumption(
                journal, channel=launcher, pipe_handle=self.receiver.fileno(), launch_id=launch_id,
                pid=99, creation_time=100, sign=lambda: envelope, publish=publish,
                resume=lambda: events.append("resumed"),
            )
            self.assertEqual(events, ["published", "resumed"])

    def test_authenticated_consumption_rejects_client_before_reservation(self):
        from tests.launch_authorization import authorize_authenticated_experimental_consumption

        with tempfile.TemporaryDirectory() as tmp:
            journal = LaunchJournal.provision(Path(tmp) / "launches.sqlite")
            launch_id = str(uuid4())
            events = []
            with self.assertRaises(LauncherChannelError):
                authorize_authenticated_experimental_consumption(
                    journal, channel=LauncherChannel(self.launcher_handle, "S-1-5-18"),
                    pipe_handle=self.receiver.fileno(), launch_id=launch_id, pid=99, creation_time=100,
                    sign=lambda: events.append("signed"), publish=lambda *_: events.append("published"),
                    resume=lambda: events.append("resumed"),
                )
            self.assertEqual(events, [])
            self.assertTrue(journal.reserve(launch_id))

    def test_authenticated_consumption_publication_failure_cannot_resume_or_retry(self):
        from tests.launch_authorization import (
            LaunchAuthorizationError,
            authorize_authenticated_experimental_consumption,
        )

        with tempfile.TemporaryDirectory() as tmp:
            journal = LaunchJournal.provision(Path(tmp) / "launches.sqlite")
            launch_id = str(uuid4())
            events = []
            def publish(_context, _receipt):
                events.append("partial")
                raise OSError("publication failed")
            arguments = {
                "journal": journal, "channel": LauncherChannel(self.launcher_handle, self.sid),
                "pipe_handle": self.receiver.fileno(), "launch_id": launch_id, "pid": 99, "creation_time": 100,
                "sign": lambda: b"signed-test-envelope", "publish": publish, "resume": lambda: events.append("resumed"),
            }
            with self.assertRaises(OSError):
                authorize_authenticated_experimental_consumption(**arguments)
            self.assertTrue(journal.confirmed(launch_id, sha256(b"signed-test-envelope").hexdigest(), 99, 100))
            with self.assertRaises(LaunchAuthorizationError):
                authorize_authenticated_experimental_consumption(**arguments)
            self.assertEqual(events, ["partial"])

    def test_authenticated_consumption_receipt_failure_prevents_publication_and_retry(self):
        from tests.launch_authorization import (
            LaunchAuthorizationError,
            authorize_authenticated_experimental_consumption,
        )

        with tempfile.TemporaryDirectory() as tmp:
            journal = LaunchJournal.provision(Path(tmp) / "launches.sqlite")
            launch_id = str(uuid4())
            events = []
            arguments = {
                "journal": journal, "channel": LauncherChannel(self.launcher_handle, self.sid),
                "pipe_handle": self.receiver.fileno(), "launch_id": launch_id, "pid": 99, "creation_time": 100,
                "sign": lambda: b"signed-test-envelope", "publish": lambda *_: events.append("published"),
                "resume": lambda: events.append("resumed"),
            }
            with patch("tests.launch_consumption.issue_experimental_consumption_receipt", side_effect=OSError):
                with self.assertRaises(OSError):
                    authorize_authenticated_experimental_consumption(**arguments)
            self.assertTrue(journal.confirmed(launch_id, sha256(b"signed-test-envelope").hexdigest(), 99, 100))
            with self.assertRaises(LaunchAuthorizationError):
                authorize_authenticated_experimental_consumption(**arguments)
            self.assertEqual(events, [])

    def test_authenticated_consumption_context_signing_failure_prevents_publication_and_retry(self):
        from tests.launch_authorization import (
            LaunchAuthorizationError,
            authorize_authenticated_experimental_consumption,
        )

        with tempfile.TemporaryDirectory() as tmp:
            journal = LaunchJournal.provision(Path(tmp) / "launches.sqlite")
            launch_id = str(uuid4())
            events = []

            def fail_sign():
                events.append("sign")
                raise OSError("signing failed")

            args = {
                "journal": journal, "channel": LauncherChannel(self.launcher_handle, self.sid),
                "pipe_handle": self.receiver.fileno(), "launch_id": launch_id, "pid": 99, "creation_time": 100,
                "sign": fail_sign, "publish": lambda *_: events.append("published"),
                "resume": lambda: events.append("resumed"),
            }
            with self.assertRaises(OSError):
                authorize_authenticated_experimental_consumption(**args)
            with self.assertRaises(LaunchAuthorizationError):
                authorize_authenticated_experimental_consumption(**args)
            self.assertEqual(events, ["sign"])
            self.assertFalse(journal.confirmed(launch_id, sha256(b"context").hexdigest(), 99, 100))

    def test_authenticated_consumption_locked_journal_prevents_signing_and_resume(self):
        from tests.launch_authorization import authorize_authenticated_experimental_consumption

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "launches.sqlite"
            LaunchJournal.provision(path)
            journal = LaunchJournal(path, timeout=0)
            launch_id = str(uuid4())
            events = []
            with closing(sqlite3.connect(path)) as blocker:
                blocker.execute("BEGIN IMMEDIATE")
                with self.assertRaises(sqlite3.OperationalError):
                    authorize_authenticated_experimental_consumption(
                        journal, channel=LauncherChannel(self.launcher_handle, self.sid),
                        pipe_handle=self.receiver.fileno(), launch_id=launch_id, pid=99, creation_time=100,
                        sign=lambda: events.append("signed"), publish=lambda *_: events.append("published"),
                        resume=lambda: events.append("resumed"),
                    )
            self.assertEqual(events, [])
            self.assertTrue(journal.reserve(launch_id))

    def _check_authorization(self, expected_sid: str, *, accepted: bool) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            journal = LaunchJournal.provision(Path(tmp) / "launches.sqlite")
            launcher = LauncherChannel(self.launcher_handle, expected_sid)
            launch_id = str(uuid4())
            envelope = b"signed-test-envelope"
            events = []

            def sign():
                events.append("signed")
                return envelope

            def publish(signed):
                self.assertEqual(signed, envelope)
                self.assertTrue(journal.confirmed(launch_id, sha256(envelope).hexdigest(), 99, 100))
                events.append("published")

            request = {
                "channel": launcher,
                "pipe_handle": self.receiver.fileno(),
                "journal": journal,
                "launch_id": launch_id,
                "pid": 99,
                "creation_time": 100,
                "sign": sign,
                "publish_context": publish,
                "resume": lambda: events.append("resumed"),
            }
            if accepted:
                authorize_authenticated_suspended_launch(**request)
                self.assertEqual(events, ["signed", "published", "resumed"])
            else:
                with self.assertRaises(LauncherChannelError):
                    authorize_authenticated_suspended_launch(**request)
                self.assertEqual(events, [])
                self.assertTrue(journal.reserve(launch_id))
