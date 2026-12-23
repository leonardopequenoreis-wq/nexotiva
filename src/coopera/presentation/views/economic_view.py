# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Painel de indicadores econômicos avançados — COOPERA v0.4."""

from decimal import Decimal

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coopera.application.dtos import EconomicIndicatorsDTO
from coopera.application.economic_indicators_service import (
    EconomicIndicatorsService,
    describe_break_even_split,
)
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.components.responsive_layout import (
    keep_rows_visible,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import reads_screen
from coopera.presentation.components.stat_card import StatCard
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_currency

_ZERO = Decimal("0.00")


def _classify_indicator_status(ind: EconomicIndicatorsDTO) -> tuple[str, str, str, str]:
    """Classifica o status usando a regra centralizada do DTO (Inc 194/195).

    Retorna ``(rotulo, icone, cor_fundo, cor_texto)``.
    """
    code = ind.status_code
    label = ind.status_label
    if code in ("SEM_MOVIMENTO", "SEM_VENDA", "EQUILIBRIO"):
        return (label, "info", "#E2E8F0", "#334155")
    if code == "LUCRATIVO":
        return (label, "check", palette.income_green, "#FFFFFF")
    return (label, "alert", palette.expense_red, "#FFFFFF")


def _unsold_text(cost: Decimal) -> str:
    return f"{format_currency(cost)} ainda não vendido"


class EconomicView(QWidget):
    """Painel de indicadores econômico-produtivos por produto.

    Exibe: Custo Unitário de Produção (CUP), Margem Bruta (MB e MB%),
    Ponto de Equilíbrio (PE), Receita Média por Cooperado.
    """

    def __init__(
        self,
        indicators_service: EconomicIndicatorsService,
        parent=None,
    ):
        super().__init__(parent)
        self.indicators_service = indicators_service
        self._indicators: list[EconomicIndicatorsDTO] = []
        self._init_ui()

    # ------------------------------------------------------------------
    # Montagem da UI
    # ------------------------------------------------------------------

    def _init_ui(self) -> None:
        layout = scrollable_page_layout(self)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(14)

        # ── Cabeçalho descritivo ──────────────────────────────────────
        info_bar = QHBoxLayout()
        desc = QLabel(
            "Indicadores calculados dinamicamente a partir de vendas, produção e custos. "
            "Nenhum dado é armazenado — os valores são recalculados ao recarregar."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(
            f"font-size: 13px; color: {palette.text_secondary}; "
            "background: #EBF5EE; border-radius: 6px; padding: 10px 14px;"
        )
        info_bar.addWidget(desc, 1)

        btn_refresh = QPushButton("Atualizar")
        btn_refresh.setObjectName("primaryBtn")
        btn_refresh.setAccessibleName("Atualizar indicadores econômicos")
        btn_refresh.clicked.connect(self.refresh)
        info_bar.addWidget(btn_refresh)
        layout.addLayout(info_bar)

        # ── Cards de Resumo Global ────────────────────────────────────
        cards_row = QGridLayout()
        cards_row.setSpacing(12)

        self.card_avg_revenue = StatCard(
            title="RECEITA MÉDIA / COOPERADO",
            value="R$ 0,00",
            subtitle="Por cooperado ativo hoje",
            icon="members",
            border_color=palette.info_blue,
        )
        self.card_total_revenue = StatCard(
            title="RECEITA TOTAL",
            value="R$ 0,00",
            subtitle="Vendas confirmadas",
            icon="economic",
            border_color=palette.income_green,
        )
        self.card_total_cost = StatCard(
            title="CUSTO TOTAL",
            value="R$ 0,00",
            subtitle=_unsold_text(_ZERO),
            icon="costs",
            border_color=palette.expense_red,
        )
        self.card_global_margin = StatCard(
            title="MARGEM BRUTA GLOBAL",
            value="0,00%",
            subtitle="Sobre o que foi vendido",
            icon="dashboard",
            border_color=palette.warning_amber,
        )

        cards_row.addWidget(self.card_avg_revenue, 0, 0)
        cards_row.addWidget(self.card_total_revenue, 0, 1)
        cards_row.addWidget(self.card_total_cost, 0, 2)
        cards_row.addWidget(self.card_global_margin, 0, 3)
        for col in range(4):
            cards_row.setColumnStretch(col, 1)
        layout.addLayout(cards_row)

        # ── Banner de Notas de Reconciliação (FIN04-03) ───────────────
        self.notes_frame = QFrame()
        self.notes_frame.setObjectName("economicNotesBanner")
        self.notes_frame.setStyleSheet(
            f"QFrame#economicNotesBanner {{ background-color: #FFFBEB; border: 1px solid {palette.warning_amber}; "
            "border-radius: 6px; padding: 10px 14px; }"
        )
        self.notes_layout = QVBoxLayout(self.notes_frame)
        self.notes_layout.setContentsMargins(10, 8, 10, 8)
        self.notes_layout.setSpacing(4)

        notes_hdr = QHBoxLayout()
        notes_hdr.setContentsMargins(0, 0, 0, 0)
        notes_hdr.setSpacing(6)
        notes_icon_lbl = QLabel()
        notes_icon_lbl.setFixedSize(16, 16)
        notes_icon_lbl.setStyleSheet("background: transparent;")
        warn_icon = load_sidebar_icon("alert", color="#92400E", size=15)
        if not warn_icon.isNull():
            notes_icon_lbl.setPixmap(warn_icon.pixmap(15, 15))
        self.notes_title = QLabel("Notas de Reconciliação Histórica e Metodológica")
        self.notes_title.setStyleSheet(
            "font-size: 13px; font-weight: 700; color: #92400E; background: transparent; border: none;"
        )
        notes_hdr.addWidget(notes_icon_lbl)
        notes_hdr.addWidget(self.notes_title, 1)
        self.notes_layout.addLayout(notes_hdr)

        self.notes_content = QLabel()
        self.notes_content.setWordWrap(True)
        self.notes_content.setStyleSheet(
            "font-size: 12px; color: #78350F; background: transparent; border: none; line-height: 1.4;"
        )
        self.notes_layout.addWidget(self.notes_content)
        self.notes_frame.setVisible(False)
        layout.addWidget(self.notes_frame)

        # ── Tabela de Indicadores por Produto ────────────────────────
        section_lbl = QLabel("Indicadores por Produto")
        section_lbl.setStyleSheet(
            f"font-size: 14px; font-weight: 700; color: {palette.text_primary};"
        )
        layout.addWidget(section_lbl)

        self.table = QTableWidget()
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de indicadores econômicos por produto")
        self.table.setColumnCount(9)
        self.table.setHorizontalHeaderLabels([
            "Produto", "Receita", "Custo Total", "CUP",
            "Custo do Vendido", "Margem Bruta", "MB%", "Ponto de Equilíbrio", "Situação"
        ])
        self.table.horizontalHeaderItem(3).setToolTip(
            "Custo Unitário de Produção (Custo Total ÷ Quantidade Produzida)"
        )
        self.table.horizontalHeaderItem(4).setToolTip(
            "Custo direto médio por unidade × quantidade vendida, mais a parte dos custos indiretos. "
            "O custo do que ainda não foi vendido fica fora da margem."
        )
        self.table.horizontalHeaderItem(5).setToolTip("Receita menos Custo do Vendido")
        self.table.horizontalHeaderItem(6).setToolTip(
            "Margem Bruta em percentual ((Margem Bruta ÷ Receita) × 100)"
        )
        configure_responsive_table(
            self.table,
            {0: 155, 1: 118, 2: 118, 3: 118, 4: 118, 5: 118, 6: 76, 7: 145, 8: 118},
            fit_content_cols=(1, 2, 3, 4, 5, 6, 8),
            stretch_col=0,
        )
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        keep_rows_visible(self.table, 4)
        layout.addWidget(self.table)

        self.empty_state_label = QLabel(
            "Nenhum produto cadastrado ainda. Cadastre produtos e registre produção, vendas "
            "ou custos para acompanhar os indicadores econômicos."
        )
        self.empty_state_label.setWordWrap(True)
        self.empty_state_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_state_label.setStyleSheet(
            f"font-size: 13px; color: {palette.text_secondary}; padding: 12px; "
            f"background-color: #F8FAFC; border: 1px dashed {palette.border}; border-radius: 6px;"
        )
        self.empty_state_label.setHidden(True)
        layout.addWidget(self.empty_state_label)

        # ── Legenda Metodológica ─────────────────────────────────────
        legend = QFrame()
        legend.setObjectName("economicLegendFrame")
        legend.setStyleSheet(
            f"QFrame#economicLegendFrame {{ background-color: #F8FAFC; border: 1px solid {palette.border}; border-radius: 6px; }}"
        )
        leg_layout = QVBoxLayout(legend)
        leg_layout.setContentsMargins(14, 10, 14, 10)
        leg_layout.setSpacing(3)

        formulas = [
            "Os números somam todo o histórico. Para um mês ou um ano, use o Boletim em Relatórios.",
            "CUP = Custo Total ÷ Quantidade Produzida",
            "Margem Bruta = Receita − Custo do Vendido (o custo do que ainda não foi vendido fica à parte)",
            "MB% = (Margem Bruta ÷ Receita) × 100",
            "PE = Custo Fixo ÷ (Preço Médio − CUP Variável), com o custo inteiro, vendido ou não",
            describe_break_even_split(),
            "\"Sem venda\" ou \"Sem colheita\": falta esse registro para fazer a conta.",
        ]
        for f in formulas:
            lbl = QLabel(f"• {f}")
            lbl.setWordWrap(True)
            lbl.setStyleSheet(
                f"font-size: 12px; color: {palette.text_muted}; background: transparent;"
            )
            leg_layout.addWidget(lbl)

        layout.addWidget(legend)

    # ------------------------------------------------------------------
    # Carga de dados
    # ------------------------------------------------------------------

    def reset_session(self) -> None:
        """Limpa tabela e cards de indicadores econômicos ao encerrar ou trocar sessão."""
        self._indicators = []
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.card_avg_revenue.update_value("R$ 0,00")
        self.card_total_revenue.update_value("R$ 0,00")
        self.card_total_cost.update_value("R$ 0,00", _unsold_text(_ZERO))
        self.card_global_margin.update_value("0,00%")
        if hasattr(self, "notes_frame"):
            self.notes_frame.setVisible(False)
        self.empty_state_label.setHidden(True)

    def clear_unread(self) -> None:
        self._indicators = []
        self.notes_frame.setVisible(False)
        self.empty_state_label.setHidden(True)

    @reads_screen
    def refresh(self) -> None:
        """Recalcula todos os indicadores e atualiza a interface."""
        summary = self.indicators_service.get_economic_report_summary()
        self._indicators = summary.indicators
        self._update_summary_cards(summary)
        self._update_reconciliation_notes(summary)
        self._populate_table()

    def _update_reconciliation_notes(self, summary) -> None:
        """Atualiza a exibição do banner de notas de reconciliação (FIN04-03)."""
        notes = getattr(summary, "reconciliation_notes", [])
        if notes:
            text = "\n".join(f"• {note}" for note in notes)
            self.notes_content.setText(text)
            self.notes_frame.setVisible(True)
        else:
            self.notes_content.setText("")
            self.notes_frame.setVisible(False)

    def _update_summary_cards(self, summary_or_avg_revenue) -> None:
        from decimal import Decimal

        if hasattr(summary_or_avg_revenue, "total_revenue"):
            summary = summary_or_avg_revenue
            self.card_avg_revenue.update_value(format_currency(summary.average_revenue_per_member))
            self.card_total_revenue.update_value(summary.formatted_total_revenue)
            self.card_total_cost.update_value(
                summary.formatted_total_economic_costs, _unsold_text(summary.unsold_cost)
            )
            self.card_global_margin.update_value(summary.formatted_global_margin_pct)
        else:
            avg_revenue = summary_or_avg_revenue
            total_rev = sum((i.revenue for i in self._indicators), Decimal("0.00"))
            total_cost = sum((i.total_cost for i in self._indicators), Decimal("0.00"))
            global_margin = (
                (sum((i.gross_margin for i in self._indicators), _ZERO) / total_rev * 100).quantize(Decimal("0.01"))
                if total_rev > Decimal("0.00")
                else Decimal("0.00")
            )
            self.card_avg_revenue.update_value(format_currency(avg_revenue))
            self.card_total_revenue.update_value(format_currency(total_rev))
            self.card_total_cost.update_value(format_currency(total_cost))
            self.card_global_margin.update_value(f"{global_margin:.2f}%".replace(".", ","))

    def _populate_table(self) -> None:
        self.table.setRowCount(0)
        self.empty_state_label.setHidden(bool(self._indicators))
        for row_idx, ind in enumerate(self._indicators):
            self.table.insertRow(row_idx)

            status_label, status_icon, status_bg, status_fg = _classify_indicator_status(ind)
            name_display = ind.display_name

            row_data = [
                name_display,
                ind.formatted_revenue,
                ind.formatted_total_cost,
                ind.formatted_cup,
                ind.formatted_cost_of_sold,
                ind.formatted_gross_margin,
                ind.formatted_gross_margin_pct,
                ind.formatted_break_even,
                status_label,
            ]
            for col, text in enumerate(row_data):
                item = QTableWidgetItem(text)
                if col in (1, 2, 3, 4, 5, 6):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
                else:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                if col == 8:
                    item.setIcon(
                        load_sidebar_icon(
                            status_icon,
                            color=status_fg,
                            size=14,
                        )
                    )
                    item.setForeground(QColor(status_fg))
                    item.setBackground(QColor(status_bg))
                self.table.setItem(row_idx, col, item)
        finalize_table_display(self.table)
