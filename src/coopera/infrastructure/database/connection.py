# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Gerenciamento de conexões, sessões e ciclo de vida SQLite com SQLAlchemy 2.0.

Implementa a abstração DatabaseManager com controle de estado de manutenção
(MaintenanceLock), bloqueio seguro de escritas e reconexão formal de produção.
"""

import ctypes
import logging
import os
import re
import sqlite3
import sys
import threading
import time
import weakref
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from enum import Enum
from pathlib import Path
from typing import IO, Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import DeclarativeBase, Session, close_all_sessions, sessionmaker

from coopera.config import config
from coopera.domain.backup_exceptions import DatabaseUnderMaintenanceError
from coopera.utils.gc_policy import collect_garbage

_logger = logging.getLogger(__name__)


def _adapt_sqlite_datetime(value: datetime) -> str:
    """Adaptador explícito ISO-8601 UTC para sqlite3 (evita DeprecationWarning Python 3.12+)."""
    if value.tzinfo is not None:
        return value.astimezone(UTC).isoformat(sep=" ")
    return value.isoformat(sep=" ")


def _adapt_sqlite_date(value: date) -> str:
    """Adaptador explícito ISO-8601 para sqlite3 date (evita DeprecationWarning Python 3.12+)."""
    return value.isoformat()


sqlite3.register_adapter(datetime, _adapt_sqlite_datetime)
sqlite3.register_adapter(date, _adapt_sqlite_date)

# Comentário de bloco /* ... */ que termina no primeiro "*/". Cada texto tem uma única leitura:
# com "/\*.*?\*/" dentro de um grupo repetido, uma sequência como "/**//**//*..." podia ser
# dividida em comentários de muitas formas, e a recusa levava tempo exponencial (ReDoS,
# CodeQL py/redos).
_SQL_BLOCK_COMMENT = r"/\*[^*]*\*+(?:[^/*][^*]*\*+)*/"
_SQL_LEADING_COMMENTS = rf"^\s*(?:--[^\n]*\n\s*|{_SQL_BLOCK_COMMENT}\s*)*"
_SQL_GAP = rf"(?:\s|--[^\n]*\n|{_SQL_BLOCK_COMMENT})+"
_DML_LEADING_PATTERN = re.compile(
    _SQL_LEADING_COMMENTS
    + r"(?:(?:INSERT|UPDATE|DELETE|REPLACE|CREATE|ALTER|DROP|BEGIN" + _SQL_GAP + r"(?:IMMEDIATE|EXCLUSIVE)"
    # R5-08 (21/12/2026): VACUUM, ATTACH e PRAGMA de escrita na forma "nome = valor". S-27 (24/12/2026): as outras
    # instruções que escrevem no arquivo, e comentário entre as palavras.
    + r"|VACUUM|ATTACH|DETACH|ANALYZE|REINDEX)\b|PRAGMA" + _SQL_GAP + r"(?:\w+\s*\.\s*)?\w+\s*=)",
    re.IGNORECASE,
)
_CTE_LEADING_PATTERN = re.compile(_SQL_LEADING_COMMENTS + r"WITH\b", re.IGNORECASE)
# Texto entre aspas simples e identificador entre aspas duplas são consumidos antes dos comentários
# que comecem depois deles: '--' dentro de "x" não esconde o resto da instrução (R5-08).
_SQL_COMMENT_OR_STRING_PATTERN = re.compile(
    rf"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|--[^\n]*|{_SQL_BLOCK_COMMENT}"
)
_CTE_WRITE_KEYWORD_PATTERN = re.compile(r"\b(INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)


def _is_write_sql_statement(statement: str) -> bool:
    """Classifica se uma instrução SQL textual (incluindo CTEs com WITH) realiza escrita.

    Cobre o DML e o DDL gerados pelo ORM, ``BEGIN IMMEDIATE/EXCLUSIVE``, ``PRAGMA nome = valor``,
    ``VACUUM`` e ``ATTACH`` (R5-08). Não cobre ``PRAGMA nome(valor)``, que o SQLite também aceita
    para alguns ajustes: o aplicativo não usa essa forma fora da conexão e da manutenção, que não
    passam por esta trava. ``BEGIN`` simples e ``SAVEPOINT`` não escrevem; a escrita que vier
    depois deles é que é classificada.
    """
    if not statement:
        return False
    if _DML_LEADING_PATTERN.match(statement):
        return True
    if _CTE_LEADING_PATTERN.match(statement):
        cleaned = _SQL_COMMENT_OR_STRING_PATTERN.sub(" ", statement)
        return bool(_CTE_WRITE_KEYWORD_PATTERN.search(cleaned))
    return False

if sys.platform == "win32":
    import msvcrt
    from ctypes import wintypes

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", ctypes.c_uint32),
            ("OffsetHigh", ctypes.c_uint32),
            ("hEvent", ctypes.c_void_p),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.LockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_OVERLAPPED),
    ]
    _kernel32.LockFileEx.restype = wintypes.BOOL
    _kernel32.UnlockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_OVERLAPPED),
    ]
    _kernel32.UnlockFileEx.restype = wintypes.BOOL

    _LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
    _LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
else:
    import fcntl


class CrossProcessDatabaseLock:
    """Lock compartilhado/exclusivo entre processos por caminho do arquivo SQLite."""

    def __init__(self, db_path: Path, *, exclusive: bool) -> None:
        canonical_db = db_path.resolve()
        self.db_path = canonical_db
        self.lock_path = canonical_db.parent / f"{canonical_db.name}.restore.lock"
        self.exclusive = exclusive
        self._file: IO[bytes] | None = None

    def try_acquire(self) -> bool:
        """Tenta adquirir o lock sem bloquear; retorna False se outro processo detiver lock incompatível."""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.lock_path, "a+b")  # noqa: SIM115 - o arquivo de trava fica aberto enquanto durar o lock
        try:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"\x00")
                fh.flush()
            fh.seek(0)
            if sys.platform == "win32":
                handle = msvcrt.get_osfhandle(fh.fileno())
                flags = _LOCKFILE_FAIL_IMMEDIATELY | (_LOCKFILE_EXCLUSIVE_LOCK if self.exclusive else 0)
                ov = _OVERLAPPED()
                ok = bool(_kernel32.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(ov)))
                if not ok:
                    fh.close()
                    return False
            else:
                op = (fcntl.LOCK_EX if self.exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB
                try:
                    fcntl.flock(fh.fileno(), op)
                except BlockingIOError:
                    fh.close()
                    return False
            self._file = fh
            return True
        except Exception:
            try:
                fh.close()
            except OSError:
                pass
            raise

    def acquire(self, *, timeout: float = 0.0, poll_interval: float = 0.02) -> None:
        """Adquire o lock ou lança DatabaseUnderMaintenanceError após o tempo limite."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if self.try_acquire():
                return
            if time.monotonic() >= deadline:
                mode = "exclusiva de manutenção" if self.exclusive else "de escrita"
                raise DatabaseUnderMaintenanceError(
                    f"Operação {mode} rejeitada: outra janela do Nexotiva mantém lock ativo sobre o banco."
                )
            time.sleep(poll_interval)

    def release(self) -> None:
        """Libera o lock do sistema operacional e fecha o handle de arquivo."""
        fh = self._file
        if fh is None:
            return
        self._file = None
        try:
            if sys.platform == "win32":
                handle = msvcrt.get_osfhandle(fh.fileno())
                ov = _OVERLAPPED()
                _kernel32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(ov))
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            try:
                fh.close()
            except OSError:
                pass


