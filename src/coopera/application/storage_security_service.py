# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diagnóstico de proteção da pasta de dados para o Administrador (S09, Inc 163).

Decisão do responsável pelo produto em 12/12/2026 ("Restringir novas + avisar"): o Nexotiva não muda
permissões de pastas que já existem; só avisa o Administrador quando a pasta de dados (ou a do banco)
está liberada para outros grupos, num pen drive, na rede ou num disco sem permissões por usuário.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from coopera.application.dtos import StorageExposureDTO
from coopera.application.session_context import SessionContext
from coopera.config import config
from coopera.domain.value_objects import Permission
from coopera.utils.private_storage import describe_exposure

# N04/N07 (Inc 170): subpastas e o próprio arquivo do banco podem ter permissão diferente da pasta.
_SENSITIVE_CHILDREN = ("backups", "logs", "sync", "keystore", "recovery")


def _default_locations() -> list[Path]:
    data_dir = Path(config.paths.data_dir)
    database = Path(config.paths.database_path)
    locations = [data_dir, database.parent, *(data_dir / name for name in _SENSITIVE_CHILDREN), database]
    unique: list[Path] = []
    for location in locations:
        # C-06 (Inc 177): o caminho configurado é inspecionado como está. Resolvê-lo antes apagava a
        # junção ou o link, e o aviso de atalho nunca chegava ao Administrador. O destino real entra
        # logo depois, para a permissão de lá também ser conferida.
        for candidate in (Path(os.path.abspath(location)), Path(location).resolve()):
            if candidate not in unique:
                unique.append(candidate)
    return unique


class StorageSecurityService:
    """Aponta riscos de exposição das pastas onde o Nexotiva guarda dados."""

    def __init__(
        self,
        locations: Callable[[], list[Path]] = _default_locations,
        inspector: Callable[[Path], list[str]] = describe_exposure,
    ) -> None:
        self._locations = locations
        self._inspector = inspector

    def check_data_locations(self) -> list[StorageExposureDTO]:
        """Lista as pastas com problema; vazia quando todas estão protegidas. Só para Administrador."""
        SessionContext.require_permission(Permission.USER_MANAGE)
        findings: list[StorageExposureDTO] = []
        seen: dict[Path, list[str]] = {}
        for location in self._locations():
            if not location.exists():
                continue
            problems = list(self._inspector(location))
            seen[location] = problems
            # Inc 170: o que a pasta de cima já mostrou não se repete em cada subpasta ou arquivo.
            inherited = {problem for parent in location.parents for problem in seen.get(parent, ())}
            new = [problem for problem in problems if problem not in inherited]
            if new:
                findings.append(StorageExposureDTO(path=str(location), problems=new))
        return findings
