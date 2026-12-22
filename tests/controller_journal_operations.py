# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Operações reais limitadas a alvos sacrificiais de uma prova descartável."""

import ctypes
import os
from ctypes import wintypes as wt
from pathlib import Path

from tests.bootstrap_context import INVALID_HANDLE_VALUE, _check_chain_no_reparse, _win32_kernel32


def prepare_sacrificial_operations(root: Path) -> None:
    """Prepara uma pasta exclusiva, vazia e previamente criada pelo controlador."""
    root = root.absolute()
    _check_chain_no_reparse(root)
    if any(root.iterdir()):
        raise FileExistsError("A pasta sacrificial deve estar vazia.")
    for name in ("write.bin", "delete.bin", "replace.bin"):
        with (root / name).open("xb") as file:
            file.write(b"original")
    with (root / "replacement.bin").open("xb") as file:
        file.write(b"replacement")
    (root / "directory").mkdir()


def run_sacrificial_operations(root: Path) -> dict[str, int]:
    """Exercita alvos da raiz sacrificial cujos ancestrais o controlador validou."""
    root = root.absolute()
    _check_chain_no_reparse(root, stop_at=root)
    targets = [root / name for name in (
        "write.bin", "delete.bin", "replace.bin", "replacement.bin", "directory",
    )]
    for target in targets:
        _check_chain_no_reparse(target, stop_at=root)

    def write() -> None:
        kernel = _win32_kernel32()
        kernel.WriteFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
        kernel.WriteFile.restype = wt.BOOL
        kernel.SetEndOfFile.argtypes = [wt.HANDLE]
        kernel.SetEndOfFile.restype = wt.BOOL
        handle = kernel.CreateFileW(str(root / "write.bin"), 0x2, 7, None, 3, 0x00200000, None)
        if not handle or handle == INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            written = wt.DWORD()
            if not kernel.WriteFile(handle, b"changed", 7, ctypes.byref(written), None):
                raise ctypes.WinError(ctypes.get_last_error())
            if written.value != 7:
                raise OSError("Escrita sacrificial parcial.")
            if not kernel.SetEndOfFile(handle):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.CloseHandle(handle)

    operations = {
        "write": write,
        "delete": (root / "delete.bin").unlink,
        "replace": lambda: os.replace(root / "replacement.bin", root / "replace.bin"),
        "rename_directory": lambda: (root / "directory").rename(root / "renamed"),
    }
    results = {}
    for name, operation in operations.items():
        try:
            operation()
        except OSError as exc:
            results[name] = exc.winerror
        else:
            results[name] = 0
    return results


def snapshot_sacrificial_targets(root: Path) -> dict[str, tuple[int, int, str | None]]:
    """Registra identidades e conteúdo dos alvos preparados antes dos observadores."""
    from hashlib import sha256

    _check_chain_no_reparse(root)
    result = {}
    for path in sorted(root.rglob("*")):
        _check_chain_no_reparse(path)
        info = path.stat()
        digest = sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        result[str(path.relative_to(root))] = (info.st_dev, info.st_ino, digest)
    return result


def verify_operation_results(owner, launcher, child) -> None:
    """Exige sucesso no controle positivo e acesso negado em cada tentativa."""
    operations = {"write", "delete", "replace", "rename_directory"}
    for result, expected in ((owner, 0), (launcher, 5), (child, 5)):
        if (not isinstance(result, dict) or set(result) != operations
                or any(type(value) is not int or value != expected for value in result.values())):
            raise ValueError("Operações sacrificiais inconclusivas ou divergentes.")
