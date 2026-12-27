# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço utilitário para exportação tabular de dados em formatos CSV e XLSX.

Garante compatibilidade plena com o padrão brasileiro (separador ponto e vírgula,
codificação UTF-8 com BOM e formatação monetária/numérica amigável ao Excel e LibreOffice).
"""

import csv
import os
from collections.abc import Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from coopera.config import config
from coopera.utils.atomic_io import replace_export_file, safe_create_temp_file
from coopera.utils.text import clean_text

FORMULA_TRIGGER_CHARS = ("=", "+", "-", "@")
LEADING_CONTROL_CHARS = ("\t", "\r", "\n")


def validate_safe_export_path(
    output_path: str | Path,
    *,
    allowed_base_dir: Path | None = None,
) -> Path:
    """Bloqueia Path Traversal, NUL e sobrescrita de arquivos internos (data_dir e banco ativo)."""
    raw = str(output_path)
    if not raw.strip() or "\x00" in raw:
        raise ValueError("Caminho de saída inválido.")
    candidate = Path(output_path)
    if ".." in candidate.parts:
        raise ValueError("O caminho escolhido não é aceito porque contém \"..\". Escolha a pasta de novo.")
    resolved = candidate.resolve()
    if allowed_base_dir is not None and not resolved.is_relative_to(allowed_base_dir.resolve()):
        raise ValueError("Escolha um arquivo dentro da pasta autorizada.")

    # Protege o diretório interno de dados (keystore, backups, logs, banco padrão)
    internal_data_dir = config.data_dir.resolve()
    if resolved == internal_data_dir or resolved.is_relative_to(internal_data_dir):
        raise ValueError(
            f"Não é permitido gravar dentro do diretório interno do {config.app_name}. "
            "Escolha outra pasta (ex.: Documentos)."
        )

    # Protege também o caminho efetivo do banco SQLite (e sidecars WAL/SHM) mesmo fora de data_dir
    active_db = config.database_path.resolve()
    protected_db_files = {
        active_db,
        active_db.parent / f"{active_db.name}-wal",
        active_db.parent / f"{active_db.name}-shm",
        active_db.parent / f"{active_db.name}-journal",
    }
    if resolved in protected_db_files:
        raise ValueError(
            f"Não é permitido gravar por cima do banco de dados ativo do {config.app_name}. "
            "Escolha outro nome ou outra pasta."
        )
    return resolved


def _atomic_save_workbook(wb: Workbook, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = safe_create_temp_file(target.parent, prefix=".coopera_xlsx_", suffix=".tmp")
    os.close(fd)
    try:
        wb.save(tmp_name)
        replace_export_file(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _sanitize_spreadsheet_text(value: Any) -> str:
    """Neutraliza Formula Injection (CWE-1236), incluindo bypasses por espaços/controles à esquerda.

    Também tira o caractere invisível (A1): o que já estava gravado, ou veio de outra estação, não impede mais
    o arquivo de sair.
    """
    if value is None:
        return ""
    text = clean_text(str(value))
    if not text:
        return ""
    stripped = text.lstrip()
    if text[0] in LEADING_CONTROL_CHARS or (stripped and stripped[0] in FORMULA_TRIGGER_CHARS):
        return f"'{text}"
    return text


class ExportService:
    """Utilitário de geração de planilhas e arquivos tabulares."""

    @staticmethod
    def export_to_csv(
        headers: Sequence[str],
        rows: Sequence[Sequence[Any]],
        output_path: str | Path,
        delimiter: str = ";",
    ) -> Path:
        """Exporta dados para arquivo CSV com codificação UTF-8-SIG (com BOM para Excel)."""
        path = validate_safe_export_path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        fd, tmp_name = safe_create_temp_file(path.parent, prefix=".coopera_csv_", suffix=".tmp")
        os.close(fd)
        try:
            with open(tmp_name, mode="w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f, delimiter=delimiter)
                writer.writerow([_sanitize_spreadsheet_text(h) for h in headers])
                for row in rows:
                    formatted_row = []
                    for cell in row:
                        if isinstance(cell, Decimal):
                            exp = cell.as_tuple().exponent
                            if exp == -3:
                                quantized = cell.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                                formatted_row.append(f"{quantized:.3f}".replace(".", ","))
                            else:
                                quantized = cell.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                                formatted_row.append(f"{quantized:.2f}".replace(".", ","))
                        elif cell is None:
                            formatted_row.append("")
                        else:
                            formatted_row.append(_sanitize_spreadsheet_text(cell))
                    writer.writerow(formatted_row)
            replace_export_file(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

        return path

    @staticmethod
    def _apply_workbook_metadata(
        wb: Workbook,
        *,
        title: str,
        creator: str | None = None,
    ) -> None:
        wb.properties.creator = creator or f"{config.app_name} v{config.version}"
        wb.properties.title = title
        wb.properties.subject = f"{config.app_name} — {config.app_subtitle}"
        wb.properties.description = (
            f"{config.app_name} — {config.app_subtitle} · Documento gerado offline"
        )

    @staticmethod
    def _write_cell_value(cell, val: Any) -> int:
        """Grava célula com tipo nativo adequado (date, Decimal, número ou texto protegido)."""
        if isinstance(val, Decimal):
            cell.value = val
            exp = val.as_tuple().exponent
            cell.number_format = "#,##0.000" if exp == -3 else "#,##0.00"
            cell.alignment = Alignment(horizontal="right")
            return len(f"{val:,.3f}" if exp == -3 else f"{val:,.2f}")
        if isinstance(val, date) and not isinstance(val, datetime):
            cell.value = val
            cell.number_format = "dd/mm/yyyy"
            cell.alignment = Alignment(horizontal="center")
            return 10
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            cell.value = val
            cell.alignment = Alignment(horizontal="right")
            return len(str(val))
        text = _sanitize_spreadsheet_text(val)
        cell.value = text
        cell.data_type = "s"
        cell.alignment = Alignment(horizontal="left")
        return len(text)

    @staticmethod
    def _write_styled_sheet(
        ws,
        headers: Sequence[str],
        rows: Sequence[Sequence[Any]],
        *,
        institutional_header: str | None = None,
        summary_rows: Sequence[Sequence[Any]] | None = None,
    ) -> None:
        header_fill = PatternFill(start_color="075E3B", end_color="075E3B", fill_type="solid")
        header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")

        sanitized_headers = [_sanitize_spreadsheet_text(h) for h in headers]
        col_count = max(len(sanitized_headers), 1)
        col_widths = [len(h) for h in sanitized_headers] + [0] * max(0, col_count - len(sanitized_headers))
        header_row = 1

        if institutional_header:
            banner_fill = PatternFill(start_color="E6F4EE", end_color="E6F4EE", fill_type="solid")
            banner_font = Font(name="Calibri", size=11, bold=True, color="075E3B")
            banner_cell = ws.cell(row=1, column=1, value=_sanitize_spreadsheet_text(institutional_header))
            banner_cell.data_type = "s"
            banner_cell.fill = banner_fill
            banner_cell.font = banner_font
            banner_cell.alignment = Alignment(horizontal="left", vertical="center")
            if col_count > 1:
                ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=col_count)
                for c_num in range(2, col_count + 1):
                    ws.cell(row=1, column=c_num).fill = banner_fill
            ws.row_dimensions[1].height = 22
            header_row = 2

        for col_num, h_text in enumerate(sanitized_headers, start=1):
            cell = ws.cell(row=header_row, column=col_num, value=h_text)
            cell.data_type = "s"
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")

        data_start_row = header_row + 1
        for r_idx, row in enumerate(rows, start=data_start_row):
            for c_idx, val in enumerate(row, start=1):
                cell = ws.cell(row=r_idx, column=c_idx)
                width = ExportService._write_cell_value(cell, val)
                if c_idx <= col_count and width > col_widths[c_idx - 1]:
                    col_widths[c_idx - 1] = width

        if summary_rows:
            summary_fill = PatternFill(start_color="E6F4EE", end_color="E6F4EE", fill_type="solid")
            summary_font = Font(name="Calibri", size=11, bold=True, color="0F172A")
            first_border = Border(
                top=Side(style="medium", color="075E3B"),
                bottom=Side(style="thin", color="CBD5E1"),
            )
            next_border = Border(
                bottom=Side(style="thin", color="CBD5E1"),
            )
            summary_start_row = data_start_row + len(rows)
            for offset, s_row in enumerate(summary_rows):
                r_idx = summary_start_row + offset
                row_border = first_border if offset == 0 else next_border
                for c_idx in range(1, col_count + 1):
                    val = s_row[c_idx - 1] if c_idx - 1 < len(s_row) else ""
                    cell = ws.cell(row=r_idx, column=c_idx)
                    width = ExportService._write_cell_value(cell, val)
                    cell.fill = summary_fill
                    cell.font = summary_font
                    cell.border = row_border
                    if width > col_widths[c_idx - 1]:
                        col_widths[c_idx - 1] = width

        for col_idx in range(1, col_count + 1):
            col_letter = ws.cell(row=header_row, column=col_idx).column_letter
            ws.column_dimensions[col_letter].width = max(col_widths[col_idx - 1] + 4, 12)

        ws.oddFooter.center.text = (
            f"{config.app_name} — {config.app_subtitle} · Documento gerado offline"
        )

    @staticmethod
    def export_to_xlsx(
        sheet_name: str,
        headers: Sequence[str],
        rows: Sequence[Sequence[Any]],
        output_path: str | Path,
        *,
        title: str | None = None,
        creator: str | None = None,
        institutional_header: str | None = None,
        summary_rows: Sequence[Sequence[Any]] | None = None,
    ) -> Path:
        """Exporta dados para uma planilha Excel estilizada com cabeçalho e metadados Nexotiva."""
        path = validate_safe_export_path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        wb = Workbook()
        ExportService._apply_workbook_metadata(
            wb,
            title=title or f"{sheet_name} — {config.app_name}",
            creator=creator,
        )
        ws = wb.active
        ws.title = sheet_name[:31]  # Limite máximo de tamanho do nome de aba do Excel

        ExportService._write_styled_sheet(
            ws,
            headers,
            rows,
            institutional_header=institutional_header,
            summary_rows=summary_rows,
        )

        _atomic_save_workbook(wb, path)
        return path

    @staticmethod
    def export_multisheet_xlsx(
        sheets_data: dict[str, tuple[Sequence[str], Sequence[Sequence[Any]]]],
        output_path: str | Path,
        *,
        title: str | None = None,
        creator: str | None = None,
        institutional_header: str | None = None,
    ) -> Path:
        """Exporta múltiplos conjuntos de dados em abas separadas na mesma pasta de trabalho."""
        path = validate_safe_export_path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        wb = Workbook()
        ExportService._apply_workbook_metadata(
            wb,
            title=title or f"Exportação {config.app_name}",
            creator=creator,
        )
        # Remove a aba default inicial criada pelo openpyxl
        wb.remove(wb.active)

        for sheet_name, (headers, rows) in sheets_data.items():
            ws = wb.create_sheet(title=sheet_name[:31])
            ExportService._write_styled_sheet(
                ws,
                headers,
                rows,
                institutional_header=institutional_header,
            )

        _atomic_save_workbook(wb, path)
        return path
