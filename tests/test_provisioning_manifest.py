# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Verificação do manifesto com provisionador CNG descartável."""

import base64
import json
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from tests.bootstrap_context import (
    RFC7515_ES256_TEST_VECTOR,
    BootstrapValidationError,
    _canonical_json_bytes,
    sign_es256_bytes,
)
from tests.controller_provisioning_key import _disposable_cng_signer
from tests.provisioning_manifest import (
    load_manifest_bound_operational_anchor,
    read_installed_operational_anchor,
    verify_provisioning_manifest,
)


@unittest.skipUnless(sys.platform == "win32", "Verificador CNG")
class ProvisioningManifestTest(unittest.TestCase):
    def setUp(self):
        self.anchor = b'{"anchor_epoch": 2}'
        self.inventory = b'{"entries": []}'
        self.payload = {
            "schema_version": "coopera.b01r.provisioning_manifest.v1",
            "operational_anchor_sha256": sha256(self.anchor).hexdigest(),
            "inventory_sha256": sha256(self.inventory).hexdigest(),
        }
        _, point, self.sign = self.enterContext(_disposable_cng_signer())
        self.public_key = base64.urlsafe_b64encode(point).decode("ascii").rstrip("=")

    def _envelope(self, domain=b"COOPERA-B01R-PROVISIONING-MANIFEST-V1\x00"):
        raw = self.sign(domain + _canonical_json_bytes(self.payload))
        signature = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        return {"payload": self.payload.copy(), "signature": signature}

    def _verify(self, envelope):
        verify_provisioning_manifest(
            json.dumps(envelope).encode(),
            provisioner_public_key=self.public_key,
            operational_anchor_bytes=self.anchor,
            measured_inventory_bytes=self.inventory,
        )

    def test_accepts_signed_manifest_bound_to_anchor_and_inventory(self):
        self._verify(self._envelope())

    def test_refuses_signature_from_context_domain(self):
        with self.assertRaises(BootstrapValidationError):
            self._verify(self._envelope(b"COOPERA-B01R-CTX-V2\x00"))

    def test_refuses_changed_signed_payload(self):
        envelope = self._envelope()
        self.anchor += b" "
        envelope["payload"]["operational_anchor_sha256"] = sha256(self.anchor).hexdigest()
        with self.assertRaises(BootstrapValidationError):
            self._verify(envelope)

    def test_refuses_anchor_or_inventory_from_another_installation(self):
        envelope = self._envelope()
        self.anchor += b" "
        with self.assertRaises(BootstrapValidationError):
            self._verify(envelope)
        self.anchor = self.anchor[:-1]
        self.inventory += b" "
        with self.assertRaises(BootstrapValidationError):
            self._verify(envelope)


    def test_refuses_signature_from_a_different_provisioner(self):
        envelope = self._envelope()
        with _disposable_cng_signer() as (_, point, _):
            self.public_key = base64.urlsafe_b64encode(point).decode("ascii").rstrip("=")
        with self.assertRaises(BootstrapValidationError) as failure:
            self._verify(envelope)
        self.assertEqual(failure.exception.code, "INVALID_MANIFEST_SIGNATURE")

    def test_refuses_valid_manifest_signed_by_synthetic_provisioner(self):
        key = RFC7515_ES256_TEST_VECTOR
        self.public_key = self._anchor_fixture()["keys"][0]["public_key_p256_x962_b64url"]
        signature = sign_es256_bytes(
            signing_input=b"COOPERA-B01R-PROVISIONING-MANIFEST-V1\x00" + _canonical_json_bytes(self.payload),
            **{name: key[name] for name in ("x_b64url", "y_b64url", "d_b64url")},
        )
        with self.assertRaises(BootstrapValidationError) as failure:
            self._verify({"payload": self.payload, "signature": signature})
        self.assertEqual(failure.exception.code, "INVALID_PROVISIONER_KEY")

    def test_refuses_key_selection_in_the_envelope(self):
        envelope = self._envelope()
        envelope["public_key"] = self.public_key
        with self.assertRaises(BootstrapValidationError):
            self._verify(envelope)

    def _load_anchor(self, anchor):
        self.anchor = json.dumps(anchor).encode()
        self.payload["operational_anchor_sha256"] = sha256(self.anchor).hexdigest()
        return load_manifest_bound_operational_anchor(
            json.dumps(self._envelope()).encode(),
            provisioner_public_key=self.public_key,
            operational_anchor_bytes=self.anchor,
            measured_inventory_bytes=self.inventory,
        )

    def _anchor_fixture(self):
        return json.loads(Path(__file__).with_name("synthetic_trust_anchor_v2.json").read_bytes())

    def test_refuses_synthetic_anchor_even_when_provisioner_signed_its_digest(self):
        with self.assertRaisesRegex(BootstrapValidationError, "Finalidade"):
            self._load_anchor(self._anchor_fixture())

    def test_refuses_an_operational_anchor_that_reuses_provisioner_key(self):
        anchor = self._operational_anchor_fixture()
        anchor["keys"][0]["public_key_p256_x962_b64url"] = self.public_key
        with self.assertRaisesRegex(BootstrapValidationError, "chave do provisionador"):
            self._load_anchor(anchor)

    def _operational_anchor_fixture(self):
        anchor = self._anchor_fixture()
        anchor["purpose"] = "OPERATIONAL_CONTROLLER"
        policy = anchor["pinned_policy"]
        policy["issuer_kind"] = "INDEPENDENT_CONTROLLER"
        anchor["pinned_policy_digest_sha256"] = sha256(_canonical_json_bytes(policy)).hexdigest()
        # Ponto gerador P-256 público usado somente nesta fixture.
        point = bytes.fromhex(
            "046b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296"
            "4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5"
        )
        test_key = base64.urlsafe_b64encode(point).decode("ascii").rstrip("=")
        anchor["keys"] = [dict(anchor["keys"][0], public_key_p256_x962_b64url=test_key)]
        anchor["approved_controller_id"] = "controller-test"
        return anchor

    def test_loads_operational_anchor_from_the_authenticated_bytes(self):
        anchor = self._operational_anchor_fixture()
        self.assertEqual(self._load_anchor(anchor), anchor)

    def test_manifest_authenticates_the_controller_that_signed_the_consumption(self):
        from uuid import uuid4

        from tests.launch_consumption import (
            issue_provisioned_consumption_receipt,
            verify_provisioned_consumption_receipt,
        )
        from tests.launch_journal import LaunchJournal

        anchor = self._operational_anchor_fixture()
        key_id, point, sign = self.enterContext(_disposable_cng_signer())
        anchor["keys"][0].update(key_id=key_id, public_key_p256_x962_b64url=base64.urlsafe_b64encode(point).decode("ascii").rstrip("="))
        authenticated = self._load_anchor(anchor)
        context = b"contexto de teste"
        binding = {"launch_id": str(uuid4()), "pid": 42, "creation_time": 100}
        with tempfile.TemporaryDirectory() as tmp:
            journal = LaunchJournal.provision(Path(tmp) / "journal.sqlite")
            journal.reserve(binding["launch_id"])
            journal.consume(binding["launch_id"], sha256(context).hexdigest(), binding["pid"], binding["creation_time"])
            receipt = issue_provisioned_consumption_receipt(journal, context, key_id=key_id, sign=sign, **binding)
        verify_provisioned_consumption_receipt(receipt, context_bytes=context, anchor=authenticated,
                                              context_key_id=key_id, **binding)
        # A mesma instalação pode conhecer outra chave com o mesmo identificador.
        with _disposable_cng_signer() as (_, other_point, _):
            anchor["keys"][0]["public_key_p256_x962_b64url"] = base64.urlsafe_b64encode(other_point).decode("ascii").rstrip("=")
        different_anchor = self._load_anchor(anchor)
        with self.assertRaises(BootstrapValidationError) as failure:
            verify_provisioned_consumption_receipt(receipt, context_bytes=context, anchor=different_anchor,
                                                  context_key_id=key_id, **binding)
        self.assertEqual(failure.exception.code, "INVALID_CONSUMPTION_SIGNATURE")

    def test_reads_installed_files_with_the_native_reader_and_refuses_changed_anchor(self):
        anchor = self._operational_anchor_fixture()
        self.anchor = json.dumps(anchor).encode()
        self.payload["operational_anchor_sha256"] = sha256(self.anchor).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            manifest_path = Path(directory) / "manifest.json"
            anchor_path = Path(directory) / "trust_anchor.json"
            manifest_path.write_bytes(json.dumps(self._envelope()).encode())
            anchor_path.write_bytes(self.anchor)
            config = {
                "manifest_path": manifest_path,
                "anchor_path": anchor_path,
                "provisioner_public_key": self.public_key,
                "measured_inventory_bytes": self.inventory,
            }
            self.assertEqual(read_installed_operational_anchor(**config), anchor)
            anchor_path.write_bytes(self.anchor + b" ")
            with self.assertRaises(BootstrapValidationError) as failure:
                read_installed_operational_anchor(**config)
            self.assertEqual(failure.exception.code, "MANIFEST_ANCHOR_MISMATCH")

    def test_manifest_rejects_changes_to_measured_files_and_directories(self):
        from tests.provisioning_inventory import InventoryFile, measure_installation
        from tests.provisioning_manifest import verify_measured_installation

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            protected = root / "protected"
            protected.mkdir()
            file = protected / "controller.bin"
            file.write_bytes(b"controller")
            files = {"controller": InventoryFile(file, 128)}
            directories = {"protected": (protected, root)}
            self.inventory = measure_installation(files, directories)
            self.payload["inventory_sha256"] = sha256(self.inventory).hexdigest()
            envelope = json.dumps(self._envelope()).encode()

            def verify():
                verify_measured_installation(
                    envelope, provisioner_public_key=self.public_key,
                    operational_anchor_bytes=self.anchor, files=files, directories=directories,
                )

            verify()
            file.write_bytes(b"changed")
            with self.assertRaises(BootstrapValidationError):
                verify()
            file.write_bytes(b"controller")
            file.rename(root / "saved")
            protected.rename(root / "old")
            protected.mkdir()
            (protected / "controller.bin").write_bytes(b"controller")
            with self.assertRaises(BootstrapValidationError):
                verify()

    def test_installed_anchor_requires_fresh_matching_installation(self):
        from unittest.mock import patch

        from tests.provisioning_inventory import InventoryFile, measure_installation
        from tests.provisioning_manifest import read_measured_installed_anchor

        anchor = self._operational_anchor_fixture()
        self.anchor = json.dumps(anchor).encode()
        self.payload["operational_anchor_sha256"] = sha256(self.anchor).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            protected = root / "protected"
            protected.mkdir()
            anchor_path = protected / "anchor.json"
            anchor_path.write_bytes(self.anchor)
            controller = protected / "controller.bin"
            controller.write_bytes(b"controller")
            manifest = root / "manifest.json"
            runtime = protected / "python.exe"
            journal = protected / "journal.sqlite"
            runtime.write_bytes(b"runtime")
            journal.write_bytes(b"journal")
            files = {
                "anchor": InventoryFile(anchor_path, 65536),
                "controller": InventoryFile(controller, 128),
                "runtime": InventoryFile(runtime, 128),
                "journal": InventoryFile(journal, 128),
            }
            directories = dict.fromkeys(files, (protected, root))
            self.inventory = measure_installation(files, directories)
            self.payload["inventory_sha256"] = sha256(self.inventory).hexdigest()
            manifest.write_bytes(json.dumps(self._envelope()).encode())
            config = {
                "manifest_path": manifest, "anchor_path": anchor_path,
                "files": files, "directories": directories,
            }
            self.enterContext(patch("tests.provisioning_manifest.read_machine_provisioner_public_key",
                                    return_value=self.public_key))
            self.assertEqual(read_measured_installed_anchor(**config), anchor)
            controller.write_bytes(b"changed")
            with self.assertRaises(BootstrapValidationError):
                read_measured_installed_anchor(**config)

    def test_machine_root_requires_the_fixed_registry_view_and_string_type(self):
        import winreg
        from unittest.mock import patch

        from tests.provisioning_manifest import read_machine_provisioner_public_key

        with patch.object(winreg, "OpenKey") as opened, patch.object(winreg, "QueryValueEx") as query:
            query.return_value = (self.public_key, winreg.REG_SZ)
            self.assertEqual(read_machine_provisioner_public_key(), self.public_key)
            opened.assert_called_once_with(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\COOPERA.B01R.Provisioner.v1",
                                           0, winreg.KEY_QUERY_VALUE | winreg.KEY_WOW64_64KEY)
            query.assert_called_once_with(opened.return_value.__enter__.return_value, "PublicKeyX962")
            for entry in (("", winreg.REG_SZ), (self.public_key, winreg.REG_EXPAND_SZ)):
                query.return_value = entry
                with self.assertRaises(BootstrapValidationError) as failure:
                    read_machine_provisioner_public_key()
                self.assertEqual(failure.exception.code, "INVALID_PROVISIONER_KEY")
            opened.side_effect = FileNotFoundError()
            with self.assertRaises(BootstrapValidationError) as failure:
                read_machine_provisioner_public_key()
            self.assertEqual(failure.exception.code, "MISSING_PROVISIONER_KEY")

    def test_measured_anchor_rejects_incomplete_resource_configuration(self):
        from tests.provisioning_inventory import InventoryFile
        from tests.provisioning_manifest import read_measured_installed_anchor

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            anchor = root / "anchor"
            files = {"anchor": InventoryFile(anchor, 100)}
            with self.assertRaisesRegex(BootstrapValidationError, "obrigatórios"):
                read_measured_installed_anchor(
                    manifest_path=root / "manifest", anchor_path=anchor,
                    files=files,
                    directories={"anchor": (root, root)},
                )

    def test_provisioned_cng_context_signature_and_domain_separation_against_operational_anchor(self):
        from base64 import urlsafe_b64encode
        from datetime import UTC, datetime

        from tests.bootstrap_context import (
            _verify_signature_against_anchor,
            sign_v2_context_with_signer,
        )
        from tests.controller_provisioning_key import _disposable_cng_signer
        from tests.launch_consumption import PROVISIONED_CONSUMPTION_DOMAIN

        with _disposable_cng_signer() as (key_name, pub_x962, sign):
            pub_b64u = urlsafe_b64encode(pub_x962).rstrip(b"=").decode("ascii")
            anchor = self._operational_anchor_fixture()
            anchor["keys"][0]["key_id"] = key_name
            anchor["keys"][0]["public_key_p256_x962_b64url"] = pub_b64u
            payload = {"issuer_kind": "INDEPENDENT_CONTROLLER", "controller_id": anchor["approved_controller_id"]}
            raw_ctx = sign_v2_context_with_signer(payload=payload, key_id=key_name, sign=sign)
            envelope = json.loads(raw_ctx.decode("utf-8"))
            now = datetime(2026, 11, 24, 22, 0, 0, tzinfo=UTC)
            self.assertEqual(_verify_signature_against_anchor(envelope=envelope, anchor=anchor, now_dt=now), payload)

            # Assinatura de domínio de recibo não pode validar como contexto v2
            wrong_domain_sig = urlsafe_b64encode(sign(PROVISIONED_CONSUMPTION_DOMAIN + raw_ctx)).rstrip(b"=").decode("ascii")
            bad_env = {**envelope, "signature": {**envelope["signature"], "value_b64url": wrong_domain_sig}}
            with self.assertRaises(BootstrapValidationError) as err:
                _verify_signature_against_anchor(envelope=bad_env, anchor=anchor, now_dt=now)
            self.assertEqual(err.exception.code, "INVALID_ATTESTATION")

            # Assinador provisionado recusa key_id sintético
            with self.assertRaises(BootstrapValidationError):
                sign_v2_context_with_signer(payload=payload, key_id="synthetic-es256-active-v2", sign=sign)

    def test_parent_metadata_handle_enforces_exact_rights_type_pid_and_closes_handle(self):
        import ctypes
        import ctypes.wintypes as wt

        from tests.bootstrap_context import (
            _PROCESS_BASIC_INFORMATION,
            _PUBLIC_OBJECT_BASIC_INFORMATION,
            _PUBLIC_OBJECT_TYPE_INFORMATION,
            OBJECT_BASIC_INFORMATION_CLASS,
            OBJECT_TYPE_INFORMATION_CLASS,
            PROCESS_QUERY_LIMITED_INFORMATION,
            Win32OSProcessInspector,
        )

        def _run_case(*, granted: int, type_name: str, handle_pid: int, parent_ts: int):
            closed: list[int] = []
            type_str_buf = ctypes.create_unicode_buffer(type_name)

            class _K32:
                @staticmethod
                def GetProcessId(_h):
                    return handle_pid

                @staticmethod
                def GetProcessTimes(_h, ct, _e, _k, _u):
                    ft = ctypes.cast(ct, ctypes.POINTER(wt.FILETIME)).contents
                    ft.dwLowDateTime = parent_ts & 0xFFFFFFFF
                    ft.dwHighDateTime = (parent_ts >> 32) & 0xFFFFFFFF
                    return True

                @staticmethod
                def CloseHandle(h):
                    closed.append(int(h.value if hasattr(h, "value") else h))
                    return True

            class _Nt:
                @staticmethod
                def NtQueryInformationProcess(_h, _cls, pbi_ptr, _sz, _ret):
                    ctypes.cast(pbi_ptr, ctypes.POINTER(_PROCESS_BASIC_INFORMATION)).contents.InheritedFromUniqueProcessId = 1000
                    return 0

                @staticmethod
                def NtQueryObject(_h, info_class, buf_ptr, _sz, _ret):
                    if info_class == OBJECT_BASIC_INFORMATION_CLASS:
                        ctypes.cast(buf_ptr, ctypes.POINTER(_PUBLIC_OBJECT_BASIC_INFORMATION)).contents.GrantedAccess = granted
                        return 0
                    if info_class == OBJECT_TYPE_INFORMATION_CLASS:
                        t = ctypes.cast(buf_ptr, ctypes.POINTER(_PUBLIC_OBJECT_TYPE_INFORMATION)).contents
                        t.TypeName.Length = len(type_name) * 2
                        t.TypeName.MaximumLength = (len(type_name) + 1) * 2
                        t.TypeName.Buffer = ctypes.cast(type_str_buf, wt.LPWSTR)
                        return 0
                    return 0xC0000001

            insp = Win32OSProcessInspector(parent_metadata_handle=777)
            try:
                return insp._query_parent_identity(
                    k32=_K32(), ntdll=_Nt(), cur_proc=1, child_pid=2000, child_creation_100ns=500,
                ), closed
            except BootstrapValidationError:
                self.assertEqual(closed, [777])
                raise

        (pid, ts), closed = _run_case(
            granted=PROCESS_QUERY_LIMITED_INFORMATION, type_name="Process", handle_pid=1000, parent_ts=400,
        )
        self.assertEqual((pid, ts), (1000, 400))
        self.assertEqual(closed, [777])

        with self.assertRaises(BootstrapValidationError) as err:
            _run_case(granted=PROCESS_QUERY_LIMITED_INFORMATION | 0x0001, type_name="Process", handle_pid=1000, parent_ts=400)
        self.assertEqual(err.exception.code, "OS_INSPECTION_PARENT_HANDLE_OVERPRIVILEGED")

        for bad_kwargs in (
            {"granted": PROCESS_QUERY_LIMITED_INFORMATION, "type_name": "File", "handle_pid": 1000, "parent_ts": 400},
            {"granted": PROCESS_QUERY_LIMITED_INFORMATION, "type_name": "Process", "handle_pid": 9999, "parent_ts": 400},
            {"granted": PROCESS_QUERY_LIMITED_INFORMATION, "type_name": "Process", "handle_pid": 1000, "parent_ts": 600},
        ):
            with self.subTest(bad_kwargs=bad_kwargs):
                with self.assertRaises(BootstrapValidationError) as err2:
                    _run_case(**bad_kwargs)
                self.assertEqual(err2.exception.code, "OS_INSPECTION_PARENT_UNAVAILABLE")

    def test_operational_anchor_in_bootstrap_forbids_missing_parent_metadata_handle(self):
        import subprocess

        repo_root = Path(__file__).resolve().parents[1]
        anchor_json = json.dumps(self._operational_anchor_fixture())
        code = (
            "import importlib.util, json, sys; "
            f"spec = importlib.util.spec_from_file_location('bp', {str(repo_root / 'tests' / 'bootstrap_pytest.py')!r}); "
            "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
            "rc = mod._execute_bootstrap("
            "['--controller-context', r'C:\\coopera_test_dummy\\ctx.json'], "
            "allow_synthetic_controller=True, "
            "use_native_win32_inspector=True, "
            "authenticated_operational_anchor=json.loads(sys.argv[1]), "
            "parent_metadata_handle=None"
            "); "
            "raise SystemExit(rc)"
        )
        proc = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", code, anchor_json],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("OS_INSPECTION_PARENT_UNAVAILABLE", proc.stderr)

    def test_rpc_launcher_rejects_inherit_parent_metadata_handle_fail_closed(self):
        from tests.synthetic_appcontainer_controller import (
            ControllerPrototypeError,
            RealWin32ControllerBackend,
        )

        backend = RealWin32ControllerBackend()
        rpc_called: list[str] = []
        backend._use_launcher_rpc = lambda: True  # type: ignore[method-assign]
        backend._rpc_call = lambda op, **kw: rpc_called.append(op)  # type: ignore[method-assign]

        with self.assertRaises(ControllerPrototypeError) as err:
            backend.spawn_suspended_appcontainer_child(
                cmd=[sys.executable, "-c", "pass"],
                env={"SystemRoot": r"C:\Windows"},
                cwd=Path(__file__).resolve().parents[1],
                appcontainer_sid="S-1-15-2-1-2-3-4-5-6-7",
                scenario_mode="rpc_negative",
                network_target="127.0.0.1:0",
                sentinels=None,  # type: ignore[arg-type]
                inherit_parent_metadata_handle=True,
            )
        self.assertEqual(err.exception.code, "UNSUPPORTED_UNDER_RPC_LAUNCHER")
        self.assertEqual(rpc_called, [])

    def test_producer_spawn_with_parent_metadata_handle_passes_0x1000_handle_list_and_closes_parent_dup(self):
        import ctypes
        import ctypes.wintypes as wt

        from tests.synthetic_appcontainer_controller import (
            ControllerPrototypeError,
            RealWin32ControllerBackend,
        )

        proc_thread_attr_handle_list = 0x00020002
        backend = RealWin32ControllerBackend()
        dup_calls: list[tuple[int, bool, int]] = []
        attr_calls: list[tuple[int, list[int]]] = []
        create_calls: list[tuple[str, bool]] = []
        closed_handles: list[int] = []

        class _StubAdv:
            @staticmethod
            def ConvertStringSidToSidW(_s, ptr_ref):
                ctypes.cast(ptr_ref, ctypes.POINTER(ctypes.c_void_p)).contents.value = 0x1234
                return True

        class _StubK32:
            @staticmethod
            def GetCurrentProcess():
                return wt.HANDLE(0x9999)

            @staticmethod
            def DuplicateHandle(_sp, _sh, _tp, out_ref, access, inherit, options):
                dup_calls.append((int(access), bool(inherit), int(options)))
                ctypes.cast(out_ref, ctypes.POINTER(wt.HANDLE)).contents.value = 0x4567
                return True

            @staticmethod
            def InitializeProcThreadAttributeList(buf, _count, _flags, size_ref):
                size_ptr = ctypes.cast(size_ref, ctypes.POINTER(ctypes.c_size_t))
                if buf is None:
                    size_ptr.contents.value = 64
                    return False
                return True

            @staticmethod
            def UpdateProcThreadAttribute(_buf, _flags, attr, val_ptr, size, _prev, _ret):
                if int(attr) == proc_thread_attr_handle_list:
                    count = int(size) // ctypes.sizeof(wt.HANDLE)
                    arr = ctypes.cast(val_ptr, ctypes.POINTER(wt.HANDLE))
                    attr_calls.append((int(attr), [int(arr[i]) for i in range(count)]))
                return True

            @staticmethod
            def DeleteProcThreadAttributeList(_buf):
                return None

            @staticmethod
            def LocalFree(_ptr):
                return 0

            @staticmethod
            def CreateProcessW(_app, cmd_buf, _pa, _ta, inherit, _flags, _env, _cwd, _si, _pi):
                cmd_text = cmd_buf.value if hasattr(cmd_buf, "value") else str(cmd_buf)
                create_calls.append((cmd_text, bool(inherit)))
                return False  # força caminho de erro para verificar fechamento em finally

            @staticmethod
            def CloseHandle(h):
                closed_handles.append(int(h.value if hasattr(h, "value") else h))
                return True

        backend._adv = _StubAdv()  # type: ignore[assignment]
        backend._k32 = _StubK32()  # type: ignore[assignment]

        with self.assertRaises(ControllerPrototypeError) as err:
            backend.spawn_suspended_appcontainer_child(
                cmd=["python.exe", "--h", "{PARENT_METADATA_HANDLE}"],
                env={"SystemRoot": r"C:\Windows"},
                cwd=Path(__file__).resolve().parents[1],
                appcontainer_sid="S-1-15-2-1-2-3-4-5-6-7",
                scenario_mode="producer_test",
                network_target="127.0.0.1:0",
                sentinels=None,  # type: ignore[arg-type]
                inherit_parent_metadata_handle=True,
            )
        self.assertEqual(err.exception.code, "CREATE_PROCESS_FAILED")
        self.assertEqual(dup_calls, [(0x1000, True, 0)])
        self.assertEqual(attr_calls, [(proc_thread_attr_handle_list, [0x4567])])
        self.assertEqual(len(create_calls), 1)
        self.assertTrue(create_calls[0][1])
        self.assertIn(str(0x4567), create_calls[0][0])
        self.assertNotIn("{PARENT_METADATA_HANDLE}", create_calls[0][0])
        self.assertEqual(closed_handles, [0x4567])

    def test_inherited_handle_emits_distinct_measured_limit_label(self):
        from dataclasses import replace

        import tests.bootstrap_context as bc

        repo_root = Path(__file__).resolve().parents[1]
        prev_session = bc._ACTIVE_BOOTSTRAP_SESSION
        prev_snapshot = bc._LAST_PROCESS_INSPECTION_SNAPSHOT
        try:
            with tempfile.TemporaryDirectory() as tmp:
                anchor_dir = Path(tmp).resolve()
                double = bc.SyntheticOSProcessDouble()
                artifacts = bc.issue_synthetic_controller_session(
                    anchor_dir,
                    approved_repo_root=repo_root,
                    approved_interpreter=sys.executable,
                    approved_site_packages=[Path(tmp).resolve()],
                    approved_targets=["tests/unit/test_b01r_confined_bootstrap_target.py"],
                    os_double=double,
                )

                class _InheritedDouble:
                    inspector_kind = double.inspector_kind

                    def __init__(self, via_inherited: bool) -> None:
                        self._via_inherited = via_inherited

                    def inspect_process_snapshot(self):
                        return replace(
                            double.inspect_process_snapshot(),
                            parent_verified_via_inherited_handle=self._via_inherited,
                        )

                session_inherited = bc.validate_controller_context_and_policy(
                    context_path_raw=str(artifacts.context_path),
                    runtime_repo_root=repo_root,
                    env={},
                    allow_synthetic_controller=True,
                    os_inspector=_InheritedDouble(True),
                )
                self.assertIn("launch_parent_process_verified", session_inherited.measured_limits)
                self.assertIn("launch_parent_verified_via_inherited_handle", session_inherited.measured_limits)

                artifacts_legacy = bc.issue_synthetic_controller_session(
                    anchor_dir,
                    approved_repo_root=repo_root,
                    approved_interpreter=sys.executable,
                    approved_site_packages=[Path(tmp).resolve()],
                    approved_targets=["tests/unit/test_b01r_confined_bootstrap_target.py"],
                    os_double=double,
                )
                session_legacy = bc.validate_controller_context_and_policy(
                    context_path_raw=str(artifacts_legacy.context_path),
                    runtime_repo_root=repo_root,
                    env={},
                    allow_synthetic_controller=True,
                    os_inspector=_InheritedDouble(False),
                )
                self.assertIn("launch_parent_process_verified", session_legacy.measured_limits)
                self.assertNotIn("launch_parent_verified_via_inherited_handle", session_legacy.measured_limits)
        finally:
            bc._ACTIVE_BOOTSTRAP_SESSION = prev_session
            bc._LAST_PROCESS_INSPECTION_SNAPSHOT = prev_snapshot

    def test_real_entrypoint_main_forbids_operational_cli_injection_and_keeps_lock(self):
        import subprocess

        from tests.bootstrap_context import TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED

        self.assertFalse(TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED)
        repo_root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(repo_root / "tests" / "bootstrap_pytest.py"),
                "--controller-context",
                r"C:\coopera_test_dummy\ctx.json",
                "--parent-metadata-handle",
                "1234",
            ],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("INVALID_CLI", proc.stderr)

    def test_operational_anchor_in_bootstrap_requires_native_inspector_and_forbids_synthetic(self):
        import subprocess

        repo_root = Path(__file__).resolve().parents[1]
        anchor_json = json.dumps(self._operational_anchor_fixture())
        code = (
            "import importlib.util, json, sys; "
            f"spec = importlib.util.spec_from_file_location('bp', {str(repo_root / 'tests' / 'bootstrap_pytest.py')!r}); "
            "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
            "rc = mod._execute_bootstrap("
            "['--controller-context', r'C:\\coopera_test_dummy\\ctx.json'], "
            "allow_synthetic_controller=True, "
            "use_native_win32_inspector=False, "
            "authenticated_operational_anchor=json.loads(sys.argv[1]), "
            "parent_metadata_handle=1234"
            "); "
            "raise SystemExit(rc)"
        )
        proc = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", code, anchor_json],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("CONFLICTING_OS_INSPECTOR", proc.stderr)

    def test_e2e_harness_outcome_verifier_enforces_all_acceptance_criteria(self):
        from tests.installed_controller_e2e_harness import verify_e2e_run_outcome

        good_ctrl = {
            "child_terminated": True,
            "child_exit_code": 0,
            "job_active_processes_at_end": 0,
            "appcontainer_profile_removed": True,
        }
        good_child = {
            "exit_code": 0,
            "issuer_kind": "INDEPENDENT_CONTROLLER",
            "os_inspector_kind": "NATIVE_WIN32",
            "measured_limits": [
                "launch_parent_process_verified",
                "launch_parent_verified_via_inherited_handle",
                "durable_consumption_receipt_verified",
            ],
            "second_barrier_before_coopera_imports": True,
        }
        ok, errors = verify_e2e_run_outcome(good_ctrl, good_child)
        self.assertTrue(ok)
        self.assertEqual(errors, [])

        for label, ctrl, child, expected_code in (
            ("missing_child", good_ctrl, None, "CHILD_REPORT_MISSING"),
            ("job_nonempty", {**good_ctrl, "job_active_processes_at_end": 1}, good_child, "JOB_NOT_EMPTY:1"),
            ("profile_kept", {**good_ctrl, "appcontainer_profile_removed": False}, good_child, "APPCONTAINER_PROFILE_NOT_REMOVED"),
            (
                "missing_handle_label",
                good_ctrl,
                {**good_child, "measured_limits": ["durable_consumption_receipt_verified"]},
                "MISSING_INHERITED_HANDLE_LIMIT_LABEL",
            ),
            (
                "missing_receipt_label",
                good_ctrl,
                {**good_child, "measured_limits": ["launch_parent_verified_via_inherited_handle"]},
                "MISSING_CONSUMPTION_RECEIPT_LIMIT_LABEL",
            ),
            (
                "bad_barrier",
                good_ctrl,
                {**good_child, "second_barrier_before_coopera_imports": False},
                "SECOND_BARRIER_ORDER_NOT_PROVEN",
            ),
        ):
            with self.subTest(case=label):
                ok_bad, errs_bad = verify_e2e_run_outcome(ctrl, child)
                self.assertFalse(ok_bad)
                self.assertIn(expected_code, errs_bad)

    def test_installed_package_signing_and_preload_verifier_accept_and_reject_tampering(self):
        import shutil
        from base64 import urlsafe_b64encode

        from tests.installed_bootstrap_entry import (
            PreloadVerificationError,
            verify_child_package_before_code_load,
        )
        from tests.installed_package import (
            build_package_file_and_dir_specs,
            sign_package_manifests,
            verify_controller_installed_package,
        )
        from tests.launch_journal import LaunchJournal

        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp, _disposable_cng_signer() as (key_name, prov_x962, prov_sign):
            pkg_root = Path(tmp).resolve() / "pkg"
            (pkg_root / "py").mkdir(parents=True)
            (pkg_root / "deps" / "pkg_dummy").mkdir(parents=True)
            (pkg_root / "ctrl").mkdir(parents=True)
            (pkg_root / "repo" / "tests").mkdir(parents=True)

            # Copia o interpretador real + artefatos de runtime (DLL/stdlib) e módulo extra do controlador
            shutil.copy2(Path(sys.executable).resolve(), pkg_root / "py" / "python.exe")
            (pkg_root / "py" / "python314_test.dll").write_bytes(b"MZ-dummy-dll")
            (pkg_root / "py" / "Lib").mkdir(parents=True)
            (pkg_root / "py" / "Lib" / "dummy_stdlib.py").write_bytes(b"STDLIB = True\n")
            (pkg_root / "deps" / "pkg_dummy" / "__init__.py").write_bytes(b"__version__ = '1'\n")
            LaunchJournal.provision(pkg_root / "ctrl" / "launch_journal.sqlite")

            files, _ = build_package_file_and_dir_specs(pkg_root, include_controller_roles=True)
            for role, spec in files.items():
                if role in {"runtime", "anchor", "runtime_inventory", "repo_tests_inventory", "deps_inventory", "journal"}:
                    continue
                src_file = repo_root / "tests" / spec.path.name
                shutil.copy2(src_file, spec.path)
            # Inclui também módulo do controlador fora da lista estática de papéis
            (pkg_root / "repo" / "tests" / "controller_extra_helper.py").write_bytes(b"HELPER = 1\n")

            anchor_obj = self._operational_anchor_fixture()
            anchor_bytes = _canonical_json_bytes(anchor_obj)
            prov_pub = urlsafe_b64encode(prov_x962).rstrip(b"=").decode("ascii")
            sign_package_manifests(
                package_root=pkg_root,
                anchor_bytes=anchor_bytes,
                sign_provisioner=prov_sign,
            )

            verified_anchor, deps_count = verify_controller_installed_package(
                pkg_root,
                provisioner_public_key=prov_pub,
                verify_current_runtime=False,
            )
            self.assertEqual(verified_anchor["approved_controller_id"], anchor_obj["approved_controller_id"])
            self.assertEqual(deps_count, 1)

            pre_verified = verify_child_package_before_code_load(
                pkg_root / "child_install_config.json",
                provisioner_public_key_override=prov_pub,
                verify_self_identity=False,
            )
            self.assertEqual(pre_verified["deps_verified_file_count"], 1)
            self.assertEqual(pre_verified["runtime_verified_file_count"], 3)
            self.assertGreater(pre_verified["repo_tests_verified_file_count"], 10)

            # Caso negativo (e): chave sintética RFC 7515 (canônica e não canônica com espaço/bits extras)
            synthetic_pub = self._anchor_fixture()["keys"][0]["public_key_p256_x962_b64url"]
            for bad_key in (synthetic_pub, f" {synthetic_pub} ", synthetic_pub[:-1] + "1"):
                with self.subTest(bad_key=bad_key[:12]):
                    with self.assertRaises(PreloadVerificationError) as err_syn:
                        verify_child_package_before_code_load(
                            pkg_root / "child_install_config.json",
                            provisioner_public_key_override=bad_key,
                            verify_self_identity=False,
                        )
                    self.assertEqual(err_syn.exception.code, "INVALID_PROVISIONER_KEY")

            # Caso negativo (f): adulteração de DLL do runtime (py/python314_test.dll)
            dll_path = pkg_root / "py" / "python314_test.dll"
            orig_dll = dll_path.read_bytes()
            dll_path.write_bytes(orig_dll + b"X")
            with self.assertRaises(PreloadVerificationError) as err_dll:
                verify_child_package_before_code_load(
                    pkg_root / "child_install_config.json",
                    provisioner_public_key_override=prov_pub,
                    verify_self_identity=False,
                )
            self.assertEqual(err_dll.exception.code, "MANIFEST_INVENTORY_MISMATCH")
            dll_path.write_bytes(orig_dll)

            # Caso negativo (g): adulteração de módulo auxiliar em repo/tests/
            helper_path = pkg_root / "repo" / "tests" / "controller_extra_helper.py"
            orig_helper = helper_path.read_bytes()
            helper_path.write_bytes(orig_helper + b"#tamper\n")
            with self.assertRaises(PreloadVerificationError) as err_helper:
                verify_child_package_before_code_load(
                    pkg_root / "child_install_config.json",
                    provisioner_public_key_override=prov_pub,
                    verify_self_identity=False,
                )
            self.assertEqual(err_helper.exception.code, "MANIFEST_INVENTORY_MISMATCH")
            helper_path.write_bytes(orig_helper)

            # Caso negativo (d): assinatura adulterada em child_manifest.json
            manifest_path = pkg_root / "child_manifest.json"
            orig_manifest = manifest_path.read_bytes()
            m_obj = json.loads(orig_manifest.decode("utf-8"))
            sig_chars = list(m_obj["signature"])
            sig_chars[0] = "A" if sig_chars[0] != "A" else "B"
            m_obj["signature"] = "".join(sig_chars)
            manifest_path.write_text(json.dumps(m_obj), encoding="utf-8")
            with self.assertRaises(PreloadVerificationError) as err_sig:
                verify_child_package_before_code_load(
                    pkg_root / "child_install_config.json",
                    provisioner_public_key_override=prov_pub,
                    verify_self_identity=False,
                )
            self.assertEqual(err_sig.exception.code, "INVALID_MANIFEST_SIGNATURE")
            manifest_path.write_bytes(orig_manifest)

            # Caso negativo (a): 1 byte alterado em bootstrap_pytest.py
            bp_path = pkg_root / "repo" / "tests" / "bootstrap_pytest.py"
            orig_bp = bp_path.read_bytes()
            bp_path.write_bytes(orig_bp + b" ")
            with self.assertRaises(PreloadVerificationError) as err_bp:
                verify_child_package_before_code_load(
                    pkg_root / "child_install_config.json",
                    provisioner_public_key_override=prov_pub,
                    verify_self_identity=False,
                )
            self.assertEqual(err_bp.exception.code, "MANIFEST_INVENTORY_MISMATCH")
            bp_path.write_bytes(orig_bp)

            # Caso negativo (b): 1 byte alterado em arquivo de deps/
            dep_file = pkg_root / "deps" / "pkg_dummy" / "__init__.py"
            orig_dep = dep_file.read_bytes()
            dep_file.write_bytes(orig_dep + b"#x\n")
            with self.assertRaises(PreloadVerificationError) as err_dep:
                verify_child_package_before_code_load(
                    pkg_root / "child_install_config.json",
                    provisioner_public_key_override=prov_pub,
                    verify_self_identity=False,
                )
            self.assertEqual(err_dep.exception.code, "MANIFEST_INVENTORY_MISMATCH")
            dep_file.write_bytes(orig_dep)

            # Caso negativo (c): arquivo extra em deps/
            extra_dep = pkg_root / "deps" / "pkg_dummy" / "extra.py"
            extra_dep.write_bytes(b"evil = 1\n")
            with self.assertRaises(PreloadVerificationError) as err_extra:
                verify_child_package_before_code_load(
                    pkg_root / "child_install_config.json",
                    provisioner_public_key_override=prov_pub,
                    verify_self_identity=False,
                )
            self.assertEqual(err_extra.exception.code, "MANIFEST_INVENTORY_MISMATCH")
            extra_dep.unlink()

    def test_serve_provisioned_authorization_over_real_pipe_signs_with_cng_and_rejects_wrong_request(self):
        import subprocess
        import uuid
        from base64 import urlsafe_b64encode

        from tests.bootstrap_context import sign_v2_context_with_signer
        from tests.controller_provisioning_identity import read_current_windows_identity
        from tests.experimental_pipe_server import PipeRequestError, serve_provisioned_authorization
        from tests.launch_consumption import (
            publish_experimental_consumption,
            verify_provisioned_consumption_receipt,
        )
        from tests.launch_journal import LaunchJournal

        repo_root = Path(__file__).resolve().parents[1]
        sid = read_current_windows_identity()[0]
        launcher_script = """
import _winapi, sys, time
deadline = time.monotonic() + 5
while True:
    try:
        h = _winapi.CreateFile(sys.argv[1], _winapi.GENERIC_WRITE, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
        break
    except FileNotFoundError:
        if time.monotonic() > deadline:
            raise
        time.sleep(0.01)
_winapi.WriteFile(h, sys.argv[2].encode('ascii'))
time.sleep(1)
_winapi.CloseHandle(h)
"""
        with _disposable_cng_signer() as (key_name, pub_x962, sign):
            anchor = self._operational_anchor_fixture()
            anchor["keys"][0]["key_id"] = key_name
            anchor["keys"][0]["public_key_p256_x962_b64url"] = (
                urlsafe_b64encode(pub_x962).rstrip(b"=").decode("ascii")
            )

            for message in ("authorize-v1", "invalid"):
                with self.subTest(message=message), tempfile.TemporaryDirectory() as tmp:
                    journal = LaunchJournal.provision(Path(tmp) / "journal.sqlite")
                    launch_id = str(uuid.uuid4())
                    pipe_name = rf"\\.\pipe\coopera_test_{uuid.uuid4().hex}"
                    ctx_path = Path(tmp) / "context.json"
                    rcpt_path = Path(tmp) / "context.json.consumed.json"
                    events: list[str] = []

                    def _sign_ctx(key_name=key_name, sign=sign, anchor=anchor):
                        return sign_v2_context_with_signer(
                            payload={
                                "issuer_kind": "INDEPENDENT_CONTROLLER",
                                "controller_id": anchor["approved_controller_id"],
                            },
                            key_id=key_name,
                            sign=sign,
                        )

                    def _publish(ctx_b: bytes, rcpt_b: bytes, ctx_path=ctx_path, rcpt_path=rcpt_path,
                                 events=events, launch_id=launch_id, anchor=anchor, key_name=key_name):
                        publish_experimental_consumption(ctx_path, ctx_b, rcpt_b)
                        verify_provisioned_consumption_receipt(
                            rcpt_path.read_bytes(),
                            context_bytes=ctx_path.read_bytes(),
                            launch_id=launch_id,
                            pid=42,
                            creation_time=100,
                            anchor=anchor,
                            context_key_id=key_name,
                        )
                        events.append("published")

                    with subprocess.Popen(
                        [getattr(sys, "_base_executable", sys.executable), "-I", "-B", "-c", launcher_script, pipe_name, message],
                        cwd=str(repo_root),
                    ) as launcher:
                        call_kwargs = {
                            "name": pipe_name,
                            "controller_sid": sid,
                            "launcher_sid": sid,
                            "launcher_handle": int(launcher._handle),
                            "timeout_ms": 5000,
                            "journal": journal,
                            "launch_id": launch_id,
                            "pid": 42,
                            "creation_time": 100,
                            "sign_context": _sign_ctx,
                            "key_id": key_name,
                            "sign_bytes": sign,
                            "publish": _publish,
                            "resume": lambda events=events: events.append("resumed"),
                        }
                        if message == "invalid":
                            with self.assertRaises(PipeRequestError):
                                serve_provisioned_authorization(**call_kwargs)
                            self.assertEqual(events, [])
                            self.assertTrue(journal.reserve(launch_id))
                        else:
                            serve_provisioned_authorization(**call_kwargs)
                            self.assertEqual(events, ["published", "resumed"])

    def test_verify_e2e_run_outcome_enforces_packaged_and_pipe_criteria(self):
        from tests.installed_controller_e2e_harness import verify_e2e_run_outcome

        good_ctrl = {
            "child_terminated": True,
            "child_exit_code": 0,
            "job_active_processes_at_end": 0,
            "appcontainer_profile_removed": True,
            "controller_package_verified": True,
            "controller_verified_before_any_tests_import": True,
            "controller_acl_allowlist_verified": True,
            "controller_runtime_verified_count": 100,
            "controller_repo_tests_verified_count": 20,
            "pipe_launcher_authenticated": True,
        }
        good_child = {
            "exit_code": 0,
            "issuer_kind": "INDEPENDENT_CONTROLLER",
            "os_inspector_kind": "NATIVE_WIN32",
            "measured_limits": [
                "launch_parent_process_verified",
                "launch_parent_verified_via_inherited_handle",
                "durable_consumption_receipt_verified",
            ],
            "second_barrier_before_coopera_imports": True,
            "manifest_verified_before_any_package_import": True,
            "loaded_initial_modules_from_verified_bytes": True,
            "helpers_reused_without_disk_reload": True,
            "read_only_sddl_verified": True,
            "acl_allowlist_verified": True,
            "runtime_and_entry_identity_verified": True,
            "runtime_inventory_verified": True,
            "runtime_verified_file_count": 100,
            "repo_tests_inventory_verified": True,
            "repo_tests_verified_file_count": 20,
            "deps_inventory_verified": True,
            "deps_verified_file_count": 42,
            "journal_access_denied_winerror": 5,
        }
        ok, errs = verify_e2e_run_outcome(
            good_ctrl,
            good_child,
            require_packaged_verification=True,
            require_pipe_auth=True,
        )
        self.assertTrue(ok)
        self.assertEqual(errs, [])

        for label, ctrl, child, expected_code in (
            (
                "ctrl_pkg_unverified",
                {**good_ctrl, "controller_package_verified": False},
                good_child,
                "CONTROLLER_PACKAGE_NOT_VERIFIED",
            ),
            (
                "ctrl_acl_unverified",
                {**good_ctrl, "controller_acl_allowlist_verified": False},
                good_child,
                "CONTROLLER_ACL_ALLOWLIST_NOT_VERIFIED",
            ),
            (
                "pipe_unauth",
                {**good_ctrl, "pipe_launcher_authenticated": False},
                good_child,
                "PIPE_LAUNCHER_NOT_AUTHENTICATED",
            ),
            (
                "manifest_late",
                good_ctrl,
                {**good_child, "manifest_verified_before_any_package_import": False},
                "MANIFEST_NOT_VERIFIED_BEFORE_PACKAGE_IMPORT",
            ),
            (
                "helpers_reloaded",
                good_ctrl,
                {**good_child, "helpers_reused_without_disk_reload": False},
                "HELPERS_RELOADED_FROM_DISK",
            ),
            (
                "acl_allowlist_missing",
                good_ctrl,
                {**good_child, "acl_allowlist_verified": False},
                "ACL_ALLOWLIST_NOT_VERIFIED",
            ),
            (
                "deps_zero",
                good_ctrl,
                {**good_child, "deps_verified_file_count": 0},
                "DEPS_INVENTORY_NOT_VERIFIED",
            ),
            (
                "journal_accessible",
                good_ctrl,
                {**good_child, "journal_access_denied_winerror": 0},
                "JOURNAL_NOT_DENIED_IN_CHILD:0",
            ),
        ):
            with self.subTest(case=label):
                ok_bad, errs_bad = verify_e2e_run_outcome(
                    ctrl,
                    child,
                    require_packaged_verification=True,
                    require_pipe_auth=True,
                )
                self.assertFalse(ok_bad)
                self.assertIn(expected_code, errs_bad)

    def test_sddl_read_only_validator_rejects_untrusted_write_ace(self):
        from tests.installed_bootstrap_entry import (
            PreloadVerificationError,
            _assert_sddl_read_only_for_untrusted,
            _assert_sddl_write_allowlist,
        )

        # SDDL limpo: proprietário SY/BA, escrita somente SY/BA, controlador e AppContainer apenas RX (0x1200a9)
        _assert_sddl_read_only_for_untrusted(
            "O:BAG:SYD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;S-1-5-21-1-2-3-1006)(A;OICI;0x1200a9;;;S-1-15-2-1)",
            label="clean_pkg",
        )
        # Allowlist estendida com provisionador aprovado explicitamente
        _assert_sddl_write_allowlist(
            "O:S-1-5-21-1-2-3-1001D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;S-1-5-21-1-2-3-1001)(A;OICI;FRFX;;;S-1-15-2-1)",
            allowed_write_trustees=frozenset({"SY", "BA", "S-1-5-21-1-2-3-1001"}),
            label="clean_prov",
        )
        for bad_sddl in (
            "O:SYD:P(A;OICI;FA;;;SY)(A;OICI;0x1301bf;;;S-1-15-2-1)",
            "O:SYD:P(A;OICI;FA;;;SY)(A;OICI;FW;;;BU)",
            "O:SYD:P(A;OICI;FA;;;SY)(A;OICI;GA;;;WD)",
            # Proprietário fora da allowlist (usuário comum não confiável)
            "O:S-1-5-21-9-9-9-1001D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)",
            # Escrita concedida a outro SID de usuário/grupo fora da allowlist
            "O:SYD:P(A;OICI;FA;;;SY)(A;OICI;FW;;;S-1-5-21-9-9-9-1001)",
            "O:SYD:P(A;OICI;FA;;;SY)(A;OICI;0x001201a9;;;S-1-5-21-9-9-9-1001)",
            # Tipo de ACE condicional/desconhecido (fail-closed)
            "O:SYD:P(A;OICI;FA;;;SY)(XA;OICI;FR;;;WD;(WIN://SYSAPPID))",
            # DACL vazia/nula
            "O:SYD:P",
        ):
            with self.subTest(sddl=bad_sddl):
                with self.assertRaises(PreloadVerificationError) as err:
                    _assert_sddl_read_only_for_untrusted(bad_sddl, label="bad_pkg")
                self.assertEqual(err.exception.code, "INSECURE_PACKAGE_ACL")

    def test_verify_live_tree_rejects_untrusted_writable_subdirectory(self):
        from tests.installed_bootstrap_entry import (
            PreloadVerificationError,
            _verify_live_tree,
            _win32_k32_adv,
        )
        from tests.installed_package import (
            SITE_PACKAGES_INVENTORY_SCHEMA,
            build_site_packages_inventory,
        )

        with tempfile.TemporaryDirectory() as tmp:
            deps_dir = Path(tmp).resolve() / "deps"
            (deps_dir / "pkg_inner").mkdir(parents=True)
            (deps_dir / "pkg_inner" / "__init__.py").write_bytes(b"X = 1\n")
            inv = build_site_packages_inventory(deps_dir)
            k32, adv = _win32_k32_adv()
            # 1) Diretório temporário pertence ao usuário atual (fora da allowlist estrita SY/BA) -> recusa no diretório
            with self.assertRaises(PreloadVerificationError) as err:
                _verify_live_tree(
                    deps_dir,
                    inv,
                    expected_schema=SITE_PACKAGES_INVENTORY_SCHEMA,
                    label="deps_inventory",
                    k32=k32,
                    adv=adv,
                    enforce_allowlist_sddl=True,
                    allowed_write_trustees=frozenset({"SY", "S-1-5-18", "BA", "S-1-5-32-544"}),
                )
            self.assertEqual(err.exception.code, "INSECURE_PACKAGE_ACL")

            # 2) Mesmo quando o diretório pai é aprovado, uma ACE de escrita diretamente em um arquivo interno é recusada!
            import subprocess

            from tests.controller_provisioning_identity import read_current_windows_identity

            cur_sid = read_current_windows_identity()[0]
            target_file = deps_dir / "pkg_inner" / "__init__.py"
            subprocess.run(
                [
                    "icacls",
                    str(deps_dir),
                    "/inheritance:r",
                    "/grant",
                    "*S-1-5-18:(OI)(CI)(F)",
                    "/grant",
                    "*S-1-5-32-544:(OI)(CI)(F)",
                    "/grant",
                    f"*{cur_sid}:(OI)(CI)(F)",
                ],
                check=True,
                capture_output=True,
            )
            # Primeiro confirma que, limpo, passa e mede ACL do arquivo interno pelo mesmo handle
            allow = frozenset({"SY", "S-1-5-18", "BA", "S-1-5-32-544", cur_sid})
            f_cnt, d_cnt, f_acl_cnt = _verify_live_tree(
                deps_dir,
                inv,
                expected_schema=SITE_PACKAGES_INVENTORY_SCHEMA,
                label="deps_inventory",
                k32=k32,
                adv=adv,
                enforce_allowlist_sddl=True,
                allowed_write_trustees=allow,
            )
            self.assertEqual(f_cnt, 1)
            self.assertEqual(d_cnt, 2)
            self.assertEqual(f_acl_cnt, 1)

            # Agora aplica ACE de escrita (M) para Users (*S-1-5-32-545) APENAS no arquivo interno (diretório segue limpo)
            subprocess.run(
                ["icacls", str(target_file), "/grant", "*S-1-5-32-545:(M)"],
                check=True,
                capture_output=True,
            )
            with self.assertRaises(PreloadVerificationError) as err_file:
                _verify_live_tree(
                    deps_dir,
                    inv,
                    expected_schema=SITE_PACKAGES_INVENTORY_SCHEMA,
                    label="deps_inventory",
                    k32=k32,
                    adv=adv,
                    enforce_allowlist_sddl=True,
                    allowed_write_trustees=allow,
                )
            self.assertEqual(err_file.exception.code, "INSECURE_PACKAGE_ACL")

    def test_bootstrap_reuses_preloaded_verified_helpers_without_disk_reload(self):
        import types
        from unittest import mock

        from tests import bootstrap_context, bootstrap_pytest, path_validation, security_guard

        # 1. Sem âncora operacional autenticada -> bloqueado fail-closed
        rc_unauth = bootstrap_pytest._execute_bootstrap(
            ["--controller-context", "unused.json"],
            allow_synthetic_controller=True,
            preloaded_verified_helpers={
                "tests.path_validation": path_validation,
                "tests.security_guard": security_guard,
                "tests.bootstrap_context": bootstrap_context,
            },
        )
        self.assertEqual(rc_unauth, 2)

        # 2. Sem marcação _COOPERA_VERIFIED_BYTES_LOADED -> bloqueado fail-closed
        fake_mod = types.ModuleType("tests.path_validation")
        fake_mod.__file__ = path_validation.__file__
        with self.assertRaises(RuntimeError) as err:
            bootstrap_pytest._validate_preloaded_verified_helpers(
                {
                    "tests.path_validation": fake_mod,
                    "tests.security_guard": security_guard,
                    "tests.bootstrap_context": bootstrap_context,
                }
            )
        self.assertIn("PRELOADED_HELPERS_INVALID", str(err.exception))

        # 3. Com marcação válida e âncora autenticada -> reutiliza sem chamar _load_trusted_module
        mods = {
            "tests.path_validation": path_validation,
            "tests.security_guard": security_guard,
            "tests.bootstrap_context": bootstrap_context,
        }
        for mod in mods.values():
            mod._COOPERA_VERIFIED_BYTES_LOADED = True  # type: ignore[attr-defined]
        try:
            with mock.patch.object(
                bootstrap_pytest,
                "_load_trusted_module",
                side_effect=AssertionError("Não deve recarregar módulo do disco"),
            ):
                repo_root, bc_mod = bootstrap_pytest._validate_preloaded_verified_helpers(mods)
                self.assertEqual(repo_root, Path(__file__).resolve().parents[1])
                self.assertIs(bc_mod, bootstrap_context)
        finally:
            for mod in mods.values():
                delattr(mod, "_COOPERA_VERIFIED_BYTES_LOADED")
