# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de gerenciamento e verificação do ciclo de vida de esquema do banco de dados (Alembic).

Garante que o Alembic seja a autoridade exclusiva de esquema em produção.
O startup da aplicação realiza uma verificação estritamente READ-ONLY (schema gate),
falhando de modo seguro (fail-closed) sem efetuar migrações automáticas nem create_all().
"""

import logging
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine
from sqlalchemy.engine.url import make_url

from coopera.config import config
from coopera.domain.exceptions import DatabaseSchemaCompatibilityError, DataFileError
from coopera.utils.storage_failure import StorageFailure, rescue_steps, storage_failure

logger = logging.getLogger(__name__)


def get_expected_schema_revision() -> str:
    """Retorna a revisão Alembic esperada pela versão atual do binário da aplicação."""
    return config.schema_version


def resolve_sqlite_path_from_url(db_url: str) -> Path | None:
    """Converte URL SQLAlchemy sqlite:/// em Path físico preservando caracteres como '#'."""
    if not db_url.startswith("sqlite"):
        return None
    if ":memory:" in db_url:
        return None

    parsed = make_url(db_url)
    if not parsed.database or parsed.database == ":memory:":
        return None
    return Path(parsed.database)


def database_file_exists(db_url: str | None = None) -> bool:
    """Verifica se o arquivo físico SQLite já existe em disco (distingue 1ª instalação de erro de leitura)."""
    if db_url is None:
        return config.database_path.exists()
    db_file = resolve_sqlite_path_from_url(db_url)
    if db_file is None:
        return True
    return db_file.exists()


def get_current_schema_revision(
    engine: Engine | None = None,
    db_url: str | None = None,
) -> str | None:
    """Inspeciona a tabela alembic_version de modo estritamente read-only.

    Retorna o version_num da revisão atual ou None caso a tabela/banco não existam.
    """
    if db_url is None and engine is None:
        db_file: Path | None = config.database_path
        target_url = config.database_url
    else:
        target_url = db_url or str(engine.url)  # type: ignore[union-attr]
        db_file = resolve_sqlite_path_from_url(target_url)

    if db_file is not None and not db_file.exists():
        return None

    # Conexão direta SQLite estritamente read-only com URI escapada (suporta '#' no caminho)
    try:
        if db_file is not None:
            conn = sqlite3.connect(f"{db_file.resolve().as_uri()}?mode=ro", uri=True)
        else:
            conn = sqlite3.connect(target_url.replace("sqlite:///", ""))

        with closing(conn):  # num banco sem a tabela, a conexão ficava aberta e prendia o arquivo
            row = conn.execute("SELECT version_num FROM alembic_version LIMIT 1;").fetchone()
        return row[0] if row else None
    except Exception:
        return None


def check_database_schema_compatibility(
    engine: Engine | None = None,
    db_url: str | None = None,
) -> None:
    """Portão de compatibilidade de esquema na inicialização (Read-Only Schema Gate).

    Verifica se a revisão corrente no banco corresponde exatamente à revisão esperada.
    Se o banco não estiver inicializado ou estiver em versão incompatível, levanta
    DatabaseSchemaCompatibilityError fail-closed sem aplicar mutações nem create_all().
    """
    current_rev = get_current_schema_revision(engine=engine, db_url=db_url)
    expected_rev = get_expected_schema_revision()

    if current_rev is None:
        _refuse_unreadable_file(config.database_path if engine is None and db_url is None else
                                resolve_sqlite_path_from_url(db_url or str(engine.url)))  # type: ignore[union-attr]
    if current_rev != expected_rev:
        raise DatabaseSchemaCompatibilityError(
            f"Incompatibilidade de esquema do banco de dados detectada.\n"
            f"Revisão atual no banco: '{current_rev}'\n"
            f"Revisão requerida pela aplicação: '{expected_rev}'\n"
            "O início da aplicação foi abortado para preservar a integridade dos dados.\n\n"
            "Como proceder:\n"
            f"1. Guarde uma cópia de segurança do banco atual e encerre todas as janelas do {config.app_name}.\n"
            f"2. Execute {config.app_name}.exe --migrate para atualizar a estrutura da base de dados.\n"
            f"3. Após a conclusão sem erros, abra o {config.app_name} novamente."
        )


