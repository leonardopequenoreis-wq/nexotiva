# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de validação estrita do ciclo de vida e autoridade de esquema Alembic (SCHEMA-01 a SCHEMA-10)."""

import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic import command

from coopera.domain.exceptions import DatabaseSchemaCompatibilityError
from coopera.infrastructure.database.migration_service import (
    check_database_schema_compatibility,
    get_alembic_config,
    get_current_schema_revision,
    run_database_migrations,
)


def _setup_revision_006_db(db_path: Path) -> None:
    """Prepara um banco temporário isolado exatamente na revisão 006."""
    cfg = get_alembic_config(db_url=f"sqlite:///{db_path.as_posix()}")
    command.upgrade(cfg, "006_sync_tracking")


def test_schema_01_startup_detects_006_and_raises(tmp_path: Path):
    """SCHEMA-01: O startup detecta revisão 006 e levanta DatabaseSchemaCompatibilityError."""
    db_path = tmp_path / "schema_006_test.db"
    _setup_revision_006_db(db_path)
    db_url = f"sqlite:///{db_path.as_posix()}"

    with pytest.raises(DatabaseSchemaCompatibilityError) as exc_info:
        check_database_schema_compatibility(db_url=db_url)
    assert "006_sync_tracking" in str(exc_info.value)
    assert "024_sale_ledger_sync_metadata" in str(exc_info.value)


def test_schema_02_schema_check_did_not_create_007_tables(tmp_path: Path):
    """SCHEMA-02: A verificação de startup não criou nenhuma tabela de 007."""
    db_path = tmp_path / "schema_check_ro.db"
    _setup_revision_006_db(db_path)
    db_url = f"sqlite:///{db_path.as_posix()}"

    with pytest.raises(DatabaseSchemaCompatibilityError):
        check_database_schema_compatibility(db_url=db_url)

    # Inspeciona tabelas físicas diretamente via sqlite3
    conn = sqlite3.connect(db_path.as_posix())
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()]
    conn.close()

    assert "sync_generations" not in tables
    assert "sync_entity_heads" not in tables
    assert "sync_origin_state" not in tables
    assert "sync_peers" not in tables


def test_schema_03_schema_check_did_not_mutate_sync_events(tmp_path: Path):
    """SCHEMA-03: A verificação de startup não alterou as colunas de sync_events."""
    db_path = tmp_path / "schema_check_events.db"
    _setup_revision_006_db(db_path)
    db_url = f"sqlite:///{db_path.as_posix()}"

    with pytest.raises(DatabaseSchemaCompatibilityError):
        check_database_schema_compatibility(db_url=db_url)

    conn = sqlite3.connect(db_path.as_posix())
    cols = [r[1] for r in conn.execute("PRAGMA table_info(sync_events);").fetchall()]
    conn.close()

    # Colunas adicionadas na 007 não devem estar presentes
    assert "protocol_version" not in cols
    assert "sync_generation_id" not in cols
    assert "event_fingerprint" not in cols


def test_schema_04_explicit_migration_upgrades_to_008(tmp_path: Path):
    """SCHEMA-04: O serviço explícito de migração atualiza o banco temporário de 006 para 008."""
    db_path = tmp_path / "explicit_mig.db"
    _setup_revision_006_db(db_path)
    db_url = f"sqlite:///{db_path.as_posix()}"

    prev_rev, new_rev = run_database_migrations(db_url=db_url)
    assert prev_rev == "006_sync_tracking"
    assert new_rev == "024_sale_ledger_sync_metadata"


def test_schema_05_startup_succeeds_after_explicit_migration(tmp_path: Path):
    """SCHEMA-05: Após migração explícita para 008, a verificação de startup sucede."""
    db_path = tmp_path / "post_mig_check.db"
    _setup_revision_006_db(db_path)
    db_url = f"sqlite:///{db_path.as_posix()}"

    run_database_migrations(db_url=db_url)
    # Não deve levantar exceção
    check_database_schema_compatibility(db_url=db_url)


