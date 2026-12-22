# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Casos determinísticos de fronteira para entradas e arquivos do COOPERA."""

import csv
import json
import zipfile
from datetime import date
from decimal import Decimal

import pytest
from openpyxl import load_workbook

from coopera.application.export_service import ExportService
from coopera.application.sync.contracts import jcs_canonical_bytes
from coopera.domain.backup_exceptions import InvalidBackupArchiveError, ZipSecurityError
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.backup.archive import MAX_METADATA_BYTES, BackupArchive
from coopera.utils.formatting import format_cnpj, format_cpf, format_date
from coopera.utils.validators import parse_decimal, validate_cnpj, validate_cpf


def test_backup_writer_checks_utf8_metadata_before_creating_package(tmp_path):
    db = tmp_path / "database.sqlite"
    db.write_bytes(b"fixture")
    package = tmp_path / "fixture.coopera-backup"
    overhead = len(json.dumps({"label": ""}, indent=2, ensure_ascii=False).encode("utf-8"))
    capacity = MAX_METADATA_BYTES - overhead
    exact = "á" * (capacity // 2) + "a" * (capacity % 2)
    with pytest.raises(ZipSecurityError):
        BackupArchive.create_package(db, {"label": exact + "á"}, package)
    assert not package.exists()
    BackupArchive.create_package(db, {"label": exact}, package)
    data, _ = BackupArchive.extract_package(package, tmp_path / "extract")
    assert data == {"label": exact}


@pytest.mark.parametrize("content", [b"{", b"\xff", b'"text"', b"[]", b"null"])
def test_backup_reader_requires_json_object(tmp_path, content):
    package = tmp_path / "fixture.coopera-backup"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("metadata.json", content)
        archive.writestr("database.sqlite", b"fixture")
    destination = tmp_path / "extract"
    with pytest.raises(InvalidBackupArchiveError):
        BackupArchive.extract_package(package, destination)
    assert not (destination / "database.sqlite").exists()


@pytest.mark.parametrize("removed", [1, 8, 22, 40])
def test_backup_reader_rejects_truncated_archive(tmp_path, removed):
    package = tmp_path / "fixture.coopera-backup"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("metadata.json", "{}")
        archive.writestr("database.sqlite", b"fixture")
    package.write_bytes(package.read_bytes()[:-removed])
    with pytest.raises(InvalidBackupArchiveError):
        BackupArchive.validate_structure(package)


def test_spreadsheet_exports_keep_formula_like_text_inert(tmp_path):
    strings = [
        prefix + expression
        for prefix in ("", " ", "\t", "\r", "\n", "\u00a0", "\u2003", "\u3000")
        for expression in ("=1+1", "+1", "-1", "@texto")
    ]
    rows = [[value] for value in strings]
    output = ExportService.export_to_csv(["Texto"], rows, tmp_path / "dados.csv")
    with output.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream, delimiter=";"))[1:] == [["'" + value] for value in strings]

    output = ExportService.export_to_xlsx("Dados", ["Texto"], rows, tmp_path / "dados.xlsx")
    workbook = load_workbook(output, read_only=True)
    try:
        cells = list(workbook["Dados"].iter_rows(min_row=2))
        assert all(row[0].data_type == "s" for row in cells)
        # Leitores XML normalizam CR isolado para LF.
        assert [row[0].value for row in cells] == ["'" + value.replace("\r", "\n") for value in strings]
    finally:
        workbook.close()


@pytest.mark.parametrize("value", ["NaN", Decimal("NaN"), "Infinity", "-Infinity", "1E+9999"])
def test_money_parser_rejects_nonfinite_or_unrepresentable_values(value):
    with pytest.raises(ValueError):
        parse_decimal(value)


@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_canonical_sync_rejects_nonfinite_decimals(value):
    with pytest.raises(ValidationError):
        jcs_canonical_bytes({"amount": value})


def test_document_and_date_boundaries():
    cpf, cnpj = "52998224725", "11222333000181"
    assert validate_cpf(format_cpf(cpf))
    assert validate_cnpj(format_cnpj(cnpj))
    for last_digit in range(10):
        candidate = str(last_digit)
        assert validate_cpf(cpf[:-1] + candidate) == (candidate == cpf[-1])
        assert validate_cnpj(cnpj[:-1] + candidate) == (candidate == cnpj[-1])
    assert format_date(date(2024, 2, 29)) == "29/02/2024"
    assert format_date("2023-02-29") == "2023-02-29"
    assert parse_decimal("R$ 1.234,565") == Decimal("1234.57")
