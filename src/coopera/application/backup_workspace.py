# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Pastas de trabalho das cópias de segurança e a limpeza das que uma queda deixou para trás (25/12/2026).

Durante uma cópia ou restauração, a base inteira fica sem cifra numa pasta temporária. No fim ela some
sozinha; se o programa cai no meio, ficava no disco para sempre, mesmo para quem usa cópia com frase-senha.

Cada pasta leva uma trava do sistema operacional. Enquanto quem a criou está vivo, outra janela não mexe
nela; se ele cai, o sistema solta a trava, e a próxima abertura do programa apaga a pasta.
"""

import logging
import re
import shutil
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from coopera.infrastructure.database.connection import CrossProcessDatabaseLock

logger = logging.getLogger(__name__)

_IN_USE = "em-uso"
# Só nomes que o próprio programa cria: o sufixo é o que ``tempfile`` e ``safe_create_temp_file`` geram.
_WORK_FOLDER = re.compile(r"coopera_(?:bkp|rst|insp|enc)_[a-z0-9_]{8}")
# Base inteira ao lado da ativa: a que ia entrar na restauração, ou a que ia voltar quando ela falhou.
_STAGED_BASE = re.compile(r"(?:coopera\.restore\.|\.rollback_)[0-9a-f]{32}\.tmp(?:-wal|-shm|-journal)?")
_UNFINISHED_COPY = re.compile(r"\.coopera_bkp_[0-9a-f]{16}\.tmp")
_STARTING = 5  # segundos entre criar a pasta e travá-la, com folga
_ABANDONED = 3600  # sem trava (versões anteriores, arquivos avulsos): nenhuma cópia leva uma hora


@contextmanager
def work_folder(prefix: str) -> Iterator[Path]:
    """Pasta temporária própria, travada enquanto estiver em uso e apagada no fim.

    Se ela não puder ser apagada (antivírus lendo um arquivo, por exemplo), a próxima abertura apaga.
    ``TemporaryDirectory`` transformava isso em erro, e a cópia já pronta era dada como não feita.
    """
    folder = Path(tempfile.mkdtemp(prefix=prefix))
    lock = CrossProcessDatabaseLock(folder / _IN_USE, exclusive=True)
    try:
        lock.acquire()
        yield folder
    finally:
        lock.release()
        _remove(folder)


def remove_interrupted_work(active_db: Path, *folders: Path) -> int:
    """Apaga o que cópias e restaurações interrompidas deixaram. Nunca impede o programa de abrir.

    ``folders`` são as pastas de destino das cópias. Devolve quantas sobras saíram.
    """
    removed = 0
    for folder in _entries(_temporary_folder(), _WORK_FOLDER):
        if folder.is_dir() and not folder.is_symlink() and _abandoned_folder(folder):
            removed += _remove(folder)
    if active_db.is_file():
        removed += _remove_old_files(active_db.parent, _STAGED_BASE)
    for target in folders:
        removed += remove_unfinished_copies(target)
    if removed:
        logger.warning("Sobras de cópia ou restauração interrompida apagadas: %d.", removed)
    return removed


def remove_unfinished_copies(folder: Path) -> int:
    """Apaga cópias que ficaram pela metade no destino (pasta padrão ou pendrive)."""
    return _remove_old_files(folder, _UNFINISHED_COPY)


def _temporary_folder() -> Path | None:
    try:
        return Path(tempfile.gettempdir())
    except OSError:  # o computador não tem pasta temporária que aceite escrita
        logger.warning("Sem pasta temporária: as sobras de cópia não foram procuradas.")
        return None


def _entries(folder: Path | None, name: re.Pattern[str]) -> list[Path]:
    if folder is None:
        return []
    try:
        return [entry for entry in folder.iterdir() if name.fullmatch(entry.name)]
    except OSError:
        return []


def _age(path: Path) -> float:
    """Segundos entre a última mudança e agora; zero se não der para saber, para nada recente ser apagado.

    Sem sinal: uma data no futuro é relógio que estava adiantado e foi acertado, e não coisa recente.
    """
    try:
        info = path.stat()
    except OSError:
        return 0.0
    return abs(time.time() - max(info.st_mtime, info.st_ctime))


def _abandoned_folder(folder: Path) -> bool:
    lock = CrossProcessDatabaseLock(folder / _IN_USE, exclusive=True)
    if not lock.lock_path.is_file():
        return _age(folder) > _ABANDONED
    if _age(lock.lock_path) <= _STARTING:
        return False
    try:
        free = lock.try_acquire()
    except OSError:
        return False
    lock.release()
    return free


def _remove_old_files(folder: Path, name: re.Pattern[str]) -> int:
    return sum(_remove(entry) for entry in _entries(folder, name) if entry.is_file() and _age(entry) > _ABANDONED)


def _remove(path: Path) -> bool:
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)  # apaga o que der, mesmo que um arquivo esteja preso
    else:
        with suppress(OSError):
            path.unlink()
    if path.exists():
        logger.warning("Uma pasta ou arquivo de cópia não pôde ser apagado agora; fica para a próxima abertura.")
        return False
    return True
