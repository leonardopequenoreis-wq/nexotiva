# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 166 — achados da 2ª auditoria independente de v0.9.4-seg.164.1 e da comparação (12/12/2026).

* N03 (segundo agente): a restauração aceitava uma cópia com operadores e nenhum Administrador
  ativo. No início seguinte o Nexotiva acusava "Inconsistência Administrativa" e travava o login,
  sem caminho pela tela para restaurar outra cópia. Agora a cópia é recusada na inspeção e de
  novo na cópia temporária já migrada, antes de qualquer troca. Base sem nenhum operador continua
  aceita (o assistente de primeira instalação cria o administrador).
* N06 (segundo agente): metadado da cooperativa ou das contagens com tipo errado quebrava a tela de
  confirmação. Agora o validador recusa o manifesto com mensagem de arquivo inválido.
* X01 (comparação): o ``env.py`` do Alembic chamava ``fileConfig`` com o padrão
  ``disable_existing_loggers=True`` e desligava todos os loggers ``coopera`` já criados, calando o
  log técnico depois da primeira instalação ou de restaurar uma cópia antiga.
Bases sintéticas.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from coopera.application.dtos import UserCreateDTO
from coopera.application.restore_coordinator import RestoreCoordinator
from coopera.application.session_context import SessionContext
from coopera.domain.backup_exceptions import IncompatibleSchemaError, InvalidBackupArchiveError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.backup.validator import (
    CURRENT_BACKUP_FORMAT_VERSION,
    CURRENT_SCHEMA_VERSION,
    BackupValidator,
)

ADMIN_PASSWORD = "senha-admin-166-12345"


@pytest.fixture
def real_admin(auth_service, user_service):
    auth_service.bootstrap_first_admin(full_name="Admin 166", username="admin.166", password=ADMIN_PASSWORD)
    auth_service.login(username="admin.166", password=ADMIN_PASSWORD)
    with SessionContext.system_scope():
        user_service.create_user(
            UserCreateDTO(
                username="operador.166", full_name="Operador 166", password="senha-oper-166-12345",
                role=UserRole.TECNICO,
            )
        )
    auth_service.login(username="admin.166", password=ADMIN_PASSWORD)


@pytest.fixture
def verified(monkeypatch):
    monkeypatch.setattr(RestoreCoordinator, "verify_backup_origin", staticmethod(lambda _m: True))


def _set_admins_active(db_path, active: bool) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("UPDATE users SET is_active = ? WHERE role = ?", (1 if active else 0, UserRole.ADMINISTRADOR.value))
        conn.commit()


def _active_admins(db_path) -> int:
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM users WHERE role = ? AND is_active = 1 AND deleted_at IS NULL",
            (UserRole.ADMINISTRADOR.value,),
        ).fetchone()[0]


@pytest.fixture
def copy_without_admin(real_admin, backup_service, restore_coordinator, tmp_path) -> Path:
    """Cópia com 1 técnico ativo e o único administrador desativado; a base atual segue normal."""
    db = restore_coordinator._active_db_path
    _set_admins_active(db, False)
    with SessionContext.system_scope():  # a sessão do admin desativado não valeria para gerar a cópia
        path = Path(backup_service.create_backup(destination_dir=tmp_path / "bkp").file_path)
    _set_admins_active(db, True)
    return path


# --- N03: cópia sem administrador ativo ------------------------------------------------------


def test_inspection_refuses_a_copy_without_an_active_administrator(copy_without_admin, restore_coordinator):
    with pytest.raises(InvalidBackupArchiveError, match="nenhum Administrador ativo"):
        restore_coordinator.inspect_restore_candidate(copy_without_admin)


def test_restore_refuses_a_copy_without_an_active_administrator_and_keeps_the_base(
    copy_without_admin, verified, restore_coordinator
):
    db = restore_coordinator._active_db_path
    with closing(sqlite3.connect(db)) as conn:
        users_before = conn.execute("SELECT id, is_active FROM users ORDER BY id").fetchall()
    with pytest.raises(InvalidBackupArchiveError, match="Nada foi restaurado"):
        restore_coordinator.restore_backup(copy_without_admin)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT id, is_active FROM users ORDER BY id").fetchall() == users_before
    assert _active_admins(db) == 1


def test_restore_with_an_active_administrator_still_works(real_admin, verified, backup_service, restore_coordinator, tmp_path):
    path = Path(backup_service.create_backup(destination_dir=tmp_path / "bkp").file_path)
    assert restore_coordinator.inspect_restore_candidate(path).accounts.backup_active_admins == 1
    assert restore_coordinator.restore_backup(path).success is True


