# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Verifica a ordem e a contenção de falhas na autorização de lançamento."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock
from uuid import uuid4

from tests.launch_authorization import LaunchAuthorizationError, authorize_suspended_launch
from tests.launch_journal import LaunchJournal


class LaunchAuthorizationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.journal_path = Path(tmp.name) / "launches.sqlite"
        self.journal = LaunchJournal.provision(self.journal_path)
        self.launch_id = str(uuid4())
        self.envelope = b"signed context"
        self.sign = Mock(return_value=self.envelope)
        self.publish = Mock()
        self.resume = Mock()

    def authorize(self, **clocks):
        authorize_suspended_launch(
            self.journal,
            launch_id=self.launch_id,
            pid=42,
            creation_time=100,
            sign=self.sign,
            publish_context=self.publish,
            resume=self.resume,
            **clocks,
        )

    def test_context_is_published_only_after_durable_consumption(self):
        def check_consumed(envelope):
            self.assertTrue(self.journal.confirmed(self.launch_id, sha256(envelope).hexdigest(), 42, 100))
            self.resume.assert_not_called()

        self.publish.side_effect = check_consumed
        self.authorize()
        self.resume.assert_called_once()
        with self.assertRaises(LaunchAuthorizationError):
            self.authorize()
        self.sign.assert_called_once()
        self.resume.assert_called_once()

    def test_signing_failure_keeps_launch_reserved(self):
        self.sign.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.authorize()
        self.publish.assert_not_called()
        self.resume.assert_not_called()
        self.assertFalse(self.journal.reserve(self.launch_id))

    def test_consumption_failure_prevents_publish_and_resume(self):
        self.journal.consume = Mock(side_effect=OSError)
        with self.assertRaises(OSError):
            self.authorize()
        self.publish.assert_not_called()
        self.resume.assert_not_called()

    def test_publication_failure_prevents_resume_and_retry(self):
        self.publish.side_effect = OSError
        with self.assertRaises(OSError):
            self.authorize()
        self.resume.assert_not_called()
        with self.assertRaises(LaunchAuthorizationError):
            self.authorize()
        self.sign.assert_called_once()

    def test_clock_regression_or_expiry_prevents_resume(self):
        for utc_end, monotonic_end in ((99.0, 11.0), (102.0, 11.0), (130.0, 40.0)):
            with self.subTest(utc_end=utc_end, monotonic_end=monotonic_end):
                self.launch_id = str(uuid4())
                with self.assertRaises(LaunchAuthorizationError):
                    self.authorize(
                        utc_clock=Mock(side_effect=[100.0, utc_end]),
                        monotonic_clock=Mock(side_effect=[10.0, monotonic_end]),
                    )
        self.publish.assert_not_called()
        self.resume.assert_not_called()

    def test_concurrent_requests_sign_publish_and_resume_only_once(self):
        ready = Barrier(2, timeout=5)

        def request():
            ready.wait()
            try:
                self.authorize()
            except LaunchAuthorizationError:
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(request) for _ in range(2)]
            self.assertEqual(sorted(item.result(timeout=10) for item in requests), [False, True])

        self.sign.assert_called_once()
        self.publish.assert_called_once_with(self.envelope)
        self.resume.assert_called_once()
        self.assertTrue(self.journal.confirmed(self.launch_id, sha256(self.envelope).hexdigest(), 42, 100))

    def test_locked_journal_blocks_delivery_and_restart_invalidates_reservation(self):
        self.journal = LaunchJournal(self.journal_path, timeout=0)
        with closing(sqlite3.connect(self.journal_path)) as blocker:
            def sign_and_lock():
                blocker.execute("BEGIN IMMEDIATE")
                return self.envelope

            self.sign.side_effect = sign_and_lock
            with self.assertRaises(sqlite3.OperationalError) as failure:
                self.authorize()
            self.assertEqual(failure.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)

        self.journal = LaunchJournal(self.journal_path)
        self.assertEqual(self.journal.invalidate_pending(), 1)
        with self.assertRaises(LaunchAuthorizationError):
            self.authorize()
        self.sign.assert_called_once()
        self.publish.assert_not_called()
        self.resume.assert_not_called()

    def test_expiry_after_publication_preserves_consumption_without_resume(self):
        with self.assertRaises(LaunchAuthorizationError):
            self.authorize(
                utc_clock=Mock(side_effect=[100.0, 101.0, 102.0, 130.0]),
                monotonic_clock=Mock(side_effect=[10.0, 11.0, 12.0, 40.0]),
            )

        self.publish.assert_called_once_with(self.envelope)
        self.resume.assert_not_called()
        self.journal = LaunchJournal(self.journal_path)
        self.assertEqual(self.journal.invalidate_pending(), 0)
        self.assertTrue(self.journal.confirmed(self.launch_id, sha256(self.envelope).hexdigest(), 42, 100))
        with self.assertRaises(LaunchAuthorizationError):
            self.authorize()
        self.sign.assert_called_once()
        self.resume.assert_not_called()
