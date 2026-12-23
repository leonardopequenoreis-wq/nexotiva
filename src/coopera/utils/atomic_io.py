# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Utilitário de criação atômica de arquivos temporários imune ao laço infinito de mkstemp no Windows.

No Windows, ``tempfile.mkstemp`` repete indefinidamente quando o diretório possui ACL que nega
criação de arquivos (ex.: raiz de ``C:\\``, ``Program Files`` ou pastas com ``deny WD``) mas
``os.access(..., os.W_OK)`` ainda retorna ``True``. Esta função usa ``os.open(..., O_CREAT|O_EXCL)``
com limite estrito de tentativas apenas para ``FileExistsError``, falhando imediatamente em pt-BR
na primeira ocorrência de ``PermissionError``.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from coopera.domain.exceptions import ValidationError


def safe_create_temp_file(
    directory: str | Path,
    *,
    prefix: str = ".tmp_",
    suffix: str = ".tmp",
    max_attempts: int = 32,
) -> tuple[int, str]:
    """Cria um arquivo temporário exclusivo em ``directory`` sem risco de loop infinito.

    Retorna ``(fd, path_str)`` com o mesmo contrato de ``tempfile.mkstemp``.
    """
    target_dir = Path(directory)
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY

    for _ in range(max(1, max_attempts)):
        candidate = target_dir / f"{prefix}{secrets.token_hex(8)}{suffix}"
        try:
            fd = os.open(str(candidate), flags, 0o600)
            return fd, str(candidate)
        except FileExistsError:
            continue
        except PermissionError as exc:
            raise PermissionError(
                f"Sem permissão para criar arquivo na pasta de destino '{target_dir}'. "
                "Escolha outra pasta com permissão de gravação (ex.: Documentos ou Área de Trabalho)."
            ) from exc

    raise FileExistsError(
        f"Não foi possível alocar arquivo temporário exclusivo em '{target_dir}' após {max_attempts} tentativas."
    )


def replace_export_file(tmp_name: str | Path, target: Path) -> None:
    """Troca o arquivo exportado pelo novo; aberto em outro programa, diz à pessoa o que fazer (C14).

    O Windows recusa a troca com "[WinError 5] Acesso negado" e o nome do temporário, que não ajudam.
    """
    try:
        os.replace(tmp_name, target)
    except PermissionError as exc:
        program = "no leitor de PDF" if target.suffix.lower() == ".pdf" else "no Excel"
        raise ValidationError(
            f'O arquivo "{target.name}" parece estar aberto em outro programa. '
            f"Feche o arquivo {program} e tente de novo, ou salve com outro nome."
        ) from exc
