# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Sonda descartável de abertura para escrita no diário do controlador."""

import ctypes
from dataclasses import dataclass
from pathlib import Path

from tests.bootstrap_context import INVALID_HANDLE_VALUE, _win32_kernel32
from tests.controller_provisioning_identity import ProvisioningIdentities


@dataclass(frozen=True)
class JournalObservation:
    pid: int
    user_sid: str
    elevated: bool
    appcontainer: bool
    appcontainer_sid: str | None
    status: int
    access_results: dict[str, int] | None = None
    operation_results: dict[str, int] | None = None


def probe_journal_write(path: Path) -> int:
    """Solicita FILE_WRITE_DATA em arquivo existente, sem gravar ou criar."""
    kernel = _win32_kernel32()
    handle = kernel.CreateFileW(str(path), 0x0002, 7, None, 3, 0x00200000, None)
    if not handle or handle == INVALID_HANDLE_VALUE:
        return ctypes.get_last_error()
    kernel.CloseHandle(handle)
    return 0



def probe_journal_access(path: Path) -> dict[str, int]:
    """Solicita os direitos de alteração e substituição sem modificar os alvos."""
    rights = {
        "file_write": (path, 0x2, False),
        "file_delete": (path, 0x10000, False),
        "file_write_dacl": (path, 0x40000, False),
        "directory_add_file": (path.parent, 0x2, True),
        "directory_delete_child": (path.parent, 0x40, True),
        "directory_delete": (path.parent, 0x10000, True),
        "directory_write_dacl": (path.parent, 0x40000, True),
    }
    kernel = _win32_kernel32()
    results = {}
    for name, (target, access, directory) in rights.items():
        flags = 0x00200000 | (0x02000000 if directory else 0)
        handle = kernel.CreateFileW(str(target), access, 7, None, 3, flags, None)
        if not handle or handle == INVALID_HANDLE_VALUE:
            results[name] = ctypes.get_last_error()
        else:
            kernel.CloseHandle(handle)
            results[name] = 0
    return results


def verify_journal_observations(
    identities: ProvisioningIdentities,
    expected_appcontainer_sid: str,
    owner: JournalObservation,
    launcher: JournalObservation,
    child: JournalObservation,
) -> None:
    """Aceita controle positivo e recusas explícitas das duas outras identidades."""
    if not expected_appcontainer_sid.startswith("S-1-15-2-"):
        raise ValueError("SID AppContainer inválido.")
    if any(type(item.pid) is not int or item.pid <= 0 for item in (owner, launcher, child)):
        raise ValueError("PID inválido.")
    if len({owner.pid, launcher.pid, child.pid}) != 3:
        raise ValueError("A prova exige três processos distintos.")
    identities.require_key_owner(owner.user_sid, elevated=owner.elevated, appcontainer=owner.appcontainer)
    if owner.appcontainer_sid is not None or owner.status != 0:
        raise ValueError("Controle positivo falhou.")
    for item, confined in ((launcher, False), (child, True)):
        if (
            item.user_sid != identities.launcher_sid
            or item.elevated is not False
            or item.appcontainer is not confined
            or item.appcontainer_sid != (expected_appcontainer_sid if confined else None)
            or item.status != 5
        ):
            raise ValueError("Identidade ou recusa de escrita não comprovada.")



def collect_journal_observations(identities, expected_appcontainer_sid, owner_session, observe_launcher, observe_child):
    """Coleta as três observações durante a sessão protegida do controlador."""
    with owner_session as (journal_path, owner):
        launcher = observe_launcher(journal_path)
        child = observe_child(journal_path)
        verify_journal_observations(identities, expected_appcontainer_sid, owner, launcher, child)
    expected = {"file_write", "file_delete", "file_write_dacl", "directory_add_file",
                "directory_delete_child", "directory_delete", "directory_write_dacl"}
    for item, status in ((owner, 0), (launcher, 5), (child, 5)):
        if item.access_results is not None:
            if set(item.access_results) != expected or any(value != status for value in item.access_results.values()):
                raise ValueError("Matriz de acesso divergente.")
    return owner, launcher, child



def build_journal_probe_command(python: Path, repo: Path, journal: Path, report: Path, *, provision: bool = False, operations_root: Path | None = None) -> list[str]:
    """Prepara execução isolada da sonda com caminhos absolutos."""
    if not all(path.is_absolute() for path in (python, repo, journal, report)):
        raise ValueError("A sonda exige caminhos absolutos.")
    if operations_root is not None and not operations_root.is_absolute():
        raise ValueError("A raiz sacrificial exige caminho absoluto.")
    return [
        str(python), "-I", "-S", "-B", "-c",
        "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
        "runpy.run_module('tests.controller_journal_probe',run_name='__main__')",
        str(repo), "--journal", str(journal), "--report", str(report),
        *(["--provision"] if provision else []),
        *(["--operations-root", str(operations_root)] if operations_root is not None else []),
    ]


def main() -> int:
    import argparse
    import json
    import os
    from dataclasses import asdict

    from tests.controller_provisioning_identity import read_current_windows_identity

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--provision", action="store_true")
    parser.add_argument("--operations-root", type=Path)
    args = parser.parse_args()
    sid, elevated, appcontainer, package_sid = read_current_windows_identity()
    if args.provision:
        from tests.launch_journal import LaunchJournal

        LaunchJournal.provision(args.journal)
    operation_results = None
    if args.operations_root is not None:
        from tests.controller_journal_operations import (
            prepare_sacrificial_operations,
            run_sacrificial_operations,
        )

        if args.provision:
            if args.operations_root != args.journal.parent / "operations-owner":
                raise ValueError("Raiz sacrificial do controlador inválida.")
            for role in ("owner", "launcher", "child"):
                directory = args.journal.parent / f"operations-{role}"
                directory.mkdir()
                prepare_sacrificial_operations(directory)
        operation_results = run_sacrificial_operations(args.operations_root)
    observation = JournalObservation(
        os.getpid(), sid, elevated, appcontainer, package_sid, probe_journal_write(args.journal),
        probe_journal_access(args.journal), operation_results,
    )
    with args.report.open("x", encoding="utf-8") as report:
        json.dump(asdict(observation), report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
