# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Por que o arquivo de dados não pôde ser lido ou gravado, e o que fazer (A2 e A3, 26/12/2026).

"Tente de novo" não ajuda quem está com o disco cheio. O SQLite diz a causa num código numérico, que vale mais
que procurar palavras na mensagem em inglês. Erro de arquivo comum (``OSError``) só é explicado quando é falta
de espaço: "sem permissão" ali costuma falar da pasta escolhida para exportar, e não do arquivo de dados.
"""

import errno
import sqlite3
from enum import Enum
from pathlib import Path

_DISK_FULL_ON_WINDOWS = (39, 112)  # ERROR_HANDLE_DISK_FULL e ERROR_DISK_FULL


class StorageFailure(Enum):
    """Causa reconhecida; o valor é o texto para a pessoa."""

    FULL = (
        "Falta espaço no disco ou no pendrive. Libere espaço e tente de novo. No computador, esvaziar a Lixeira "
        "costuma ajudar."
    )
    BUSY = (
        "O arquivo de dados está sendo usado por outro programa. Espere um minuto e tente de novo. "
        "Se continuar, reinicie o computador."
    )
    NOT_OPENED = (
        "Não foi possível abrir o arquivo de dados. Outro programa (antivírus ou cópia em nuvem, por exemplo) pode "
        "estar com ele, ou falta permissão na pasta. Espere um minuto e tente de novo. Se continuar, reinicie o "
        "computador."
    )
    READ_ONLY = (
        "O arquivo de dados está protegido contra gravação ou a pasta dele não permite gravar. "
        "Peça a quem cuida do computador para liberar a gravação na pasta de dados do programa."
    )
    DISK = (
        "O disco não respondeu. Confira se há espaço livre e reinicie o computador. "
        "Se continuar, peça ajuda técnica antes de lançar qualquer coisa."
    )
    DAMAGED = (
        "O arquivo de dados deste computador está danificado. Não lance nada novo. Entre com o administrador, "
        "abra “Cópias de Segurança” e restaure a última cópia boa."
    )


_BY_CODE = {
    sqlite3.SQLITE_FULL: StorageFailure.FULL,
    sqlite3.SQLITE_BUSY: StorageFailure.BUSY,
    sqlite3.SQLITE_LOCKED: StorageFailure.BUSY,
    sqlite3.SQLITE_READONLY: StorageFailure.READ_ONLY,
    sqlite3.SQLITE_CANTOPEN: StorageFailure.NOT_OPENED,
    sqlite3.SQLITE_PERM: StorageFailure.READ_ONLY,
    sqlite3.SQLITE_IOERR: StorageFailure.DISK,
    sqlite3.SQLITE_CORRUPT: StorageFailure.DAMAGED,
    sqlite3.SQLITE_NOTADB: StorageFailure.DAMAGED,
}


def storage_failure(exc: BaseException | None) -> StorageFailure | None:
    """A causa, se for uma das conhecidas. Olha também o erro original que o SQLAlchemy embrulha."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, sqlite3.Error):
            # Os 8 bits de baixo são a família do erro; os de cima, o detalhe.
            return _BY_CODE.get(getattr(exc, "sqlite_errorcode", 0) & 0xFF)
        if isinstance(exc, OSError) and (
            exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in _DISK_FULL_ON_WINDOWS
        ):
            return StorageFailure.FULL
        original = getattr(exc, "orig", None)
        exc = original if isinstance(original, BaseException) else exc.__cause__
    return None


def storage_advice(exc: BaseException | None) -> str | None:
    """O texto da causa, ou ``None`` quando ela não é conhecida."""
    cause = storage_failure(exc)
    return cause.value if cause else None


def entry_advice(exc: BaseException | None) -> str | None:
    """Como ``storage_advice``, para quando não dá para usar o programa por dentro.

    Com dano, "entre e restaure" não funciona: o caminho é partir de uma base nova.
    """
    from coopera.config import config

    if storage_failure(exc) is StorageFailure.DAMAGED:
        return rescue_steps(config.database_path, config.app_name)
    return storage_advice(exc)


def rescue_steps(db_file: Path, app_name: str) -> str:
    """O que fazer quando o dano não deixa nem entrar: a restauração parte de uma base nova."""
    return (
        f"O arquivo de dados deste computador está danificado ou vazio, e o {app_name} não consegue usá-lo.\n\n"
        "Não apague nada. Se você já usava o programa:\n"
        f"1. Feche o {app_name} e mova este arquivo para outra pasta, com os que começam pelo mesmo nome:\n{db_file}\n"
        "2. Abra o programa de novo, aceite criar a base e cadastre um administrador.\n"
        "3. Em “Cópias de Segurança”, restaure a última cópia boa. Os usuários e as senhas voltam com ela.\n\n"
        "Se nunca chegou a usar, faça só os passos 1 e 2."
    )
