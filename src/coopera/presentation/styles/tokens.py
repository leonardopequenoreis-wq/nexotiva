# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Tokens centralizados do Design System Nexotiva (NEX-BRAND-001 v0.2 / NEX-BRAND-002 v0.1).

Decisões vinculantes implementadas:
- DEC-03: Tipografia híbrida (Montserrat em marca/títulos/cards/botões + Segoe UI em tabelas e campos numéricos).
- DEC-05: Tema Claro (LIGHT_THEME) ativo na interface; DARK_THEME e HIGH_CONTRAST_THEME estruturados
  para evolução futura sem ativação nesta fase.
- B13 (decisão do responsável pelo produto em 7/12/2026, "Corrigir só ao ativar o tema"): no
  HIGH_CONTRAST_THEME o texto desativado (text_muted) fica a 1,44:1 do ativo (text_primary), e o
  botão desativado não se distingue. Corrigir ao ativar o tema; o guarda
  tests/unit/test_disabled_contrast_guard.py falha se ele for ativado assim.
"""

from __future__ import annotations

from dataclasses import dataclass


def _srgb_channel_to_linear(value: int) -> float:
    srgb = value / 255.0
    if srgb <= 0.04045:
        return srgb / 12.92
    return ((srgb + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    """Calcula a luminância relativa W3C (WCAG 2.2) de uma cor hexadecimal #RRGGBB."""
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Cor hexadecimal inválida: {hex_color!r}")
    r = _srgb_channel_to_linear(int(cleaned[0:2], 16))
    g = _srgb_channel_to_linear(int(cleaned[2:4], 16))
    b = _srgb_channel_to_linear(int(cleaned[4:6], 16))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    """Calcula a razão de contraste WCAG 2.2 entre duas cores #RRGGBB."""
    l1 = relative_luminance(fg_hex)
    l2 = relative_luminance(bg_hex)
    lighter = max(l1, l2)
    darker = min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


@dataclass(frozen=True)
class ColorTokens:
    """Tokens cromáticos oficiais da Nexotiva (institucionais, sidebar, superfícies e semânticos)."""

    # Marca institucional
    primary: str
    primary_hover: str
    primary_light: str
    primary_dark: str
    tech_blue: str
    tech_blue_hover: str
    productive_green: str
    teal_accent: str
    lime_accent: str
    amber_accent: str

    # Superfícies e neutros
    bg_main: str
    bg_card: str
    border: str
    border_control: str
    border_subtle: str
    border_focus: str

    # Barra lateral (pares ajustados WCAG 2.2 — NEX-BRAND-001 v0.2 Seção 5.2)
    bg_sidebar: str
    sidebar_text: str
    sidebar_text_active: str
    sidebar_item_hover: str
    sidebar_item_active: str
    sidebar_active_indicator: str
    sidebar_focus_ring: str
    sidebar_divider: str
    sidebar_user_card: str
    sidebar_user_role: str
    sidebar_logout: str

    # Tipografia
    text_primary: str
    text_secondary: str
    text_muted: str
    text_white: str

    # Semânticas (separadas das cores de marca; WCAG 1.4.1 com ícone/texto)
    income_green: str
    income_bg: str
    expense_red: str
    expense_bg: str
    warning_amber: str
    warning_border: str
    warning_bg: str
    info_blue: str
    info_bg: str

    # Cor da marca nas áreas que eram verde-escuras (menu lateral, botões principais) — pedidos do
    # responsável pelo produto, 11/12/2026: "para as áreas que estão em verde escuro" e "tente essa cor
    # #0f7566". Texto branco 5,6:1 (AA). O verde-escuro ``primary`` segue como cor de texto e ícone.
    brand_surface: str = "#0F7566"
    brand_surface_hover: str = "#0D6357"  # mesmo matiz (171°), mais escuro: branco 7,1:1
    brand_surface_pressed: str = "#0A5147"
    on_brand_surface: str = "#FFFFFF"

    # Seleção no mesmo matiz — "uma cor de destaque que não mude tanto o tom". Na página branca, a aba
    # selecionada é o próprio #0F7566 (5,6:1 contra o branco); o turquesa claro sumiria ali (1,2:1).
    selected_accent: str = "#0F7566"
    selected_text: str = "#FFFFFF"
    tab_idle_bg: str = "#E2E8F0"
    tab_hover_bg: str = "#DBFAF6"


