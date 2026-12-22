# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import unittest

from tests.controller_provisioning_identity import ProvisioningIdentities

PROVISIONER = "S-1-5-21-1-2-3-1001"
CONTROLLER = "S-1-5-21-1-2-3-1002"
LAUNCHER = "S-1-5-21-1-2-3-1003"


class ProvisioningIdentitiesTest(unittest.TestCase):
    def test_only_standard_controller_token_can_create_key(self):
        identities = ProvisioningIdentities(PROVISIONER, CONTROLLER, LAUNCHER)
        identities.require_key_owner(CONTROLLER, elevated=False, appcontainer=False)
        for sid, elevated, appcontainer in (
            (PROVISIONER, False, False),
            (LAUNCHER, False, False),
            (CONTROLLER, True, False),
            (CONTROLLER, False, True),
        ):
            with self.subTest(sid=sid, elevated=elevated, appcontainer=appcontainer):
                with self.assertRaises(PermissionError):
                    identities.require_key_owner(sid, elevated=elevated, appcontainer=appcontainer)

    def test_duplicate_and_noncanonical_sids_are_rejected(self):
        for sid in (PROVISIONER, LAUNCHER, "S-1-5-18", "S-1-5-21-01-2-3-1002", "S-1-5-21-1-2-3-4294967296"):
            with self.subTest(sid=sid):
                with self.assertRaises(ValueError):
                    ProvisioningIdentities(PROVISIONER, sid, LAUNCHER)
