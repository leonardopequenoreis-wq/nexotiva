# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários de conformidade visual, tipografia, contraste e metadados da Etapa 4 (Nexotiva)."""

from __future__ import annotations

import os
import re
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

from coopera.application.export_service import ExportService
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.styles.theme import get_application_stylesheet
from coopera.presentation.styles.tokens import LIGHT_THEME, contrast_ratio
from coopera.utils.formatting import member_labels

REPO_ROOT = Path(__file__).resolve().parents[2]
PRESENTATION_DIR = REPO_ROOT / "src" / "coopera" / "presentation"


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_e4_05_zero_emojis_or_variation_selectors_in_presentation():
    """Varre toda a camada presentation/ proibindo emojis, U+FE0F e glifos ausentes nas fontes (✓ ✕ ⚠ ℹ)."""
    offenders: list[str] = []
    missing_font_glyphs = {"✓", "✕", "⚠", "ℹ"}

    for py_file in sorted(PRESENTATION_DIR.rglob("*.py")):
        lines = py_file.read_text(encoding="utf-8").splitlines()
        in_legacy_map = False
        for lineno, line in enumerate(lines, start=1):
            if py_file.name == "stat_card.py":
                if "_ICON_TO_SVG" in line and "{" in line:
                    in_legacy_map = True
                    continue
                if in_legacy_map:
                    if line.strip() == "}":
                        in_legacy_map = False
                    continue
            for ch in line:
                cp = ord(ch)
                if cp == 0xFE0F or cp >= 0x1F000 or (0x2600 <= cp <= 0x27BF) or ch in missing_font_glyphs:
                    offenders.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno}: U+{cp:04X} ({ch})")

    assert offenders == [], "Emojis, U+FE0F ou glifos ausentes encontrados em presentation/:\n" + "\n".join(offenders)


def test_e4_14_minimum_typography_12px_in_presentation():
    """Garante piso tipográfico >= 12 px em toda a camada presentation/ (DEC-03)."""
    font_re = re.compile(r"font-size\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*px")
    offenders: list[str] = []

    for py_file in sorted(PRESENTATION_DIR.rglob("*.py")):
        for lineno, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), start=1):
            for match in font_re.finditer(line):
                size = float(match.group(1))
                if size < 12.0:
                    offenders.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno}: {match.group(0)}")

    assert offenders == [], "Tamanhos de fonte < 12px encontrados:\n" + "\n".join(offenders)


def test_e4_08_e4_10_wcag_borders_and_lgpd_button_contrast():
    """Valida contraste WCAG 1.4.11 (>= 3:1) em bordas de controles e WCAG AA (>= 4.5:1) em botões e rodapé PDF."""
    c = LIGHT_THEME.colors
    assert contrast_ratio(c.border_control, c.bg_card) >= 3.0
    assert contrast_ratio(c.tech_blue, "#FFFFFF") >= 4.5
    assert contrast_ratio("#475569", "#FFFFFF") >= 4.5

    qss = get_application_stylesheet()
    assert f"border: 1px solid {c.border_control};" in qss
    assert f"border: 2px solid {c.border_focus};" in qss
    assert "QDialog QLabel" in qss


def test_e4_12_manual_documents_border_control_and_collapsible_sidebar_without_registered_symbol():
    manual = (REPO_ROOT / "docs" / "branding" / "MANUAL_IDENTIDADE_NEXOTIVA.md").read_text(encoding="utf-8")
    assert "\u00ae" not in manual
    assert "#64748B" in manual
    assert "recolhível" in manual.lower()


def test_sidebar_toggle_and_semantic_svg_icons_load(qapp):
    for icon_name in ("menu", "alert", "close", "check"):
        icon = load_sidebar_icon(icon_name, color="#075E3B", size=18)
        assert not icon.isNull(), f"Ícone SVG '{icon_name}' não carregou"


def test_e4_13_export_xlsx_sets_nexotiva_metadata_and_optional_header(tmp_path: Path):
    out = tmp_path / "relatorio_nexotiva.xlsx"
    ExportService.export_to_xlsx(
        "Financeiro",
        ["Data", "Valor"],
        [["2026-12-01", Decimal("1234.56")]],
        out,
        title="Demonstrativo Financeiro — Nexotiva",
        institutional_header="Nexotiva — Gestão Cooperativa Inteligente | Demonstrativo Financeiro",
    )
    wb = load_workbook(out)
    try:
        assert "Nexotiva" in (wb.properties.creator or "")
        assert "Nexotiva" in (wb.properties.title or "")
        ws = wb["Financeiro"]
        assert "Nexotiva" in str(ws["A1"].value or "")
        assert ws["A2"].value == "Data"
        assert ws["B3"].number_format == "#,##0.00"
        assert "Nexotiva" in (ws.oddFooter.center.text or "")
    finally:
        wb.close()


def _person(record_id, name="Maria Silva", code=None, community=None, cpf=None):
    return SimpleNamespace(id=record_id, name=name, internal_code=code, community=community, cpf=cpf)


def test_e4_16_member_labels_differentiate_homonyms():
    alone = [_person("a", code="COOP-01", community="Ilha das Onças"), _person("b", "Ana")]
    assert member_labels(alone) == {"a": "Maria Silva [COOP-01]", "b": "Ana"}
    assert member_labels(alone, with_community=True)["a"] == "Maria Silva [COOP-01] (Ilha das Onças)"

    apart = [_person("a", community="Ilha das Onças"), _person("b", "maria  silva", community="Moju")]
    assert list(member_labels(apart).values()) == ["Maria Silva (Ilha das Onças)", "maria silva (Moju)"]

    same_place = [
        _person("a", community="Moju", cpf="123.456.789-01"), _person("b", community="Moju", cpf="987.654.321-00")
    ]
    assert list(member_labels(same_place).values()) == [
        "Maria Silva (Moju) [CPF •••8901]", "Maria Silva (Moju) [CPF •••2100]"
    ]


def test_member_labels_never_repeat_even_with_incomplete_records():
    """Sem código, comunidade nem CPF que separem, vale um pedaço do identificador."""
    empty = [_person("11111111-aa"), _person("22222222-bb"), _person("33333333-cc", community="Moju")]
    labels = member_labels(empty)
    assert labels["33333333-cc"] == "Maria Silva (Moju)"
    assert labels["11111111-aa"] == "Maria Silva · 11111111" and labels["22222222-bb"] == "Maria Silva · 22222222"
    same_cpf_end = [
        _person("11111111-aa", community="Moju", cpf="111.444.777-35"),
        _person("22222222-bb", community="Moju", cpf="222.444.777-35"),
    ]
    labels = member_labels(same_cpf_end)
    assert len(set(labels.values())) == 2
    masked = [_person(f"{n}{n}{n}{n}{n}{n}{n}{n}-x", community="Moju", cpf="***.444.777-**") for n in (1, 2)]
    assert len(set(member_labels(masked).values())) == 2