@dataclass(frozen=True)
class TypographyTokens:
    """Tokens tipográficos híbridos (DEC-03)."""

    brand_family: str = "'Montserrat', 'Segoe UI', Arial, sans-serif"
    tabular_family: str = "'Segoe UI', Arial, sans-serif"
    size_xs: int = 12  # Piso mínimo rural (NEX-BRAND-002 Seção 11)
    size_sm: int = 12
    size_base: int = 13
    size_md: int = 14
    size_lg: int = 16
    size_xl: int = 20
    size_2xl: int = 24


@dataclass(frozen=True)
class SpacingTokens:
    """Escala de espaçamento em múltiplos de 4 px."""

    xs: int = 4
    sm: int = 8
    md: int = 12
    lg: int = 16
    xl: int = 20
    xxl: int = 24
    xxxl: int = 32


@dataclass(frozen=True)
class RadiusTokens:
    """Raios de borda padronizados."""

    control: int = 6
    card: int = 10
    brand_badge: int = 14
    pill: int = 999


@dataclass(frozen=True)
class ElevationTokens:
    """Tokens de separação visual (sem sombras pesadas que comprometam legibilidade)."""

    card_border_width: int = 1
    focus_ring_width: int = 2


@dataclass(frozen=True)
class ThemeSpec:
    """Especificação completa de um tema do Design System Nexotiva."""

    name: str
    active: bool
    colors: ColorTokens
    typography: TypographyTokens = TypographyTokens()
    spacing: SpacingTokens = SpacingTokens()
    radius: RadiusTokens = RadiusTokens()
    elevation: ElevationTokens = ElevationTokens()


LIGHT_THEME = ThemeSpec(
    name="light",
    active=True,
    colors=ColorTokens(
        # Marca institucional
        primary="#075E3B",
        primary_hover="#05472C",
        primary_light="#E6F4EE",
        primary_dark="#043A24",
        tech_blue="#0B5FA5",
        tech_blue_hover="#094D86",
        productive_green="#2E8B57",
        teal_accent="#008D91",
        lime_accent="#A7D400",
        amber_accent="#F2B705",
        # Superfícies e neutros
        bg_main="#F8FAFC",
        bg_card="#FFFFFF",
        border="#E6E6E6",
        border_control="#64748B",
        border_subtle="#E2E8F0",
        border_focus="#0B5FA5",
        # Barra lateral clara, como na referência do responsável pelo produto ("perfil mais
        # profissional", Inc 147): texto cinza-escuro e só o item ativo cheio na cor da marca #0F7566.
        bg_sidebar="#F6F8FA",
        sidebar_text="#334155",  # 9,6:1 AAA
        sidebar_text_active="#FFFFFF",  # texto do item ativo, sobre #0F7566 (5,6:1)
        sidebar_item_hover="#DBFAF6",  # mesmo matiz da marca, bem claro
        sidebar_item_active="#0F7566",  # = brand_surface
        sidebar_active_indicator="#0F7566",
        sidebar_focus_ring="#0B5FA5",
        sidebar_divider="#E2E8F0",
        sidebar_user_card="#FFFFFF",
        sidebar_user_role="#0F7566",
        sidebar_logout="#B91C1C",
        # Tipografia
        text_primary="#0F172A",
        text_secondary="#334155",
        text_muted="#475569",
        text_white="#FFFFFF",
        # Semânticas
        income_green="#15803D",
        income_bg="#DCFCE7",
        expense_red="#B91C1C",
        expense_bg="#FEE2E2",
        warning_amber="#92400E",
        warning_border="#F2B705",
        warning_bg="#FEF3C7",
        info_blue="#0B5FA5",
        info_bg="#DBEAFE",
    ),
)

