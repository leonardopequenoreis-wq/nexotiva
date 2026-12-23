# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Tela de relatórios gerenciais e exportações de dados (COOPERA v0.5)."""

import calendar
from collections.abc import Callable
from datetime import date

from PySide6.QtCore import QDate, QEventLoop, QSize, Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from coopera.application.contribution_service import ContributionService
from coopera.application.document_service import DocumentService
from coopera.application.member_service import MemberService
from coopera.application.report_service import ReportService
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import Permission
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.background_task import NonClosableProgressDialog, ReportWorker
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.components.export_paths import default_export_path
from coopera.presentation.components.screen_feedback import reads_screen
from coopera.presentation.components.searchable_combo import (
    configure_searchable_combo,
    resolve_combo_data,
)
from coopera.presentation.styles.palette import palette
from coopera.presentation.styles.tokens import ACTIVE_THEME
from coopera.presentation.views.documents_panel import DocumentsPanel
from coopera.utils.formatting import format_member_display


class ReportsView(QWidget):
    """Tela principal para emissão de relatórios em PDF e exportação de dados (CSV/XLSX)."""

    def __init__(
        self,
        report_service: ReportService,
        member_service: MemberService,
        parent=None,
        *,
        document_service: DocumentService | None = None,
        contribution_service: ContributionService | None = None,
    ):
        super().__init__(parent)
        self.report_service = report_service
        self.member_service = member_service
        self.document_service = document_service
        self.contribution_service = contribution_service
        self.tabs: QTabWidget | None = None
        self.documents_panel: DocumentsPanel | None = None
        self._init_ui()

    def _init_ui(self) -> None:
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(16, 14, 16, 16)
        outer_layout.setSpacing(10)

        if self.document_service is not None:
            self.tabs = QTabWidget()
            self.tabs.setAccessibleName("Abas de relatórios e documentos")
            reports_tab = QWidget()
            main_layout = QVBoxLayout(reports_tab)
            main_layout.setContentsMargins(8, 8, 8, 8)
            main_layout.setSpacing(12)
        else:
            reports_tab = None
            main_layout = outer_layout

        # Barra de Descrição Superior
        desc_box = QFrame()
        desc_box.setObjectName("reportsDescBox")
        desc_box.setStyleSheet(
            f"QFrame#reportsDescBox {{ background-color: {palette.primary_light}; "
            f"border-left: 4px solid {palette.primary}; border-radius: 6px; padding: 10px; }}"
        )
        desc_layout = QVBoxLayout(desc_box)
        desc_layout.setContentsMargins(10, 4, 10, 4)
        desc_title = QLabel("Central de Relatórios Gerenciais & Exportação Interoperável")
        desc_title.setStyleSheet(
            f"font-size: 15px; font-weight: bold; color: {palette.primary_dark}; "
            "background: transparent; border: none;"
        )
        desc_text = QLabel(
            "Emita demonstrativos formais em PDF prontos para impressão A4 e prestação de contas em assembleias, "
            "ou exporte planilhas em Excel/CSV e conjuntos de dados pseudonimizados em conformidade com a LGPD."
        )
        desc_text.setStyleSheet(
            f"font-size: 12px; color: {palette.text_secondary}; background: transparent; border: none;"
        )
        desc_text.setWordWrap(True)
        desc_layout.addWidget(desc_title)
        desc_layout.addWidget(desc_text)
        main_layout.addWidget(desc_box)

        # Painel de Filtros Globais de Período (2 linhas para caber sem rolagem em 980x620)
        filter_group = QGroupBox("Parâmetros do Período de Emissão")
        filter_group.setStyleSheet(
            f"QGroupBox {{ font-weight: bold; font-size: 13px; color: {palette.text_primary}; "
            f"border: 1px solid {palette.border_control}; border-radius: 8px; margin-top: 10px; padding-top: 14px; }}"
            "QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0 5px; }"
        )
        filter_vbox = QVBoxLayout(filter_group)
        filter_vbox.setSpacing(8)

        radios_row = QHBoxLayout()
        radios_row.setSpacing(14)
        self.radio_all = QRadioButton("Todo o Histórico")
        self.radio_all.setAccessibleName("Período do relatório: Todo o Histórico")
        self.radio_current_month = QRadioButton("Mês Atual")
        self.radio_current_month.setAccessibleName("Período do relatório: Mês Atual")
        self.radio_custom = QRadioButton("Personalizado")
        self.radio_custom.setAccessibleName("Período do relatório: Personalizado")
        self.radio_current_month.setChecked(True)
        self.radio_all.toggled.connect(self._on_period_type_changed)
        self.radio_current_month.toggled.connect(self._on_period_type_changed)
        self.radio_custom.toggled.connect(self._on_period_type_changed)

        radios_row.addWidget(self.radio_current_month)
        radios_row.addWidget(self.radio_all)
        radios_row.addWidget(self.radio_custom)
        radios_row.addStretch()
        filter_vbox.addLayout(radios_row)

        dates_row = QHBoxLayout()
        dates_row.setSpacing(10)
        lbl_de = QLabel("De:")
        self.date_start = QDateEdit()
        self.date_start.setAccessibleName("Data inicial do período do relatório")
        self.date_start.setCalendarPopup(True)
        self.date_start.setDate(QDate.currentDate().addMonths(-1))
        self.date_start.setDisplayFormat("dd/MM/yyyy")
        self.date_start.setEnabled(False)
        lbl_de.setBuddy(self.date_start)
        dates_row.addWidget(lbl_de)
        dates_row.addWidget(self.date_start)

        lbl_ate = QLabel("Até:")
        self.date_end = QDateEdit()
        self.date_end.setAccessibleName("Data final do período do relatório")
        self.date_end.setCalendarPopup(True)
        self.date_end.setDate(QDate.currentDate())
        self.date_end.setDisplayFormat("dd/MM/yyyy")
        self.date_end.setEnabled(False)
        lbl_ate.setBuddy(self.date_end)
        dates_row.addWidget(lbl_ate)
        dates_row.addWidget(self.date_end)
        dates_row.addStretch()
        filter_vbox.addLayout(dates_row)
        self._sync_current_month_dates()

        main_layout.addWidget(filter_group)

        # Área Rolável Vertical com os Cards de Relatórios (sem rolagem horizontal em 980x620)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        scroll.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_content = QWidget()
        scroll_content.setStyleSheet("background: transparent;")
        cards_grid = QGridLayout(scroll_content)
        cards_grid.setContentsMargins(0, 0, 4, 0)
        cards_grid.setSpacing(12)
        cards_grid.setColumnStretch(0, 1)
        cards_grid.setColumnStretch(1, 1)

        # 1. Card Financeiro
        card_fin = self._create_report_card(
            title="Demonstrativo Financeiro do Período",
            desc="Extrato consolidado de receitas, despesas operacionais e saldo contábil com discriminação detalhada por categoria.",
            icon="finance",
            btn_pdf_text="Gerar Relatório PDF",
            pdf_handler=self._generate_financial_pdf,
            btn_export_text="Exportar Planilha (XLSX)",
            export_handler=self._export_financial_xlsx,
        )
        self.btn_financial_pdf = card_fin._primary_button
        self.btn_financial_xlsx = card_fin._secondary_button
        cards_grid.addWidget(card_fin, 0, 0)

        # 2. Card Produção Agroextrativista
        card_prod = self._create_report_card(
            title="Colheitas por Cooperado",
            desc="Volumes colhidos dos SAFs, preços pagos, lotes e valor total gerado por família cooperada.",
            icon="production",
            btn_pdf_text="Gerar Relatório PDF",
            pdf_handler=self._generate_production_pdf,
            btn_export_text="Exportar Planilha (XLSX)",
            export_handler=self._export_production_xlsx,
            extra_widget=self._build_member_filter(),
        )
        self.btn_production_pdf = card_prod._primary_button
        self.btn_production_xlsx = card_prod._secondary_button
        cards_grid.addWidget(card_prod, 0, 1)

        # 3. Card Viabilidade e Indicadores Econômicos
        card_eco = self._create_report_card(
            title="Boletim de Indicadores Econômicos",
            desc="Custo Unitário de Produção (CUP), Margem Bruta (R$ e %), Ponto de Equilíbrio e Receita Média por Cooperado.",
            icon="economic",
            btn_pdf_text="Gerar Relatório PDF",
            pdf_handler=self._generate_economic_pdf,
            btn_export_text="Exportar Planilha (XLSX)",
            export_handler=self._export_economic_xlsx,
        )
        self.btn_economic_pdf = card_eco._primary_button
        self.btn_economic_xlsx = card_eco._secondary_button
        cards_grid.addWidget(card_eco, 1, 0)

        # 4. Card Extrator de Base Analítica Pseudonimizada (LGPD)
        card_lgpd = self._create_report_card(
            title="Base Analítica Pseudonimizada (LGPD)",
            desc="Conjunto de dados 100% pseudonimizado em conformidade com a LGPD para análises socioeconômicas, auditorias e prestação de contas.",
            icon="reports",
            btn_pdf_text="Extrair Base Completa (XLSX)",
            pdf_handler=self._export_research_xlsx,
            btn_export_text="Exportar CSV (pt-BR)",
            export_handler=self._export_research_csv,
            is_analytical=True,
        )
        self.btn_research_xlsx = card_lgpd._primary_button
        self.btn_research_csv = card_lgpd._secondary_button
        cards_grid.addWidget(card_lgpd, 1, 1)

        # 5. Card Comprovante / Extrato Individual do Cooperado (PDF)
        card_individual = self._create_report_card(
            title="Extrato Individual do Cooperado",
            desc="Comprovante formal em PDF pronto para assinatura com as colheitas, as entregas, o saldo em custódia e as movimentações financeiras de um cooperado específico.",
            icon="members",
            btn_pdf_text="Emitir Extrato Individual (PDF)",
            pdf_handler=self._generate_member_statement_pdf,
            btn_export_text=None,
            export_handler=None,
            extra_widget=self._build_individual_member_filter(),
        )
        self.btn_individual_pdf = card_individual._primary_button
        cards_grid.addWidget(card_individual, 2, 0)

        # 6. Card Prestação de Contas das Contribuições (CND12)
        card_contrib = self._create_report_card(
            title="Prestação de Contas — Contribuições",
            desc="Demonstrativo A4 em PDF com arrecadação de contribuições por política/modalidade e transparência das despesas operacionais do período.",
            icon="finance",
            btn_pdf_text="Emitir Prestação de Contas (PDF)",
            pdf_handler=self._generate_contribution_accountability_pdf,
            btn_export_text=None,
            export_handler=None,
        )
        self.btn_contrib_pdf = card_contrib._primary_button
        cards_grid.addWidget(card_contrib, 2, 1)

        scroll.setWidget(scroll_content)
        main_layout.addWidget(scroll)

        if self.tabs is not None and reports_tab is not None and self.document_service is not None:
            self.tabs.addTab(reports_tab, "Relatórios && Exportações")
            self.documents_panel = DocumentsPanel(
                self.document_service,
                self.member_service,
                parent=self,
            )
            self.tabs.addTab(self.documents_panel, "Documentos && Pendências")
            outer_layout.addWidget(self.tabs)

        self._update_action_states()

    def _create_report_card(
        self,
        title: str,
        desc: str,
        icon: str,
        btn_pdf_text: str,
        pdf_handler,
        btn_export_text: str | None = None,
        export_handler=None,
        extra_widget: QWidget | None = None,
        is_analytical: bool = False,
    ) -> QFrame:
        card = QFrame()
        card.setObjectName("reportCard")
        # E4-10 / NEX-E4-005: Azul tecnológico #0B5FA5 (6,57:1 AA+) no card analítico LGPD
        accent_color = palette.tech_blue if is_analytical else palette.primary
        # Botão: a cor da marca com texto escuro em todos os cartões (Inc 147). Inc 222 (pedido de
        # 20/12/2026): "Extrair Base Completa (XLSX)" deixou de ser azul; só a faixa e o ícone seguem azuis.
        button_bg = palette.brand_surface
        button_hover = ACTIVE_THEME.colors.brand_surface_hover
        button_text = palette.on_brand_surface
        card.setStyleSheet(
            f"QFrame#reportCard {{ background-color: #FFFFFF; border: 1px solid {palette.border}; "
            f"border-top: 4px solid {accent_color}; border-radius: 8px; padding: 10px; }}"
        )
        layout = QVBoxLayout(card)
        layout.setSpacing(8)

        # Título com Ícone Linear SVG
        t_box = QHBoxLayout()
        t_box.setSpacing(8)
        icon_lbl = QLabel()
        icon_lbl.setStyleSheet("background: transparent; border: none;")
        icon_lbl.setPixmap(load_sidebar_icon(icon, color=accent_color, size=20).pixmap(20, 20))
        icon_lbl.setFixedSize(22, 22)
        title_lbl = QLabel(title)
        title_lbl.setStyleSheet(
            f"font-size: 14px; font-weight: bold; color: {palette.text_primary}; "
            "background: transparent; border: none;"
        )
        title_lbl.setWordWrap(True)
        t_box.addWidget(icon_lbl)
        t_box.addWidget(title_lbl, 1)
        layout.addLayout(t_box)

        # Descrição (>= 12 px)
        desc_lbl = QLabel(desc)
        desc_lbl.setStyleSheet(
            f"font-size: 12px; color: {palette.text_secondary}; background: transparent; border: none;"
        )
        desc_lbl.setWordWrap(True)
        layout.addWidget(desc_lbl)

        if extra_widget:
            layout.addWidget(extra_widget)

        layout.addStretch()

        # Botões de Ação empilhados verticalmente para caber nas 2 colunas em 980x620 sem rolagem horizontal
        btn_box = QVBoxLayout()
        btn_box.setSpacing(6)

        btn_primary = QPushButton(f" {btn_pdf_text}")
        btn_primary.setIcon(load_sidebar_icon("reports", color=button_text, size=14))
        btn_primary.setIconSize(QSize(14, 14))
        btn_primary.setAccessibleName(f"{btn_pdf_text} — {title}")
        btn_primary.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_primary.setStyleSheet(
            f"QPushButton {{ background-color: {button_bg}; color: {button_text}; border: none; "
            "border-radius: 6px; padding: 7px 12px; font-weight: 600; font-size: 12px; }"
            f"QPushButton:hover {{ background-color: {button_hover}; }}"
            f"QPushButton:focus {{ border: 2px solid {palette.text_primary}; }}"
        )
        btn_primary.clicked.connect(pdf_handler)
        btn_box.addWidget(btn_primary)

        btn_secondary: QPushButton | None = None
        if btn_export_text and export_handler is not None:
            btn_secondary = QPushButton(btn_export_text)
            btn_secondary.setObjectName("secondaryBtn")
            btn_secondary.setAccessibleName(f"{btn_export_text} — {title}")
            btn_secondary.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_secondary.clicked.connect(export_handler)
            btn_box.addWidget(btn_secondary)

        card._primary_button = btn_primary  # type: ignore[attr-defined]
        card._secondary_button = btn_secondary  # type: ignore[attr-defined]
        layout.addLayout(btn_box)
        return card

    def _update_action_states(self) -> None:
        """Atualiza habilitação e explicação dos botões conforme permissões do operador (J7-03)."""
        can_view = SessionContext.has_permission(Permission.REPORT_VIEW)
        can_export = SessionContext.has_permission(Permission.REPORT_EXPORT)
        can_fin = SessionContext.has_permission(Permission.FINANCE_READ)
        can_prod = SessionContext.has_permission(Permission.PRODUCTION_READ)
        can_econ_read = SessionContext.has_any_permission(
            Permission.COSTS_READ, Permission.FINANCE_READ, Permission.REPORT_VIEW
        )

        set_action_state(
            self.btn_financial_pdf,
            can_view,
            reason="Seu perfil não tem permissão para emitir relatórios em PDF.",
        )
        set_action_state(
            self.btn_financial_xlsx,
            can_export and can_fin,
            reason="Seu perfil não tem permissão para exportar dados financeiros.",
        )
        set_action_state(
            self.btn_production_pdf,
            can_view,
            reason="Seu perfil não tem permissão para emitir relatórios em PDF.",
        )
        set_action_state(
            self.btn_production_xlsx,
            can_export and can_prod,
            reason="Seu perfil não tem permissão para exportar dados de produção.",
        )
        set_action_state(
            self.btn_economic_pdf,
            can_view,
            reason="Seu perfil não tem permissão para emitir relatórios em PDF.",
        )
        set_action_state(
            self.btn_economic_xlsx,
            can_export and can_econ_read,
            reason="Seu perfil não tem permissão para exportar indicadores econômicos.",
        )
        set_action_state(
            self.btn_research_xlsx,
            can_export,
            reason="Seu perfil não tem permissão para exportar a base pseudonimizada.",
        )
        set_action_state(
            self.btn_research_csv,
            can_export,
            reason="Seu perfil não tem permissão para exportar a base em CSV.",
        )
        set_action_state(
            self.btn_individual_pdf,
            can_view,
            reason="Seu perfil não tem permissão para emitir extratos individuais.",
        )
        set_action_state(
            self.btn_contrib_pdf,
            can_view and (can_fin or can_export),
            reason="Seu perfil não tem permissão para emitir a prestação de contas.",
        )

    def _build_member_filter(self) -> QWidget:
        container = QWidget()
        container.setObjectName("memberFilterBox")
        container.setStyleSheet("QWidget#memberFilterBox { background: transparent; border: none; }")
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 4, 0, 4)
        lbl = QLabel("Filtrar Cooperado:")
        lbl.setStyleSheet("background: transparent; border: none;")
        self.member_combo = QComboBox()
        self.member_combo.addItem("Todos os Cooperados", None)
        configure_searchable_combo(
            self.member_combo,
            placeholder="Todos os Cooperados ou digite para buscar...",
            accessible_name="Filtrar cooperado para relatório de produção",
        )
        lbl.setBuddy(self.member_combo)
        layout.addWidget(lbl)
        layout.addWidget(self.member_combo, 1)
        return container

    def _build_individual_member_filter(self) -> QWidget:
        container = QWidget()
        container.setObjectName("individualMemberFilterBox")
        container.setStyleSheet(
            "QWidget#individualMemberFilterBox { background: transparent; border: none; }"
        )
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 4, 0, 4)
        lbl = QLabel("Cooperado:")
        lbl.setStyleSheet("background: transparent; border: none;")
        self.individual_member_combo = QComboBox()
        self.individual_member_combo.addItem("Selecione um cooperado...", None)
        configure_searchable_combo(
            self.individual_member_combo,
            placeholder="Digite o nome do cooperado...",
            accessible_name="Selecionar cooperado para extrato individual",
        )
        lbl.setBuddy(self.individual_member_combo)
        layout.addWidget(lbl)
        layout.addWidget(self.individual_member_combo, 1)
        return container

    def reset_session(self) -> None:
        """Reseta filtros, abas internas e painel de documentos ao encerrar ou trocar sessão."""
        if self.tabs is not None and self.tabs.count() > 0:
            self.tabs.setCurrentIndex(0)
        for combo, placeholder in (
            (self.member_combo, "Todos os Cooperados"),
            (self.individual_member_combo, "Selecione um cooperado..."),
        ):
            combo.blockSignals(True)
            try:
                combo.clear()
                combo.addItem(placeholder, None)
                if combo.isEditable() and combo.lineEdit() is not None:
                    combo.lineEdit().clear()
            finally:
                combo.blockSignals(False)
        if self.documents_panel is not None:
            self.documents_panel._docs = []
            self.documents_panel.entity_filter.blockSignals(True)
            self.documents_panel.chk_only_alerts.blockSignals(True)
            try:
                self.documents_panel.entity_filter.setCurrentIndex(0)
                self.documents_panel.chk_only_alerts.setChecked(False)
            finally:
                self.documents_panel.entity_filter.blockSignals(False)
                self.documents_panel.chk_only_alerts.blockSignals(False)
            self.documents_panel.table.clearSelection()
            self.documents_panel.table.setRowCount(0)
            self.documents_panel._update_buttons()
        self._update_action_states()

    @reads_screen
    def refresh(self) -> None:
        """Atualiza os seletores de cooperados (inativos marcados) e o estado das ações conforme RBAC."""
        selected_id, _ = resolve_combo_data(self.member_combo)
        selected_individual_id, _ = resolve_combo_data(self.individual_member_combo)
        self.member_combo.blockSignals(True)
        self.individual_member_combo.blockSignals(True)
        try:
            self.member_combo.clear()
            self.member_combo.addItem("Todos os Cooperados", None)
            self.individual_member_combo.clear()
            self.individual_member_combo.addItem("Selecione um cooperado...", None)
            members = self.member_service.list_members(include_inactive=True)
            name_counts: dict[str, int] = {}
            for m in members:
                key = (m.name or "").strip().lower()
                name_counts[key] = name_counts.get(key, 0) + 1
            for m in members:
                base = format_member_display(
                    m.name,
                    m.internal_code,
                    m.cpf,
                    m.community,
                    is_homonym=name_counts.get((m.name or "").strip().lower(), 0) > 1,
                )
                label = f"{base} ({m.community})" if (m.community and f"({m.community})" not in base) else base
                if not m.is_active:
                    label = f"{label} (Inativo)"  # A7: o passado dele continua nos relatórios
                self.member_combo.addItem(label, m.id)
                self.individual_member_combo.addItem(label, m.id)
            if selected_id is not None:
                idx = self.member_combo.findData(selected_id)
                self.member_combo.setCurrentIndex(max(idx, 0))
            else:
                self.member_combo.setCurrentIndex(0)
            if selected_individual_id is not None:
                idx_ind = self.individual_member_combo.findData(selected_individual_id)
                self.individual_member_combo.setCurrentIndex(max(idx_ind, 0))
            else:
                self.individual_member_combo.setCurrentIndex(0)
        finally:
            self.member_combo.blockSignals(False)
            self.individual_member_combo.blockSignals(False)
        for combo in (self.member_combo, self.individual_member_combo):
            proxy = getattr(combo, "_search_proxy", None)
            if proxy is not None:
                proxy.set_query("")
        self._update_action_states()
        if self.documents_panel is not None:
            self.documents_panel.refresh()

    def _sync_current_month_dates(self) -> None:
        """VP-04: mantém os campos de data alinhados ao intervalo real do Mês Atual."""
        today = date.today()
        _, last_day = calendar.monthrange(today.year, today.month)
        self.date_start.setDate(QDate(today.year, today.month, 1))
        self.date_end.setDate(QDate(today.year, today.month, last_day))

    def _on_period_type_changed(self) -> None:
        custom = self.radio_custom.isChecked()
        self.date_start.setEnabled(custom)
        self.date_end.setEnabled(custom)
        if self.radio_current_month.isChecked():
            self._sync_current_month_dates()

    def _get_selected_dates(self) -> tuple[date | None, date | None]:
        if self.radio_all.isChecked():
            return None, None
        if self.radio_current_month.isChecked():
            today = date.today()
            m_start = date(today.year, today.month, 1)
            # Fim do mês corrente
            import calendar
            _, last_day = calendar.monthrange(today.year, today.month)
            m_end = date(today.year, today.month, last_day)
            return m_start, m_end
        q_s = self.date_start.date()
        q_e = self.date_end.date()
        return (
            date(q_s.year(), q_s.month(), q_s.day()),
            date(q_e.year(), q_e.month(), q_e.day()),
        )

    def _get_validated_dates(self) -> tuple[date | None, date | None] | None:
        """Retorna o período selecionado ou None quando a data inicial for posterior à final."""
        start_d, end_d = self._get_selected_dates()
        if start_d is not None and end_d is not None and start_d > end_d:
            QMessageBox.warning(
                self,
                "Período inválido",
                "A data inicial não pode ser posterior à data final.\n"
                "Corrija o período informado antes de exportar.",
            )
            self.date_start.setFocus()
            return None
        return start_d, end_d

    def _run_with_busy_feedback(self, message: str, action: Callable[[], object]) -> None:
        """Gera o relatório fora da thread da tela, com aviso de andamento, e repassa o erro se houver.

        A chamada só retorna no fim, mas a janela continua respondendo: em períodos longos o Windows
        mostrava "Não está respondendo" e a pessoa podia fechar o programa.
        """
        worker = ReportWorker(action, SessionContext.get_current_user())
        progress = NonClosableProgressDialog(message, None, 0, 0, self)
        progress.setWindowTitle("Gerando Relatório")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setCancelButton(None)
        progress.setMinimumDuration(0)
        waiting = QEventLoop()
        worker.finished.connect(waiting.quit)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            progress.show()
            worker.start()
            waiting.exec()
        finally:
            worker.wait()
            progress.allow_close = True
            progress.close()
            progress.deleteLater()
            QApplication.restoreOverrideCursor()
        if worker.error is not None:
            raise worker.error

    @staticmethod
    def _suggest_filename(
        prefix: str,
        ext: str,
        start_d: date | None,
        end_d: date | None,
    ) -> str:
        """Sugere nome descritivo com o período selecionado, sem dados pessoais."""
        if start_d is None and end_d is None:
            return f"{prefix}_Historico.{ext}"
        if start_d is not None and end_d is not None:
            _, last_day = calendar.monthrange(start_d.year, start_d.month)
            if (
                start_d.year == end_d.year
                and start_d.month == end_d.month
                and start_d.day == 1
                and end_d.day == last_day
            ):
                return f"{prefix}_{start_d:%Y-%m}.{ext}"
            return f"{prefix}_{start_d:%Y-%m-%d}_a_{end_d:%Y-%m-%d}.{ext}"
        ref = start_d or end_d or date.today()
        return f"{prefix}_{ref:%Y-%m-%d}.{ext}"

    def _show_report_error(self, exc: Exception, fallback_title: str, action_desc: str) -> None:
        """Diferencia erros esperados de domínio/destino (warning) de falhas inesperadas (critical)."""
        if isinstance(exc, CooperaDomainError):
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        elif isinstance(exc, ValueError):
            QMessageBox.warning(self, "Destino ou Dados Inválidos", str(exc))
        else:
            QMessageBox.critical(self, fallback_title, f"Falha inesperada ao {action_desc}:\n{exc}")

    # ------------------------------------------------------------------
    # Disparadores de Relatórios
    # ------------------------------------------------------------------

    def _generate_financial_pdf(self) -> None:
        dates = self._get_validated_dates()
        if dates is None:
            return
        start_d, end_d = dates
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Salvar Relatório Financeiro",
            default_export_path(self._suggest_filename("Financeiro", "pdf", start_d, end_d)),
            "Documento PDF (*.pdf)",
        )
        if not out_path:
            return
        try:
            self._run_with_busy_feedback(
                "Gerando demonstrativo financeiro em PDF, aguarde...",
                lambda: self.report_service.generate_financial_statement_pdf(start_d, end_d, out_path),
            )
            QMessageBox.information(self, "Sucesso", f"Relatório financeiro gerado com êxito em:\n{out_path}")
        except Exception as exc:
            self._show_report_error(exc, "Erro na Geração", "gerar PDF financeiro")

    def _export_financial_xlsx(self) -> None:
        dates = self._get_validated_dates()
        if dates is None:
            return
        start_d, end_d = dates
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar Movimentações Financeiras",
            default_export_path(self._suggest_filename("Financeiro", "xlsx", start_d, end_d)),
            "Planilha Excel (*.xlsx)",
        )
        if not out_path:
            return
        try:
            self._run_with_busy_feedback(
                "Exportando movimentações financeiras em XLSX, aguarde...",
                lambda: self.report_service.export_financial_xlsx(start_d, end_d, out_path),
            )
            QMessageBox.information(self, "Sucesso", f"Planilha exportada com sucesso em:\n{out_path}")
        except Exception as exc:
            self._show_report_error(exc, "Erro na Exportação", "exportar planilha financeira")

    def _generate_production_pdf(self) -> None:
        dates = self._get_validated_dates()
        if dates is None:
            return
        start_d, end_d = dates
        member_id, matched = resolve_combo_data(self.member_combo)
        if not matched:
            QMessageBox.warning(
                self,
                "Cooperado não encontrado",
                "Selecione um cooperado da lista ou escolha 'Todos os Cooperados'.",
            )
            self.member_combo.setFocus()
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Salvar Relatório de Produção",
            default_export_path(self._suggest_filename("Producao", "pdf", start_d, end_d)),
            "Documento PDF (*.pdf)",
        )
        if not out_path:
            return
        try:
            self._run_with_busy_feedback(
                "Gerando relatório de produção em PDF, aguarde...",
                lambda: self.report_service.generate_production_report_pdf(start_d, end_d, out_path, member_id=member_id),
            )
            QMessageBox.information(self, "Sucesso", f"Relatório de produção gerado com êxito em:\n{out_path}")
        except Exception as exc:
            self._show_report_error(exc, "Erro na Geração", "gerar PDF de produção")

    def _export_production_xlsx(self) -> None:
        dates = self._get_validated_dates()
        if dates is None:
            return
        start_d, end_d = dates
        member_id, matched = resolve_combo_data(self.member_combo)
        if not matched:
            QMessageBox.warning(
                self,
                "Cooperado não encontrado",
                "Selecione um cooperado da lista ou escolha 'Todos os Cooperados'.",
            )
            self.member_combo.setFocus()
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar Colheitas",
            default_export_path(self._suggest_filename("Producao", "xlsx", start_d, end_d)),
            "Planilha Excel (*.xlsx)",
        )
        if not out_path:
            return
        try:
            self._run_with_busy_feedback(
                "Exportando colheitas em XLSX, aguarde...",
                lambda: self.report_service.export_production_xlsx(start_d, end_d, out_path, member_id=member_id),
            )
            QMessageBox.information(self, "Sucesso", f"Planilha de produção exportada com sucesso em:\n{out_path}")
        except Exception as exc:
            self._show_report_error(exc, "Erro na Exportação", "exportar planilha de produção")

    def _generate_economic_pdf(self) -> None:
        dates = self._get_validated_dates()
        if dates is None:
            return
        start_d, end_d = dates
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Salvar Boletim Econômico",
            default_export_path(self._suggest_filename("Boletim_Economico", "pdf", start_d, end_d)),
            "Documento PDF (*.pdf)",
        )
        if not out_path:
            return
        try:
            self._run_with_busy_feedback(
                "Gerando boletim econômico em PDF, aguarde...",
                lambda: self.report_service.generate_economic_indicators_pdf(start_d, end_d, out_path),
            )
            QMessageBox.information(self, "Sucesso", f"Boletim econômico gerado com êxito em:\n{out_path}")
        except Exception as exc:
            self._show_report_error(exc, "Erro na Geração", "gerar PDF de indicadores")

    def _export_economic_xlsx(self) -> None:
        dates = self._get_validated_dates()
        if dates is None:
            return
        start_d, end_d = dates
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar Indicadores Econômicos",
            default_export_path(self._suggest_filename("Boletim_Economico", "xlsx", start_d, end_d)),
            "Planilha Excel (*.xlsx)",
        )
        if not out_path:
            return
        try:
            self._run_with_busy_feedback(
                "Exportando indicadores econômicos em XLSX, aguarde...",
                lambda: self.report_service.export_economic_indicators_xlsx(start_d, end_d, out_path),
            )
            QMessageBox.information(self, "Sucesso", f"Planilha exportada com sucesso em:\n{out_path}")
        except Exception as exc:
            self._show_report_error(exc, "Erro na Exportação", "exportar planilha de indicadores")

    def _export_research_xlsx(self) -> None:
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Extrair Base Analítica Pseudonimizada",
            default_export_path(f"Base_Pseudonimizada_Nexotiva_{date.today():%Y-%m-%d}.xlsx"),
            "Pasta de Trabalho Excel (*.xlsx)",
        )
        if not out_path:
            return
        try:
            self._run_with_busy_feedback(
                "Gerando base analítica pseudonimizada (LGPD), aguarde...",
                lambda: self.report_service.export_anonymized_research_dataset(out_path, format_type="xlsx"),
            )
            QMessageBox.information(
                self,
                "Base Pseudonimizada Exportada (LGPD)",
                f"Base analítica pseudonimizada (LGPD) gerada com sucesso em:\n{out_path}\n\n"
                "Nomes, CPFs e contatos civis foram substituídos por pseudônimos exclusivos desta exportação.\n"
                "Atenção: dados pseudonimizados ainda permitem correlação interna de eventos dentro do arquivo.",
            )
        except Exception as exc:
            self._show_report_error(exc, "Erro na Exportação", "extrair base analítica")

    def _export_research_csv(self) -> None:
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Extrair Base de Produção Pseudonimizada CSV",
            default_export_path(f"Base_Producao_Pseudonimizada_Nexotiva_{date.today():%Y-%m-%d}.csv"),
            "Arquivo CSV (*.csv)",
        )
        if not out_path:
            return
        try:
            self._run_with_busy_feedback(
                "Gerando base de produção pseudonimizada em CSV, aguarde...",
                lambda: self.report_service.export_anonymized_research_dataset(out_path, format_type="csv"),
            )
            QMessageBox.information(
                self,
                "Base CSV Exportada",
                f"Arquivo CSV estruturado em padrão pt-BR gerado com sucesso em:\n{out_path}",
            )
        except Exception as exc:
            self._show_report_error(exc, "Erro na Exportação", "extrair base CSV")

    def _generate_member_statement_pdf(self) -> None:
        dates = self._get_validated_dates()
        if dates is None:
            return
        start_d, end_d = dates
        member_id, matched = resolve_combo_data(self.individual_member_combo)
        if not matched or not member_id:
            QMessageBox.warning(
                self,
                "Cooperado não selecionado",
                "Selecione um cooperado válido da lista para emitir o extrato individual.",
            )
            self.individual_member_combo.setFocus()
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Salvar Extrato Individual do Cooperado",
            default_export_path(self._suggest_filename("Extrato_Cooperado", "pdf", start_d, end_d)),
            "Documento PDF (*.pdf)",
        )
        if not out_path:
            return
        try:
            self._run_with_busy_feedback(
                "Gerando extrato individual do cooperado em PDF, aguarde...",
                lambda: self.report_service.generate_member_statement_pdf(
                    member_id, start_d, end_d, out_path
                ),
            )
            QMessageBox.information(
                self,
                "Sucesso",
                f"Extrato individual do cooperado gerado com êxito em:\n{out_path}",
            )
        except Exception as exc:
            self._show_report_error(exc, "Erro na Geração", "gerar extrato individual em PDF")

    def _generate_contribution_accountability_pdf(self) -> None:
        dates = self._get_validated_dates()
        if dates is None:
            return
        start_d, end_d = dates
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Salvar Prestação de Contas das Contribuições",
            default_export_path(self._suggest_filename("Prestacao_Contas_Contribuicoes", "pdf", start_d, end_d)),
            "Documento PDF (*.pdf)",
        )
        if not out_path:
            return
        try:
            self._run_with_busy_feedback(
                "Gerando prestação de contas das contribuições em PDF, aguarde...",
                lambda: self.report_service.generate_contribution_accountability_pdf(
                    start_d,
                    end_d,
                    out_path,
                    contribution_service=self.contribution_service,
                ),
            )
            QMessageBox.information(
                self,
                "Sucesso",
                f"Prestação de contas gerada com êxito em:\n{out_path}",
            )
        except Exception as exc:
            self._show_report_error(exc, "Erro na Geração", "gerar prestação de contas em PDF")