def _refuse_unreadable_file(db_file: Path | None) -> None:
    """Arquivo ilegível não é "versão incompatível": mandar rodar ``--migrate`` ali não resolve (A2)."""
    if db_file is None or not db_file.exists():
        return
    try:
        with closing(sqlite3.connect(f"{db_file.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            if conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                conn.execute("SELECT count(*) FROM alembic_version").fetchone()
                return
        cause = StorageFailure.DAMAGED  # abriu, mas não tem tabela nenhuma: arquivo vazio
    except sqlite3.Error as exc:
        logger.warning("O arquivo de dados não pôde ser lido: %s", exc)
        found = storage_failure(exc)
        if found is None:  # tem tabelas, mas não a de versão: é a base antiga, e a orientação é migrar
            return
        cause = found
    if cause is not StorageFailure.DAMAGED:
        raise DataFileError(cause.value, damaged=False)
    raise DataFileError(rescue_steps(db_file, config.app_name), damaged=True)


def data_file_is_damaged(db_file: Path | None = None) -> bool:
    """Confere a estrutura do arquivo, só em leitura. Levou 0,2 s numa base de 66 MB."""
    target = db_file or config.database_path
    try:
        with closing(sqlite3.connect(f"{target.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            row = conn.execute("PRAGMA quick_check(1);").fetchone()
        if row and row[0] == "ok":
            return False
        logger.error("O arquivo de dados está danificado: %s", row)
        return True
    except sqlite3.Error as exc:
        logger.warning("A conferência do arquivo de dados não terminou: %s", exc)
        return storage_failure(exc) is StorageFailure.DAMAGED


def resolve_alembic_paths() -> tuple[Path, Path]:
    """Resolve os caminhos de alembic.ini e migrations/ em modo desenvolvimento e PyInstaller."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        bundle_dir = Path(meipass) if meipass else Path(sys.executable).resolve().parent
        alembic_ini_path = bundle_dir / "alembic.ini"
        migrations_dir = bundle_dir / "coopera" / "infrastructure" / "database" / "migrations"
    else:
        root_dir = Path(__file__).resolve().parent.parent.parent.parent.parent
        alembic_ini_path = root_dir / "alembic.ini"
        migrations_dir = root_dir / "src" / "coopera" / "infrastructure" / "database" / "migrations"

    if not alembic_ini_path.is_file():
        raise FileNotFoundError(f"Arquivo alembic.ini não encontrado em '{alembic_ini_path}'.")
    if not migrations_dir.is_dir():
        raise FileNotFoundError(f"Diretório de migrações Alembic não encontrado em '{migrations_dir}'.")
    return alembic_ini_path, migrations_dir


def get_alembic_config(db_url: str | None = None) -> Config:
    """Monta a configuração do Alembic apontando para o alembic.ini e o banco alvo."""
    alembic_ini_path, migrations_dir = resolve_alembic_paths()

    cfg = Config(str(alembic_ini_path))
    # ConfigParser exige %% quando o caminho contém um sinal de porcentagem literal. O Alembic põe a pasta
    # do ini em "here" sem esse cuidado, e a migração lê a seção inteira.
    cfg.file_config.defaults()["here"] = alembic_ini_path.absolute().parent.as_posix().replace("%", "%%")
    cfg.set_main_option("path_separator", "os")
    cfg.set_main_option("script_location", str(migrations_dir).replace("%", "%%"))
    target_url = db_url or config.database_url
    cfg.set_main_option("sqlalchemy.url", target_url.replace("%", "%%"))
    return cfg


def run_database_migrations(
    target_revision: str | None = None,
    db_url: str | None = None,
) -> tuple[str | None, str]:
    """Ponto de entrada explícito de manutenção para execução de migrações via Alembic.

    Executa o upgrade para a revisão indicada (ou 'head') e retorna
    (revisao_anterior, nova_revisao).
    """
    target_url = db_url or config.database_url
    db_file = config.database_path if db_url is None else resolve_sqlite_path_from_url(target_url)
    alembic_cfg = get_alembic_config(db_url=target_url)

    from contextlib import nullcontext

    from coopera.infrastructure.database.connection import DatabaseManager

    lock_cm = (
        DatabaseManager.exclusive_maintenance_lock(db_file, timeout=10.0)
        if db_file is not None
        else nullcontext()
    )
    with lock_cm:
        prev_rev = get_current_schema_revision(db_url=target_url)
        rev_to_apply = target_revision or "head"

        command.upgrade(alembic_cfg, rev_to_apply)

        new_rev = get_current_schema_revision(db_url=target_url)
        if new_rev is None:
            raise DatabaseSchemaCompatibilityError(
                "Migração concluída mas alembic_version não foi localizada."
            )

        return prev_rev, new_rev
