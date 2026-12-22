# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tests.controller_journal_probe import (
    JournalObservation,
    probe_journal_write,
    verify_journal_observations,
)
from tests.controller_provisioning_identity import ProvisioningIdentities
from tests.test_controller_provisioning_identity import CONTROLLER, LAUNCHER, PROVISIONER


class JournalProbeTest(unittest.TestCase):
    def test_existing_file_write_access_is_probed_without_modification(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "journal.sqlite"
            target.write_bytes(b"unchanged")
            self.assertEqual(probe_journal_write(target), 0)
            self.assertEqual(target.read_bytes(), b"unchanged")
            self.assertEqual(probe_journal_write(target.with_name("missing")), 2)

    def test_requires_verified_identities_and_only_access_denied(self):
        identities = ProvisioningIdentities(PROVISIONER, CONTROLLER, LAUNCHER)
        package = "S-1-15-2-1-2-3-4-5-6-7"
        owner = JournalObservation(1, CONTROLLER, False, False, None, 0)
        launcher = JournalObservation(2, LAUNCHER, False, False, None, 5)
        child = JournalObservation(3, LAUNCHER, False, True, package, 5)
        verify_journal_observations(identities, package, owner, launcher, child)
        for invalid in (replace(child, status=2), replace(child, status=0),
                        replace(child, user_sid=CONTROLLER), replace(child, pid=2),
                        replace(child, appcontainer_sid="S-1-15-2-999")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                verify_journal_observations(identities, package, owner, launcher, invalid)

    def test_observer_failure_releases_controller_session(self):
        from contextlib import contextmanager

        from tests.controller_journal_probe import collect_journal_observations

        identities = ProvisioningIdentities(PROVISIONER, CONTROLLER, LAUNCHER)
        owner = JournalObservation(1, CONTROLLER, False, False, None, 0)
        events = []

        @contextmanager
        def owner_session():
            events.append("started")
            try:
                yield Path("journal.sqlite"), owner
            finally:
                events.append("released")

        def fail(_path):
            raise TimeoutError("observador")

        with self.assertRaises(TimeoutError):
            collect_journal_observations(identities, "S-1-15-2-1", owner_session(), fail, fail)
        self.assertEqual(events, ["started", "released"])

    def test_collector_accepts_only_complete_valid_observations(self):
        from contextlib import contextmanager

        from tests.controller_journal_probe import collect_journal_observations

        identities = ProvisioningIdentities(PROVISIONER, CONTROLLER, LAUNCHER)
        package = "S-1-15-2-1"
        owner = JournalObservation(1, CONTROLLER, False, False, None, 0)
        launcher = JournalObservation(2, LAUNCHER, False, False, None, 5)
        child = JournalObservation(3, LAUNCHER, False, True, package, 5)
        events = []

        @contextmanager
        def session():
            try:
                yield Path("journal.sqlite"), owner
            finally:
                events.append("closed")

        result = collect_journal_observations(identities, package, session(), lambda _: launcher, lambda _: child)
        self.assertEqual(result, (owner, launcher, child))
        self.assertEqual(events, ["closed"])

    def test_child_failure_also_releases_controller_session(self):
        from contextlib import contextmanager

        from tests.controller_journal_probe import collect_journal_observations

        identities = ProvisioningIdentities(PROVISIONER, CONTROLLER, LAUNCHER)
        owner = JournalObservation(1, CONTROLLER, False, False, None, 0)
        launcher = JournalObservation(2, LAUNCHER, False, False, None, 5)
        events = []

        @contextmanager
        def session():
            try:
                yield Path("journal.sqlite"), owner
            finally:
                events.append("released")

        def fail(_path):
            raise RuntimeError("child")

        with self.assertRaises(RuntimeError):
            collect_journal_observations(identities, "S-1-15-2-1", session(), lambda _: launcher, fail)
        self.assertEqual(events, ["released"])

    def test_probe_command_requires_absolute_paths_and_isolates_python(self):
        from tests.controller_journal_probe import build_journal_probe_command

        with self.assertRaises(ValueError):
            build_journal_probe_command(Path("python.exe"), Path("repo"), Path("journal"), Path("report"))
        command = build_journal_probe_command(
            Path(r"C:\runtime\python.exe"), Path(r"C:\repo"),
            Path(r"C:\work\journal.sqlite"), Path(r"C:\out\observation.json"),
        )
        self.assertEqual(command[1:4], ["-I", "-S", "-B"])
        self.assertIn("tests.controller_journal_probe", command[5])

    def test_isolated_worker_provisions_journal_and_emits_observation(self):
        import json
        import subprocess
        import sys

        from tests.controller_journal_probe import build_journal_probe_command

        with tempfile.TemporaryDirectory() as tmp:
            journal = Path(tmp) / "journal.sqlite"
            report = Path(tmp) / "owner.json"
            cmd = build_journal_probe_command(
                Path(getattr(sys, "_base_executable", sys.executable)), Path(__file__).resolve().parents[1], journal, report,
                provision=True,
            )
            with subprocess.Popen(cmd) as worker:
                self.assertEqual(worker.wait(timeout=10), 0)
                observation = JournalObservation(**json.loads(report.read_text(encoding="utf-8")))
                self.assertEqual(observation.pid, worker.pid)
            self.assertEqual(observation.status, 0)
            self.assertEqual(journal.read_bytes()[:16], b"SQLite format 3\x00")

    def test_access_matrix_covers_file_and_directory_replacement_rights(self):
        from tests.controller_journal_probe import probe_journal_access

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "journal.sqlite"
            target.write_bytes(b"unchanged")
            results = probe_journal_access(target)
            self.assertEqual(set(results), {
                "file_write", "file_delete", "file_write_dacl",
                "directory_add_file", "directory_delete_child",
                "directory_delete", "directory_write_dacl",
            })
            self.assertTrue(all(status == 0 for status in results.values()))
            self.assertEqual(target.read_bytes(), b"unchanged")

    def test_sacrificial_operations_change_only_their_dedicated_targets(self):
        from tests.controller_journal_operations import (
            prepare_sacrificial_operations,
            run_sacrificial_operations,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "operations"
            root.mkdir()
            prepare_sacrificial_operations(root)
            results = run_sacrificial_operations(root)
            self.assertEqual(results, {"write": 0, "delete": 0, "replace": 0, "rename_directory": 0})
            self.assertEqual((root / "write.bin").read_bytes(), b"changed")
            self.assertFalse((root / "delete.bin").exists())
            self.assertEqual((root / "replace.bin").read_bytes(), b"replacement")
            self.assertTrue((root / "renamed").is_dir())

    def test_isolated_operations_worker_preserves_other_identities_targets(self):
        import json
        import subprocess
        import sys

        from tests.controller_journal_probe import build_journal_probe_command

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "owner.json"
            cmd = build_journal_probe_command(
                Path(getattr(sys, "_base_executable", sys.executable)), Path(__file__).resolve().parents[1],
                root / "journal.sqlite", report, provision=True,
                operations_root=root / "operations-owner",
            )
            subprocess.run(cmd, check=True, timeout=10, cwd=Path(__file__).resolve().parents[1])
            observation = JournalObservation(**json.loads(report.read_bytes()))
            self.assertEqual(observation.operation_results, {
                "write": 0, "delete": 0, "replace": 0, "rename_directory": 0,
            })
            for role in ("launcher", "child"):
                for name in ("write.bin", "delete.bin", "replace.bin"):
                    self.assertEqual((root / f"operations-{role}" / name).read_bytes(), b"original")

    def test_operation_evidence_requires_four_explicit_denials(self):
        from tests.controller_journal_operations import verify_operation_results

        allowed = {"write": 0, "delete": 0, "replace": 0, "rename_directory": 0}
        denied = dict.fromkeys(allowed, 5)
        verify_operation_results(allowed, denied, denied)
        for bad in (dict(denied, delete=32), dict(denied, write=0), {"write": 5}, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                verify_operation_results(allowed, denied, bad)

    def test_observer_checks_only_the_controller_validated_sacrificial_tree(self):
        from unittest.mock import patch

        from tests.controller_journal_operations import (
            prepare_sacrificial_operations,
            run_sacrificial_operations,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "operations"
            root.mkdir()
            prepare_sacrificial_operations(root)
            checked = []

            def inspect(path):
                checked.append(path)
                return path == root.parent

            with patch("tests.bootstrap_context._is_reparse_or_symlink", side_effect=inspect):
                result = run_sacrificial_operations(root)
            self.assertEqual(set(result.values()), {0})
            self.assertTrue(checked)
            self.assertNotIn(root.parent, checked)
            with patch("tests.bootstrap_context._is_reparse_or_symlink", return_value=True):
                from tests.bootstrap_context import BootstrapValidationError

                with self.assertRaises(BootstrapValidationError):
                    run_sacrificial_operations(root)
