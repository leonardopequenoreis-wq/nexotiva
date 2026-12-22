# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import os
import subprocess
import sys
import unittest
from unittest.mock import Mock

from tests.experimental_child_environment import environment_arguments, observe_environment


class ChildEnvironmentTest(unittest.TestCase):
    def test_real_payload_compares_matching_missing_and_different_paths(self):
        expected = os.path.abspath("environment-fixture")
        env = dict.fromkeys(("LOCALAPPDATA", "TEMP", "TMP", "USERPROFILE"), expected)
        if "SystemRoot" in os.environ:
            env["SystemRoot"] = os.environ["SystemRoot"]
        argv = [sys.executable, *environment_arguments(expected)]
        for changes, exit_code in (({}, 0x5F), ({"TMP": ""}, 0x5B), ({"TEMP": expected + "-other"}, 0x5D)):
            with self.subTest(changes=changes):
                proc = subprocess.run(argv, env=env | changes, timeout=5, check=False)
                self.assertEqual(proc.returncode, exit_code)

    def test_reports_individual_mismatches_without_path_values(self):
        backend = Mock()
        backend.wait_process_terminated.return_value = (True, 0x5D)
        report = {}
        observe_environment(backend, Mock(thread_handle=10, process_handle=20), report)
        self.assertEqual(report, {
            "status": "FAILED",
            "matches": {"LOCALAPPDATA": True, "TEMP": False, "TMP": True, "USERPROFILE": True},
        })
        backend.resume_thread.assert_called_once_with(10)

    def test_payload_reapplies_validated_directory_after_startup(self):
        expected = os.path.abspath("environment-fixture")
        argv = [sys.executable, *environment_arguments(expected, normalize=True)]
        proc = subprocess.run(argv, timeout=5, check=False)
        backend = Mock()
        backend.wait_process_terminated.return_value = (True, proc.returncode)
        report = {}
        observe_environment(backend, Mock(), report)
        self.assertEqual(report["status"], "PASSED")
        self.assertTrue(all(report["matches"].values()))
        self.assertFalse(all(report["startup_matches"].values()))

    def test_timeout_and_unknown_exit_are_inconclusive(self):
        for outcome in ((False, None), (True, 1)):
            with self.subTest(outcome=outcome):
                backend = Mock()
                backend.wait_process_terminated.return_value = outcome
                report = {}
                observe_environment(backend, Mock(), report)
                self.assertEqual(report["status"], "INCONCLUSIVE")
