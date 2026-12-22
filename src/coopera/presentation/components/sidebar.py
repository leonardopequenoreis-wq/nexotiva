# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Menu lateral de navegação (Sidebar) Nexotiva com ícones SVG lineares, RBAC e WCAG 2.2."""

from __future__ import annotations

import itertools

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.config import config
from coopera.domain.value_objects import Permission
from coopera.presentation.components.brand_logo import BrandLogo, load_sidebar_icon
from coopera.presentation.styles.tokens import ACTIVE_THEME


class Sidebar(QFrame):
    """Barra lateral de navegação Nexotiva com filtros visuais RBAC e ícones vetoriais."""

    navigate = Signal(str)  # Emite o identificador da view (ex: 'dashboard', 'members', 'finance')
    logout_requested = Signal()  # Emite quando o operador clica em Sair
    about_requested = Signal()  # Emite quando o operador clica em Sobre a Nexotiva
    collapsed_changed = Signal(bool)  # Emite True ao recolher e False ao abrir a barra lateral

    def __init__(self, parent=None):
        super().__init__(parent)
        c = ACTIVE_THEME.colors
        t = ACTIVE_THEME.typography
        self._active_key = "dashboard"
        self._collapsed = False

        self.setFixedWidth(224)
        self.setObjectName("sidebar")

        self.setStyleSheet(f"""
            QFrame#sidebar {{
                background-color: {c.bg_sidebar};
                border: none;
                border-right: 1px solid {c.border_subtle};
            }}
            QLabel {{
                background: transparent;
            }}
            QPushButton.navBtn {{
                font-family: {t.brand_family};
                background-color: transparent;
                color: {c.sidebar_text};
                border: none;
                border-radius: 6px;
                text-align: left;
                /* Compacto (Inc 151, decisão "Compactar itens"): os 16 itens cabem sem rolar em
                   1456×819; cada item continua com mais de 24 px de altura (WCAG 2.5.8). */
                padding: 5px 12px;
                font-size: 13px;
                font-weight: 500;
            }}
            QPushButton.navBtn:hover {{
                background-color: {c.sidebar_item_hover};
                color: {c.sidebar_text};
            }}
            QPushButton.navBtn.active {{
                background-color: {c.sidebar_item_active};
                color: {c.sidebar_text_active};
                font-weight: 700;
                border-left: 4px solid {c.sidebar_active_indicator};
            }}
            QPushButton.navBtn:focus {{
                border: 2px solid {c.sidebar_focus_ring};
                color: {c.sidebar_text};
            }}
            QPushButton.navBtn.active:hover, QPushButton.navBtn.active:focus {{
                background-color: {c.sidebar_item_active};
                color: {c.sidebar_text_active};
            }}
            QPushButton.navBtn.active:focus {{
                border: 2px solid {c.sidebar_text_active};
                border-left: 4px solid {c.sidebar_active_indicator};
            }}
            QPushButton.navBtn:disabled {{
                color: #94A3B8;
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 14, 12, 14)
        layout.setSpacing(6)

        # Cabeçalho da marca Nexotiva: versão colorida, sobre o menu claro (Inc 147). A negativa traz
        # letras brancas e um retângulo verde-escuro próprio.
        brand_layout = QVBoxLayout()
        brand_layout.setContentsMargins(4, 0, 4, 6)
        brand_layout.setSpacing(4)

        self.brand_logo = BrandLogo(
            variant="horizontal",
            height=42,
            accessible_name=f"{config.app_name} — {config.app_subtitle}",
            parent=self,
        )
        brand_layout.addWidget(self.brand_logo, alignment=Qt.AlignmentFlag.AlignLeft)

        app_sub = QLabel(config.app_subtitle)
        app_sub.setStyleSheet(
            f"font-family: {t.tabular_family}; font-size: 12px; color: {c.sidebar_text}; font-weight: 500;"
        )
        brand_layout.addWidget(app_sub)
        layout.addLayout(brand_layout)

        # Card de Identificação do Operador (branco com borda suave sobre o menu claro)
        self.user_card = QFrame()
        self.user_card.setObjectName("sidebarUserCard")
        self.user_card.setStyleSheet(
            f"QFrame#sidebarUserCard {{ background-color: {c.sidebar_user_card}; border: 1px solid {c.border_subtle}; border-radius: 8px; padding: 6px 8px; margin-bottom: 4px; }}"
        )
        user_card_layout = QVBoxLayout(self.user_card)
        user_card_layout.setContentsMargins(6, 4, 6, 4)
        user_card_layout.setSpacing(2)

        user_top = QHBoxLayout()
        self.lbl_user_name = QLabel("Operador")
        self.lbl_user_name.setStyleSheet(
            f"color: {c.sidebar_text}; font-weight: 700; font-size: 12.5px;"
        )
        user_top.addWidget(self.lbl_user_name)
        user_top.addStretch()

        self.btn_logout = QPushButton(" Sair")
        self.btn_logout.setIcon(load_sidebar_icon("logout", color=c.sidebar_logout, size=15))
        self.btn_logout.setIconSize(QSize(15, 15))
        self.btn_logout.setAccessibleName("Encerrar sessão do operador")
        self.btn_logout.setCursor(Qt.CursorShape.PointingHandCursor)
        # U8 (Inc 224): com 20 px de altura o clique escapava; 28 px passa do alvo mínimo de 24 px.
        self.btn_logout.setMinimumHeight(28)
        self.btn_logout.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {c.sidebar_logout}; border: none; "
            "font-size: 12px; font-weight: 700; padding: 4px 10px; border-radius: 4px; }"
            f"QPushButton:hover {{ background-color: {c.sidebar_item_hover}; }}"
            f"QPushButton:focus {{ border: 2px solid {c.sidebar_focus_ring}; }}"
        )
        self.btn_logout.clicked.connect(self.logout_requested.emit)
        user_top.addWidget(self.btn_logout)
        user_card_layout.addLayout(user_top)

        self.lbl_user_role = QLabel("Perfil")
        self.lbl_user_role.setStyleSheet(
            f"color: {c.sidebar_user_role}; font-size: 12px; font-weight: 600;"
        )
        user_card_layout.addWidget(self.lbl_user_role)

        layout.addWidget(self.user_card)

        # Botões de Navegação em área rolável (evita sobreposição em telas compactas 980x620)
        self.buttons: dict[str, QPushButton] = {}
        self.nav_scroll = QScrollArea()
        self.nav_scroll.setWidgetResizable(True)
        self.nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.nav_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.nav_scroll.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        nav_container = QWidget()
        # Só o próprio contêiner: sem seletor, a regra valia também para os botões e, por ser a folha
        # mais próxima, apagava o fundo do item ativo e do item sob o mouse (Inc 147).
        nav_container.setObjectName("navContainer")
        nav_container.setStyleSheet("QWidget#navContainer { background: transparent; }")
        nav_layout = QVBoxLayout(nav_container)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(3)

        self._add_nav_item(nav_layout, "dashboard", "Painel Inicial", enabled=True)
        self._add_nav_item(nav_layout, "members", "Cooperados", enabled=True)
        self._add_nav_item(nav_layout, "production", "Produção", enabled=True)
        self._add_nav_item(nav_layout, "receiving", "Recebimentos", enabled=True)
        self._add_nav_item(nav_layout, "management", "Análise Gerencial", enabled=True)
        self._add_nav_item(nav_layout, "planning", "Planejamento", enabled=True)
        self._add_nav_item(nav_layout, "finance", "Financeiro", enabled=True)
        self._add_nav_item(nav_layout, "sales", "Vendas", enabled=True)
        self._add_nav_item(nav_layout, "inventory", "Estoque", enabled=True)
        self._add_nav_item(nav_layout, "costs", "Custos de Produção", enabled=True)
        self._add_nav_item(nav_layout, "economic", "Indicadores", enabled=True)
        self._add_nav_item(nav_layout, "reports", "Relatórios", enabled=True)

        # Divisor administrativo (oculto quando o perfil não tem itens abaixo dele — J11-05)
        self._admin_divider = QFrame()
        self._admin_divider.setFrameShape(QFrame.Shape.HLine)
        self._admin_divider.setStyleSheet(f"background-color: {c.sidebar_divider}; margin: 4px 0;")
        self._admin_divider.setFixedHeight(1)
        nav_layout.addWidget(self._admin_divider)

        self._add_nav_item(nav_layout, "sync", "Sincronização", enabled=True)
        self._add_nav_item(nav_layout, "backup", "Cópias de Segurança", enabled=True)
        self._add_nav_item(nav_layout, "audit", "Auditoria", enabled=True)
        self._add_nav_item(nav_layout, "users", "Operadores", enabled=True)

        nav_layout.addStretch()
        self.nav_scroll.setWidget(nav_container)
        layout.addWidget(self.nav_scroll, 1)

        # Rodapé da Barra Lateral
        footer = QFrame()
        footer.setObjectName("sidebarFooter")
        footer.setStyleSheet(
            f"QFrame#sidebarFooter {{ background-color: transparent; border-top: 1px solid {c.sidebar_divider}; }}"
        )
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(4, 8, 4, 0)
        footer_layout.setSpacing(4)

        offline_box = QHBoxLayout()
        offline_box.setSpacing(6)
        dot = QFrame()
        dot.setObjectName("offlineStatusDot")
        dot.setFixedSize(8, 8)
        dot.setStyleSheet(
            f"QFrame#offlineStatusDot {{ background-color: {c.sidebar_active_indicator}; "
            "border-radius: 4px; border: none; }"
        )
        status_lbl = QLabel("Funciona sem internet")
        status_lbl.setStyleSheet(
            f"color: {c.sidebar_text}; font-size: 12px; font-weight: 600; background: transparent;"
        )
        offline_box.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
        offline_box.addWidget(status_lbl)
        offline_box.addStretch()
        footer_layout.addLayout(offline_box)

        self.btn_about = QPushButton(f"  Sobre a {config.app_name} (v{config.version})")
        self.btn_about.setIcon(load_sidebar_icon("about", color=c.sidebar_text, size=15))
        self.btn_about.setIconSize(QSize(15, 15))
        self.btn_about.setAccessibleName(f"Sobre a {config.app_name}")
        self.btn_about.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_about.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {c.sidebar_text}; border: none; "
            "text-align: left; font-size: 12px; font-weight: 500; padding: 4px 6px; border-radius: 4px; }"
            f"QPushButton:hover {{ background-color: {c.sidebar_item_hover}; color: {c.sidebar_text}; }}"
            f"QPushButton:focus {{ border: 2px solid {c.sidebar_focus_ring}; }}"
        )
        self.btn_about.clicked.connect(self.about_requested.emit)
        footer_layout.addWidget(self.btn_about)

        layout.addWidget(footer)

        # V-06: mantém o botão Sair ao final da ordem de Tab da barra lateral,
        # evitando que o foco inicial caia sobre encerramento de sessão após o login.
        nav_btns = list(self.buttons.values())
        for prev_btn, next_btn in itertools.pairwise(nav_btns):
            QWidget.setTabOrder(prev_btn, next_btn)
        if nav_btns:
            QWidget.setTabOrder(nav_btns[-1], self.btn_about)
        QWidget.setTabOrder(self.btn_about, self.btn_logout)

        # Ativa o dashboard por padrão
        self.set_active("dashboard")

    def _add_nav_item(
        self, layout: QVBoxLayout, key: str, text: str, enabled: bool = True
    ) -> None:
        c = ACTIVE_THEME.colors
        btn = QPushButton(f"  {text}")
        btn.setIcon(load_sidebar_icon(key, color=c.sidebar_text, size=18))
        btn.setIconSize(QSize(18, 18))
        btn.setAccessibleName(text.strip())
        btn.setProperty("class", "navBtn")
        btn.setEnabled(enabled)
        btn.setCursor(
            Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ForbiddenCursor
        )
        btn.clicked.connect(lambda: self._on_nav_clicked(key))

        self.buttons[key] = btn
        layout.addWidget(btn)

    def _on_nav_clicked(self, key: str) -> None:
        self.set_active(key)
        self.navigate.emit(key)

    def set_active(self, key: str) -> None:
        """Marca o botão correspondente como ativo visualmente e ajusta a cor do ícone SVG."""
        c = ACTIVE_THEME.colors
        self._active_key = key
        for k, btn in self.buttons.items():
            is_active = k == key
            btn.setProperty("class", "navBtn active" if is_active else "navBtn")
            icon_color = c.sidebar_text_active if is_active else c.sidebar_text
            btn.setIcon(load_sidebar_icon(k, color=icon_color, size=18))
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def apply_user_session(self, user: UserDTO | None) -> None:
        """Aplica permissões visuais e atualiza o card do operador ativo."""
        if not user:
            self.lbl_user_name.setText("Desconectado")
            self.lbl_user_role.setText("Nenhum operador ativo")
            for btn in self.buttons.values():
                btn.setVisible(False)
            self._admin_divider.setVisible(False)
            return

        self.lbl_user_name.setText(user.full_name.split()[0] if user.full_name else user.username)
        self.lbl_user_role.setText(user.role_label)

        # Decidido em 20/12/2026 ("Manter oculto", J1-08): sem painel de campo próprio; o Painel
        # Inicial (indicadores financeiros) fica oculto para TECNICO, que vai direto às telas de campo.
        perms_map = {
            "dashboard": SessionContext.has_permission(Permission.FINANCE_READ),
            "management": SessionContext.has_permission(Permission.FINANCE_READ),
            "planning": SessionContext.has_permission(Permission.COSTS_READ),
            "members": SessionContext.has_permission(Permission.MEMBER_READ),
            "production": SessionContext.has_permission(Permission.PRODUCTION_READ),
            "receiving": SessionContext.has_permission(Permission.RECEIVING_READ),
            "finance": SessionContext.has_permission(Permission.FINANCE_READ),
            "sales": SessionContext.has_permission(Permission.SALES_READ),
            "inventory": SessionContext.has_permission(Permission.INVENTORY_READ),
            "costs": SessionContext.has_permission(Permission.COSTS_READ),
            "economic": SessionContext.has_permission(Permission.COSTS_READ),
            "reports": SessionContext.has_permission(Permission.REPORT_VIEW),
            "sync": (
                SessionContext.has_permission(Permission.SYNC_EXECUTE)
                or SessionContext.has_permission(Permission.SYNC_RESOLVE_CONFLICT)
                or SessionContext.has_permission(Permission.SYNC_MANAGE_DEVICE)
            ),
            "backup": (
                SessionContext.has_permission(Permission.BACKUP_CREATE)
                or SessionContext.has_permission(Permission.BACKUP_RESTORE)
            ),
            "audit": SessionContext.has_permission(Permission.AUDIT_READ),
            "users": SessionContext.has_permission(Permission.USER_MANAGE),
        }

        for key, btn in self.buttons.items():
            visible = perms_map.get(key, True)
            btn.setVisible(visible)
        has_admin_items = any(perms_map.get(k, False) for k in ("sync", "backup", "audit", "users"))
        self._admin_divider.setVisible(has_admin_items)

    @property
    def is_collapsed(self) -> bool:
        """Indica se a barra lateral está recolhida."""
        return self._collapsed

    def set_collapsed(self, collapsed: bool) -> None:
        """Recolhe ou abre a barra lateral e notifica observadores."""
        target = bool(collapsed)
        if self._collapsed == target and self.isVisible() == (not target):
            return
        self._collapsed = target
        self.setVisible(not target)
        self.collapsed_changed.emit(self._collapsed)

    def toggle_collapsed(self) -> bool:
        """Alterna entre recolhida e aberta, retornando o novo estado recolhido."""
        self.set_collapsed(not self._collapsed)
        return self._collapsed
