# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para validação de integridade, hash e conformidade de schemas de backup (v0.6)."""

import sqlite3
from pathlib import Path

import pytest

from coopera.domain.backup_exceptions import (
    ChecksumMismatchError,
    CorruptDatabaseError,
    IncompatibleSchemaError,
)
from coopera.infrastructure.backup.validator import CURRENT_SCHEMA_VERSION, BackupValidator


class TestBackupValidator:
    def test_sha256_calculation_and_validation(self, tmp_path: Path):
        """Valida que o hash SHA-256 é calculado com exatidão e detecta divergências."""
        test_file = tmp_path / "data.bin"
        test_file.write_bytes(b"Cooperativa Agroextrativista 2026")

        calculated = BackupValidator.calculate_sha256(test_file)
        assert len(calculated) == 64

        # Sucesso com o hash exato
        BackupValidator.validate_checksum(test_file, calculated)

        # Rejeição com hash modificado/adulterado
        with pytest.raises(ChecksumMismatchError, match="Falha na verificação de integridade"):
            BackupValidator.validate_checksum(test_file, "0" * 64)

    def test_validate_metadata_schema_equality(self):
        """Rejeita schemas divergentes da revisão atual por igualdade estrita de strings."""
        valid_meta = {
            "backup_format_version": 1,
            "app_version": "0.6.0",
            "schema_version": CURRENT_SCHEMA_VERSION,
            "database": {"sha256": "a" * 64},  # C-15 (Inc 182): resumo SHA-256 em texto hexadecimal
        }
        BackupValidator.validate_metadata(valid_meta)

        # Schema diferente (mesmo com prefixo menor ou maior)
        invalid_schema = dict(valid_meta)
        invalid_schema["schema_version"] = "005_future_migration"
        with pytest.raises(IncompatibleSchemaError, match="diferente da versão atualmente suportada"):
            BackupValidator.validate_metadata(invalid_schema)

        old_schema = dict(valid_meta)
        old_schema["schema_version"] = "003_sales_and_inventory_tables"
        with pytest.raises(IncompatibleSchemaError, match="diferente da versão atualmente suportada"):
            BackupValidator.validate_metadata(old_schema)

    def test_validate_sqlite_database_checks(self, tmp_path: Path):
        """Valida que o validador aprova banco íntegro e rejeita banco com falhas."""
        db_file = tmp_path / "test.db"
        conn = sqlite3.connect(str(db_file))
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL);")
        conn.execute(f"INSERT INTO alembic_version VALUES ('{CURRENT_SCHEMA_VERSION}');")
        conn.execute("CREATE TABLE members (id VARCHAR(36) PRIMARY KEY, name TEXT, deleted_at TIMESTAMP);")
        conn.execute("INSERT INTO members VALUES ('m1', 'João', NULL);")
        conn.commit()
        conn.close()

        # Deve passar sem exceções
        BackupValidator.validate_sqlite_database(db_file)

    def test_validate_sqlite_truncated_corrupt_fails(self, tmp_path: Path):
        """Arquivo corrompido ou truncado deve levantar CorruptDatabaseError."""
        corrupt_file = tmp_path / "corrupt.db"
        corrupt_file.write_bytes(b"SQLite format 3\x00" + b"\xff" * 500)

        with pytest.raises(CorruptDatabaseError):
            BackupValidator.validate_sqlite_database(corrupt_file)

    def test_validate_sqlite_foreign_key_violation_fails(self, tmp_path: Path):
        """Banco com violações de chave estrangeira deve levantar CorruptDatabaseError."""
        db_file = tmp_path / "fk_fail.db"
        conn = sqlite3.connect(str(db_file))
        conn.execute("PRAGMA foreign_keys=OFF;")  # Força violação ignorando verificação na inserção
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL);")
        conn.execute(f"INSERT INTO alembic_version VALUES ('{CURRENT_SCHEMA_VERSION}');")
        conn.execute("CREATE TABLE parent (id TEXT PRIMARY KEY);")
        conn.execute("CREATE TABLE child (id TEXT PRIMARY KEY, parent_id TEXT REFERENCES parent(id));")
        conn.execute("CREATE TABLE members (id VARCHAR(36) PRIMARY KEY, deleted_at TIMESTAMP);")
        conn.execute("INSERT INTO child VALUES ('c1', 'inexistente');")
        conn.commit()
        conn.close()

        with pytest.raises(CorruptDatabaseError, match="violações de integridade referencial"):
            BackupValidator.validate_sqlite_database(db_file)
