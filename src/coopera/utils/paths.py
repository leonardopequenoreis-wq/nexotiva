# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Utilitários para manipulação de caminhos e recursos."""

import sys
from pathlib import Path


def get_resource_path(relative_path: str) -> Path:
    """Retorna o caminho absoluto para um recurso, tratando execução local e PyInstaller.

    Quando empacotado com PyInstaller (_MEIPASS), aponta para a pasta temporária extraída.
    """
    if hasattr(sys, "_MEIPASS"):
        base_path = Path(sys._MEIPASS)  # type: ignore[attr-defined]
    else:
        # Raiz do projeto (dois níveis acima de src/coopera/utils)
        base_path = Path(__file__).resolve().parent.parent.parent.parent
    return base_path / relative_path


def get_database_path() -> Path:
    """Retorna o caminho do arquivo de banco de dados SQLite."""
    from coopera.config import config

    return config.database_path


def get_data_directory() -> Path:
    """Retorna o diretório de dados do usuário."""
    from coopera.config import config

    return config.data_dir
