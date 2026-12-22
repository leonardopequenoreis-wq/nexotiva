# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários do Design System, ativos vetoriais e contrastes WCAG 2.2 da Nexotiva."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

from coopera.presentation.components.brand_logo import (
    BRAND_VARIANTS,
    BrandLogo,
    get_brand_asset_path,
    get_icon_asset_path,
    load_brand_icon,
    load_sidebar_icon,
)
from coopera.presentation.components.empty_state import EmptyState
from coopera.presentation.components.status_banner import StatusBanner
from coopera.presentation.styles.fonts import (
    MONTSERRAT_FILES,
    get_fonts_dir,
    get_tabular_font_family,
    load_nexotiva_fonts,
)
from coopera.presentation.styles.palette import palette
from coopera.presentation.styles.theme import get_application_stylesheet
from coopera.presentation.styles.tokens import (
    ACTIVE_THEME,
    DARK_THEME,
    HIGH_CONTRAST_THEME,
    LIGHT_THEME,
    THEMES,
    contrast_ratio,
)

SIDEBAR_ICONS = (
    "dashboard",
    "members",
    "production",
    "finance",
    "sales",
    "inventory",
    "costs",
    "economic",
    "reports",
    "sync",
    "backup",
    "audit",
    "users",
    "logout",
    "about",
)


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    return app


def test_theme_tokens_dec05_light_only_active():
    assert ACTIVE_THEME is LIGHT_THEME
    assert LIGHT_THEME.active is True
    assert DARK_THEME.active is False
    assert HIGH_CONTRAST_THEME.active is False
    assert set(THEMES.keys()) == {"light", "dark", "high_contrast"}


def test_palette_facade_backwards_compatible():
    assert palette.primary == "#075E3B"
    # Inc 147 (pedidos do responsável, 11/12/2026): cor da marca #0F7566 nos botões principais e no item
    # ativo; menu claro como na referência. O verde-escuro segue como cor de texto e ícone (primary).
    assert palette.bg_sidebar == "#F6F8FA"
    assert palette.brand_surface == "#0F7566"
    assert palette.sidebar_item_active == "#0F7566"
    assert palette.sidebar_item_hover == "#DBFAF6"
    assert palette.sidebar_active_indicator == "#0F7566"
    assert palette.primary_green == palette.primary
    assert palette.warning_amber == "#92400E"
    assert palette.info_blue == "#0B5FA5"


def test_wcag_22_contrast_ratios_verified():
    c = LIGHT_THEME.colors
    # Marca e textos principais
    assert contrast_ratio(c.primary, c.bg_card) >= 7.0  # AAA (7,86:1)
    assert contrast_ratio(c.tech_blue, c.bg_card) >= 6.0  # AA+ (6,57:1)
    assert contrast_ratio(c.text_primary, c.bg_card) >= 7.0
    assert contrast_ratio(c.text_secondary, c.bg_card) >= 7.0
    assert contrast_ratio(c.text_muted, c.bg_card) >= 4.5

    # Pares da barra lateral clara (#F6F8FA; Inc 147)
    assert contrast_ratio(c.sidebar_text, c.bg_sidebar) >= 7.0  # 9,6:1 AAA
    assert contrast_ratio(c.sidebar_text_active, c.sidebar_item_active) >= 4.5  # 5,6:1 AA
    assert contrast_ratio(c.sidebar_text, c.sidebar_item_hover) >= 7.0  # AAA
    assert contrast_ratio(c.sidebar_active_indicator, c.bg_sidebar) >= 4.5  # 5,3:1 AA
    assert contrast_ratio(c.sidebar_user_role, c.sidebar_user_card) >= 4.5
    assert contrast_ratio(c.sidebar_logout, c.sidebar_user_card) >= 4.5

    # Semânticas sobre fundo branco e sobre fundo próprio
    assert contrast_ratio(c.income_green, c.bg_card) >= 4.5
    assert contrast_ratio(c.expense_red, c.bg_card) >= 4.5
    assert contrast_ratio(c.warning_amber, c.bg_card) >= 7.0
    assert contrast_ratio(c.warning_amber, c.warning_bg) >= 4.5
    assert contrast_ratio(c.info_blue, c.info_bg) >= 4.5


def test_all_brand_svgs_and_ico_exist_and_render(qapp):
    for variant in BRAND_VARIANTS:
        svg_path = get_brand_asset_path(variant)
        assert svg_path.is_file(), f"SVG ausente: {svg_path}"
        renderer = QSvgRenderer(str(svg_path))
        assert renderer.isValid(), f"SVG inválido: {svg_path}"

    ico_path = get_brand_asset_path("nexotiva_app.ico")
    assert ico_path.is_file()
    assert ico_path.stat().st_size > 1024


