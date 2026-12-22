# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de validação do sistema de migrações com Alembic."""

import os
import sqlite3
import tempfile
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from coopera.infrastructure.database.connection import create_db_engine


def test_alembic_upgrade_creates_all_tables():
    """Testa se a execução das migrações Alembic cria todas as 7 tabelas esperadas."""
    fd, temp_db = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db_path = Path(temp_db)

    prev_db_path = os.environ.get("COOPERA_DB_PATH")
    try:
        os.environ["COOPERA_DB_PATH"] = str(db_path)

        # Configura o Alembic
        root_dir = Path(__file__).resolve().parent.parent.parent
        alembic_ini_path = root_dir / "alembic.ini"
        alembic_cfg = Config(str(alembic_ini_path))
        alembic_cfg.set_main_option(
            "script_location",
            str(root_dir / "src" / "coopera" / "infrastructure" / "database" / "migrations"),
        )
        alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")

        # Executa upgrade head
        command.upgrade(alembic_cfg, "head")

        # Inspeciona tabelas criadas
        engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
        inspector = inspect(engine)
        table_names = set(inspector.get_table_names())

        expected_tables = {
            "cooperatives",
            "members",
            "products",
            "financial_categories",
            "financial_transactions",
            "users",
            "audit_logs",
            "alembic_version",
            "sync_events",
            "sync_sequence_counters",
        }

        assert expected_tables.issubset(table_names), f"Faltam tabelas: {expected_tables - table_names}"

        # Verifica colunas da tabela members
        member_cols = {c["name"] for c in inspector.get_columns("members")}
        assert "id" in member_cols
        assert "name" in member_cols
        assert "cpf" in member_cols
        assert "is_active" in member_cols
        assert "sync_status" in member_cols

        engine.dispose()

    finally:
        if prev_db_path is None:
            os.environ.pop("COOPERA_DB_PATH", None)
        else:
            os.environ["COOPERA_DB_PATH"] = prev_db_path
        if db_path.exists():
            try:
                db_path.unlink()
            except PermissionError:
                pass


def test_migration_005_preserves_legacy_users(tmp_path: Path):
    """Garante que usuários preexistentes na 004 sobrevivem intactos às migrações 005 e 006."""
    db_path = tmp_path / "legacy_users_test.db"
    root_dir = Path(__file__).resolve().parent.parent.parent
    alembic_ini_path = root_dir / "alembic.ini"

    cfg = Config(str(alembic_ini_path))
    cfg.set_main_option(
        "script_location",
        str(root_dir / "src" / "coopera" / "infrastructure" / "database" / "migrations"),
    )
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")

    # 1. Cria esquema inicial na revisão 004
    command.upgrade(cfg, "004_production_costs")

    # 2. Insere usuários legados válidos
    u1_id = str(uuid.uuid4())
    u2_id = str(uuid.uuid4())
    u3_id = str(uuid.uuid4())

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()

    cur.execute(
        """
        INSERT INTO users (id, created_at, updated_at, deleted_at, version, device_id, sync_status, username, full_name, role, password_hash, is_active)
        VALUES (?, '2026-09-20 10:00:00', '2026-09-20 10:00:00', NULL, 1, 'dev-1', 'LOCAL_ONLY', 'admin_legacy', 'Admin Legado', 'ADMINISTRADOR', 'hash_admin_scrypt_999', 1)
        """,
        (u1_id,),
    )
    cur.execute(
        """
        INSERT INTO users (id, created_at, updated_at, deleted_at, version, device_id, sync_status, username, full_name, role, password_hash, is_active)
        VALUES (?, '2026-09-20 10:05:00', '2026-09-20 10:05:00', NULL, 1, 'dev-1', 'LOCAL_ONLY', 'tecnico_rural', 'Tecnico Rural', 'TECNICO', 'hash_tec_legacy_888', 1)
        """,
        (u2_id,),
    )
    cur.execute(
        """
        INSERT INTO users (id, created_at, updated_at, deleted_at, version, device_id, sync_status, username, full_name, role, password_hash, is_active)
        VALUES (?, '2026-09-20 10:10:00', '2026-09-20 10:10:00', NULL, 1, 'dev-1', 'LOCAL_ONLY', 'consulta_inativo', 'Consulta Inativo', 'CONSULTA', 'hash_cons_legacy_777', 0)
        """,
        (u3_id,),
    )
    conn.commit()
    conn.close()

    # 3. Executa migração 004 -> 005
    command.upgrade(cfg, "005_users_and_access_control")

    conn = sqlite3.connect(db_path.as_posix())
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM users ORDER BY username")
    rows = cur.fetchall()
    conn.close()

    assert len(rows) == 3

    user_map = {r["username"]: r for r in rows}

    # Validações Admin
    admin_row = user_map["admin_legacy"]
    assert admin_row["id"] == u1_id
    assert admin_row["full_name"] == "Admin Legado"
    assert admin_row["role"] == "ADMINISTRADOR"
    assert admin_row["password_hash"] == "hash_admin_scrypt_999"
    assert admin_row["is_active"] in (1, True)
    assert admin_row["must_change_password"] in (0, False, "0")
    assert admin_row["last_login_at"] is None

    # Validações Técnico
    tec_row = user_map["tecnico_rural"]
    assert tec_row["id"] == u2_id
    assert tec_row["full_name"] == "Tecnico Rural"
    assert tec_row["role"] == "TECNICO"
    assert tec_row["password_hash"] == "hash_tec_legacy_888"
    assert tec_row["is_active"] in (1, True)
    assert tec_row["must_change_password"] in (0, False, "0")
    assert tec_row["last_login_at"] is None

    # Validações Consulta Inativo
    cons_row = user_map["consulta_inativo"]
    assert cons_row["id"] == u3_id
    assert cons_row["full_name"] == "Consulta Inativo"
    assert cons_row["role"] == "CONSULTA"
    assert cons_row["password_hash"] == "hash_cons_legacy_777"
    assert cons_row["is_active"] in (0, False)
    assert cons_row["must_change_password"] in (0, False, "0")
    assert cons_row["last_login_at"] is None

    # 4. Executa migração 005 -> 006 e confirma preservação contínua
    command.upgrade(cfg, "006_sync_tracking")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute("SELECT count(*) FROM users")
    count_006 = cur.fetchone()[0]
    conn.close()

    assert count_006 == 3


