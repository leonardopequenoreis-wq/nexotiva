# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regressões do diário de lançamentos com banco descartável."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from tests.launch_journal import LaunchJournal

DIGEST = "a" * 64


class LaunchJournalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "journal.sqlite"
        self.journal = LaunchJournal.provision(self.path)

    def test_concurrent_reservation_has_one_winner(self):
        launch_id = str(uuid4())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.journal.reserve, [launch_id, launch_id]))
        self.assertEqual(sorted(results), [False, True])

    def test_consumption_is_bound_and_cannot_be_repeated(self):
        launch_id = str(uuid4())
        self.assertTrue(self.journal.reserve(launch_id))
        self.assertFalse(self.journal.confirmed(launch_id, DIGEST, 42, 100))
        self.assertTrue(self.journal.consume(launch_id, DIGEST, 42, 100))
        self.assertTrue(LaunchJournal(self.path).confirmed(launch_id, DIGEST, 42, 100))
        self.assertFalse(self.journal.confirmed(launch_id, DIGEST, 42, 101))
        self.assertFalse(self.journal.confirmed(launch_id, "b" * 64, 42, 100))
        self.assertFalse(self.journal.consume(launch_id, DIGEST, 42, 100))
        self.assertFalse(self.journal.reserve(launch_id))

    def test_restart_invalidates_incomplete_reservations(self):
        incomplete, spent = str(uuid4()), str(uuid4())
        self.assertTrue(self.journal.reserve(incomplete))
        self.assertTrue(self.journal.reserve(spent))
        self.assertTrue(self.journal.consume(spent, DIGEST, 42, 100))
        restarted = LaunchJournal(self.path)
        self.assertEqual(restarted.invalidate_pending(), 1)
        self.assertFalse(restarted.reserve(incomplete))
        self.assertFalse(restarted.consume(incomplete, DIGEST, 42, 100))
        self.assertTrue(restarted.confirmed(spent, DIGEST, 42, 100))

    def test_missing_journal_is_not_recreated(self):
        missing = self.path.with_name("missing.sqlite")
        with self.assertRaises(sqlite3.Error):
            LaunchJournal(missing).reserve(str(uuid4()))
        self.assertFalse(missing.exists())

    def test_locked_journal_refuses_consumption(self):
        launch_id = str(uuid4())
        self.assertTrue(self.journal.reserve(launch_id))
        with closing(sqlite3.connect(self.path)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                LaunchJournal(self.path, timeout=0).consume(launch_id, DIGEST, 42, 100)
        self.assertFalse(self.journal.confirmed(launch_id, DIGEST, 42, 100))

    def test_reservation_refuses_hard_link_to_existing_journal(self):
        alias = self.path.with_name("alias.sqlite")
        alias.hardlink_to(self.path)
        launch_id = str(uuid4())
        with self.assertRaises(sqlite3.Error):
            LaunchJournal(alias).reserve(launch_id)
        alias.unlink()
        self.assertTrue(self.journal.reserve(launch_id))

    def test_reservation_refuses_replacement_after_binding(self):
        replacement = self.path.with_name("replacement.sqlite")
        LaunchJournal.provision(replacement)
        self.path.rename(self.path.with_name("original.sqlite"))
        replacement.rename(self.path)
        launch_id = str(uuid4())
        with self.assertRaises(sqlite3.Error):
            self.journal.reserve(launch_id)
        self.assertTrue(LaunchJournal(self.path).reserve(launch_id))
