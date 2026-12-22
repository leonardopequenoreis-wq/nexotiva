# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Medição nativa do inventário de arquivos protegidos da B0.1-R."""

import ctypes
import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from tests.bootstrap_context import (
    _BY_HANDLE_FILE_INFORMATION,
    INVALID_HANDLE_VALUE,
    BootstrapValidationError,
    Win32SingleHandleReader,
    _canonical_json_bytes,
    _check_chain_no_reparse,
    _read_owner_and_dacl_sddl,
    _win32_kernel32,
)


@dataclass(frozen=True)
class InventoryFile:
    path: Path
    max_bytes: int


def measure_provisioned_files(files: Mapping[str, InventoryFile]) -> bytes:
    """Mede arquivos da configuração confiável e retorna JSON canônico.

    A identidade física e o digest vêm do mesmo handle. O provisionamento
    precisa manter os arquivos protegidos durante o uso após a medição.
    """
    if not files:
        raise BootstrapValidationError("INVALID_INVENTORY", "Inventário de arquivos vazio.")
    reader = Win32SingleHandleReader()
    identities: set[tuple[int, int]] = set()
    entries = {}
    for role, file in sorted(files.items()):
        if not role.strip() or type(file.max_bytes) is not int or file.max_bytes <= 0:
            raise BootstrapValidationError("INVALID_INVENTORY", "Papel ou limite de leitura inválido.")
        measured = reader.read_verified_bounded_file(
            str(file.path),
            max_bytes=file.max_bytes,
            label=role,
            purpose="ANCORA",
            lexical_error_code="INVALID_INVENTORY_PATH",
            include_security=True,
            metadata_only=role == "journal",
        )
        identity = (measured.st_dev, measured.st_ino)
        if not measured.st_ino or identity in identities:
            raise BootstrapValidationError("INVALID_INVENTORY", "Identidade física indisponível ou repetida.")
        identities.add(identity)
        entries[role] = {
            "path": measured.canonical_path,
            "volume_serial": measured.st_dev,
            "file_id": measured.st_ino,
            "owner_and_dacl_sddl": measured.owner_and_dacl_sddl,
        }
        if role != "journal":
            entries[role]["sha256"] = sha256(measured.raw_bytes).hexdigest()
    return _canonical_json_bytes({"schema_version": "coopera.b01r.file_inventory.v3", "files": entries})



def measure_directory_chain(path: Path, *, stop_at: Path) -> bytes:
    """Mede cada diretório entre stop_at e path, incluindo os dois extremos."""
    path = Path(os.path.abspath(path))
    root = Path(os.path.abspath(stop_at))
    if path != root and root not in path.parents:
        raise BootstrapValidationError("INVALID_INVENTORY_PATH", "Raiz fora da cadeia solicitada.")
    chain = list(reversed([path, *path.parents[:path.parents.index(root) + 1]])) if path != root else [root]
    reader = Win32SingleHandleReader()
    kernel = _win32_kernel32()
    entries = []
    for directory in chain:
        _check_chain_no_reparse(directory)
        try:
            before = directory.lstat()
        except OSError as exc:
            raise BootstrapValidationError("MISSING_RESOURCE", "Diretório indisponível.") from exc
        handle = kernel.CreateFileW(str(directory), 0x20000, 1, None, 3, 0x02200000, None)
        if not handle or handle == INVALID_HANDLE_VALUE:
            raise BootstrapValidationError("OPEN_HANDLE_FAILED", "Falha ao abrir diretório.")
        try:
            info = _BY_HANDLE_FILE_INFORMATION()
            if not kernel.GetFileInformationByHandle(handle, ctypes.byref(info)):
                raise BootstrapValidationError("HANDLE_INSPECTION_FAILED", "Falha ao inspecionar diretório.")
            identity = (int(info.dwVolumeSerialNumber), (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow))
            if (not stat.S_ISDIR(before.st_mode) or not info.dwFileAttributes & 0x10
                    or info.dwFileAttributes & 0x400 or not identity[1]
                    or identity[1] != int(before.st_ino)):
                raise BootstrapValidationError("INVALID_INVENTORY_PATH", "Diretório trocado ou inválido.")
            final_path = reader._verify_final_path_by_handle(
                k32=kernel, os_handle=handle, canonical_str=str(directory), label="diretório",
            )
            descriptor = _read_owner_and_dacl_sddl(handle)
            after = directory.lstat()
            if (int(before.st_dev), identity[1]) != (int(after.st_dev), int(after.st_ino)):
                raise BootstrapValidationError("TOCTOU_REPLACEMENT_DETECTED", "Diretório substituído.")
            entries.append({"path": final_path, "volume_serial": identity[0],
                            "file_id": identity[1], "owner_and_dacl_sddl": descriptor})
        finally:
            kernel.CloseHandle(handle)
    return _canonical_json_bytes({"schema_version": "coopera.b01r.directory_inventory.v1", "directories": entries})


def measure_installation(
    files: Mapping[str, InventoryFile],
    directories: Mapping[str, tuple[Path, Path]],
) -> bytes:
    """Compõe medições nativas conforme os papéis da configuração confiável."""
    if not directories:
        raise BootstrapValidationError("INVALID_INVENTORY", "Inventário de diretórios vazio.")
    directory_entries = {}
    for role, (path, root) in sorted(directories.items()):
        if not role.strip():
            raise BootstrapValidationError("INVALID_INVENTORY", "Papel do diretório inválido.")
        directory_entries[role] = json.loads(measure_directory_chain(path, stop_at=root))
    return _canonical_json_bytes({
        "schema_version": "coopera.b01r.installation_inventory.v1",
        "files": json.loads(measure_provisioned_files(files)),
        "directory_chains": directory_entries,
    })
