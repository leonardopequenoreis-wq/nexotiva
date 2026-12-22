# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Confirmação assinada do consumo experimental com SQLite real e CNG."""

import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from tests.bootstrap_context import (
    RFC7515_ES256_TEST_VECTOR,
    BootstrapValidationError,
    load_and_verify_fixed_trust_anchor,
)
from tests.launch_consumption import (
    issue_experimental_consumption_receipt,
    verify_experimental_consumption_receipt,
)
from tests.launch_journal import LaunchJournal


class ConsumptionReceiptTest(unittest.TestCase):
    def test_cng_receipt_is_bound_to_consumption_and_uses_distinct_domain(self):
        import base64

        from tests.controller_provisioning_key import _disposable_cng_signer
        from tests.launch_consumption import (
            CONSUMPTION_DOMAIN,
            issue_provisioned_consumption_receipt,
            verify_provisioned_consumption_receipt,
        )

        with _disposable_cng_signer() as (key_id, point, sign):
            public_key = base64.urlsafe_b64encode(point).decode("ascii").rstrip("=")
            with self.assertRaisesRegex(BootstrapValidationError, "Consumo durável"):
                issue_provisioned_consumption_receipt(self.journal, self.context, key_id=key_id,
                                                      sign=sign, **self.binding)
            synthetic_receipt = self.receipt()
            provisioned = issue_provisioned_consumption_receipt(self.journal, self.context, key_id=key_id,
                                                               sign=sign, **self.binding)
            anchor = {**self.anchor, "purpose": "OPERATIONAL_CONTROLLER", "keys": [{
                "key_id": key_id, "public_key_p256_x962_b64url": public_key,
                "status": "ACTIVE", "key_epoch": self.anchor["min_key_epoch"],
            }]}
            verify_provisioned_consumption_receipt(
                provisioned, context_bytes=self.context, anchor=anchor, context_key_id=key_id, **self.binding,
            )
            with self.assertRaises(BootstrapValidationError):
                verify_provisioned_consumption_receipt(
                    synthetic_receipt, context_bytes=self.context, anchor=anchor, context_key_id=key_id, **self.binding,
                )
            with self.assertRaises(BootstrapValidationError):
                verify_experimental_consumption_receipt(
                    provisioned, context_bytes=self.context, anchor=anchor, context_key_id=key_id, **self.binding,
                )
            from tests.bootstrap_context import _canonical_json_bytes

            wrong_domain = json.loads(provisioned)
            wrong_domain["signature"] = base64.urlsafe_b64encode(
                sign(CONSUMPTION_DOMAIN + _canonical_json_bytes(wrong_domain["payload"])),
            ).decode("ascii").rstrip("=")
            with self.assertRaisesRegex(BootstrapValidationError, "Assinatura"):
                verify_provisioned_consumption_receipt(
                    json.dumps(wrong_domain).encode(), context_bytes=self.context, anchor=anchor,
                    context_key_id=key_id, **self.binding,
                )

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.journal = LaunchJournal.provision(Path(temporary.name) / 'launches.sqlite')
        self.launch_id = str(uuid4())
        self.context = b'signed-context-bytes'
        self.binding = {'launch_id': self.launch_id, 'pid': 42, 'creation_time': 100}
        self.anchor = load_and_verify_fixed_trust_anchor()

    def receipt(self):
        self.journal.reserve(self.launch_id)
        self.journal.consume(self.launch_id, sha256(self.context).hexdigest(), 42, 100)
        return issue_experimental_consumption_receipt(self.journal, self.context, **self.binding)

    def verify(self, receipt, **changes):
        options = dict(self.binding, context_bytes=self.context, anchor=self.anchor,
                       context_key_id=RFC7515_ES256_TEST_VECTOR['key_id'])
        options.update(changes)
        verify_experimental_consumption_receipt(receipt, **options)

    def test_only_durably_consumed_launch_can_issue_receipt(self):
        with self.assertRaises(BootstrapValidationError):
            issue_experimental_consumption_receipt(self.journal, self.context, **self.binding)
        self.journal.reserve(self.launch_id)
        with self.assertRaises(BootstrapValidationError):
            issue_experimental_consumption_receipt(self.journal, self.context, **self.binding)
        self.verify(self.receipt())

    def test_receipt_rejects_different_context_or_process_instance(self):
        receipt = self.receipt()
        for change in ({'context_bytes': b'other'}, {'pid': 43}, {'creation_time': 101},
                       {'launch_id': str(uuid4())}):
            with self.subTest(change=change), self.assertRaises(BootstrapValidationError):
                self.verify(receipt, **change)

    def test_modified_receipt_payload_or_unknown_signing_key_is_rejected(self):
        receipt = self.receipt()
        document = json.loads(receipt)
        document['payload']['pid'] = 43
        with self.assertRaises(BootstrapValidationError):
            self.verify(json.dumps(document).encode(), pid=43)
        with self.assertRaises(BootstrapValidationError):
            self.verify(receipt, context_key_id='unknown')

    def test_extra_fields_and_boolean_process_identity_are_rejected(self):
        document = json.loads(self.receipt())
        document['payload']['extra'] = True
        with self.assertRaises(BootstrapValidationError):
            self.verify(json.dumps(document).encode())
        with self.assertRaises((BootstrapValidationError, ValueError)):
            self.verify(self.receipt(), pid=True)

    def test_bootstrap_gate_checks_receipt_before_pytest_import(self):
        import os
        import subprocess
        import sys

        script = r'''
import json, os, sys, tempfile
from pathlib import Path
from hashlib import sha256
sys.path.insert(0, sys.argv[1])
from tests.bootstrap_context import (
    BootstrapValidationError, SyntheticOSProcessDouble,
    issue_synthetic_controller_session, validate_controller_context_and_policy,
)
from tests.launch_consumption import issue_experimental_consumption_receipt
from tests.launch_journal import LaunchJournal
repo = Path(sys.argv[1])
mode = sys.argv[2]
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    inspector = SyntheticOSProcessDouble()
    session = issue_synthetic_controller_session(
        root, approved_repo_root=repo, approved_interpreter=sys.executable,
        approved_site_packages=[repo / '.venv/Lib/site-packages'],
        approved_targets=['tests/unit'], os_double=inspector,
    )
    context = session.context_path.read_bytes()
    binding = session.payload['launch_binding']
    launch_id = binding['launch_id']
    pid = binding['expected_child_pid']
    created = binding['expected_child_creation_time_100ns']
    if mode != 'missing':
        journal = LaunchJournal.provision(root / 'journal.sqlite')
        journal.reserve(launch_id)
        journal.consume(launch_id, sha256(context).hexdigest(), pid, created)
        receipt = issue_experimental_consumption_receipt(
            journal, context, launch_id=launch_id, pid=pid, creation_time=created,
        )
        if mode == 'wrong_instance':
            doc = json.loads(receipt)
            doc['payload']['creation_time'] += 1
            receipt = json.dumps(doc).encode()
        session.context_path.with_name(session.context_path.name + '.consumed.json').write_bytes(receipt)
    try:
        validate_controller_context_and_policy(
            context_path_raw=str(session.context_path), runtime_repo_root=repo,
            requested_targets=['tests/unit'], allow_synthetic_controller=True,
            os_inspector=inspector, require_consumption_receipt=True,
        )
        result = 'accepted'
    except BootstrapValidationError as exc:
        result = exc.code
    print(json.dumps({'result': result, 'pytest_imported': 'pytest' in sys.modules}))
'''
        environment = dict(os.environ)
        for name in ('PYTHONPATH', 'PYTHONHOME', 'PYTEST_ADDOPTS', 'PYTEST_PLUGINS',
                     'PYTEST_DISABLE_PLUGIN_AUTOLOAD', 'COOPERA_TEST_ANCHOR', 'COOPERA_DATA_DIR',
                     'COOPERA_DB_PATH', 'COOPERA_DEVICE_ID'):
            environment.pop(name, None)
        for mode, expected in (('missing', 'MISSING_RESOURCE'),
                               ('wrong_instance', 'CONSUMPTION_BINDING_MISMATCH'), ('valid', 'accepted')):
            with self.subTest(mode=mode):
                result = subprocess.run(
                    [sys.executable, '-I', '-S', '-B', '-c', script,
                     str(Path(__file__).resolve().parents[1]), mode],
                    env=environment, capture_output=True, text=True, check=True, timeout=20,
                )
                self.assertEqual(json.loads(result.stdout), {'result': expected, 'pytest_imported': False})

    def test_signature_from_context_domain_cannot_confirm_consumption(self):
        from tests.bootstrap_context import (
            CONTEXT_DOMAIN_PREFIX,
            _canonical_json_bytes,
            sign_es256_bytes,
        )

        document = json.loads(self.receipt())
        key = RFC7515_ES256_TEST_VECTOR
        document['signature'] = sign_es256_bytes(
            signing_input=CONTEXT_DOMAIN_PREFIX + _canonical_json_bytes(document['payload']),
            x_b64url=key['x_b64url'], y_b64url=key['y_b64url'], d_b64url=key['d_b64url'],
        )
        with self.assertRaises(BootstrapValidationError):
            self.verify(json.dumps(document).encode())
