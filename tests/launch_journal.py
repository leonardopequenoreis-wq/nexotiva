# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diário local do controlador de ensaio. A proteção do diretório é responsabilidade do provisionador."""

import re
import sqlite3
import stat
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID


class LaunchJournal:
    """Mantém reservas e transições terminais em um banco previamente provisionado."""

    def __init__(self, path: Path, *, timeout: float = 2.0):
        self._path = path.absolute()
        self._identity = self._inspect_file()
        self._timeout = timeout

    @classmethod
    def provision(cls, path: Path) -> "LaunchJournal":
        with path.open("xb"):
            pass
        journal = cls(path)
        with journal._transaction() as conn:
            conn.execute("""
                CREATE TABLE launches (
                    launch_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL CHECK (state IN ('reserved', 'consumed', 'invalidated')),
                    digest TEXT,
                    pid INTEGER,
                    creation_time INTEGER
                ) STRICT
                """)
        return journal

    def _inspect_file(self) -> tuple[int, int]:
        try:
            info = self._path.lstat()
        except OSError as exc:
            raise sqlite3.OperationalError("Arquivo do diário indisponível.") from exc
        attributes = getattr(info, "st_file_attributes", 0)
        if (
            not stat.S_ISREG(info.st_mode)
            or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or info.st_nlink != 1
            or not info.st_ino
        ):
            raise sqlite3.OperationalError("Identidade física do diário inválida.")
        return info.st_dev, info.st_ino

    @contextmanager
    def _connection(self, *, read_only: bool = False):
        # O provisionador protege o diretório, inclusive durante as aberturas do SQLite.
        if self._inspect_file() != self._identity:
            raise sqlite3.OperationalError("O arquivo provisionado do diário mudou.")
        mode = "ro" if read_only else "rw"
        uri = f"{self._path.as_uri()}?mode={mode}"
        with closing(sqlite3.connect(uri, uri=True, timeout=self._timeout)) as conn:
            if self._inspect_file() != self._identity:
                raise sqlite3.OperationalError("O arquivo do diário mudou durante a abertura.")
            yield conn

    @contextmanager
    def _transaction(self):
        with self._connection() as conn, conn:
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA fullfsync = ON")
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    @staticmethod
    def _check_id(launch_id: str) -> None:
        parsed = UUID(launch_id)
        if parsed.version != 4 or str(parsed) != launch_id:
            raise ValueError("launch_id deve ser UUID v4 canônico.")

    @staticmethod
    def _check_binding(digest: str, pid: int, creation_time: int) -> None:
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ValueError("Digest SHA-256 inválido.")
        if any(type(value) is not int or not 0 < value < 2**63 for value in (pid, creation_time)):
            raise ValueError("Identidade do processo inválida.")

    def reserve(self, launch_id: str) -> bool:
        self._check_id(launch_id)
        with self._transaction() as conn:
            result = conn.execute(
                "INSERT INTO launches (launch_id, state) VALUES (?, 'reserved') ON CONFLICT(launch_id) DO NOTHING",
                (launch_id,),
            )
            return result.rowcount == 1

    def consume(self, launch_id: str, digest: str, pid: int, creation_time: int) -> bool:
        self._check_id(launch_id)
        self._check_binding(digest, pid, creation_time)
        with self._transaction() as conn:
            result = conn.execute(
                """UPDATE launches SET state = 'consumed', digest = ?, pid = ?, creation_time = ?
                   WHERE launch_id = ? AND state = 'reserved'""",
                (digest, pid, creation_time, launch_id),
            )
            return result.rowcount == 1

    def invalidate_pending(self) -> int:
        """Usar na inicialização, após garantir que nenhum controlador anterior está ativo."""
        with self._transaction() as conn:
            return conn.execute("UPDATE launches SET state = 'invalidated' WHERE state = 'reserved'").rowcount

    def confirmed(self, launch_id: str, digest: str, pid: int, creation_time: int) -> bool:
        """Consulta o registro. A confirmação autenticada ao filho cabe ao controlador."""
        self._check_id(launch_id)
        self._check_binding(digest, pid, creation_time)
        with self._connection(read_only=True) as conn:
            row = conn.execute(
                """SELECT 1 FROM launches WHERE launch_id = ? AND state = 'consumed'
                   AND digest = ? AND pid = ? AND creation_time = ?""",
                (launch_id, digest, pid, creation_time),
            ).fetchone()
            return row is not None