def test_copy_of_a_base_without_any_operator_is_still_accepted(
    real_admin, verified, backup_service, restore_coordinator, tmp_path
):
    """Base sem nenhum operador abre o assistente de primeira instalação: não trava ninguém."""
    db = restore_coordinator._active_db_path
    with closing(sqlite3.connect(db)) as conn:
        saved = conn.execute("SELECT * FROM users").fetchall()
        conn.execute("DELETE FROM users")
        conn.commit()
    with SessionContext.system_scope():
        path = Path(backup_service.create_backup(destination_dir=tmp_path / "bkp").file_path)
    with closing(sqlite3.connect(db)) as conn:
        placeholders = ",".join("?" * len(saved[0]))
        conn.executemany(f"INSERT INTO users VALUES ({placeholders})", saved)
        conn.commit()
    candidate = restore_coordinator.inspect_restore_candidate(path)
    assert candidate.accounts.backup_active_users == 0
    assert restore_coordinator.restore_backup(path).success is True


def test_administrator_rule_is_the_same_as_the_login_rule(tmp_path):
    """Inativo ou excluído não conta; só a base sem nenhum operador é aceita sem administrador."""
    from coopera.application.restore_coordinator import _refuse_copy_without_active_admin

    db = tmp_path / "regra.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE users (id TEXT, role TEXT, is_active INTEGER, deleted_at TEXT)")
        conn.commit()
        _refuse_copy_without_active_admin(db)  # vazia: aceita
        conn.execute("INSERT INTO users VALUES ('a', 'ADMINISTRADOR', 1, '2026-12-01')")  # excluído
        conn.execute("INSERT INTO users VALUES ('b', 'ADMINISTRADOR', 0, NULL)")  # inativo
        conn.execute("INSERT INTO users VALUES ('c', 'TECNICO', 1, NULL)")
        conn.commit()
        with pytest.raises(InvalidBackupArchiveError):
            _refuse_copy_without_active_admin(db)
        conn.execute("INSERT INTO users VALUES ('d', 'ADMINISTRADOR', 1, NULL)")
        conn.commit()
    _refuse_copy_without_active_admin(db)


def test_unreadable_users_table_is_refused_not_assumed_safe(tmp_path):
    from coopera.application.restore_coordinator import _refuse_copy_without_active_admin

    db = tmp_path / "sem_tabela.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE outra (x INTEGER)")
        conn.commit()
    with pytest.raises(InvalidBackupArchiveError):
        _refuse_copy_without_active_admin(db)


# --- N06: tipos do manifesto ------------------------------------------------------------------


def _manifest(**extra) -> dict:
    data = {
        "backup_format_version": CURRENT_BACKUP_FORMAT_VERSION,
        "schema_version": CURRENT_SCHEMA_VERSION,
        "database": {"sha256": "0" * 64, "counts": {"members": 1}},
        "cooperative": {"trade_name": "Coop Sintética"},
    }
    data.update(extra)
    return data


def test_manifest_with_valid_or_missing_optional_parts_is_accepted():
    BackupValidator.validate_metadata(_manifest())
    BackupValidator.validate_metadata(_manifest(database={"sha256": "0" * 64}))
    data = _manifest()
    del data["cooperative"]
    BackupValidator.validate_metadata(data)


@pytest.mark.parametrize(
    "extra",
    [
        {"cooperative": "Coop em texto"},
        {"cooperative": ["lista"]},
        {"database": {"sha256": "0" * 64, "counts": "texto"}},
        {"database": {"sha256": "0" * 64, "counts": [1, 2]}},
    ],
)
def test_manifest_with_wrong_types_is_refused_as_invalid(extra):
    with pytest.raises(IncompatibleSchemaError, match="formato inválido"):
        BackupValidator.validate_metadata(_manifest(**extra))


# --- X01: a migração não desliga o log do Nexotiva --------------------------------------------


def test_migration_does_not_disable_existing_coopera_loggers(tmp_path):
    from coopera.infrastructure.database.migration_service import run_database_migrations

    probe = logging.getLogger("coopera.inc166.sonda")
    root_app = logging.getLogger("coopera")
    probe.disabled = False
    root_app.disabled = False
    run_database_migrations(db_url=f"sqlite:///{(tmp_path / 'migrada.db').as_posix()}")
    assert probe.disabled is False
    assert root_app.disabled is False


def test_alembic_env_keeps_existing_loggers_when_configuring_logging():
    env = Path(__file__).resolve().parents[2] / "src/coopera/infrastructure/database/migrations/env.py"
    text = env.read_text(encoding="utf-8")
    assert "fileConfig(alembic_config.config_file_name, disable_existing_loggers=False)" in text
