# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Fachada retrocompatível de paleta de cores apontando para LIGHT_THEME.colors (Nexotiva)."""

from __future__ import annotations

from dataclasses import dataclass

from coopera.presentation.styles.tokens import ACTIVE_THEME

_c = ACTIVE_THEME.colors


@dataclass(frozen=True)
class ColorPalette:
    """Paleta de cores oficial da Nexotiva com compatibilidade retroativa total de atributos."""

    # Cores primárias institucionais
    primary: str = _c.primary
    primary_hover: str = _c.primary_hover
    primary_light: str = _c.primary_light
    primary_dark: str = _c.primary_dark
    primary_green: str = _c.primary
    primary_green_hover: str = _c.primary_hover
    income_green_light: str = _c.income_bg

    # Acentos institucionais Nexotiva
    tech_blue: str = _c.tech_blue
    tech_blue_hover: str = _c.tech_blue_hover
    productive_green: str = _c.productive_green
    teal_accent: str = _c.teal_accent
    lime_accent: str = _c.lime_accent
    amber_accent: str = _c.amber_accent

    # Neutros e superfícies
    bg_main: str = _c.bg_main
    bg_card: str = _c.bg_card
    bg_sidebar: str = _c.bg_sidebar
    sidebar_text: str = _c.sidebar_text
    sidebar_text_active: str = _c.sidebar_text_active
    sidebar_item_hover: str = _c.sidebar_item_hover
    sidebar_item_active: str = _c.sidebar_item_active
    sidebar_active_indicator: str = _c.sidebar_active_indicator
    sidebar_focus_ring: str = _c.sidebar_focus_ring
    sidebar_divider: str = _c.sidebar_divider
    sidebar_user_card: str = _c.sidebar_user_card
    sidebar_user_role: str = _c.sidebar_user_role
    sidebar_logout: str = _c.sidebar_logout

    # Bordas e divisores
    border: str = _c.border
    border_control: str = _c.border_control
    border_subtle: str = _c.border_subtle
    border_focus: str = _c.border_focus

    # Tipografia
    text_primary: str = _c.text_primary
    text_secondary: str = _c.text_secondary
    text_muted: str = _c.text_muted
    text_white: str = _c.text_white

    # Cores semânticas financeiras e de status
    income_green: str = _c.income_green
    income_bg: str = _c.income_bg
    expense_red: str = _c.expense_red
    expense_bg: str = _c.expense_bg
    warning_amber: str = _c.warning_amber
    warning_border: str = _c.warning_border
    warning_bg: str = _c.warning_bg
    info_blue: str = _c.info_blue
    info_bg: str = _c.info_bg
    brand_surface: str = _c.brand_surface
    on_brand_surface: str = _c.on_brand_surface


palette = ColorPalette()