def _resolve_sqlite_file_from_url(url: str) -> Path | None:
    if not url or not url.startswith("sqlite") or ":memory:" in url:
        return None
    try:
        db_str = make_url(url).database
    except Exception:
        return None
    if not db_str or db_str == ":memory:":
        return None
    return Path(db_str)


class Base(DeclarativeBase):
    """Classe base declarativa do SQLAlchemy."""


class MaintenanceState(str, Enum):
    """Estados do ciclo de vida operacional do banco de dados."""
    NORMAL = "NORMAL"
    RESTORE_PREPARATION = "RESTORE_PREPARATION"
    RESTORING = "RESTORING"
    VALIDATING = "VALIDATING"
    ROLLING_BACK = "ROLLING_BACK"


def create_db_engine(db_url: str | None = None) -> Engine:
    """Cria e configura a engine do SQLAlchemy para SQLite.

    Aplica PRAGMA foreign_keys = ON e PRAGMA journal_mode = WAL para
    garantir integridade referencial e alta performance concorrente.
    """
    url = db_url or config.database_url
    db_file_path = _resolve_sqlite_file_from_url(url)
    engine = create_engine(
        url,
        echo=False,
        hide_parameters=True,  # a mensagem de erro não leva valores (senha resumida, CPF) para a tela nem para o log
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection: Any, connection_record: Any) -> None:
        try:
            dbapi_connection.create_function("lower", 1, lambda s: s.lower() if s is not None else None)
        except Exception:  # noqa: S110 - sem a função lower própria, o SQLite usa a nativa
            pass
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.execute("PRAGMA secure_delete=ON")
        cursor.execute("PRAGMA temp_store=MEMORY")
        # Inc 158 (S15): explícito, para não depender do padrão de compilação do SQLite; FULL
        # garante que um lançamento confirmado sobrevive a queda de energia, comum no campo.
        cursor.execute("PRAGMA synchronous=FULL")
        if ":memory:" not in url:
            cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    def _release_conn_write_guard(info: dict[str, Any]) -> None:
        lock = info.pop("coopera_conn_cross_proc_lock", None)
        if lock is not None:
            lock.release()
        if info.pop("coopera_conn_write_tracked", False):
            DatabaseManager.exit_write_operation()

    @event.listens_for(engine, "before_cursor_execute")
    def _guard_direct_dml_before_cursor_execute(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if not statement or not _is_write_sql_statement(statement):
            return
        if DatabaseManager.is_in_maintenance_internal_scope():
            return
        if DatabaseManager.is_current_thread_write_tracked():
            return
        if conn.info.get("coopera_conn_write_tracked"):
            return
        DatabaseManager.enter_write_operation()
        lock: CrossProcessDatabaseLock | None = None
        try:
            if db_file_path is not None:
                lock = CrossProcessDatabaseLock(db_file_path, exclusive=False)
                lock.acquire(timeout=0.0)
        except Exception:
            DatabaseManager.exit_write_operation()
            raise
        conn.info["coopera_conn_write_tracked"] = True
        if lock is not None:
            conn.info["coopera_conn_cross_proc_lock"] = lock

    @event.listens_for(engine, "commit")
    def _release_conn_guard_on_commit(conn: Any) -> None:
        _release_conn_write_guard(conn.info)

    @event.listens_for(engine, "rollback")
    def _release_conn_guard_on_rollback(conn: Any) -> None:
        _release_conn_write_guard(conn.info)

    @event.listens_for(engine, "checkin")
    def _release_conn_guard_on_checkin(dbapi_connection: Any, connection_record: Any) -> None:
        if connection_record is not None:
            _release_conn_write_guard(connection_record.info)

    return engine


class DatabaseManager:
    """Controlador central de ciclo de vida da engine e conexões SQLite."""

    _state: MaintenanceState = MaintenanceState.NORMAL
    _state_lock = threading.Lock()
    _maintenance_excl_lock = threading.Lock()
    _active_writes: int = 0
    _writes_cond = threading.Condition(_state_lock)
    _tls = threading.local()

    _engine: Engine | None = None
    _session_factory: sessionmaker[Session] | None = None
    _active_db_url: str | None = None
    _generation: int = 0
    _known_engines: "weakref.WeakSet[Engine]" = weakref.WeakSet()

    @classmethod
    def get_generation(cls) -> int:
        """Retorna a geração atual do ciclo de vida de conexões (incrementa em disconnect/reconnect)."""
        return cls._generation

    @classmethod
    def is_in_maintenance_internal_scope(cls) -> bool:
        return getattr(cls._tls, "maintenance_internal_depth", 0) > 0

    @classmethod
    def is_current_thread_write_tracked(cls) -> bool:
        return getattr(cls._tls, "write_depth", 0) > 0

    @classmethod
    @contextmanager
    def maintenance_internal_scope(cls) -> Generator[None, None, None]:
        """Autoriza escrita interna controlada da própria rotina de manutenção/auditoria."""
        depth = getattr(cls._tls, "maintenance_internal_depth", 0)
        cls._tls.maintenance_internal_depth = depth + 1
        try:
            yield
        finally:
            cls._tls.maintenance_internal_depth = max(0, getattr(cls._tls, "maintenance_internal_depth", 1) - 1)

    @classmethod
    @contextmanager
    def exclusive_maintenance_lock(cls, db_path: Path | None = None, *, timeout: float = 10.0) -> Generator[None, None, None]:
        """Adquire exclusão intra e interprocessos por caminho de banco para restore/migração.

        É reentrante na mesma thread para o mesmo caminho físico (por exemplo, quando
        `run_database_migrations()` invoca `alembic/env.py` no mesmo processo).
        """
        target_db = db_path or cls.get_active_db_path()
        normalized_target = str(target_db.resolve()) if target_db is not None and str(target_db) != ":memory:" else None

        held_path = getattr(cls._tls, "held_maintenance_lock_path", None)
        held_depth = getattr(cls._tls, "held_maintenance_lock_depth", 0)
        if held_depth > 0 and held_path == normalized_target:
            cls._tls.held_maintenance_lock_depth = held_depth + 1
            try:
                yield
            finally:
                cls._tls.held_maintenance_lock_depth = max(0, getattr(cls._tls, "held_maintenance_lock_depth", 1) - 1)
            return

        if not cls._maintenance_excl_lock.acquire(blocking=False):
            raise DatabaseUnderMaintenanceError(
                "Operação rejeitada: já existe uma restauração ou manutenção exclusiva em andamento neste processo."
            )
        cross_lock: CrossProcessDatabaseLock | None = None
        try:
            if target_db is not None and str(target_db) != ":memory:":
                cross_lock = CrossProcessDatabaseLock(target_db, exclusive=True)
                cross_lock.acquire(timeout=timeout)
            cls._tls.held_maintenance_lock_path = normalized_target
            cls._tls.held_maintenance_lock_depth = 1
            yield
        finally:
            cls._tls.held_maintenance_lock_depth = 0
            cls._tls.held_maintenance_lock_path = None
            if cross_lock is not None:
                cross_lock.release()
            cls._maintenance_excl_lock.release()

    @classmethod
    def get_engine(cls) -> Engine:
        """Retorna a engine ativa da aplicação (bloqueada durante substituição física em RESTORING)."""
        with cls._state_lock:
            if cls._state == MaintenanceState.RESTORING:
                raise DatabaseUnderMaintenanceError(
                    "Operação rejeitada: banco de dados em substituição física (RESTORING)."
                )
            if cls._engine is None:
                url = cls._active_db_url or config.database_url
                cls._engine = create_db_engine(url)
                cls._known_engines.add(cls._engine)
            return cls._engine

    @classmethod
    def get_session_factory(cls) -> sessionmaker[Session]:
        """Retorna a fábrica de sessões configurada."""
        if cls._session_factory is None:
            cls._session_factory = sessionmaker(
                bind=cls.get_engine(),
                autocommit=False,
                autoflush=False,
                expire_on_commit=False,
            )
        return cls._session_factory

    @classmethod
    def get_maintenance_state(cls) -> MaintenanceState:
        with cls._state_lock:
            return cls._state

    @classmethod
    def set_maintenance_state(cls, state: MaintenanceState) -> None:
        with cls._state_lock:
            cls._state = state
            cls._writes_cond.notify_all()

    @classmethod
    def committed_writes(cls) -> int:
        """Quantas transações com escrita esta thread já confirmou (ver ``application/save_watch.py``)."""
        return getattr(cls._tls, "committed_writes", 0)

    @classmethod
    def enter_write_operation(cls) -> None:
        """Registra início de uma escrita ou lança exceção se em manutenção."""
        with cls._state_lock:
            if cls._state != MaintenanceState.NORMAL:
                raise DatabaseUnderMaintenanceError(
                    f"Operação rejeitada: banco de dados em manutenção ({cls._state.value})."
                )
            cls._active_writes += 1

    @classmethod
    def exit_write_operation(cls) -> None:
        """Registra o término de uma operação de escrita."""
        with cls._state_lock:
            cls._active_writes = max(0, cls._active_writes - 1)
            if cls._active_writes == 0:
                cls._writes_cond.notify_all()

    @classmethod
    def _resolve_session_db_path(cls, session: Session) -> Path | None:
        try:
            bind = session.get_bind()
            if bind is not None and hasattr(bind, "url"):
                return _resolve_sqlite_file_from_url(str(bind.url))
        except Exception:  # noqa: S110 - sem bind resolvido, usa a URL ativa abaixo
            pass
        return _resolve_sqlite_file_from_url(cls._active_db_url or config.database_url)

    @classmethod
    def register_session_write(cls, session: Session) -> None:
        """Vincula a escrita de uma sessão SQLAlchemy ao controle de manutenção e drenagem.

        Se a sessão já estiver rastreada (por exemplo, via get_db_session ou mutação
        anterior na mesma transação raiz), não incrementa em duplicidade.
        """
        if session.info.get("coopera_maintenance_internal") or cls.is_in_maintenance_internal_scope():
            return
        session.info["coopera_has_writes"] = True
        if session.info.get("coopera_write_tracked_by_cm") or session.info.get("coopera_write_tracked_by_tx"):
            return
        cls.enter_write_operation()
        cross_lock: CrossProcessDatabaseLock | None = None
        try:
            db_path = cls._resolve_session_db_path(session)
            if db_path is not None:
                cross_lock = CrossProcessDatabaseLock(db_path, exclusive=False)
                cross_lock.acquire(timeout=0.0)
        except Exception:
            cls.exit_write_operation()
            raise
        session.info["coopera_write_tracked_by_tx"] = True
        if cross_lock is not None:
            session.info["coopera_cross_proc_lock"] = cross_lock
        cls._tls.write_depth = getattr(cls._tls, "write_depth", 0) + 1

    @classmethod
    def wait_for_active_writes_to_drain(cls, timeout: float = 10.0) -> bool:
        """Aguarda a conclusão de escritas concorrentes em voo."""
        with cls._state_lock:
            if cls._active_writes == 0:
                return True
            return cls._writes_cond.wait_for(lambda: cls._active_writes == 0, timeout=timeout)

    @classmethod
    def disconnect(cls) -> None:
        """Fecha conexões do pool, encerra sessões ativas e descarta todas as engines conhecidas."""
        with cls._state_lock:
            cls._generation += 1
            close_all_sessions()
            engines_to_dispose: list[Engine] = list(cls._known_engines)
            if cls._engine is not None and cls._engine not in engines_to_dispose:
                engines_to_dispose.append(cls._engine)
            for eng in engines_to_dispose:
                try:
                    eng.dispose(close=True)
                except Exception:  # noqa: S110 - descarte de engine de melhor esforço no encerramento
                    pass
            # As engines antigas seguem conhecidas enquanto alguém as usa (é um WeakSet): repositório que
            # recebeu a sessão de outro continua preso à engine anterior e a reabre. Esquecê-la deixava o
            # arquivo aberto e a segunda restauração falhava com "Acesso negado" no Windows (22/12/2026).
            cls._engine = None
            cls._session_factory = None
        # Fora do lock: a coleta pode ser feita pela thread principal (R5-01), e um finalizador
        # que precisasse de ``_state_lock`` esperaria pela thread que pediu a coleta.
        collect_garbage()

    @classmethod
    def close_for_shutdown(cls, drain_timeout: float = 5.0) -> bool:
        """Fecha o banco ao sair do aplicativo, gravando o WAL no arquivo principal (U0, Inc 222).

        Sem isto o processo terminava com conexões abertas e tudo o que foi lançado na sessão ficava
        só no ``coopera.db-wal``: uma cópia manual apenas do ``coopera.db`` abria vazia.
        Espera as escritas em andamento, executa ``PRAGMA wal_checkpoint(TRUNCATE)`` e descarta as
        engines. Em manutenção (restauração em curso) não faz nada e devolve ``False``.

        Returns:
            ``True`` quando o checkpoint terminou sem leitor bloqueando (coluna ``busy`` = 0).
        """
        with cls._state_lock:
            if cls._state != MaintenanceState.NORMAL:
                return False
            engine = cls._engine
        if not cls.wait_for_active_writes_to_drain(timeout=drain_timeout):
            _logger.warning("Encerramento: escritas ainda em andamento após %.1fs; fechando assim mesmo.", drain_timeout)
        checkpointed = False
        if engine is not None and engine.url.get_backend_name() == "sqlite":
            try:
                close_all_sessions()
                with engine.connect() as conn:
                    row = conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                checkpointed = row is not None and int(row[0]) == 0
            except Exception:
                _logger.exception("Encerramento: falha ao gravar o WAL no arquivo principal.")
        cls.disconnect()
        if engine is not None and not checkpointed:
            _logger.warning("Encerramento: o checkpoint do WAL não foi concluído.")
        return checkpointed

    @classmethod
    def reconnect(cls, custom_url: str | None = None) -> Engine:
        """Reconstrói a engine e o session factory de produção de forma limpa."""
        with cls._state_lock:
            cls._generation += 1
            if custom_url is not None:
                cls._active_db_url = custom_url
            if cls._engine is not None:
                cls._engine.dispose(close=True)
            url = cls._active_db_url or config.database_url
            cls._engine = create_db_engine(url)
            cls._known_engines.add(cls._engine)
            cls._session_factory = sessionmaker(
                bind=cls._engine,
                autocommit=False,
                autoflush=False,
                expire_on_commit=False,
            )
            return cls._engine

    @classmethod
    def get_active_db_path(cls) -> Path:
        """Retorna o caminho do banco de dados ativo em disco."""
        url = cls._active_db_url or config.database_url
        resolved = _resolve_sqlite_file_from_url(url)
        if resolved is not None:
            return resolved
        return config.database_path

    @classmethod
    def create_raw_connection(cls, db_path: str | None = None) -> sqlite3.Connection:
        """Cria conexão direta via driver sqlite3 para backup, PRAGMAs e inspeção."""
        path = db_path or str(cls.get_active_db_path())
        conn = sqlite3.connect(path, timeout=30.0)
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA secure_delete=ON;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        return conn


# Funções de compatibilidade para código existente
def get_engine() -> Engine:
    return DatabaseManager.get_engine()


def get_session_factory() -> sessionmaker[Session]:
    return DatabaseManager.get_session_factory()


def reset_engine_for_testing(custom_url: str | None = None) -> Engine:
    """Função de conveniência delegada a DatabaseManager.reconnect."""
    return DatabaseManager.reconnect(custom_url)


@event.listens_for(Session, "before_flush")
def _track_orm_session_write_before_flush(session: Session, flush_context: Any, instances: Any) -> None:
    """Registra qualquer escrita ORM na barreira de manutenção e drenagem do restore."""
    if session.info.get("coopera_maintenance_internal") or DatabaseManager.is_in_maintenance_internal_scope():
        return
    if session.new or session.dirty or session.deleted:
        DatabaseManager.register_session_write(session)


@event.listens_for(Session, "do_orm_execute")
def _track_core_dml_in_session_execute(orm_execute_state: Any) -> None:
    """Registra DML direto (UPDATE/DELETE/INSERT Core ou SQL textual) executado via Session.execute."""
    session = orm_execute_state.session
    if session.info.get("coopera_maintenance_internal") or DatabaseManager.is_in_maintenance_internal_scope():
        return
    is_dml = bool(
        getattr(orm_execute_state, "is_insert", False)
        or getattr(orm_execute_state, "is_update", False)
        or getattr(orm_execute_state, "is_delete", False)
    )
    if not is_dml:
        stmt = getattr(orm_execute_state, "statement", None)
        stmt_text = getattr(stmt, "text", None)
        if isinstance(stmt_text, str) and _is_write_sql_statement(stmt_text):
            is_dml = True
    if is_dml:
        DatabaseManager.register_session_write(session)


@event.listens_for(Session, "after_commit")
def _count_committed_write(session: Session) -> None:
    """Conta a transação raiz confirmada que gravou algo (ponto de salvamento não conta)."""
    if session.info.get("coopera_has_writes") and not session.in_nested_transaction():
        DatabaseManager._tls.committed_writes = DatabaseManager.committed_writes() + 1


@event.listens_for(Session, "after_transaction_end")
def _release_session_write_on_root_tx_end(session: Session, transaction: Any) -> None:
    """Libera o contador e o lock interprocessos ao encerrar a transação raiz (commit, rollback ou close)."""
    if getattr(transaction, "parent", None) is None:
        session.info.pop("coopera_has_writes", None)
        cross_lock = session.info.pop("coopera_cross_proc_lock", None)
        if cross_lock is not None:
            cross_lock.release()
        if session.info.pop("coopera_write_tracked_by_tx", False):
            DatabaseManager._tls.write_depth = max(0, getattr(DatabaseManager._tls, "write_depth", 1) - 1)
            DatabaseManager.exit_write_operation()


@contextmanager
def get_db_session() -> Generator[Session, None, None]:
    """Context manager para fornecer uma sessão do banco com commit/rollback automático."""
    DatabaseManager.enter_write_operation()
    cross_lock: CrossProcessDatabaseLock | None = None
    db_path = _resolve_sqlite_file_from_url(DatabaseManager._active_db_url or config.database_url)
    try:
        if db_path is not None:
            cross_lock = CrossProcessDatabaseLock(db_path, exclusive=False)
            cross_lock.acquire(timeout=0.0)
    except Exception:
        DatabaseManager.exit_write_operation()
        raise

    DatabaseManager._tls.write_depth = getattr(DatabaseManager._tls, "write_depth", 0) + 1
    factory = DatabaseManager.get_session_factory()
    session = factory()
    session.info["coopera_write_tracked_by_cm"] = True
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.info.pop("coopera_write_tracked_by_cm", None)
        session.close()
        DatabaseManager._tls.write_depth = max(0, getattr(DatabaseManager._tls, "write_depth", 1) - 1)
        if cross_lock is not None:
            cross_lock.release()
        DatabaseManager.exit_write_operation()


def init_db(engine: Engine | None = None) -> None:
    """Inicializa as tabelas do banco de dados a partir dos modelos declarativos."""
    from coopera.infrastructure.database import models  # noqa: F401

    target_engine = engine or DatabaseManager.get_engine()
    Base.metadata.create_all(bind=target_engine)
