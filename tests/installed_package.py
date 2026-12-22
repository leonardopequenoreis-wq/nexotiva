# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Empacotamento, inventário real completo e verificação da instalação B0.1-R (C7).

Vincula o manifesto assinado pelo provisionador ao fechamento completo dos artefatos
efetivamente carregados:
- Inventário recursivo completo do runtime (`py/`: `python.exe`, `python*.dll`, `DLLs/*`, `Lib/*`);
- Inventário recursivo completo dos módulos de bootstrap e controlador (`repo/tests/*`);
- Inventário recursivo completo das dependências (`deps/*`);
- Âncora operacional, entrada confiável, cadeias de diretórios e diário do controlador
  (somente metadados + owner/DACL SDDL).
"""

from __future__ import annotations

import os
import stat
import sys
from base64 import urlsafe_b64encode
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import Any

from tests.bootstrap_context import (
    MAX_ANCHOR_BYTES,
    BootstrapValidationError,
    _assert_exact_keys,
    _canonical_json_bytes,
    _check_chain_no_reparse,
    parse_strict_json_bytes,
)
from tests.provisioning_inventory import InventoryFile, measure_installation
from tests.provisioning_manifest import (
    _MANIFEST_DOMAIN,
    _MANIFEST_SCHEMA,
    load_manifest_bound_operational_anchor,
    read_machine_provisioner_public_key,
    read_measured_installed_anchor,
)

SITE_PACKAGES_INVENTORY_SCHEMA = "coopera.b01r.site_packages_inventory.v1"
RUNTIME_TREE_INVENTORY_SCHEMA = "coopera.b01r.runtime_tree_inventory.v1"
REPO_TESTS_TREE_INVENTORY_SCHEMA = "coopera.b01r.repo_tests_tree_inventory.v1"
CHILD_INSTALL_CONFIG_SCHEMA = "coopera.b01r.child_install_config.v1"
CONTROLLER_INSTALL_CONFIG_SCHEMA = "coopera.b01r.controller_install_config.v1"
MAX_TREE_INVENTORY_BYTES = 8 * 1024 * 1024
MAX_DEPS_INVENTORY_BYTES = MAX_TREE_INVENTORY_BYTES
MAX_RUNTIME_BYTES = 16 * 1024 * 1024
MAX_CODE_FILE_BYTES = 2 * 1024 * 1024


def _b64u(data: bytes) -> str:
    return urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def build_tree_inventory(root_dir: Path, *, schema_version: str, label: str = "tree") -> bytes:
    """Mede recursivamente todos os arquivos regulares (sem reparse) sob root_dir."""
    root = Path(os.path.abspath(root_dir))
    if not root.is_dir():
        raise BootstrapValidationError("MISSING_RESOURCE", f"Diretório '{label}' ausente: '{root}'.")
    _check_chain_no_reparse(root, stop_at=root)
    entries: dict[str, dict[str, Any]] = {}
    for current_root, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        cur_path = Path(current_root)
        for dname in list(dirnames):
            dpath = cur_path / dname
            st = dpath.lstat()
            if stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400):
                raise BootstrapValidationError("REPARSE_POINT_DETECTED", f"Reparse em '{label}': '{dpath}'.")
        for fname in filenames:
            fpath = cur_path / fname
            st = fpath.lstat()
            if stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400):
                raise BootstrapValidationError("REPARSE_POINT_DETECTED", f"Reparse em '{label}': '{fpath}'.")
            if not stat.S_ISREG(st.st_mode):
                raise BootstrapValidationError("NOT_A_FILE", f"Item não regular em '{label}': '{fpath}'.")
            rel = fpath.relative_to(root).as_posix()
            raw = fpath.read_bytes()
            entries[rel] = {"sha256": sha256(raw).hexdigest(), "size": len(raw)}
    if not entries:
        raise BootstrapValidationError("INVALID_INVENTORY", f"Inventário '{label}' vazio.")
    return _canonical_json_bytes({"schema_version": schema_version, "files": entries})


def verify_tree_inventory(
    root_dir: Path,
    raw_inventory: bytes,
    *,
    schema_version: str,
    label: str = "tree",
) -> int:
    """Re-mede root_dir ao vivo e exige correspondência exata com o inventário autenticado."""
    parsed = _assert_exact_keys(
        parse_strict_json_bytes(raw_inventory, max_bytes=MAX_TREE_INVENTORY_BYTES, label=label),
        frozenset({"schema_version", "files"}),
        label=label,
    )
    if parsed["schema_version"] != schema_version:
        raise BootstrapValidationError("INVALID_INVENTORY", f"Versão de inventário '{label}' não aprovada.")
    expected_files = parsed["files"]
    if not isinstance(expected_files, dict) or not expected_files:
        raise BootstrapValidationError("INVALID_INVENTORY", f"Mapa de arquivos '{label}' inválido.")
    live_bytes = build_tree_inventory(root_dir, schema_version=schema_version, label=label)
    if sha256(live_bytes).hexdigest() != sha256(_canonical_json_bytes(parsed)).hexdigest():
        raise BootstrapValidationError(
            "MANIFEST_INVENTORY_MISMATCH",
            f"Conteúdo real de '{label}' diverge do inventário assinado.",
        )
    return len(expected_files)


def build_site_packages_inventory(deps_dir: Path) -> bytes:
    """Mede todos os arquivos regulares (sem reparse) sob deps_dir e retorna JSON canônico."""
    return build_tree_inventory(deps_dir, schema_version=SITE_PACKAGES_INVENTORY_SCHEMA, label="deps_inventory")


def verify_site_packages_inventory(deps_dir: Path, raw_inventory: bytes) -> int:
    """Re-mede deps_dir ao vivo e exige correspondência exata com o inventário autenticado."""
    return verify_tree_inventory(
        deps_dir,
        raw_inventory,
        schema_version=SITE_PACKAGES_INVENTORY_SCHEMA,
        label="deps_inventory",
    )


def build_package_file_and_dir_specs(
    package_root: Path,
    *,
    include_controller_roles: bool,
) -> tuple[dict[str, InventoryFile], dict[str, tuple[Path, Path]]]:
    """Constrói os mapas de arquivos e cadeias de diretórios reais do pacote instalado."""
    root = Path(os.path.abspath(package_root))
    tests_dir = root / "repo" / "tests"
    py_dir = root / "py"
    ctrl_dir = root / "ctrl"

    files: dict[str, InventoryFile] = {
        "runtime": InventoryFile(py_dir / "python.exe", MAX_RUNTIME_BYTES),
        "anchor": InventoryFile(root / "anchor.data", MAX_ANCHOR_BYTES),
        "runtime_inventory": InventoryFile(root / "runtime_inventory.json", MAX_TREE_INVENTORY_BYTES),
        "repo_tests_inventory": InventoryFile(root / "repo_tests_inventory.json", MAX_TREE_INVENTORY_BYTES),
        "deps_inventory": InventoryFile(root / "deps_inventory.json", MAX_TREE_INVENTORY_BYTES),
        "bootstrap_entry": InventoryFile(tests_dir / "installed_bootstrap_entry.py", MAX_CODE_FILE_BYTES),
        "bootstrap_pytest": InventoryFile(tests_dir / "bootstrap_pytest.py", MAX_CODE_FILE_BYTES),
        "bootstrap_context": InventoryFile(tests_dir / "bootstrap_context.py", MAX_CODE_FILE_BYTES),
        "security_guard": InventoryFile(tests_dir / "security_guard.py", MAX_CODE_FILE_BYTES),
        "path_validation": InventoryFile(tests_dir / "path_validation.py", MAX_CODE_FILE_BYTES),
        "launch_consumption": InventoryFile(tests_dir / "launch_consumption.py", MAX_CODE_FILE_BYTES),
        "launch_journal": InventoryFile(tests_dir / "launch_journal.py", MAX_CODE_FILE_BYTES),
        "provisioning_inventory": InventoryFile(tests_dir / "provisioning_inventory.py", MAX_CODE_FILE_BYTES),
        "provisioning_manifest": InventoryFile(tests_dir / "provisioning_manifest.py", MAX_CODE_FILE_BYTES),
        "conftest": InventoryFile(tests_dir / "conftest.py", MAX_CODE_FILE_BYTES),
    }
    directories: dict[str, tuple[Path, Path]] = {
        "runtime": (py_dir, root),
        "anchor": (root, root),
        "deps_inventory": (root, root),
        "deps_dir": (root / "deps", root),
        "repo_tests": (tests_dir, root),
    }
    if include_controller_roles:
        files["controller"] = InventoryFile(tests_dir / "installed_controller_e2e_harness.py", MAX_CODE_FILE_BYTES)
        files["installed_package"] = InventoryFile(tests_dir / "installed_package.py", MAX_CODE_FILE_BYTES)
        files["launch_authorization"] = InventoryFile(tests_dir / "launch_authorization.py", MAX_CODE_FILE_BYTES)
        files["experimental_pipe_server"] = InventoryFile(
            tests_dir / "experimental_pipe_server.py", MAX_CODE_FILE_BYTES
        )
        files["controller_launcher_channel"] = InventoryFile(
            tests_dir / "controller_launcher_channel.py", MAX_CODE_FILE_BYTES
        )
        files["journal"] = InventoryFile(ctrl_dir / "launch_journal.sqlite", MAX_CODE_FILE_BYTES)
        directories["controller"] = (tests_dir, root)
        directories["journal"] = (ctrl_dir, root)
    return files, directories


def build_child_install_config(package_root: Path) -> dict[str, Any]:
    """Serializa a configuração de medição consumida por installed_bootstrap_entry.py."""
    root = Path(os.path.abspath(package_root))
    files, directories = build_package_file_and_dir_specs(root, include_controller_roles=False)
    return {
        "schema_version": CHILD_INSTALL_CONFIG_SCHEMA,
        "package_root": str(root),
        "manifest_path": str(root / "child_manifest.json"),
        "anchor_path": str(root / "anchor.data"),
        "runtime_dir": str(root / "py"),
        "repo_tests_dir": str(root / "repo" / "tests"),
        "deps_dir": str(root / "deps"),
        "journal_probe_path": str(root / "ctrl" / "launch_journal.sqlite"),
        "files": {
            role: {"path": str(spec.path), "max_bytes": spec.max_bytes}
            for role, spec in sorted(files.items())
        },
        "directories": {
            role: {"path": str(path), "stop_at": str(stop_at)}
            for role, (path, stop_at) in sorted(directories.items())
        },
    }


def build_controller_install_config(package_root: Path) -> dict[str, Any]:
    """Serializa a configuração de medição pré-import consumida pelo controlador."""
    root = Path(os.path.abspath(package_root))
    files, directories = build_package_file_and_dir_specs(root, include_controller_roles=True)
    return {
        "schema_version": CONTROLLER_INSTALL_CONFIG_SCHEMA,
        "package_root": str(root),
        "manifest_path": str(root / "controller_manifest.json"),
        "anchor_path": str(root / "anchor.data"),
        "runtime_dir": str(root / "py"),
        "repo_tests_dir": str(root / "repo" / "tests"),
        "deps_dir": str(root / "deps"),
        "journal_probe_path": None,
        "files": {
            role: {"path": str(spec.path), "max_bytes": spec.max_bytes}
            for role, spec in sorted(files.items())
        },
        "directories": {
            role: {"path": str(path), "stop_at": str(stop_at)}
            for role, (path, stop_at) in sorted(directories.items())
        },
    }


def _sign_manifest_bytes(
    *,
    anchor_bytes: bytes,
    measured_inventory_bytes: bytes,
    sign_provisioner: Callable[[bytes], bytes],
) -> bytes:
    payload = {
        "schema_version": _MANIFEST_SCHEMA,
        "operational_anchor_sha256": sha256(anchor_bytes).hexdigest(),
        "inventory_sha256": sha256(measured_inventory_bytes).hexdigest(),
    }
    signature = _b64u(sign_provisioner(_MANIFEST_DOMAIN + _canonical_json_bytes(payload)))
    return _canonical_json_bytes({"payload": payload, "signature": signature})


def sign_package_manifests(
    *,
    package_root: Path,
    anchor_bytes: bytes,
    sign_provisioner: Callable[[bytes], bytes],
) -> dict[str, str]:
    """Gera inventários recursivos completos (py/, repo/tests/, deps/) e assina os manifestos.

    As ACLs dos arquivos/diretórios já devem estar aplicadas antes da chamada para que
    owner_and_dacl_sddl reflita a proteção final durante o uso.
    """
    root = Path(os.path.abspath(package_root))
    (root / "anchor.data").write_bytes(anchor_bytes)
    runtime_inv_bytes = build_tree_inventory(
        root / "py", schema_version=RUNTIME_TREE_INVENTORY_SCHEMA, label="runtime_inventory"
    )
    (root / "runtime_inventory.json").write_bytes(runtime_inv_bytes)
    repo_tests_inv_bytes = build_tree_inventory(
        root / "repo" / "tests", schema_version=REPO_TESTS_TREE_INVENTORY_SCHEMA, label="repo_tests_inventory"
    )
    (root / "repo_tests_inventory.json").write_bytes(repo_tests_inv_bytes)
    deps_inv_bytes = build_site_packages_inventory(root / "deps")
    (root / "deps_inventory.json").write_bytes(deps_inv_bytes)

    (root / "child_install_config.json").write_bytes(_canonical_json_bytes(build_child_install_config(root)))
    (root / "controller_install_config.json").write_bytes(
        _canonical_json_bytes(build_controller_install_config(root))
    )

    ctrl_files, ctrl_dirs = build_package_file_and_dir_specs(root, include_controller_roles=True)
    ctrl_inv_bytes = measure_installation(ctrl_files, ctrl_dirs)
    ctrl_manifest_bytes = _sign_manifest_bytes(
        anchor_bytes=anchor_bytes,
        measured_inventory_bytes=ctrl_inv_bytes,
        sign_provisioner=sign_provisioner,
    )
    (root / "controller_manifest.json").write_bytes(ctrl_manifest_bytes)

    child_files, child_dirs = build_package_file_and_dir_specs(root, include_controller_roles=False)
    child_inv_bytes = measure_installation(child_files, child_dirs)
    child_manifest_bytes = _sign_manifest_bytes(
        anchor_bytes=anchor_bytes,
        measured_inventory_bytes=child_inv_bytes,
        sign_provisioner=sign_provisioner,
    )
    (root / "child_manifest.json").write_bytes(child_manifest_bytes)

    return {
        "anchor_sha256": sha256(anchor_bytes).hexdigest(),
        "runtime_inventory_sha256": sha256(runtime_inv_bytes).hexdigest(),
        "repo_tests_inventory_sha256": sha256(repo_tests_inv_bytes).hexdigest(),
        "deps_inventory_sha256": sha256(deps_inv_bytes).hexdigest(),
        "controller_inventory_sha256": sha256(ctrl_inv_bytes).hexdigest(),
        "controller_manifest_sha256": sha256(ctrl_manifest_bytes).hexdigest(),
        "child_inventory_sha256": sha256(child_inv_bytes).hexdigest(),
        "child_manifest_sha256": sha256(child_manifest_bytes).hexdigest(),
    }


def verify_controller_installed_package(
    package_root: Path,
    *,
    provisioner_public_key: str | None = None,
    verify_current_runtime: bool = True,
) -> tuple[dict[str, Any], int]:
    """Mede ao vivo todos os artefatos reais do controlador, valida HKLM/manifesto e árvores."""
    root = Path(os.path.abspath(package_root))
    files, directories = build_package_file_and_dir_specs(root, include_controller_roles=True)
    manifest_path = root / "controller_manifest.json"
    anchor_path = root / "anchor.data"

    if provisioner_public_key is None:
        anchor = read_measured_installed_anchor(
            manifest_path=manifest_path,
            anchor_path=anchor_path,
            files=files,
            directories=directories,
        )
    else:
        measured = measure_installation(files, directories)
        anchor = load_manifest_bound_operational_anchor(
            manifest_path.read_bytes(),
            provisioner_public_key=provisioner_public_key,
            operational_anchor_bytes=anchor_path.read_bytes(),
            measured_inventory_bytes=measured,
        )

    if verify_current_runtime:
        cur_st = Path(sys.executable).resolve().lstat()
        rt_st = files["runtime"].path.resolve().lstat()
        if (int(cur_st.st_dev), int(cur_st.st_ino)) != (int(rt_st.st_dev), int(rt_st.st_ino)):
            raise BootstrapValidationError(
                "INTERPRETER_IDENTITY_MISMATCH",
                "Interpretador em execução diverge do runtime autenticado pelo manifesto.",
            )

    verify_tree_inventory(
        root / "py",
        (root / "runtime_inventory.json").read_bytes(),
        schema_version=RUNTIME_TREE_INVENTORY_SCHEMA,
        label="runtime_inventory",
    )
    verify_tree_inventory(
        root / "repo" / "tests",
        (root / "repo_tests_inventory.json").read_bytes(),
        schema_version=REPO_TESTS_TREE_INVENTORY_SCHEMA,
        label="repo_tests_inventory",
    )
    deps_count = verify_site_packages_inventory(root / "deps", (root / "deps_inventory.json").read_bytes())
    return anchor, deps_count


def read_provisioner_public_key_safe() -> str:
    """Atalho explícito para leitura da raiz instalada em HKLM 64-bit."""
    return read_machine_provisioner_public_key()
