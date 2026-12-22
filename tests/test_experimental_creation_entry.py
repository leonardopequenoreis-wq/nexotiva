# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Recusas de vínculo da entrada do convidado antes de operar contas."""

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from tests.experimental_creation_entry import (
    _run_independent,
    validate_guest_binding,
    validate_independent_handoff,
)
from tests.experimental_creation_guest import LauncherHandoff
from tests.synthetic_appcontainer_controller import build_session_launcher_username


class EntryBindingTest(unittest.TestCase):
    def test_independent_entry_uses_local_backend_and_separate_report(self):
        state = SimpleNamespace(collector_account=SimpleNamespace(user_sid="provisioner"))
        handoff = LauncherHandoff("controller", 55, 14, 999)
        with (
            patch("tests.experimental_creation_entry.RealWin32ControllerBackend") as backend,
            patch("tests.experimental_creation_entry.run_guest_probe_with_diagnostic") as report,
        ):
            self.assertEqual(_run_independent(state, handoff), 0)
        backend.assert_called_once_with(direct_mode=True)
        self.assertEqual(report.call_args.kwargs["report_path"].name, "independent-creation-probe.json")
        self.assertEqual(report.call_args.kwargs["handoff"], handoff)
        self.assertEqual(report.call_args.kwargs["provisioner_sid"], "provisioner")

    def test_independent_handoff_matches_session_and_distinct_roles(self):
        meta = {
            "host_session_id": str(uuid4()), "guid": str(uuid4()), "launch_id": str(uuid4()),
            "collector_account": {"user_sid": "S-1-5-21-1-2-3-1001"},
            "launcher_account": {"user_sid": "S-1-5-21-1-2-3-1002"},
        }
        raw = {key: meta[key] for key in ("host_session_id", "guid", "launch_id")}
        raw.update(controller_sid="S-1-5-21-1-2-3-1003", launcher_process_handle=256,
                   launcher_pid=64, launcher_creation_time_100ns=1234)
        self.assertEqual(validate_independent_handoff(meta, raw), LauncherHandoff(
            "S-1-5-21-1-2-3-1003", 256, 64, 1234,
        ))
        for key, value in (
            ("guid", str(uuid4())), ("launcher_process_handle", -1),
            ("launcher_pid", True), ("controller_sid", meta["collector_account"]["user_sid"]),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_independent_handoff(meta, dict(raw, **{key: value}))

    def test_valid_binding_and_rejected_host_mode_root_account_and_profile(self):
        guid = str(uuid4())
        meta = {
            "guid": guid, "launch_id": str(uuid4()), "host_session_id": str(uuid4()),
            "operational_entrypoint_locked": True, "disposable_root": "C:/coopera_b01r_sbx",
            "external_report_dir": "C:/out/relatorios", "sentinels": {},
            "launcher_account": {"username": build_session_launcher_username(guid)},
            "appcontainer_name": f"coopera.b01r.sbx.{guid[:8]}",
        }
        binding = {"host_session_id": meta["host_session_id"], "expected_mode": "experimental_isolated"}
        validate_guest_binding(meta, binding)
        for key, value in (
            ("host_session_id", str(uuid4())), ("operational_entrypoint_locked", False),
            ("disposable_root", "C:/Users"), ("external_report_dir", "C:/other"),
            ("launcher_account", {"username": "other"}), ("appcontainer_name", "other"),
        ):
            changed = copy.deepcopy(meta)
            changed[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_guest_binding(changed, binding)
        with self.assertRaises(ValueError):
            validate_guest_binding(meta, dict(binding, expected_mode="combined"))
