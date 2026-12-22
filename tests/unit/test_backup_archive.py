# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para o subsistema de empacotamento defensivo .coopera-backup (v0.6)."""

import json
import zipfile
from pathlib import Path

import pytest

from coopera.domain.backup_exceptions import InvalidBackupArchiveError, ZipSecurityError
from coopera.infrastructure.backup import archive
from coopera.infrastructure.backup.archive import BackupArchive


class TestBackupArchive:
    def test_create_and_extract_package_structure(self, tmp_path: Path):
        """Valida que o pacote é gerado estritamente com metadata.json e database.sqlite."""
        db_file = tmp_path / "original.sqlite"
        db_file.write_bytes(b"SQLite format 3\x00Dummy Database Content")

        metadata = {
            "backup_format_version": 1,
            "app_version": "0.6.0",
            "schema_version": "004_production_costs",
            "cooperative": {"trade_name": "Coop Teste"},
        }
        pkg_path = tmp_path / "backup_teste.coopera-backup"

        result_pkg = BackupArchive.create_package(db_file, metadata, pkg_path)
        assert result_pkg.exists()

        # Validação da estrutura
        BackupArchive.validate_structure(result_pkg)

        # Extração defensiva
        extract_dir = tmp_path / "extracted"
        extracted_meta, extracted_db = BackupArchive.extract_package(result_pkg, extract_dir)

        assert extracted_meta["app_version"] == "0.6.0"
        assert extracted_db.exists()
        assert extracted_db.read_bytes() == db_file.read_bytes()

    def test_rejects_zip_slip_path_traversal(self, tmp_path: Path):
        """Rejeita pacotes contendo '../evil.txt' antes de qualquer extração física."""
        malicious_pkg = tmp_path / "malicious_slip.coopera-backup"
        with zipfile.ZipFile(malicious_pkg, "w") as zf:
            zf.writestr("../evil.txt", b"malicious content")
            zf.writestr("metadata.json", b"{}")

        with pytest.raises(ZipSecurityError, match="Caminho malicioso detectado"):
            BackupArchive.validate_structure(malicious_pkg)

    def test_rejects_absolute_path(self, tmp_path: Path):
        """Rejeita pacotes contendo caminhos absolutos ou com prefixo de barra."""
        malicious_pkg = tmp_path / "malicious_abs.coopera-backup"
        with zipfile.ZipFile(malicious_pkg, "w") as zf:
            zf.writestr("/etc/passwd", b"malicious content")
            zf.writestr("metadata.json", b"{}")

        with pytest.raises(ZipSecurityError, match="Caminho malicioso detectado"):
            BackupArchive.validate_structure(malicious_pkg)

    def test_rejects_drive_letters(self, tmp_path: Path):
        """Rejeita pacotes contendo letras de unidade (ex: C:)."""
        malicious_pkg = tmp_path / "malicious_drive.coopera-backup"
        with zipfile.ZipFile(malicious_pkg, "w") as zf:
            zf.writestr("C:Windows/system.ini", b"malicious content")
            zf.writestr("metadata.json", b"{}")

        with pytest.raises(ZipSecurityError, match="Prefixo de unidade não permitido"):
            BackupArchive.validate_structure(malicious_pkg)

    def test_rejects_extra_unexpected_files(self, tmp_path: Path):
        """Rejeita pacotes contendo arquivos adicionais não permitidos na raiz."""
        pkg = tmp_path / "extra_files.coopera-backup"
        with zipfile.ZipFile(pkg, "w") as zf:
            zf.writestr("metadata.json", b"{}")
            zf.writestr("database.sqlite", b"content")
            zf.writestr("extra_payload.exe", b"malware")

        with pytest.raises(InvalidBackupArchiveError, match="Estrutura do pacote inválida"):
            BackupArchive.validate_structure(pkg)

    def test_rejects_duplicate_filenames(self, tmp_path: Path):
        """Rejeita pacotes construídos com entradas repetidas do mesmo arquivo."""
        pkg = tmp_path / "dup_names.coopera-backup"
        with zipfile.ZipFile(pkg, "w") as zf:
            zf.writestr("metadata.json", json.dumps({"v": 1}))
            with pytest.warns(UserWarning, match="Duplicate name"):
                zf.writestr("metadata.json", json.dumps({"v": 2}))

        with pytest.raises(ZipSecurityError, match="nomes duplicados"):
            BackupArchive.validate_structure(pkg)

    def test_rejects_physical_size_above_budget(self, tmp_path, monkeypatch):
        pkg = tmp_path / "size.coopera-backup"
        with zipfile.ZipFile(pkg, "w") as zf:
            zf.writestr("metadata.json", "{}")
            zf.writestr("database.sqlite", b"content")

        monkeypatch.setattr(archive, "MAX_ARCHIVE_BYTES", pkg.stat().st_size - 1)
        with pytest.raises(ZipSecurityError, match="tamanho físico"):
            BackupArchive.extract_package(pkg, tmp_path / "extract")
        assert not (tmp_path / "extract").exists()

    def test_extracts_zip64_at_physical_budget(self, tmp_path, monkeypatch):
        pkg = tmp_path / "zip64.coopera-backup"
        content = b"SQLite data " * 10
        with monkeypatch.context() as writer:
            writer.setattr(zipfile, "ZIP64_LIMIT", 100)
            with zipfile.ZipFile(pkg, "w") as zf:
                zf.writestr("metadata.json", "{}")
                zf.writestr("database.sqlite", content)
                zf.comment = b"backup"

        monkeypatch.setattr(archive, "MAX_ARCHIVE_BYTES", pkg.stat().st_size)
        metadata, database = BackupArchive.extract_package(pkg, tmp_path / "extract")
        assert metadata == {}
        assert database.read_bytes() == content
