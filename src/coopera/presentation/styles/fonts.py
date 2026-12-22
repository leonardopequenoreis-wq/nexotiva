# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Carregamento offline de fontes locais da Nexotiva (DEC-03: estratégia tipográfica híbrida)."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtGui import QFontDatabase

MONTSERRAT_FILES: tuple[str, ...] = (
    "Montserrat-Regular.ttf",
    "Montserrat-Medium.ttf",
    "Montserrat-SemiBold.ttf",
    "Montserrat-Bold.ttf",
    "Montserrat-ExtraBold.ttf",
)

_LOADED_FAMILIES: list[str] = []


def get_presentation_assets_dir() -> Path:
    """Resolve o diretório de ativos gráficos/fontes em modo dev ou PyInstaller (--onedir)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "coopera" / "presentation" / "assets"
        if bundled.exists():
            return bundled
    return Path(__file__).resolve().parent.parent / "assets"


def get_fonts_dir() -> Path:
    """Retorna o diretório de fontes TTF empacotadas localmente."""
    return get_presentation_assets_dir() / "fonts"


def load_nexotiva_fonts() -> list[str]:
    """Carrega os pesos TTF da fonte Montserrat (SIL OFL 1.1) 100% offline.

    Seguro para ambientes headless/offscreen: nunca lança exceção se o QGuiApplication
    não estiver inicializado ou se algum arquivo estiver ausente.
    """
    global _LOADED_FAMILIES  # noqa: PLW0603 - cache do carregamento das fontes
    if _LOADED_FAMILIES:
        return list(_LOADED_FAMILIES)

    fonts_dir = get_fonts_dir()
    loaded: list[str] = []
    for filename in MONTSERRAT_FILES:
        font_path = fonts_dir / filename
        if not font_path.is_file():
            continue
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        if font_id >= 0:
            for family in QFontDatabase.applicationFontFamilies(font_id):
                if family not in loaded:
                    loaded.append(family)

    _LOADED_FAMILIES = loaded
    return list(loaded)


def get_brand_font_family() -> str:
    """Retorna a família principal da marca (Montserrat se carregada; fallback Segoe UI)."""
    if "Montserrat" in _LOADED_FAMILIES:
        return "Montserrat"
    return "Segoe UI"


def get_tabular_font_family() -> str:
    """Retorna a família tabular para tabelas densas e campos numéricos (DEC-03)."""
    return "Segoe UI"
