# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Gerador de folha de estilos QSS unificada do Design System Nexotiva."""

from __future__ import annotations

from coopera.presentation.styles.fonts import get_presentation_assets_dir
from coopera.presentation.styles.tokens import ACTIVE_THEME, ThemeSpec


def get_application_stylesheet(theme: ThemeSpec = ACTIVE_THEME) -> str:
    """Gera a folha de estilo QSS global da aplicação a partir dos tokens do tema ativo.

    Aplica tipografia híbrida (DEC-03): Montserrat para títulos, cabeçalhos, cards e botões
    principais; Segoe UI para tabelas densas e campos numéricos/monetários.
    """
    c = theme.colors
    t = theme.typography
    r = theme.radius
    check_icon = (get_presentation_assets_dir() / "icons" / "check_on_brand.svg").as_posix()
    chevron_icon = (get_presentation_assets_dir() / "icons" / "chevron_down.svg").as_posix()

    return f"""
    /* Estilo Geral da Aplicação (piso mínimo 12 px; base 13 px) */
    QWidget {{
        font-family: {t.tabular_family};
        font-size: {t.size_base}px;
        color: {c.text_primary};
        background-color: {c.bg_main};
    }}

    /* Janela Principal */
    QMainWindow {{
        background-color: {c.bg_main};
    }}

    /* Cabeçalhos e Títulos (Montserrat) */
    QLabel#viewTitle {{
        font-family: {t.brand_family};
        font-size: {t.size_xl}px;
        font-weight: 700;
        color: {c.primary};
        margin-bottom: 2px;
    }}

    QLabel#viewSubtitle {{
        font-family: {t.tabular_family};
        font-size: {t.size_base}px;
        color: {c.text_secondary};
    }}

    QLabel#sectionTitle {{
        font-family: {t.brand_family};
        font-size: {t.size_lg}px;
        font-weight: 600;
        color: {c.primary};
    }}

    /* Botões Primários na cor da marca #0F7566 com texto branco (5,6:1 AA; Inc 147 / Inc 200 V-03) */
    QPushButton#primaryBtn {{
        font-family: {t.brand_family};
        background-color: {c.brand_surface};
        color: {c.on_brand_surface};
        border: 2px solid transparent;
        border-radius: {r.control}px;
        padding: 7px 20px;
        font-size: {t.size_base}px;
        font-weight: 600;
        min-height: 22px;
    }}

    QPushButton#primaryBtn:hover {{
        background-color: {c.brand_surface_hover};
    }}

    QPushButton#primaryBtn:pressed {{
        background-color: {c.brand_surface_pressed};
    }}

    QPushButton#primaryBtn:focus {{
        border: 2px solid {c.border_focus};
    }}

    QPushButton#primaryBtn:disabled {{
        background-color: {c.bg_main};
        color: {c.text_muted};
        border: 1px solid {c.border};
    }}

    /* Botão Tecnológico Secundário (Azul tecnológico #0B5FA5 — 6,57:1 AA+; Inc 200 V-03) */
    QPushButton#techBtn {{
        font-family: {t.brand_family};
        background-color: {c.tech_blue};
        color: {c.text_white};
        border: 2px solid transparent;
        border-radius: {r.control}px;
        padding: 7px 20px;
        font-size: {t.size_base}px;
        font-weight: 600;
        min-height: 22px;
    }}

    QPushButton#techBtn:hover {{
        background-color: {c.tech_blue_hover};
    }}

    QPushButton#techBtn:focus {{
        border: 2px solid {c.text_primary};
    }}

    /* Botões Secundários (borda >= 3:1 WCAG 1.4.11; folga de largura sob DirectWrite DPI) */
    QPushButton#secondaryBtn {{
        font-family: {t.brand_family};
        background-color: {c.bg_card};
        color: {c.text_primary};
        border: 1px solid {c.border_control};
        border-radius: {r.control}px;
        padding: 7px 14px;
        font-size: {t.size_base}px;
        font-weight: 500;
        min-height: 22px;
    }}

    QPushButton#secondaryBtn:hover {{
        background-color: {c.bg_main};
        border-color: {c.text_primary};
    }}

    QPushButton#secondaryBtn:focus {{
        border: 2px solid {c.border_focus};
        padding: 6px 13px;
    }}

    QPushButton#secondaryBtn:disabled {{
        background-color: {c.bg_main};
        color: {c.text_muted};
        border-color: {c.border};
    }}

    /* Botão comum, sem estilo próprio (Inc 148): com a folha global, o estilo "windows11" do Qt o
       desenhava sem moldura, parecendo texto solto. Botões com nome (#primaryBtn etc.) e com
       folha própria continuam com o visual deles; setFlat(True) segue sem moldura. */
    QPushButton {{
        background-color: {c.bg_card};
        color: {c.text_primary};
        border: 1px solid {c.border_control};
        border-radius: {r.control}px;
        padding: 6px 10px;
    }}

    QPushButton:hover {{
        background-color: {c.bg_main};
        border-color: {c.text_primary};
    }}

    QPushButton:flat {{
        background-color: transparent;
        border: none;
    }}

    /* Foco visível padrão de fallback para qualquer QPushButton (WCAG 2.4.7) */
    QPushButton:focus {{
        border: 2px solid {c.border_focus};
        padding: 5px 9px;
    }}

    /* Botão de texto desativado: a regra de QWidget acima dá a todo widget a cor do texto
       principal e cobria o cinza do Qt; os botões com estilo próprio têm regra :disabled mais
       específica e não mudam (incremento 54). */
    QPushButton:disabled {{
        color: {c.text_muted};
        border-color: {c.border};
    }}

    /* Botão Perigo/Exclusão */
    QPushButton#dangerBtn {{
        font-family: {t.brand_family};
        background-color: {c.expense_bg};
        color: {c.expense_red};
        border: 1px solid {c.expense_red};
        border-radius: {r.control}px;
        padding: 7px 16px;
        font-size: {t.size_base}px;
        font-weight: 600;
    }}

    QPushButton#dangerBtn:hover {{
        background-color: {c.expense_red};
        color: {c.text_white};
    }}

    QPushButton#dangerBtn:focus {{
        border: 2px solid {c.border_focus};
        padding: 6px 15px;
    }}

    QPushButton#dangerBtn:disabled {{
        background-color: {c.bg_main};
        color: {c.text_muted};
        border-color: {c.border};
    }}

    /* Indicadores de opção e de caixa de marcar (Inc 148): no estilo "windows11" a bolinha marcada
       e a caixa desmarcada não apareciam. Marcado = cor da marca. */
    QRadioButton::indicator, QCheckBox::indicator {{
        width: 16px;
        height: 16px;
        background-color: {c.bg_card};
        border: 1px solid {c.border_control};
    }}

    QRadioButton::indicator {{
        border-radius: 9px;
    }}

    QCheckBox::indicator {{
        border-radius: 4px;
    }}

    QRadioButton::indicator:checked {{
        width: 8px;
        height: 8px;
        border: 5px solid {c.brand_surface};
    }}

    QCheckBox::indicator:checked {{
        background-color: {c.brand_surface};
        border-color: {c.brand_surface};
        image: url("{check_icon}");
    }}

    QRadioButton::indicator:disabled, QCheckBox::indicator:disabled {{
        background-color: {c.bg_main};
        border-color: {c.border};
    }}

    QCheckBox:focus, QRadioButton:focus {{
        outline: 1px dotted {c.border_focus};
        color: {c.primary_dark};
    }}

    /* Campos de Entrada de Texto e Numéricos (Segoe UI — DEC-03; borda >= 3:1 WCAG 1.4.11) */
    QLineEdit, QDateEdit, QComboBox, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox {{
        font-family: {t.tabular_family};
        font-size: {t.size_base}px;
        background-color: {c.bg_card};
        border: 1px solid {c.border_control};
        border-radius: {r.control}px;
        padding: 6px 10px;
        color: {c.text_primary};
        selection-background-color: {c.selected_accent};
        selection-color: {c.selected_text};
    }}

    /* Data completa sem corte (Inc 148): "dd/mm/aaaa" + botão do calendário. */
    QDateEdit {{
        min-width: 96px;
    }}

    /* Botão da lista sem moldura própria: a do Qt deixava um traço cinza no canto da caixa. */
    QComboBox::drop-down, QDateEdit::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: center right;
        width: 22px;
        border: none;
        background: transparent;
    }}
    QComboBox::down-arrow, QDateEdit::down-arrow {{
        image: url("{chevron_icon}");
        width: 12px;
        height: 12px;
    }}

    QLineEdit:focus, QDateEdit:focus, QComboBox:focus, QTextEdit:focus,
    QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border: 2px solid {c.border_focus};
    }}

    /* Data que o programa não entendeu: borda de aviso até ser corrigida (DateField). */
    QDateEdit[invalidDate="true"] {{
        border: 2px solid {c.expense_red};
    }}

    QLineEdit:disabled, QDateEdit:disabled, QComboBox:disabled, QTextEdit:disabled {{
        background-color: {c.bg_main};
        color: {c.text_muted};
        border-color: {c.border};
    }}

    /* Tabelas Densas (Segoe UI — DEC-03) */
    QTableWidget, QTableView {{
        font-family: {t.tabular_family};
        font-size: {t.size_base}px;
        background-color: {c.bg_card};
        border: 1px solid {c.border_control};
        /* Canto quase reto (Inc 150): com o raio do cartão (10 px) o cabeçalho cobria a curva e a
           borda de cima aparecia solta, como uma linha acima da tabela. */
        border-radius: 3px;
        gridline-color: {c.border_subtle};
        /* U14 (Inc 224): a linha escolhida usa o mesmo verde forte das abas (contraste >= 3:1 com o
           fundo); o verde-claro anterior quase não se distinguia do branco. */
        selection-background-color: {c.selected_accent};
        selection-color: {c.selected_text};
    }}

    /* U14 (Inc 224): sem esta regra o estilo nativo do Windows 11 pinta a seleção por conta própria
       e ignora selection-background-color: a linha escolhida ficava branca, como as outras. */
    QTableWidget::item:selected, QTableView::item:selected {{
        background-color: {c.selected_accent};
        color: {c.selected_text};
    }}

    QTableWidget:focus, QTableView:focus {{
        border: 2px solid {c.border_focus};
    }}

    QHeaderView::section {{
        font-family: {t.tabular_family};
        background-color: {c.bg_main};
        color: {c.text_secondary};
        font-size: {t.size_sm}px;
        font-weight: 600;
        padding: 8px 10px;
        border: none;
        border-bottom: 1px solid {c.border};
    }}

    /* Banners Semânticos (StatusBanner) */
    QFrame#statusBanner {{
        border-radius: {r.card}px;
        padding: 8px 12px;
    }}

    /* Estado Vazio (EmptyState) */
    QFrame#emptyStateCard {{
        background-color: {c.bg_card};
        border: 1px dashed {c.border};
        border-radius: {r.card}px;
    }}

    /* Caixas de Diálogo / Modais */
    QDialog {{
        background-color: {c.bg_card};
    }}

    QDialog QLabel {{
        background-color: transparent;
    }}

    /* Scrollbars Limpas */
    QScrollBar:vertical {{
        background: {c.bg_main};
        width: 10px;
        margin: 0;
        border: none;
    }}
    QScrollBar:horizontal {{
        background: {c.bg_main};
        height: 10px;
        margin: 0;
        border: none;
    }}
    /* A alça usa a cor das bordas de controle (contraste >= 3:1): em cinza-claro ninguém percebia
       que o menu e as tabelas continuavam para baixo. */
    QScrollBar::handle:vertical {{
        background: {c.border_control};
        min-height: 28px;
        margin: 1px 2px;
        border-radius: 3px;
    }}
    QScrollBar::handle:horizontal {{
        background: {c.border_control};
        min-width: 28px;
        margin: 2px 1px;
        border-radius: 3px;
    }}
    QScrollBar::handle:hover {{
        background: {c.text_secondary};
    }}
    /* Sem estas regras o Qt desenha o trilho pontilhado e os botões antigos nas pontas. */
    QScrollBar::add-page, QScrollBar::sub-page {{
        background: transparent;
    }}
    QScrollBar::add-line, QScrollBar::sub-line {{
        width: 0;
        height: 0;
        border: none;
        background: transparent;
    }}

    /* Abas: a selecionada em destaque (#0F7566, texto branco, linha escura embaixo); as outras
       neutras; sob o mouse, turquesa bem claro. Regra única para todas as telas (Inc 147). */
    QTabBar::tab {{
        font-family: {t.brand_family};
        font-size: {t.size_base}px;
        font-weight: 600;
        background-color: {c.tab_idle_bg};
        color: {c.text_secondary};
        border: 1px solid {c.border_subtle};
        border-bottom: 3px solid {c.tab_idle_bg};
        border-top-left-radius: 6px;
        border-top-right-radius: 6px;
        padding: 8px 16px;
        margin-right: 4px;
    }}

    QTabBar::tab:hover:!selected {{
        background-color: {c.tab_hover_bg};
        border-bottom-color: {c.tab_hover_bg};
        color: {c.text_primary};
    }}

    QTabBar::tab:selected {{
        background-color: {c.selected_accent};
        color: {c.selected_text};
        font-weight: 700;
        border-color: {c.selected_accent};
        border-bottom: 3px solid {c.primary_dark};
    }}

    QTabBar::tab:disabled {{
        color: {c.text_muted};
    }}
    """
