# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import unittest
from unittest.mock import Mock

from tests.experimental_object_access import decode_live_access, observe_object_access


class ObjectAccessTest(unittest.TestCase):
    def test_missing_object_is_not_recorded_as_access_denied(self):
        result = decode_live_access(0x18000002)
        self.assertEqual(result["process"]["terminate"], "NOT_FOUND")
        self.assertEqual(result["process"]["vm_write"], "DENIED")
        self.assertIsNone(decode_live_access(1))

    def test_records_grant_and_refusals_for_each_observer(self):
        check = Mock(side_effect=lambda _handle, role, _right: role == "controller")
        report = {}
        observe_object_access(process=11, thread=12, job=13, check=check, report=report, confined=True)
        self.assertTrue(report["controller"]["job"]["terminate"])
        self.assertFalse(report["launcher"]["process"]["duplicate_handle"])
        self.assertFalse(report["suspended_appcontainer"]["thread"]["suspend_resume"])
        self.assertNotIn("13", str(report))

    def test_refuses_single_granted_right_and_keeps_observations(self):
        def check(_handle, role, right):
            return role == "controller" or right == 0x0040

        report = {}
        with self.assertRaises(PermissionError):
            observe_object_access(process=11, thread=12, job=13, check=check, report=report, confined=False)
        self.assertTrue(report["launcher"]["process"]["duplicate_handle"])
        self.assertNotIn("suspended_appcontainer", report)
