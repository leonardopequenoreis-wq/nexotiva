# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Resolução segura da pasta inicial de exportação (Documentos do usuário no Windows — V-04)."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QStandardPaths


def _is_writable_dir(candidate: Path) -> bool:
    try:
        return candidate.exists() and candidate.is_dir() and os.access(candidate, os.W_OK)
    except OSError:
        return False


def get_default_export_dir() -> Path:
    """Retorna a pasta Documentos configurada no sistema, com fallback seguro se indisponível."""
    candidates: list[Path] = []

    docs_loc = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    if docs_loc:
        candidates.append(Path(docs_loc))

    try:
        home = Path.home()
        candidates.append(home / "Documents")
        candidates.append(home)
    except (OSError, RuntimeError):
        pass

    temp_loc = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.TempLocation)
    if temp_loc:
        candidates.append(Path(temp_loc))

    for candidate in candidates:
        if _is_writable_dir(candidate):
            return candidate

    return Path.cwd()


def default_export_path(filename: str) -> str:
    """Combina a pasta inicial de exportação com o nome sugerido, preservando extensão."""
    clean_name = Path(filename).name if filename else ""
    base_dir = get_default_export_dir()
    if not clean_name:
        return str(base_dir)
    return str(base_dir / clean_name)