def test_schema_06_fresh_database_created_via_alembic(tmp_path: Path):
    """SCHEMA-06: Um banco vazio temporário é inicializado via Alembic até 008."""
    db_path = tmp_path / "fresh_alembic.db"
    db_url = f"sqlite:///{db_path.as_posix()}"

    prev_rev, new_rev = run_database_migrations(db_url=db_url)
    assert prev_rev is None
    assert new_rev == "024_sale_ledger_sync_metadata"
    assert get_current_schema_revision(db_url=db_url) == "024_sale_ledger_sync_metadata"


def test_schema_07_normal_startup_never_auto_migrates(tmp_path: Path):
    """SCHEMA-07: A checagem de startup normal NUNCA invoca command.upgrade automaticamente."""
    db_path = tmp_path / "no_auto_mig.db"
    _setup_revision_006_db(db_path)
    db_url = f"sqlite:///{db_path.as_posix()}"

    with patch("alembic.command.upgrade") as mock_upgrade:
        with pytest.raises(DatabaseSchemaCompatibilityError):
            check_database_schema_compatibility(db_url=db_url)
        mock_upgrade.assert_not_called()


def test_schema_08_startup_never_invokes_create_all_on_production_path():
    """SCHEMA-08: O ponto de entrada da aplicação desktop não chama create_all() no caminho de produção."""
    with patch("coopera.presentation.app.is_first_installation", return_value=False), \
         patch("coopera.presentation.app.check_schema_compatibility") as mock_check, \
         patch("coopera.presentation.app.build_application_services") as mock_services, \
         patch("coopera.presentation.app.create_app") as mock_app, \
         patch("coopera.presentation.app.MainWindow") as mock_window, \
         patch("coopera.infrastructure.database.connection.Base.metadata.create_all") as mock_create_all:

        from coopera.presentation.app import run_desktop_app
        mock_window.return_value.authenticate_and_initialize.return_value = False
        run_desktop_app()

        mock_check.assert_called_once()
        mock_services.assert_called_once()
        mock_app.assert_called_once()
        mock_create_all.assert_not_called()


def test_schema_09_newer_revision_fails_closed(tmp_path: Path):
    """SCHEMA-09: Revisão futura/inesperada no banco falha de modo seguro (fail-closed)."""
    db_path = tmp_path / "newer_rev.db"
    conn = sqlite3.connect(db_path.as_posix())
    conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL);")
    conn.execute("INSERT INTO alembic_version VALUES ('999_future_schema');")
    conn.commit()
    conn.close()

    db_url = f"sqlite:///{db_path.as_posix()}"
    with pytest.raises(DatabaseSchemaCompatibilityError, match="999_future_schema"):
        check_database_schema_compatibility(db_url=db_url)


def test_schema_10_migration_error_does_not_fallback_to_create_all(tmp_path: Path):
    """SCHEMA-10: Falha de migração não oculta o erro com fallback silencioso para create_all."""
    db_path = tmp_path / "mig_err.db"
    db_url = f"sqlite:///{db_path.as_posix()}"

    with patch("alembic.command.upgrade", side_effect=RuntimeError("Falha proposital de migração")), \
         patch("coopera.infrastructure.database.connection.Base.metadata.create_all") as mock_create_all:

        with pytest.raises(RuntimeError, match="Falha proposital"):
            run_database_migrations(db_url=db_url)

        mock_create_all.assert_not_called()


def test_migration_008_preserves_existing_operator(tmp_path: Path):
    db_path = tmp_path / "legacy_auth.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    command.upgrade(get_alembic_config(db_url=db_url), "007_sync_v09_foundation")
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO users (
                id, created_at, updated_at, version, sync_status, username,
                full_name, role, password_hash, is_active, must_change_password
            )
            VALUES (
                'legacy-id', '2025-01-01', '2025-01-01', 1, 'LOCAL_ONLY', 'legacy',
                'Legacy Operator', 'ADMINISTRADOR', 'stored-hash', 1, 0
            )
            """
        )

    assert run_database_migrations(db_url=db_url) == (
        "007_sync_v09_foundation",
        "024_sale_ledger_sync_metadata",
    )
    check_database_schema_compatibility(db_url=db_url)
    with sqlite3.connect(db_path) as conn:
        assert conn.execute(
            "SELECT username, password_hash, session_generation FROM users"
        ).fetchone() == ("legacy", "stored-hash", "legacy")
        assert conn.execute("SELECT count(*) FROM auth_login_failures").fetchone() == (0,)