def test_migration_005_rejects_case_insensitive_username_collision(tmp_path: Path):
    """Garante que a migration 005 detecta defensivamente colisões case-insensitive e aborta."""
    db_path = tmp_path / "collision_users_test.db"
    root_dir = Path(__file__).resolve().parent.parent.parent
    alembic_ini_path = root_dir / "alembic.ini"

    cfg = Config(str(alembic_ini_path))
    cfg.set_main_option(
        "script_location",
        str(root_dir / "src" / "coopera" / "infrastructure" / "database" / "migrations"),
    )
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")

    # 1. Cria esquema na revisão 004
    command.upgrade(cfg, "004_production_costs")

    # 2. Insere dois registros conflitantes permitidos pelo esquema 004 (unicidade BINARY)
    u1_id = str(uuid.uuid4())
    u2_id = str(uuid.uuid4())

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO users (id, created_at, updated_at, deleted_at, version, device_id, sync_status, username, full_name, role, password_hash, is_active)
        VALUES (?, '2026-09-20 10:00:00', '2026-09-20 10:00:00', NULL, 1, 'dev-1', 'LOCAL_ONLY', 'Operador', 'Operador Maiusculo', 'ADMINISTRADOR', 'hash_op_1', 1)
        """,
        (u1_id,),
    )
    cur.execute(
        """
        INSERT INTO users (id, created_at, updated_at, deleted_at, version, device_id, sync_status, username, full_name, role, password_hash, is_active)
        VALUES (?, '2026-09-20 10:05:00', '2026-09-20 10:05:00', NULL, 1, 'dev-1', 'LOCAL_ONLY', 'operador', 'operador Minusculo', 'TECNICO', 'hash_op_2', 1)
        """,
        (u2_id,),
    )
    conn.commit()
    conn.close()

    # 3. Tenta upgrade para 005; deve falhar com RuntimeError claro indicando duplicatas
    with pytest.raises(RuntimeError, match="Inconsistência detectada: existem usernames duplicados"):
        command.upgrade(cfg, "005_users_and_access_control")

    # 4. Verifica integridade do banco: versão deve continuar em 004 e usuários intactos
    conn = sqlite3.connect(db_path.as_posix())
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    cur.execute("SELECT version_num FROM alembic_version")
    ver = cur.fetchone()[0]
    assert ver == "004_production_costs"

    cur.execute("SELECT username, full_name, role, password_hash FROM users ORDER BY username")
    remaining_users = cur.fetchall()
    conn.close()

    assert len(remaining_users) == 2
    assert remaining_users[0]["username"] == "Operador"
    assert remaining_users[0]["full_name"] == "Operador Maiusculo"
    assert remaining_users[0]["role"] == "ADMINISTRADOR"
    assert remaining_users[0]["password_hash"] == "hash_op_1"

    assert remaining_users[1]["username"] == "operador"
    assert remaining_users[1]["full_name"] == "operador Minusculo"
    assert remaining_users[1]["role"] == "TECNICO"
    assert remaining_users[1]["password_hash"] == "hash_op_2"


def test_alembic_env_respects_custom_sqlalchemy_url_and_never_targets_production(tmp_path: Path):
    """ALEMBIC_TEMP_DB_ROUTING_PROVEN: Prova que env.py consome sqlalchemy.url configurado no teste.

    Garante que mesmo que o arquivo temporário termine em 'coopera.db', ele é roteado
    para o arquivo temporário em tmp_path e JAMAIS faz fallback para o banco de produção.
    """
    from coopera.config import config

    temp_db_path = tmp_path / "custom_coopera.db"
    assert temp_db_path != config.database_path
    assert str(tmp_path) in str(temp_db_path)

    root_dir = Path(__file__).resolve().parent.parent.parent
    alembic_ini_path = root_dir / "alembic.ini"
    cfg = Config(str(alembic_ini_path))
    cfg.set_main_option(
        "script_location",
        str(root_dir / "src" / "coopera" / "infrastructure" / "database" / "migrations"),
    )
    temp_url = f"sqlite:///{temp_db_path.as_posix()}"
    cfg.set_main_option("sqlalchemy.url", temp_url)

    # Executa upgrade 001 no banco temporário
    command.upgrade(cfg, "001_initial")

    # Verifica que o arquivo temporário foi criado fisicamente e contém as tabelas da 001
    assert temp_db_path.exists()
    conn = sqlite3.connect(temp_db_path.as_posix())
    cur = conn.cursor()
    cur.execute("SELECT version_num FROM alembic_version")
    ver = cur.fetchone()[0]
    conn.close()
    assert ver == "001_initial"

