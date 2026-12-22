# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import unittest
from dataclasses import replace

from tests.controller_provisioning_evidence import KeyObservation, verify_live_key_observations
from tests.controller_provisioning_identity import ProvisioningIdentities
from tests.test_controller_provisioning_identity import CONTROLLER, LAUNCHER, PROVISIONER


class ProvisioningEvidenceTest(unittest.TestCase):
    def test_only_controlled_cross_account_denials_are_accepted(self):
        identities = ProvisioningIdentities(PROVISIONER, CONTROLLER, LAUNCHER)
        owner = KeyObservation(1, CONTROLLER, False, False, "0x00000000")
        launcher = KeyObservation(2, LAUNCHER, False, False, "0x80090016")
        package_sid = "S-1-15-2-1-2-3-4-5-6-7"
        child = KeyObservation(3, LAUNCHER, False, True, "0x80090010", package_sid)
        verify_live_key_observations(identities, expected_appcontainer_sid=package_sid, owner=owner, launcher=launcher, child=child)

        for invalid in (
            replace(child, pid=2),
            replace(child, user_sid=CONTROLLER),
            replace(child, elevated=True),
            replace(child, appcontainer=False),
            replace(child, appcontainer_sid=None),
            replace(child, appcontainer_sid="S-1-15-2-7-6-5-4-3-2-1"),
            replace(child, open_status="0x00000000"),
            replace(child, open_status="0x80090029"),
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    verify_live_key_observations(identities, expected_appcontainer_sid=package_sid, owner=owner, launcher=launcher, child=invalid)

    def test_observer_failure_releases_owner_session(self):
        from contextlib import contextmanager
        from unittest.mock import Mock

        from tests.controller_provisioning_evidence import collect_live_key_evidence

        identities = ProvisioningIdentities(PROVISIONER, CONTROLLER, LAUNCHER)
        owner = KeyObservation(1, CONTROLLER, False, False, "0x00000000")
        events = []

        @contextmanager
        def session():
            events.append("ready")
            try:
                yield "test-key", owner
            finally:
                events.append("released")

        launcher = Mock(side_effect=TimeoutError)
        child = Mock()
        with self.assertRaises(TimeoutError):
            collect_live_key_evidence(identities, "S-1-15-2-1", session(), launcher, child)

        launcher.assert_called_once_with("test-key")
        child.assert_not_called()
        self.assertEqual(events, ["ready", "released"])

    def test_persisted_cng_signer_opens_non_exportable_key_without_deleting_it(self):
        from base64 import urlsafe_b64encode

        from tests.bootstrap_context import verify_es256_signature
        from tests.controller_provisioning_key import (
            _disposable_cng_signer,
            persisted_cng_signer,
            probe_key_visibility,
        )

        with _disposable_cng_signer() as (key_name, expected_pub, _disposable_sign):
            with persisted_cng_signer(key_name) as (persisted_pub, sign):
                self.assertEqual(persisted_pub, expected_pub)
                sig = sign(b"COOPERA-PERSISTED-TEST")
                self.assertEqual(len(sig), 64)
                self.assertTrue(
                    verify_es256_signature(
                        signing_input=b"COOPERA-PERSISTED-TEST",
                        signature_b64url=urlsafe_b64encode(sig).rstrip(b"=").decode("ascii"),
                        public_key_x962_b64url=urlsafe_b64encode(persisted_pub).rstrip(b"=").decode("ascii"),
                    )
                )
            self.assertEqual(probe_key_visibility(key_name), 0)
            with self.assertRaises(RuntimeError):
                sign(b"after-close")
        self.assertEqual(probe_key_visibility(key_name), 0x80090016)