# Estruturas preparadas para evolução futura (DEC-05: não ativadas na UI nesta fase)
DARK_THEME = ThemeSpec(
    name="dark",
    active=False,
    colors=ColorTokens(
        primary="#2E8B57",
        primary_hover="#3AA368",
        primary_light="#114D34",
        primary_dark="#043A24",
        tech_blue="#38BDF8",
        tech_blue_hover="#0EA5E9",
        productive_green="#2E8B57",
        teal_accent="#2DD4BF",
        lime_accent="#A7D400",
        amber_accent="#F2B705",
        bg_main="#0F172A",
        bg_card="#1E293B",
        border="#334155",
        border_control="#94A3B8",
        border_subtle="#334155",
        border_focus="#A7D400",
        bg_sidebar="#043A24",
        sidebar_text="#E2E8F0",
        sidebar_text_active="#FFFFFF",
        sidebar_item_hover="#075E3B",
        sidebar_item_active="#0E7149",
        sidebar_active_indicator="#A7D400",
        sidebar_focus_ring="#A7D400",
        sidebar_divider="#0E7149",
        sidebar_user_card="#032C1B",
        sidebar_user_role="#A7D400",
        sidebar_logout="#FCA5A5",
        text_primary="#F8FAFC",
        text_secondary="#CBD5E1",
        text_muted="#94A3B8",
        text_white="#FFFFFF",
        income_green="#4ADE80",
        income_bg="#14532D",
        expense_red="#FCA5A5",
        expense_bg="#7F1D1D",
        warning_amber="#FDE68A",
        warning_border="#F2B705",
        warning_bg="#78350F",
        info_blue="#93C5FD",
        info_bg="#1E3A8A",
    ),
)

HIGH_CONTRAST_THEME = ThemeSpec(
    name="high_contrast",
    active=False,
    colors=ColorTokens(
        primary="#004D2E",
        primary_hover="#003821",
        primary_light="#E6F4EE",
        primary_dark="#002918",
        tech_blue="#004A8F",
        tech_blue_hover="#003566",
        productive_green="#005A32",
        teal_accent="#005F63",
        lime_accent="#A7D400",
        amber_accent="#F2B705",
        bg_main="#FFFFFF",
        bg_card="#FFFFFF",
        border="#0F172A",
        border_control="#0F172A",
        border_subtle="#334155",
        border_focus="#004A8F",
        bg_sidebar="#003821",
        sidebar_text="#FFFFFF",
        sidebar_text_active="#FFFFFF",
        sidebar_item_hover="#005231",
        sidebar_item_active="#002918",
        sidebar_active_indicator="#A7D400",
        sidebar_focus_ring="#A7D400",
        sidebar_divider="#FFFFFF",
        sidebar_user_card="#002214",
        sidebar_user_role="#A7D400",
        sidebar_logout="#FFD6D6",
        text_primary="#000000",
        text_secondary="#0F172A",
        text_muted="#1E293B",
        text_white="#FFFFFF",
        income_green="#005A2B",
        income_bg="#DCFCE7",
        expense_red="#8F0000",
        expense_bg="#FEE2E2",
        warning_amber="#663000",
        warning_border="#000000",
        warning_bg="#FEF3C7",
        info_blue="#004A8F",
        info_bg="#DBEAFE",
    ),
)

ACTIVE_THEME: ThemeSpec = LIGHT_THEME

THEMES: dict[str, ThemeSpec] = {
    "light": LIGHT_THEME,
    "dark": DARK_THEME,
    "high_contrast": HIGH_CONTRAST_THEME,
}
