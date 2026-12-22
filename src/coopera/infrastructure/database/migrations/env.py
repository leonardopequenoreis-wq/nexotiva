# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import sys
from contextlib import nullcontext
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

# Adiciona o diretório src ao path se necessário
src_dir = Path(__file__).resolve().parent.parent.parent.parent.parent
if str(src_dir) not in sys.path:
    sys.path.insert(0, str(src_dir))

from coopera.config import config
from coopera.infrastructure.database import models  # noqa: F401
from coopera.infrastructure.database.connection import (
    Base,
    DatabaseManager,
    _resolve_sqlite_file_from_url,
)

alembic_config = context.config

if alembic_config.config_file_name is not None:
    # X01 (Inc 166): o padrão disable_existing_loggers=True desligava todos os loggers do
    # Nexotiva já criados, calando o log técnico depois de migrar dentro do aplicativo.
    fileConfig(alembic_config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def get_url() -> str:
    """Obtém a URL do banco a partir da configuração do Alembic ou da aplicação.

    Prioridade:
    1. Se alembic_config possui sqlalchemy.url explicitamente configurado e diferente do
       placeholder estático padrão ('sqlite:///data/coopera.db'), utiliza essa URL diretamente.
    2. Caso contrário, utiliza a URL configurada da aplicação (config.database_url).
    """
    custom_url = alembic_config.get_main_option("sqlalchemy.url")
    if custom_url and custom_url != "sqlite:///data/coopera.db" and custom_url.strip() != "":
        return custom_url
    return config.database_url


def run_migrations_offline() -> None:
    """Executa migrações em modo offline."""
    url = get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,  # Essencial para SQLite
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Executa migrações em modo online sob lock exclusivo de manutenção por banco."""
    url = get_url()
    configuration = alembic_config.get_section(alembic_config.config_ini_section) or {}
    configuration["sqlalchemy.url"] = url

    db_file = _resolve_sqlite_file_from_url(url)
    lock_cm = (
        DatabaseManager.exclusive_maintenance_lock(db_file, timeout=10.0)
        if db_file is not None
        else nullcontext()
    )

    with lock_cm:
        connectable = engine_from_config(
            configuration,
            prefix="sqlalchemy.",
            poolclass=pool.NullPool,
        )

        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                render_as_batch=True,  # Essencial para SQLite
            )

            with context.begin_transaction():
                context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
