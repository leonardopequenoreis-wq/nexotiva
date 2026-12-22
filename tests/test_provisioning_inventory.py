# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regressões NTFS do inventário de arquivos do provisionamento B0.1-R."""

import json
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from tests.bootstrap_context import BootstrapValidationError
from tests.provisioning_inventory import (
    InventoryFile,
    measure_directory_chain,
    measure_provisioned_files,
)
from tests.synthetic_appcontainer_controller import read_path_dacl_sddl


@unittest.skipUnless(sys.platform == "win32", "Leitura nativa Win32")
class ProvisioningInventoryTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.runtime = self.root / "runtime.bin"
        self.runtime.write_bytes(b"runtime")
        self.controller = self.root / "controller.bin"
        self.controller.write_bytes(b"controller")

    def test_records_ntfs_identity_and_digest_with_deterministic_order(self):
        files = {
            "runtime": InventoryFile(self.runtime, 128),
            "controller": InventoryFile(self.controller, 128),
        }
        raw = measure_provisioned_files(files)
        self.assertEqual(raw, measure_provisioned_files(dict(reversed(files.items()))))
        entries = json.loads(raw)["files"]
        self.assertEqual(len(entries), 2)
        runtime = entries["runtime"]
        info = self.runtime.stat()
        self.assertEqual((runtime["volume_serial"], runtime["file_id"]), (info.st_dev, info.st_ino))
        self.assertEqual(runtime["sha256"], sha256(b"runtime").hexdigest())
        self.runtime.write_bytes(b"changed")
        self.assertNotEqual(raw, measure_provisioned_files(files))

    def test_records_native_owner_and_dacl_for_the_measured_file(self):
        raw = measure_provisioned_files({"runtime": InventoryFile(self.runtime, 128)})
        descriptor = json.loads(raw)["files"]["runtime"]["owner_and_dacl_sddl"]
        owner, dacl = descriptor.split("D:", 1)
        self.assertTrue(owner.startswith("O:") and len(owner) > 2)
        self.assertEqual(f"D:{dacl}", read_path_dacl_sddl(self.runtime))

    def test_refuses_reuse_of_one_file_for_two_inventory_roles(self):
        file = InventoryFile(self.runtime, 128)
        with self.assertRaises(BootstrapValidationError):
            measure_provisioned_files({"runtime": file, "controller": file})

    def test_refuses_missing_and_oversized_files(self):
        for file in (
            InventoryFile(self.root / "missing.bin", 128),
            InventoryFile(self.runtime, 6),
        ):
            with self.subTest(file=file), self.assertRaises(BootstrapValidationError):
                measure_provisioned_files({"runtime": file})

    def test_directory_inventory_includes_each_ancestor_and_detects_replacement(self):
        child = self.root / "protected" / "runtime"
        child.mkdir(parents=True)
        result = json.loads(measure_directory_chain(child, stop_at=self.root))
        self.assertEqual(len(result["directories"]), 3)
        self.assertEqual(result["directories"][-1]["file_id"], child.stat().st_ino)
        self.assertIn("D:", result["directories"][-1]["owner_and_dacl_sddl"])
        child.rename(child.with_name("old"))
        child.mkdir()
        self.assertNotEqual(result, json.loads(measure_directory_chain(child, stop_at=self.root)))

    def test_directory_inventory_rejects_unrelated_root_and_file(self):
        with self.assertRaises(BootstrapValidationError):
            measure_directory_chain(self.root, stop_at=self.root / "other")
        with self.assertRaises(BootstrapValidationError):
            measure_directory_chain(self.runtime, stop_at=self.root)

    def test_journal_updates_preserve_inventory_and_replacement_changes_it(self):
        from uuid import uuid4

        from tests.launch_journal import LaunchJournal

        path = self.root / "journal.sqlite"
        journal = LaunchJournal.provision(path)
        files = {"journal": InventoryFile(path, 1)}
        before = measure_provisioned_files(files)
        self.assertTrue(journal.reserve(str(uuid4())))
        self.assertEqual(before, measure_provisioned_files(files))
        path.rename(self.root / "original.sqlite")
        LaunchJournal.provision(path)
        self.assertNotEqual(before, measure_provisioned_files(files))
