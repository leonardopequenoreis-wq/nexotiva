# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import ctypes
import sys
import unittest
from unittest.mock import Mock, patch

from tests.experimental_profile_diagnostic import compare_profile_contexts, record_native_call


class ProfileDiagnosticTest(unittest.TestCase):
    def test_trace_controls_include_pid_and_four_observations(self):
        from tests.experimental_profile_diagnostic import trace_controls

        report = trace_controls()
        self.assertEqual(report["pid"], __import__("os").getpid())
        self.assertEqual(set(report["controls"]), {"file_exists", "file_missing", "registry_exists", "registry_missing"})
        self.assertEqual(report["controls"]["file_exists"]["winerror"], 0)
        self.assertEqual(report["controls"]["file_missing"]["errno"], 2)
        self.assertEqual(report["controls"]["registry_exists"]["winerror"], 0)
        self.assertEqual(report["controls"]["registry_missing"]["winerror"], 2)
        self.assertLessEqual(report["start_utc_ns"], report["end_utc_ns"])
    @unittest.skipUnless(sys.platform == "win32", "Requer token Windows")
    def test_thread_token_and_process_privilege_measured_with_real_windows_token(self):
        from tests.controller_provisioning_identity import read_current_windows_identity
        from tests.experimental_authority_guest_runner import _observe_privileges
        from tests.experimental_profile_diagnostic import inspect_current_thread_token
        from tests.synthetic_appcontainer_controller import RealWin32ControllerBackend

        backend = RealWin32ControllerBackend(direct_mode=True)
        sid = read_current_windows_identity()[0]
        privileges = _observe_privileges(backend, backend._k32.GetCurrentProcess())
        self.assertIn("SeImpersonatePrivilege", privileges)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        adv.ImpersonateSelf.argtypes = [ctypes.c_int]
        adv.ImpersonateSelf.restype = ctypes.c_int
        adv.RevertToSelf.restype = ctypes.c_int
        if not adv.ImpersonateSelf(2):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            result = inspect_current_thread_token(backend)
            self.assertEqual(result, {"user_sid": sid, "impersonation_level": 2})
        finally:
            self.assertTrue(adv.RevertToSelf())
    def test_identification_level_is_inconclusive_and_skips_launcher_lookup(self):
        lookup = Mock(return_value={"hresult": "controller"})
        report = {}
        compare_profile_contexts(
            lookup=lookup, impersonate=lambda: None, revert=lambda: None, verify=lambda: None,
            park=lambda: self.fail("unexpected park"), report=report,
            inspect_thread=lambda: {"user_sid": "launcher", "impersonation_level": 1},
            expected_sid="launcher",
        )
        self.assertEqual(report["launcher"]["status"], "INCONCLUSIVE_IMPERSONATION")
        self.assertEqual(lookup.call_count, 2)
        self.assertEqual(report["thread_token"]["impersonation_level"], 1)

    def test_wrong_sid_is_inconclusive(self):
        report = {}
        compare_profile_contexts(
            lookup=lambda: {}, impersonate=lambda: None, revert=lambda: None, verify=lambda: None,
            park=lambda: self.fail("unexpected park"), report=report,
            inspect_thread=lambda: {"user_sid": "other", "impersonation_level": 2}, expected_sid="launcher",
        )
        self.assertEqual(report["launcher"]["status"], "INCONCLUSIVE_IMPERSONATION")
    @unittest.skipUnless(sys.platform == "win32", "Requer registro Windows")
    def test_registry_context_reports_current_user_hives_without_modification(self):
        from tests.experimental_profile_diagnostic import observe_registry_context

        result = observe_registry_context()
        self.assertEqual(result["cached_hkcu"]["status"], 0)
        self.assertEqual(result["thread_current_user"]["status"], 0)
        self.assertTrue(result["cached_hkcu"]["key_name"].startswith("\\REGISTRY\\USER\\"))
        self.assertEqual(result["cached_hkcu"]["key_name"], result["thread_current_user"]["key_name"])
    def test_worker_result_requires_current_launcher_identity(self):
        from tests.experimental_profile_diagnostic import observe_launcher_process_profile

        with (
            patch("tests.experimental_profile_diagnostic.read_current_windows_identity", return_value=("sid", False, False, None)),
            patch("tests.experimental_profile_diagnostic.get_profile_folder", return_value={"hresult": "0x00000000", "folder_exists": True}),
            patch("tests.experimental_profile_diagnostic.observe_registry_context", return_value={}),
            patch("tests.experimental_profile_diagnostic.os.getpid", return_value=42),
        ):
            observed = observe_launcher_process_profile("S-1-15-2-1", expected_launcher_sid="sid")
        self.assertEqual(observed["pid"], 42)
        self.assertEqual(observed["user_sid"], "sid")
        self.assertTrue(observed["folder_exists"])
        with patch("tests.experimental_profile_diagnostic.read_current_windows_identity", return_value=("other", False, False, None)):
            with self.assertRaises(PermissionError):
                observe_launcher_process_profile("S-1-15-2-1", expected_launcher_sid="sid")
    def test_revert_occurs_on_lookup_error(self):
        events = []
        lookup = Mock(side_effect=[{"hresult": 2}, OSError("query failed")])
        with self.assertRaises(OSError):
            compare_profile_contexts(
                lookup=lookup, impersonate=lambda: events.append("impersonate"),
                revert=lambda: events.append("revert"), verify=lambda: events.append("verified"),
                park=lambda: self.fail("unexpected park"), report={},
            )
        self.assertEqual(events, ["impersonate", "revert", "verified"])

    def test_failed_reversion_parks_before_any_further_action(self):
        events = []
        with self.assertRaisesRegex(RuntimeError, "park"):
            compare_profile_contexts(
                lookup=lambda: {}, impersonate=lambda: None,
                revert=lambda: (_ for _ in ()).throw(OSError()),
                verify=lambda: self.fail("identity unverified"),
                park=lambda: (_ for _ in ()).throw(RuntimeError("park")), report={},
            )
        self.assertEqual(events, [])

    def test_native_error_is_recorded_before_it_is_raised(self):
        report = []
        with self.assertRaises(OSError):
            record_native_call(report, "CreateProcessAsUserW", lambda: False, get_error=lambda: 2)
        self.assertEqual(report[0]["api"], "CreateProcessAsUserW")
        self.assertFalse(report[0]["success"])
        self.assertEqual(report[0]["winerror"], 2)
        self.assertLessEqual(report[0]["start_utc_ns"], report[0]["end_utc_ns"])

    def test_native_boundaries_preserve_last_error(self):
        events, report = [], []
        def marker(name):
            events.append(name)
        def call():
            events.append("call")
            return False
        with patch("tests.experimental_profile_diagnostic.trace_boundary", side_effect=marker):
            with self.assertRaises(OSError):
                record_native_call(report, "CreateProcessAsUserW", call, get_error=lambda: 2)
        self.assertEqual(len(events), 3)
        self.assertEqual(events[1], "call")
        self.assertEqual(report[0]["winerror"], 2)
        self.assertEqual(report[0]["trace_boundaries"], {"before": events[0], "after": events[2]})

    def test_marker_failure_after_success_does_not_hide_created_handles(self):
        report = []
        with patch("tests.experimental_profile_diagnostic.trace_boundary", side_effect=[None, PermissionError()]):
            self.assertTrue(record_native_call(report, "CreateProcessAsUserW", lambda: True))
        self.assertEqual(report[0]["trace_boundary_error"], "PermissionError")

    def test_unverified_restoration_parks_without_second_lookup(self):
        lookup = Mock(return_value={})
        with self.assertRaisesRegex(RuntimeError, "park"):
            compare_profile_contexts(
                lookup=lookup, impersonate=lambda: None, revert=lambda: None,
                verify=lambda: (_ for _ in ()).throw(PermissionError()),
                park=lambda: (_ for _ in ()).throw(RuntimeError("park")), report={},
            )
        self.assertEqual(lookup.call_count, 2)