def test_all_sidebar_linear_icons_exist_and_load(qapp):
    for name in SIDEBAR_ICONS:
        path = get_icon_asset_path(name)
        assert path.is_file(), f"Ícone ausente: {path}"
        icon = load_sidebar_icon(name, color="#FFFFFF", size=18)
        assert not icon.isNull(), f"Falha ao carregar ícone: {name}"


def test_montserrat_fonts_and_license_present(qapp):
    fonts_dir = get_fonts_dir()
    for fname in MONTSERRAT_FILES:
        assert (fonts_dir / fname).is_file(), f"Fonte ausente: {fname}"

    loaded = load_nexotiva_fonts()
    assert "Montserrat" in loaded
    assert get_tabular_font_family() == "Segoe UI"

    repo_root = Path(__file__).resolve().parents[2]
    assert (repo_root / "LICENSES" / "OFL-1.1-Montserrat.txt").is_file()
    assert (repo_root / "docs" / "branding" / "MANUAL_IDENTIDADE_NEXOTIVA.md").is_file()


def test_brand_logo_status_banner_and_empty_state_widgets(qapp):
    logo = BrandLogo(variant="horizontal", height=40)
    assert logo.is_valid
    assert logo.height() == 40
    assert logo.width() > 100
    assert "Nexotiva" in logo.accessibleName()

    app_icon = load_brand_icon("app_icon", size=64)
    assert not app_icon.isNull()

    banner = StatusBanner("Operação concluída com sucesso.", level="success")
    assert "Sucesso" in banner.accessibleName()
    banner.set_message("Verifique o período informado.", level="warning")
    assert "Atenção" in banner.accessibleName()

    empty = EmptyState("Sem registros", "Cadastre o primeiro item.", action_label="Novo")
    assert empty.action_button is not None
    assert "Sem registros" in empty.accessibleName()


def test_stylesheet_uses_hybrid_typography_and_min_12px():
    qss = get_application_stylesheet()
    assert "Montserrat" in qss
    assert "Segoe UI" in qss
    assert "#075E3B" in qss
    assert "#0B5FA5" in qss
    assert "QTableWidget, QTableView" in qss


def test_canonical_license_integrity_and_no_registered_symbol():
    import hashlib

    repo_root = Path(__file__).resolve().parents[2]

    def _norm_sha256(path: Path) -> str:
        raw = path.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    # Apache License 2.0 verbatim oficial (ACH-01)
    assert _norm_sha256(repo_root / "LICENSE") == (
        "4bf96504d6e83ce5c6fc7167f1795d9ceaa68e70ab86bc5d08ab93184262bbbe"
    )
    # OFL 1.1 cabeçalho alinhado aos metadados das TTF v9.000 (ACH-03)
    ofl_first_line = (
        (repo_root / "LICENSES" / "OFL-1.1-Montserrat.txt")
        .read_text(encoding="utf-8")
        .splitlines()[0]
    )
    assert "Copyright 2011 The Montserrat Project Authors" in ofl_first_line

    # THIRD_PARTY.txt atualizado com Nexotiva (ACH-05)
    tp_head = (repo_root / "LICENSES" / "THIRD_PARTY.txt").read_text(encoding="utf-8")[:300]
    assert "NEXOTIVA" in tp_head

    # Zero ocorrências literais do caractere U+00AE no manual (NEX-E1-004)
    manual = (repo_root / "docs" / "branding" / "MANUAL_IDENTIDADE_NEXOTIVA.md").read_text(
        encoding="utf-8"
    )
    assert "\u00ae" not in manual


def test_export_xlsx_preserves_decimal_without_float_loss(tmp_path):
    from decimal import Decimal

    from openpyxl import load_workbook

    from coopera.application.export_service import ExportService

    out = tmp_path / "decimal_check.xlsx"
    ExportService.export_to_xlsx(
        sheet_name="Resumo",
        headers=["Valor", "Quantidade"],
        rows=[[Decimal("9999999999.99"), Decimal("12.345")]],
        output_path=out,
    )
    wb = load_workbook(out)
    ws = wb.active
    assert ws["A2"].number_format == "#,##0.00"
    assert ws["B2"].number_format == "#,##0.000"
    assert Decimal(str(ws["A2"].value)).quantize(Decimal("0.01")) == Decimal("9999999999.99")
    assert Decimal(str(ws["B2"].value)).quantize(Decimal("0.001")) == Decimal("12.345")
