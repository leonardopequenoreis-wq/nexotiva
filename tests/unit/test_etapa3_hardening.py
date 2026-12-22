# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários de regressão dos achados da Etapa 3 (E3-01, E3-03, E3-04, E3-05)."""

from __future__ import annotations

import os
import time
from decimal import Decimal
from pathlib import Path

import pytest

from coopera.application.export_service import ExportService
from coopera.domain.entities import Member
from coopera.domain.exceptions import ValidationError
from coopera.utils.atomic_io import safe_create_temp_file
from coopera.utils.validators import parse_quantity


def test_e3_01_safe_create_temp_file_fails_fast_on_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """E3-01: falha imediata (< 1s) em pt-BR quando o diretório nega criação de arquivos."""
    calls = 0

    def _deny_open(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(os, "open", _deny_open)
    start = time.monotonic()
    with pytest.raises(PermissionError, match="Sem permissão para criar arquivo"):
        safe_create_temp_file(tmp_path, prefix=".test_")
    elapsed = time.monotonic() - start

    assert calls == 1
    assert elapsed < 1.0


def test_e3_01_export_csv_and_xlsx_fail_fast_when_dir_denies_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """E3-01: exportações CSV e XLSX falham imediatamente sem entrar em loop de mkstemp."""

    def _deny_open(*args, **kwargs):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(os, "open", _deny_open)

    with pytest.raises(PermissionError, match="Sem permissão"):
        ExportService.export_to_csv(["A"], [["1"]], tmp_path / "out.csv")

    with pytest.raises(PermissionError, match="Sem permissão"):
        ExportService.export_to_xlsx("Dados", ["A"], [["1"]], tmp_path / "out.xlsx")


def test_e3_03_parse_quantity_enforces_numeric_12_3_ceiling():
    """E3-03: parse_quantity respeita o teto de Numeric(12, 3) (999.999.999,999)."""
    assert parse_quantity("999.999.999,999") == Decimal("999999999.999")
    with pytest.raises(ValueError, match="limite máximo"):
        parse_quantity("1000000000.000")
    with pytest.raises(ValueError, match="limite máximo"):
        parse_quantity("10000000000.00")


def test_e3_04_csv_export_preserves_3_decimal_quantities_and_2_decimal_currency(tmp_path: Path):
    """E3-04: CSV preserva 3 casas para quantidades (0,001 / 0,125) e 2 casas para moeda."""
    out = tmp_path / "pesquisa.csv"
    ExportService.export_to_csv(
        headers=["Quantidade", "Valor"],
        rows=[
            [Decimal("0.001"), Decimal("10.50")],
            [Decimal("0.125"), Decimal("250.00")],
            [Decimal("0.005"), Decimal("0.05")],
        ],
        output_path=out,
    )
    content = out.read_text(encoding="utf-8-sig")
    assert "0,001;10,50" in content
    assert "0,125;250,00" in content
    assert "0,005;0,05" in content


def test_e3_05_member_validate_rejects_oversized_and_control_char_names():
    """E3-05: Member.validate rejeita nomes > 200 caracteres e caracteres de controle Unicode."""
    Member(name="A" * 200).validate()

    with pytest.raises(ValidationError, match="200 caracteres"):
        Member(name="A" * 201).validate()

    with pytest.raises(ValidationError, match="caracteres de controle"):
        Member(name="Ana\x00\x07Lima").validate()
