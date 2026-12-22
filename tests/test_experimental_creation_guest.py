# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ligação da prova ao token da instância retida, com duplos do Windows."""

import ctypes
import json
import tempfile
import unittest
from contextlib import nullcontext
from ctypes import wintypes as wt
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


class GuestProbeTest(unittest.TestCase):
    def test_profile_probe_deletes_only_exclusively_created_profile(self):
        from tests.experimental_creation_guest import run_controller_profile_probe

        backend = Mock()
        backend.create_exclusive_profile.return_value = "S-1-15-2-1"
        evidence = {}
        with self.assertRaisesRegex(ValueError, "probe failed"):
            run_controller_profile_probe(
                backend, profile_name="profile", expected_sid="S-1-15-2-1", evidence=evidence,
                probe=lambda: (_ for _ in ()).throw(ValueError("probe failed")),
            )
        backend.delete_appcontainer.assert_called_once_with("profile")
        self.assertTrue(evidence["deleted"])

    def test_profile_probe_never_deletes_existing_profile(self):
        from tests.experimental_creation_guest import run_controller_profile_probe

        backend = Mock()
        backend.create_exclusive_profile.side_effect = FileExistsError()
        with self.assertRaises(FileExistsError):
            run_controller_profile_probe(backend, profile_name="profile", expected_sid="S-1-15-2-1",
                                         evidence={}, probe=lambda: self.fail("probe must not run"))
        backend.delete_appcontainer.assert_not_called()

    def test_profile_probe_refuses_mismatched_sid_and_deletes_created_profile(self):
        from tests.experimental_creation_guest import run_controller_profile_probe

        backend = Mock()
        backend.create_exclusive_profile.return_value = "S-1-15-2-2"
        with self.assertRaisesRegex(ValueError, "SID"):
            run_controller_profile_probe(backend, profile_name="profile", expected_sid="S-1-15-2-1",
                                         evidence={}, probe=lambda: self.fail("probe must not run"))
        backend.delete_appcontainer.assert_called_once_with("profile")

    def test_profile_probe_parks_when_profile_deletion_fails(self):
        from tests.experimental_creation_guest import (
            ProfileCleanupUnconfirmed,
            run_controller_profile_probe,
        )

        backend = Mock()
        backend.create_exclusive_profile.return_value = "S-1-15-2-1"
        backend.delete_appcontainer.side_effect = OSError("deletion failure")
        with self.assertRaises(ProfileCleanupUnconfirmed):
            run_controller_profile_probe(backend, profile_name="profile", expected_sid="S-1-15-2-1",
                                         evidence={}, probe=lambda: None)

    def test_profile_probe_does_not_cleanup_if_child_containment_unconfirmed(self):
        from tests.experimental_creation_guest import run_controller_profile_probe
        from tests.experimental_creation_probe import ProbeContainmentError

        backend = Mock()
        backend.create_exclusive_profile.return_value = "S-1-15-2-1"
        with self.assertRaises(ProbeContainmentError):
            run_controller_profile_probe(
                backend, profile_name="profile", expected_sid="S-1-15-2-1", evidence={},
                probe=lambda: (_ for _ in ()).throw(ProbeContainmentError(10, 11, 12)),
            )
        backend.delete_appcontainer.assert_not_called()
    def test_t1_only_queries_profile_and_retained_identity(self):
        from tests.experimental_creation_guest import run_independent_t1

        state = SimpleNamespace(launcher_account=SimpleNamespace(user_sid="S-1-5-21-1-2-3-1002"),
                                appcontainer_sid="S-1-15-2-1")
        handoff = SimpleNamespace(controller_sid="S-1-5-21-1-2-3-1003")
        report = {}
        with (
            patch("tests.experimental_creation_guest.RealWin32ControllerBackend"),
            patch("tests.experimental_creation_guest._require_independent_controller"),
            patch("tests.experimental_creation_guest._retained_launcher_token",
                  return_value=nullcontext((52, lambda: None))),
            patch("tests.experimental_creation_guest.collect_profile_contexts") as collect,
            patch("tests.experimental_creation_guest.run_suspended_creation_probe") as create,
        ):
            run_independent_t1(state, object(), provisioner_sid="S-1-5-21-1-2-3-1001", handoff=handoff,
                               evidence=report)
        collect.assert_called_once()
        self.assertFalse(collect.call_args.kwargs["measure_profile"])
        create.assert_not_called()
    def test_independent_diagnostic_keeps_phase_results_when_control_fails(self):
        from tests.experimental_creation_guest import run_guest_probe_with_diagnostic

        def fail(_state, _backend, *, limits, provisioner_sid, evidence, handoff, measure_environment, measure_access):
            self.assertEqual(provisioner_sid, "provisioner")
            self.assertIsNone(handoff)
            evidence.update(control={"status": "FAILED", "winerror": 1314}, appcontainer={"status": "NOT_EXECUTED"})
            raise PermissionError("controle reprovado")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "diagnostic.json"
            state = SimpleNamespace(host_session_id="session", guid="guid", disposable_root=Path(tmp) / "root")
            with (
                patch("tests.experimental_creation_guest.assert_report_outside_disposable_root"),
                patch("tests.experimental_creation_guest.run_independent_guest_creation_pair", side_effect=fail),
                self.assertRaisesRegex(PermissionError, "controle reprovado"),
            ):
                run_guest_probe_with_diagnostic(
                    state, object(), limits=None, report_path=path, provisioner_sid="provisioner",
                )
            report = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(report["independent_creation"]["control"]["winerror"], 1314)
            self.assertEqual(report["independent_creation"]["appcontainer"]["status"], "NOT_EXECUTED")
            self.assertEqual(report["status"], "FAILED")

    def test_independent_pair_uses_same_retained_token_and_stops_on_failed_control(self):
        from tests.experimental_creation_guest import run_independent_guest_creation_pair

        launcher = "S-1-5-21-1-2-3-1001"
        controller = "S-1-5-21-1-2-3-1002"
        provisioner = "S-1-5-21-1-2-3-1003"
        state = SimpleNamespace(
            launcher_account=SimpleNamespace(user_sid=launcher),
            collector_account=SimpleNamespace(user_sid=controller),
            appcontainer_sid="S-1-15-2-1",
            sentinels=SimpleNamespace(runtime_python_exe="C:/python.exe", authorized_temp_dir="C:/tmp"),
        )

        def coordinate(_backend, *, create, **_kwargs):
            return create()

        def token_context(_backend):
            return nullcontext((52, lambda: None))

        with (
            patch("tests.experimental_creation_guest._retained_launcher_token", side_effect=token_context),
            patch("tests.experimental_creation_guest._require_independent_controller"),
            patch("tests.experimental_creation_guest.RealWin32ControllerBackend"),
            patch("tests.experimental_creation_guest.build_confined_bootstrap_child_env", return_value={}),
            patch("tests.experimental_creation_guest.collect_profile_contexts"),
            patch("tests.experimental_creation_guest.trace_controls", return_value={}),
            patch("tests.experimental_creation_guest.run_suspended_creation_probe", side_effect=coordinate),
            patch("tests.experimental_creation_guest.create_suspended_standard_from_token") as standard,
            patch("tests.experimental_creation_guest.create_suspended_appcontainer_from_token") as confined,
        ):
            standard.return_value = {"terminated": True}
            confined.return_value = {"terminated": True}
            evidence = {}
            run_independent_guest_creation_pair(state, object(), provisioner_sid=provisioner, limits=None,
                                                evidence=evidence)
            self.assertEqual(standard.call_args.args, (52,))
            self.assertEqual(confined.call_args.args, (52,))
            self.assertEqual(evidence["control"]["status"], "COMPLETED")
            self.assertEqual(evidence["appcontainer"]["status"], "COMPLETED")

            confined.reset_mock()
            standard.side_effect = OSError("creation failed")
            evidence = {}
            with self.assertRaises(OSError):
                run_independent_guest_creation_pair(state, object(), provisioner_sid=provisioner, limits=None,
                                                    evidence=evidence)
            confined.assert_not_called()
            self.assertEqual(evidence["control"]["status"], "FAILED")
            self.assertEqual(evidence["appcontainer"]["status"], "NOT_EXECUTED")

    def test_diagnostic_records_precreation_state_and_windows_error(self):
        from tests.experimental_creation_guest import run_guest_probe_with_diagnostic

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "diagnostic.json"
            state = SimpleNamespace(host_session_id="session", guid="guid", disposable_root=Path(tmp) / "root")
            failure = OSError("synthetic failure")
            failure.winerror = 2

            def probe(*_args, diagnostic, **_kwargs):
                diagnostic.update(executable_exists=True, working_directory_exists=True, launcher_profile_hive_loaded=False)
                raise failure

            with (
                patch("tests.experimental_creation_guest.assert_report_outside_disposable_root"),
                patch("tests.experimental_creation_guest.run_guest_creation_probe", side_effect=probe),
                self.assertRaises(OSError),
            ):
                run_guest_probe_with_diagnostic(state, object(), limits=object(), report_path=path)
            report = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(report["winerror"], 2)
            self.assertEqual(report["before_creation"]["launcher_profile_hive_loaded"], False)
            self.assertTrue(report["before_creation"]["executable_exists"])

    def test_complete_caller_orders_probe_launcher_and_cleanup(self):
        from tests.experimental_creation_guest import run_guest_probe_lifecycle

        events = []
        report = {"status": "COMPLETED", "result": dict.fromkeys(
            ("created", "assigned", "verified", "terminated", "job_empty"), True,
        )}

        class Backend:
            def confirm_and_close_launcher_session(self):
                events.append("launcher_closed")
                return SimpleNamespace(terminated_observed_on_open_handle=True, exit_code=0)

        def probe(*_args, **_kwargs):
            events.append("probe_written")
            return report

        with patch("tests.experimental_creation_guest.run_guest_probe_with_diagnostic", side_effect=probe):
            result = run_guest_probe_lifecycle(
                object(), Backend(), limits=object(), report_path=Path("unused"),
                cleanup=lambda: events.append("cleanup"),
            )
        self.assertIs(result, report)
        self.assertEqual(events, ["probe_written", "launcher_closed", "cleanup"])

    def test_complete_caller_preserves_containment_error_without_cleanup(self):
        from unittest.mock import Mock

        from tests.experimental_creation_guest import run_guest_probe_lifecycle
        from tests.experimental_creation_probe import ProbeContainmentError

        backend, cleanup = Mock(), Mock()
        failure = ProbeContainmentError(10, 11, 12)
        with patch("tests.experimental_creation_guest.run_guest_probe_with_diagnostic", side_effect=failure):
            with self.assertRaises(ProbeContainmentError) as raised:
                run_guest_probe_lifecycle(object(), backend, limits=object(), report_path=Path("unused"), cleanup=cleanup)
        self.assertIs(raised.exception, failure)
        backend.confirm_and_close_launcher_session.assert_not_called()
        cleanup.assert_not_called()

    def test_diagnostic_preserves_failure_and_never_serializes_handles(self):
        from tests.experimental_creation_guest import run_guest_probe_with_diagnostic
        from tests.experimental_creation_probe import ProbeContainmentError

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "diagnostic.json"
            state = SimpleNamespace(host_session_id="session", guid="guid", disposable_root=Path(tmp) / "root")
            failure = ProbeContainmentError(10, 11, 12)
            with (
                patch("tests.experimental_creation_guest.assert_report_outside_disposable_root"),
                patch("tests.experimental_creation_guest.run_guest_creation_probe", side_effect=failure),
                self.assertRaises(ProbeContainmentError) as raised,
            ):
                run_guest_probe_with_diagnostic(state, object(), limits=object(), report_path=path)
            self.assertIs(raised.exception, failure)
            report = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "CONTAINMENT_UNCONFIRMED")
            self.assertEqual(report["host_session_id"], "session")
            self.assertNotIn("process_handle", report)
            self.assertNotIn("thread_handle", report)

    def test_uses_retained_launcher_token_and_closes_it(self):
        from tests.experimental_creation_guest import run_guest_creation_probe

        events = []

        class LauncherBackend:
            _launcher_proc_handle = 51

            def _ensure_launcher_worker_rpc(self):
                events.append("launcher_started")

            class _k32:
                @staticmethod
                def WaitForSingleObject(handle, timeout):
                    self_test.assertEqual((handle, timeout), (51, 0))
                    return 258

                @staticmethod
                def CloseHandle(handle):
                    events.append(("close_token", handle.value))

            class _adv:
                @staticmethod
                def OpenProcessToken(handle, access, out):
                    self_test.assertEqual((handle, access), (51, 0x000B))
                    ctypes.cast(out, ctypes.POINTER(wt.HANDLE)).contents.value = 52
                    return True

        state = SimpleNamespace(
            launcher_account=SimpleNamespace(user_sid="S-1-5-21-1-2-3-1001"), appcontainer_sid="S-1-15-2-1",
            sentinels=SimpleNamespace(runtime_python_exe="C:/python.exe", authorized_temp_dir="C:/tmp"),
        )
        self_test = self
        token_creation = []

        def creation(token, **kwargs):
            token_creation.append((token, kwargs))
            return "child"

        def coordinate(_backend, *, limits, create):
            self_test.assertEqual(create(), "child")
            return {"created": True}

        with (
            patch("tests.experimental_creation_guest.RealWin32ControllerBackend", return_value="local"),
            patch("tests.experimental_creation_guest.create_suspended_appcontainer_from_token", side_effect=creation),
            patch("tests.experimental_creation_guest.run_suspended_creation_probe", side_effect=coordinate),
            patch("tests.experimental_creation_guest.build_confined_bootstrap_child_env", return_value={}),
        ):
            result = run_guest_creation_probe(state, LauncherBackend(), limits="limits")
        self.assertEqual(result, {"created": True})
        self.assertEqual(events, ["launcher_started", ("close_token", 52)])
        self.assertEqual(token_creation[0][0], 52)
        self.assertEqual(token_creation[0][1]["expected_launcher_sid"], state.launcher_account.user_sid)
        with (
            patch("tests.experimental_creation_guest.RealWin32ControllerBackend", return_value="local"),
            patch("tests.experimental_creation_guest.run_suspended_creation_probe", side_effect=PermissionError("fail")),
        ):
            with self.assertRaises(PermissionError):
                run_guest_creation_probe(state, LauncherBackend(), limits="limits")
        self.assertEqual(events[-1], ("close_token", 52))
