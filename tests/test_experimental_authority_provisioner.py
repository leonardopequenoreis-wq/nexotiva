# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import ctypes
import io
import json
import unittest
from ctypes import wintypes as wt
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from tests.controller_provisioning_identity import ProvisioningIdentities
from tests.experimental_authority_guest_runner import verify_case_report
from tests.experimental_authority_provisioner import deliver_launcher_handoff, run_disposable_case


class AuthorityProvisionerTest(unittest.TestCase):
    def test_integrated_case_uses_minimal_creation_right(self):
        from tests.experimental_authority_guest_runner import controller_arguments
        from tests.experimental_authority_provisioner import ASSIGN, CASE_RIGHTS

        self.assertEqual(CASE_RIGHTS["PA-chain"], {ASSIGN})
        self.assertEqual(controller_arguments("PA-chain"), ["--independent", "--measure-chain"])
        for case, fault in (("PA-chain-collision", "collision"), ("PA-chain-tampered", "receipt")):
            with self.subTest(case=case):
                self.assertEqual(CASE_RIGHTS[case], {ASSIGN})
                self.assertEqual(controller_arguments(case),
                                 ["--independent", "--measure-chain", "--chain-fault", fault])

    def test_pipe_probe_has_no_privilege_grant_and_checks_retained_launcher(self):
        from tests.experimental_authority_guest_runner import (
            controller_arguments,
            verify_pipe_report,
        )
        from tests.experimental_authority_provisioner import CASE_RIGHTS

        state = SimpleNamespace(host_session_id="host", guid="guest", launch_id="launch",
                                launcher_account=SimpleNamespace(user_sid="launcher"))
        data = {
            "host_session_id": "host", "session_guid": "guest", "operational_entrypoint_locked": True,
            "status": "COMPLETED",
            "pipe": {"controller_sid": "controller", "launcher_sid": "launcher", "launcher_pid": 31,
                     "launch_id": "launch", "authenticated": True},
        }
        self.assertFalse(CASE_RIGHTS["T-pipe"])
        self.assertEqual(controller_arguments("T-pipe"), ["--independent", "--measure-pipe"])
        verify_pipe_report(data, state=state, controller_sid="controller", launcher_pid=31)
        with self.assertRaises(ValueError):
            verify_pipe_report(data, state=state, controller_sid="controller", launcher_pid=32)

    def test_profile_cases_isolate_each_privilege_and_select_profile(self):
        from tests.experimental_authority_guest_runner import controller_arguments
        from tests.experimental_authority_provisioner import ASSIGN, CASE_RIGHTS, QUOTA

        for case, rights in (("P0-profile", set()), ("P1-profile", {QUOTA}),
                             ("PA-profile", {ASSIGN}), ("P2-profile", {QUOTA, ASSIGN})):
            with self.subTest(case=case):
                self.assertEqual(CASE_RIGHTS[case], rights)
                self.assertEqual(controller_arguments(case), ["--independent", "--controller-profile"])

    def test_t1_adds_no_rights(self):
        backend, args = self.inputs()
        args["case"] = "T1"
        backend.list_rights.side_effect = [set(), set(), set(), set()]
        report = {}
        run_disposable_case(backend, report=report, **args)
        backend.add_rights.assert_not_called()
        backend.remove_rights.assert_not_called()
        self.assertEqual(report["requested_additions"], [])
    def inputs(self):
        backend = Mock()
        backend.create_controller.return_value.sid = "S-1-5-21-1-2-3-1003"
        backend.list_rights.side_effect = [set(), {"SeIncreaseQuotaPrivilege"}, {"SeIncreaseQuotaPrivilege"}, set()]
        backend.confirm_stopped.return_value = True
        return backend, {
            "session_guid": str(uuid4()),
            "provisioner_sid": "S-1-5-21-1-2-3-1001",
            "launcher_sid": "S-1-5-21-1-2-3-1002",
            "case": "P1",
        }

    def test_trial_reverts_new_rights_after_confirmed_stop(self):
        backend, args = self.inputs()
        report = {}
        run_disposable_case(backend, report=report, **args)
        names = [call[0] for call in backend.mock_calls]
        self.assertLess(names.index("confirm_stopped"), names.index("remove_rights"))
        self.assertLess(names.index("remove_rights"), names.index("delete_controller"))
        self.assertTrue(report["rights_restored"])
        rights = backend.remove_rights.call_args.args[1]
        self.assertEqual(rights, {"SeIncreaseQuotaPrivilege"})

    def test_partial_grant_failure_still_reverts_observed_delta(self):
        backend, args = self.inputs()
        backend.add_rights.side_effect = OSError("partial")
        backend.list_rights.side_effect = [set(), {"SeIncreaseQuotaPrivilege"}, set()]
        with self.assertRaisesRegex(OSError, "partial"):
            run_disposable_case(backend, report={}, **args)
        backend.run_case.assert_not_called()
        backend.remove_rights.assert_called_once()
        backend.delete_controller.assert_called_once()

    def test_unconfirmed_process_preserves_resources(self):
        backend, args = self.inputs()
        backend.confirm_stopped.return_value = False
        report = {}
        with self.assertRaises(RuntimeError):
            run_disposable_case(backend, report=report, **args)
        backend.remove_rights.assert_not_called()
        backend.delete_controller.assert_not_called()
        self.assertFalse(report["processes_stopped"])

    def test_handoff_duplicates_only_query_and_synchronization_into_controller(self):
        identities = ProvisioningIdentities(
            "S-1-5-21-1-2-3-1001", "S-1-5-21-1-2-3-1003", "S-1-5-21-1-2-3-1002",
        )
        state = SimpleNamespace(
            collector_account=SimpleNamespace(user_sid=identities.provisioner_sid),
            launcher_account=SimpleNamespace(user_sid=identities.launcher_sid),
            guid="guest", launch_id="launch", host_session_id="host",
        )
        controller = SimpleNamespace(process_handle=23, pid=24)
        launcher = SimpleNamespace(process_handle=33, pid=34, creation_time_100ns=35)
        backend = Mock()
        backend._k32.GetCurrentProcess.return_value = 11

        def duplicate(source, original, target, out, access, inherit, flags):
            self.assertEqual((source, original, target, access, inherit, flags), (11, 33, 23, 0x101000, False, 0))
            ctypes.cast(out, ctypes.POINTER(wt.HANDLE)).contents.value = 45
            return True

        backend._k32.DuplicateHandle.side_effect = duplicate
        stream = io.BytesIO()
        with patch("tests.experimental_authority_provisioner._validate_process") as validate:
            deliver_launcher_handoff(backend, state=state, launcher=launcher, controller=controller,
                                     identities=identities, private_input=stream)
        self.assertEqual(validate.call_count, 2)
        self.assertEqual(json.loads(stream.getvalue()), {
            "host_session_id": "host", "guid": "guest", "launch_id": "launch",
            "controller_sid": identities.controller_sid, "launcher_process_handle": 45,
            "launcher_pid": 34, "launcher_creation_time_100ns": 35,
        })

    def test_success_requires_both_phases_and_session_binding(self):
        state = SimpleNamespace(host_session_id="host", guid="guest", launcher_account=SimpleNamespace(user_sid="std"))
        result = dict.fromkeys(("created", "assigned", "verified", "terminated", "job_empty"), True)
        phase = {"status": "COMPLETED", "result": result, "process_parent": {"child_pid": 42, "parent_pid": 24}}
        evidence = {
            "host_session_id": "host", "session_guid": "guest", "operational_entrypoint_locked": True,
            "status": "COMPLETED",
            "independent_creation": {"controller_sid": "ctl", "launcher_sid": "std",
                                     "control": phase, "appcontainer": phase},
        }
        verify_case_report(evidence, state=state, controller_sid="ctl", controller_pid=24)
        with self.assertRaisesRegex(ValueError, "pai"):
            verify_case_report(evidence, state=state, controller_sid="ctl", controller_pid=25)
        evidence["independent_creation"]["appcontainer"] = {"status": "NOT_EXECUTED"}
        with self.assertRaisesRegex(ValueError, "incompleto"):
            verify_case_report(evidence, state=state, controller_sid="ctl", controller_pid=24)
