# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Painel de Títulos Financeiros (A Pagar / A Receber) e Caixa Projetado (I2.1 — F01 / F03)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from html import escape
from uuid import uuid4

from PySide6.QtCore import QDate, QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coopera.application import code_labels
from coopera.application.contribution_service import ContributionService
from coopera.application.dtos import (
    ContributionAssessmentDTO,
    FinancialTitleCreateDTO,
    FinancialTitleDTO,
    FinancialTitleSettlementCreateDTO,
    MemberDTO,
    SaleReceivableDTO,
)
from coopera.application.member_service import MemberService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.application.title_service import TitleService, is_retention
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import (
    CommercialModality,
    ContributionAssessmentStatus,
    ContributionPolicyState,
    PaymentMethod,
    Permission,
    TitleOriginType,
    TitleStatus,
    TitleType,
)
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.correction import in_lines
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.empty_state import EmptyState
from coopera.presentation.components.negative_cash import accepts_negative_cash
from coopera.presentation.components.period_combo import PeriodCombo
from coopera.presentation.components.responsive_layout import (
    keep_rows_visible,
    make_dialog_scrollable,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import (
    reads_screen,
    report_failure,
    warn_not_read,
)
from coopera.presentation.components.stat_card import StatCard
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.components.text_limit import limit_text
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_count, format_currency, id_mark, plural
from coopera.utils.validators import parse_decimal

RECEIVABLE_CARD_NOTE = "No horizonte, sem os filtros"


def title_action_reasons(sel, *, can_write: bool, has_retention: bool = False) -> dict[str, str]:
    """Motivo de cada ação de título estar desativada ("" quando vale) — Inc 150."""
    keys = ("settle", "reverse", "cancel", "retain", "reverse_retention")
    if not can_write:
        return dict.fromkeys(keys, "Seu perfil de acesso não permite esta ação.")
    if sel is None:
        return dict.fromkeys(keys, "Selecione um título na tabela.")
    return {
        "settle": ""
        if sel.status in (TitleStatus.OPEN, TitleStatus.PARTIALLY_SETTLED)
        else "Só títulos em aberto ou baixados em parte recebem baixa.",
        "reverse": "" if sel.settled_amount > Decimal("0.00") else "Este título ainda não tem baixa para estornar.",
        "cancel": ""
        if sel.status == TitleStatus.OPEN and sel.settled_amount == Decimal("0.00")
        else "Só títulos em aberto e sem baixa podem ser cancelados.",
        "retain": "" if can_retain_on(sel) else "A retenção vale só para acerto a pagar ao cooperado, em aberto.",
        "reverse_retention": "" if has_retention else "Este título não tem contribuição retida para estornar.",
    }


class TitleDialog(QDialog):
    """Diálogo para emissão de título financeiro único ou parcelado."""

    def __init__(
        self,
        title_service: TitleService,
        members: list[MemberDTO],
        parent=None,
    ):
        super().__init__(parent)
        self.title_service = title_service
        self.members = members
        self.created_titles: list[FinancialTitleDTO] = []
        self.setWindowTitle("Novo Título Financeiro")
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(8)

        self.type_combo = QComboBox()
        self.type_combo.setAccessibleName("Tipo do título financeiro")
        self.type_combo.addItem("A Receber", TitleType.RECEIVABLE)
        self.type_combo.addItem("A Pagar", TitleType.PAYABLE)
        form.addRow("Tipo:", self.type_combo)

        self.origin_combo = QComboBox()
        self.origin_combo.setAccessibleName("Origem do título financeiro")
        for orig in TitleOriginType:
            self.origin_combo.addItem(code_labels.label(code_labels.TITLE_ORIGIN_LABELS, orig), orig)
        idx_manual = self.origin_combo.findData(TitleOriginType.MANUAL)
        if idx_manual >= 0:
            self.origin_combo.setCurrentIndex(idx_manual)
        form.addRow("Origem:", self.origin_combo)

        self.desc_input = QLineEdit()
        self.desc_input.setAccessibleName("Descrição do título financeiro")
        self.desc_input.setPlaceholderText("Ex.: Acerto de entrega, compra de embalagens, venda a prazo...")
        limit_text(self.desc_input)
        form.addRow("Descrição*:", self.desc_input)

        self.amount_input = QLineEdit()
        self.amount_input.setAccessibleName("Valor total do título em reais")
        self.amount_input.setPlaceholderText("Ex.: 250,00")
        form.addRow("Valor Total (R$)*:", self.amount_input)

        self.issue_date = DateField(QDate.currentDate())
        self.issue_date.setAccessibleName("Data de emissão do título")
        form.addRow("Emissão:", self.issue_date)

        self.due_date = DateField(QDate.currentDate().addDays(30))
        self.due_date.setAccessibleName("Data do primeiro vencimento")
        form.addRow("1º Vencimento:", self.due_date)

        self.installments_spin = QSpinBox()
        self.installments_spin.setRange(1, 120)
        self.installments_spin.setValue(1)
        self.installments_spin.setAccessibleName("Número de parcelas")
        form.addRow("Parcelas:", self.installments_spin)

        self.monthly_combo = QComboBox()
        self.monthly_combo.setAccessibleName("Quando vencem as parcelas")
        self.monthly_combo.addItem("Todo mês, no mesmo dia", True)
        self.monthly_combo.addItem("A cada tantos dias", False)
        self.monthly_combo.setToolTip("Se o mês não tiver o dia do 1º vencimento, a parcela vence no último dia do mês.")
        self.monthly_combo.currentIndexChanged.connect(
            lambda: form.setRowVisible(self.interval_spin, not self.monthly_combo.currentData())
        )
        form.addRow("Vencem:", self.monthly_combo)

        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(0, 365)
        self.interval_spin.setValue(30)
        self.interval_spin.setSuffix(" dias")
        self.interval_spin.setAccessibleName("Intervalo entre parcelas em dias")
        form.addRow("Intervalo:", self.interval_spin)
        form.setRowVisible(self.interval_spin, False)

        self.member_combo = QComboBox()
        self.member_combo.setAccessibleName("Cooperado vinculado ao título")
        self.member_combo.addItem("Sem vínculo com cooperado", None)
        for m in self.members:
            self.member_combo.addItem(m.label, m.id)
        form.addRow("Cooperado:", self.member_combo)

        self.notes_input = QLineEdit()
        self.notes_input.setAccessibleName("Observações do título")
        self.notes_input.setPlaceholderText("Observações opcionais...")
        form.addRow("Observações:", self.notes_input)

        layout.addLayout(form)

        btn_bar = QHBoxLayout()
        btn_bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        btn_bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Emitir Título")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setAutoDefault(False)
        self.btn_save.setDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        btn_bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            btn_bar,
            preferred_width=480,
            min_width=380,
            min_height=300,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )

    def _on_save(self) -> None:
        desc = self.desc_input.text().strip()
        if not desc:
            QMessageBox.warning(
                self,
                "Descrição Obrigatória",
                "Informe a descrição do título financeiro.",
            )
            self.desc_input.setFocus()
            return

        raw_amount = self.amount_input.text().strip()
        if not raw_amount:
            QMessageBox.warning(
                self,
                "Valor Obrigatório",
                "Informe o valor total do título (ex.: 250,00).",
            )
            self.amount_input.setFocus()
            return
        try:
            amount = parse_decimal(raw_amount)
            if amount <= Decimal("0.00"):
                raise ValueError("Valor deve ser maior que zero.")
        except ValueError as exc:
            QMessageBox.warning(
                self,
                "Valor Inválido",
                f"{exc}\n\nInforme um valor total válido maior que zero (ex.: 250,00).",
            )
            self.amount_input.setFocus()
            return

        if not dates_are_valid(self, self.issue_date, self.due_date):
            return

        watch = SaveWatch()
        try:
            issue_q = self.issue_date.date()
            due_q = self.due_date.date()
            dto = FinancialTitleCreateDTO(
                title_type=TitleType(self.type_combo.currentData()),
                issue_date=date(issue_q.year(), issue_q.month(), issue_q.day()),
                first_due_date=date(due_q.year(), due_q.month(), due_q.day()),
                total_amount=amount,
                origin_type=TitleOriginType(self.origin_combo.currentData()),
                description=desc,
                installments=self.installments_spin.value(),
                installment_interval_days=self.interval_spin.value(),
                monthly_installments=self.monthly_combo.currentData(),
                member_id=self.member_combo.currentData(),
                notes=self.notes_input.text().strip() or None,
            )
            self.created_titles = self.title_service.create_title(dto)
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except ValueError as exc:
            QMessageBox.warning(self, "Valor Inválido", str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class SettleTitleDialog(QDialog):
    """Diálogo para registrar baixa parcial ou integral de um título financeiro."""

    def __init__(self, title_service: TitleService, title_dto: FinancialTitleDTO, parent=None, *, party: str = ""):
        super().__init__(parent)
        self.title_service = title_service
        self.title_dto = title_dto
        self.party = party  # o cooperado do título, com o que o separa de quem tem o mesmo nome
        self.setWindowTitle("Registrar Baixa de Título")
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        pays = self.title_dto.title_type == TitleType.PAYABLE
        self.party_label = QLabel(
            f"{'Quem recebe' if pays else 'Quem paga'}: <b>{escape(self.party or 'nenhum cooperado vinculado a este título')}</b>"
        )
        self.party_label.setTextFormat(Qt.TextFormat.RichText)
        self.party_label.setWordWrap(True)
        layout.addWidget(self.party_label)

        info = QLabel(
            f"<b>{escape(self.title_dto.description)}</b><br>"
            f"Saldo em aberto: <b>{format_currency(self.title_dto.remaining_amount)}</b>"
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        form = QFormLayout()
        form.setSpacing(8)

        self.amount_input = QLineEdit(f"{self.title_dto.remaining_amount:.2f}".replace(".", ","))
        self.amount_input.setAccessibleName("Valor da baixa em reais")
        form.addRow("Valor da Baixa (R$)*:", self.amount_input)

        self.date_edit = DateField(QDate.currentDate())
        self.date_edit.setAccessibleName("Data da baixa")
        form.addRow("Data da Baixa:", self.date_edit)

        self.method_combo = QComboBox()
        self.method_combo.setAccessibleName("Forma de pagamento da baixa")
        for method in PaymentMethod:
            self.method_combo.addItem(
                code_labels.label(code_labels.PAYMENT_METHOD_LABELS, method), method
            )
        form.addRow("Forma de Pagamento:", self.method_combo)

        self.record_finance_check = QCheckBox("Lançar automaticamente no Fluxo de Caixa")
        self.record_finance_check.setChecked(True)
        self.record_finance_check.setAccessibleName("Lançar baixa automaticamente no fluxo de caixa")
        form.addRow("", self.record_finance_check)

        self.category_combo = QComboBox()
        self.category_combo.setAccessibleName("Categoria da baixa no fluxo de caixa")
        categories, suggested = self.title_service.settlement_categories(self.title_dto)
        if suggested is None:
            self.category_combo.addItem("Definir pela origem do título", None)
        for category_id, name in categories:
            self.category_combo.addItem(name, category_id)
        self.category_combo.setCurrentIndex(max(0, self.category_combo.findData(suggested)))
        self.record_finance_check.toggled.connect(self.category_combo.setEnabled)
        form.addRow("Categoria no Caixa:", self.category_combo)

        self.reason_input = QLineEdit()
        self.reason_input.setAccessibleName("Observação ou comprovante da baixa")
        self.reason_input.setPlaceholderText("Opcional: nº do comprovante, observação...")
        form.addRow("Observação:", self.reason_input)

        layout.addLayout(form)

        btn_bar = QHBoxLayout()
        btn_bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        btn_bar.addWidget(self.btn_cancel)

        self.btn_confirm = QPushButton("Confirmar Baixa")
        self.btn_confirm.setObjectName("primaryBtn")
        self.btn_confirm.setAutoDefault(False)
        self.btn_confirm.setDefault(False)
        self.btn_confirm.clicked.connect(self._on_confirm)
        btn_bar.addWidget(self.btn_confirm)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            btn_bar,
            preferred_width=540,
            min_width=380,
            min_height=280,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )

    def _on_confirm(self) -> None:
        raw_amount = self.amount_input.text().strip()
        if not raw_amount:
            QMessageBox.warning(
                self,
                "Valor Obrigatório",
                "Informe o valor da baixa (ex.: 150,00).",
            )
            self.amount_input.setFocus()
            return
        try:
            amount = parse_decimal(raw_amount)
            if amount <= Decimal("0.00"):
                raise ValueError("Valor da baixa deve ser maior que zero.")
        except ValueError as exc:
            QMessageBox.warning(
                self,
                "Valor Inválido",
                f"{exc}\n\nInforme um valor de baixa válido maior que zero (ex.: 150,00).",
            )
            self.amount_input.setFocus()
            return

        if not dates_are_valid(self, self.date_edit):
            return

        watch = SaveWatch()
        try:
            qd = self.date_edit.date()
            dto = FinancialTitleSettlementCreateDTO(
                title_id=self.title_dto.id,
                command_id=f"ui-settle-{uuid4()}",
                settlement_date=date(qd.year(), qd.month(), qd.day()),
                amount=amount,
                payment_method=PaymentMethod(self.method_combo.currentData()),
                record_in_finance=self.record_finance_check.isChecked(),
                category_id=self.category_combo.currentData(),
                reason=self.reason_input.text().strip() or None,
            )
            if self._takes_cash(dto) and not accepts_negative_cash(
                self, self.title_service.negative_cash_after(amount, dto.settlement_date), go_on="Pagar Assim Mesmo"
            ):
                return  # o que foi digitado continua na janela
            self.title_service.settle_title(dto)
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except ValueError as exc:
            QMessageBox.warning(self, "Valor Inválido", str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


    def _takes_cash(self, dto: FinancialTitleSettlementCreateDTO) -> bool:
        """Só pagamento que entra no caixa. Acima do saldo do título, a gravação já recusa e explica."""
        return (
            self.title_dto.title_type == TitleType.PAYABLE
            and dto.record_in_finance
            and dto.amount <= self.title_dto.remaining_amount
        )


RETAINABLE_STATUSES = (ContributionAssessmentStatus.CALCULATED, ContributionAssessmentStatus.RECOGNIZED)


def can_retain_on(title: FinancialTitleDTO | None) -> bool:
    """Acerto a pagar ao cooperado em aberto: onde a contribuição pode ser retida (A05, Q3)."""
    return (
        title is not None
        and title.title_type == TitleType.PAYABLE
        and title.origin_type == TitleOriginType.MEMBER_SETTLEMENT
        and title.status in (TitleStatus.OPEN, TitleStatus.PARTIALLY_SETTLED)
        and title.member_id is not None
    )


class RetainContributionDialog(QDialog):
    """Retém a contribuição apurada de venda da cooperativa no acerto com o cooperado.

    Fórmula exibida: repasse = saldo do acerto − contribuição (ex.: R$ 2.000,00 − R$ 150,00 = R$ 1.850,00).
    A retenção é compensação: não movimenta o caixa.
    """

    def __init__(self, contribution_service: ContributionService, title: FinancialTitleDTO, parent=None):
        super().__init__(parent)
        self.contribution_service = contribution_service
        self.title = title
        self.updated_assessment: ContributionAssessmentDTO | None = None
        self._command_id = f"ui-retain-{uuid4()}"
        self.setWindowTitle("Reter Contribuição no Acerto")
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        self.intro_label = QLabel(
            "Só a contribuição de venda da cooperativa pode ser retida no acerto: nas vendas mediadas e "
            "particulares o comprador paga direto ao cooperado. A retenção não movimenta o caixa."
        )
        self.intro_label.setWordWrap(True)
        layout.addWidget(self.intro_label)
        form = QFormLayout()
        self.assessment_combo = QComboBox()
        self.assessment_combo.setAccessibleName("Contribuição a reter")
        self.candidates = self._candidates()
        for a in self.candidates:
            self.assessment_combo.addItem(
                f"{a.operation_date.strftime('%d/%m/%Y')} — {format_currency(a.computed_amount)}"
                f" ({a.policy_name or 'Política'})",
                a.id,
            )
        self.assessment_combo.currentIndexChanged.connect(self._update_summary)
        form.addRow("Contribuição*:", self.assessment_combo)
        self.date_edit = DateField(QDate.currentDate())
        self.date_edit.setAccessibleName("Data da retenção")
        form.addRow("Data*:", self.date_edit)
        layout.addLayout(form)
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)
        self.hint_label = QLabel()
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.hint_label)
        bar = QHBoxLayout()
        bar.addStretch(1)
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setAutoDefault(False)
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.clicked.connect(self.reject)
        bar.addWidget(btn_cancel)
        self.btn_save = QPushButton("Reter no Acerto")
        self.btn_save.setAutoDefault(False)
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            bar,
            preferred_width=500,
            min_width=380,
            min_height=260,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )
        self._update_summary()

    def _candidates(self) -> list[ContributionAssessmentDTO]:
        rows = self.contribution_service.list_assessments(member_id=self.title.member_id)
        return [
            a for a in rows
            if a.modality == CommercialModality.COOP_LED
            and a.status in RETAINABLE_STATUSES
            and a.policy_state != ContributionPolicyState.UNCONFIGURED
            and a.computed_amount > Decimal("0.00")
        ]

    def _selected(self) -> ContributionAssessmentDTO | None:
        aid = self.assessment_combo.currentData()
        return next((a for a in self.candidates if a.id == aid), None)

    def _update_summary(self) -> None:
        a = self._selected()
        balance = self.title.remaining_amount
        if a is None:
            self.summary_label.setText(f"Saldo do acerto: {format_currency(balance)}.")
            self.hint_label.setText(
                "Nenhuma contribuição de venda da cooperativa a reter para este cooperado."
            )
            self.btn_save.setEnabled(False)
            return
        if a.computed_amount > balance:
            self.summary_label.setText(
                f"Saldo do acerto {format_currency(balance)}; contribuição {format_currency(a.computed_amount)}."
            )
            self.hint_label.setText("A contribuição é maior que o saldo deste acerto e não pode ser retida nele.")
            self.btn_save.setEnabled(False)
            return
        self.summary_label.setText(
            f"Saldo do acerto {format_currency(balance)} − contribuição {format_currency(a.computed_amount)}"
            f" = repasse de {format_currency(balance - a.computed_amount)}."
        )
        self.hint_label.setText("")
        self.btn_save.setEnabled(SessionContext.has_permission(Permission.FINANCE_WRITE))

    def _on_save(self) -> None:
        a = self._selected()
        if a is None:
            return
        if not dates_are_valid(self, self.date_edit):
            return
        qd = self.date_edit.date()
        watch = SaveWatch()
        try:
            self.updated_assessment = self.contribution_service.retain_in_settlement(
                command_id=self._command_id,
                assessment_id=a.id,
                payable_title_id=self.title.id,
                retention_date=date(qd.year(), qd.month(), qd.day()),
            )
            self.accept()
        except CooperaDomainError as exc:
            self._command_id = f"ui-retain-{uuid4()}"
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


def can_reverse_retention_on(title: FinancialTitleDTO | None) -> bool:
    """Acerto a pagar ao cooperado que já teve alguma baixa (a retenção é uma baixa por compensação)."""
    return (
        title is not None
        and title.title_type == TitleType.PAYABLE
        and title.origin_type == TitleOriginType.MEMBER_SETTLEMENT
        and title.status != TitleStatus.CANCELLED
        and bool(title.member_id)
        and title.settled_amount > Decimal("0.00")
    )


class ReverseRetentionDialog(QDialog):
    """Estorna a retenção da contribuição no acerto (decisão de 11/12/2026).

    O valor retido volta ao repasse do cooperado e a contribuição volta a ficar a cobrar. Não
    movimenta o caixa, como a retenção também não movimentou.
    """

    def __init__(self, contribution_service: ContributionService, title: FinancialTitleDTO, parent=None):
        super().__init__(parent)
        self.contribution_service = contribution_service
        self.title = title
        self.reversed_assessment: ContributionAssessmentDTO | None = None
        self._command_id = f"ui-unretain-{uuid4()}"
        self.setWindowTitle("Estornar Retenção da Contribuição")
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        self.intro_label = QLabel(
            "Use quando a contribuição foi retida no acerto por engano. O valor retido volta ao repasse "
            "do cooperado e a contribuição volta a ficar a cobrar. O estorno não movimenta o caixa."
        )
        self.intro_label.setWordWrap(True)
        layout.addWidget(self.intro_label)
        form = QFormLayout()
        self.assessment_combo = QComboBox()
        self.assessment_combo.setAccessibleName("Retenção a estornar")
        self.candidates = contribution_service.list_retentions_on_title(title.id)
        for a in self.candidates:
            self.assessment_combo.addItem(
                f"{a.operation_date.strftime('%d/%m/%Y')} — {format_currency(a.computed_amount)}"
                f" ({a.policy_name or 'Política'})",
                a.id,
            )
        self.assessment_combo.currentIndexChanged.connect(self._update_summary)
        form.addRow("Retenção*:", self.assessment_combo)
        self.reason_input = QLineEdit()
        self.reason_input.setPlaceholderText("Ex.: retido no acerto errado")
        self.reason_input.setAccessibleName("Motivo do estorno da retenção")
        self.reason_input.textChanged.connect(self._update_summary)
        form.addRow("Motivo*:", self.reason_input)
        self.date_edit = DateField(QDate.currentDate())
        self.date_edit.setAccessibleName("Data do estorno")
        form.addRow("Data*:", self.date_edit)
        layout.addLayout(form)
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)
        self.hint_label = QLabel()
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.hint_label)
        bar = QHBoxLayout()
        bar.addStretch(1)
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setAutoDefault(False)
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.clicked.connect(self.reject)
        bar.addWidget(btn_cancel)
        self.btn_save = QPushButton("Estornar Retenção")
        self.btn_save.setAutoDefault(False)
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            bar,
            preferred_width=500,
            min_width=380,
            min_height=280,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )
        self._update_summary()

    def _selected(self) -> ContributionAssessmentDTO | None:
        aid = self.assessment_combo.currentData()
        return next((a for a in self.candidates if a.id == aid), None)

    def _update_summary(self) -> None:
        a = self._selected()
        balance = self.title.remaining_amount
        if a is None:
            self.summary_label.setText(f"Saldo do acerto: {format_currency(balance)}.")
            self.hint_label.setText("Nenhuma retenção de contribuição ativa neste acerto.")
            self.btn_save.setEnabled(False)
            return
        self.summary_label.setText(
            f"Saldo do acerto {format_currency(balance)} + contribuição devolvida "
            f"{format_currency(a.computed_amount)} = saldo de {format_currency(balance + a.computed_amount)}. "
            f"A contribuição de {format_currency(a.computed_amount)} volta a ficar a cobrar."
        )
        has_reason = bool(self.reason_input.text().strip())
        self.hint_label.setText("" if has_reason else "Informe o motivo do estorno.")
        self.btn_save.setEnabled(has_reason and SessionContext.has_permission(Permission.FINANCE_WRITE))

    def _on_save(self) -> None:
        a = self._selected()
        reason = self.reason_input.text().strip()
        if a is None or not reason:
            return
        if not dates_are_valid(self, self.date_edit):
            return
        qd = self.date_edit.date()
        watch = SaveWatch()
        try:
            self.reversed_assessment = self.contribution_service.reverse_retention(
                command_id=self._command_id,
                assessment_id=a.id,
                reason=reason,
                reversal_date=date(qd.year(), qd.month(), qd.day()),
            )
            self.accept()
        except CooperaDomainError as exc:
            self._command_id = f"ui-unretain-{uuid4()}"
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class TitlesPanel(QWidget):
    """Aba de Títulos Financeiros (Contas a Pagar/Receber) e Caixa Projetado."""

    def __init__(
        self,
        title_service: TitleService,
        member_service: MemberService,
        on_cash_changed=None,
        parent=None,
        *,
        contribution_service: ContributionService | None = None,
    ):
        super().__init__(parent)
        self.contribution_service = contribution_service
        self.sale_receivables: list[SaleReceivableDTO] = []
        self.title_service = title_service
        self.member_service = member_service
        self._on_cash_changed = on_cash_changed
        self.current_titles: list[FinancialTitleDTO] = []
        self._only_older_titles = False
        self._member_labels: dict[str, str] = {}
        self._init_ui()
        # Emitir e cancelar título, reter e estornar a retenção: a base restaurada não os recusa.
        guard_consult_mode(self.btn_settle, self.btn_reverse)

    def _init_ui(self) -> None:
        layout = scrollable_page_layout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        # Linha 1: Filtros
        filter_bar = WrappingBar()
        filter_bar.setSpacing(8)

        type_lbl = QLabel("Tipo:")
        type_lbl.setStyleSheet(f"font-weight: 600; color: {palette.text_primary};")
        filter_bar.addWidget(type_lbl)

        self.type_combo = QComboBox()
        self.type_combo.setAccessibleName("Filtrar títulos por tipo")
        self.type_combo.addItem("Todos", None)
        self.type_combo.addItem("A Receber", TitleType.RECEIVABLE)
        self.type_combo.addItem("A Pagar", TitleType.PAYABLE)
        self.type_combo.currentIndexChanged.connect(self.refresh)
        type_lbl.setBuddy(self.type_combo)
        filter_bar.addWidget(self.type_combo)

        status_lbl = QLabel("Situação:")
        status_lbl.setStyleSheet(f"font-weight: 600; color: {palette.text_primary}; margin-left: 8px;")
        filter_bar.addWidget(status_lbl)

        self.status_combo = QComboBox()
        self.status_combo.setAccessibleName("Filtrar títulos por situação")
        self.status_combo.addItem("Todas", None)
        for st in TitleStatus:
            self.status_combo.addItem(code_labels.label(code_labels.TITLE_STATUS_LABELS, st), st)
        self.status_combo.currentIndexChanged.connect(self.refresh)
        status_lbl.setBuddy(self.status_combo)
        filter_bar.addWidget(self.status_combo)

        period_lbl = QLabel("Período:")
        period_lbl.setStyleSheet(f"font-weight: 600; color: {palette.text_primary}; margin-left: 8px;")
        filter_bar.addWidget(period_lbl)
        self.period_combo = PeriodCombo("Período dos títulos", "Em aberto e ano atual")
        self.period_combo.setToolTip(
            "O que está em aberto aparece sempre, de qualquer ano. "
            "\"Todo o histórico\" mostra também os quitados e cancelados de anos anteriores."
        )
        self.period_combo.currentIndexChanged.connect(self.refresh)
        period_lbl.setBuddy(self.period_combo)
        filter_bar.addWidget(self.period_combo)

        self.overdue_check = QCheckBox("Apenas vencidos")
        self.overdue_check.setAccessibleName("Filtrar apenas títulos vencidos")
        self.overdue_check.stateChanged.connect(self.refresh)
        filter_bar.addWidget(self.overdue_check)

        horizon_lbl = QLabel("Horizonte:")
        horizon_lbl.setStyleSheet(f"font-weight: 600; color: {palette.text_primary}; margin-left: 8px;")
        filter_bar.addWidget(horizon_lbl)

        self.horizon_combo = QComboBox()
        self.horizon_combo.setAccessibleName("Horizonte de projeção de caixa em dias")
        for days in (30, 60, 90, 180):
            self.horizon_combo.addItem(f"{days} dias", days)
        self.horizon_combo.currentIndexChanged.connect(self.refresh)
        horizon_lbl.setBuddy(self.horizon_combo)
        filter_bar.addWidget(self.horizon_combo)

        filter_bar.addStretch(1)
        layout.addLayout(filter_bar)

        # Linha 2: Ações principais e secundárias em 2 linhas para evitar compressão a 125% DPI
        action_bar_primary = QHBoxLayout()
        action_bar_primary.setSpacing(8)

        self.btn_new_title = QPushButton("+ Novo Título")
        self.btn_new_title.setObjectName("primaryBtn")
        self.btn_new_title.setAccessibleName("Emitir novo título financeiro")
        self.btn_new_title.clicked.connect(self.open_new_title_dialog)
        action_bar_primary.addWidget(self.btn_new_title)

        self.btn_settle = QPushButton("Registrar Baixa")
        self.btn_settle.setObjectName("secondaryBtn")
        self.btn_settle.setAccessibleName("Registrar baixa do título selecionado")
        self.btn_settle.setEnabled(False)
        self.btn_settle.clicked.connect(self.open_settle_dialog)
        action_bar_primary.addWidget(self.btn_settle)

        self.btn_cancel_title = QPushButton("Cancelar Título")
        self.btn_cancel_title.setObjectName("dangerBtn")
        self.btn_cancel_title.setAccessibleName("Cancelar título financeiro selecionado")
        self.btn_cancel_title.setEnabled(False)
        self.btn_cancel_title.clicked.connect(self.cancel_selected_title)
        action_bar_primary.addWidget(self.btn_cancel_title)

        action_bar_primary.addStretch(1)

        self.btn_refresh = QPushButton("Atualizar")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh)
        action_bar_primary.addWidget(self.btn_refresh)
        layout.addLayout(action_bar_primary)

        action_bar_secondary = QHBoxLayout()
        action_bar_secondary.setSpacing(8)

        self.btn_reverse = QPushButton("Estornar Última Baixa")
        self.btn_reverse.setObjectName("secondaryBtn")
        self.btn_reverse.setAccessibleName("Estornar última baixa do título selecionado")
        self.btn_reverse.setEnabled(False)
        self.btn_reverse.clicked.connect(self.reverse_last_settlement)
        action_bar_secondary.addWidget(self.btn_reverse)

        self.btn_retain = QPushButton("Reter Contribuição", self)
        self.btn_retain.setObjectName("secondaryBtn")
        self.btn_retain.setAccessibleName("Reter a contribuição no acerto a pagar ao cooperado selecionado")
        self.btn_retain.setToolTip(
            "Abate a contribuição de venda da cooperativa do acerto a pagar ao cooperado,\n"
            "sem movimentar o caixa."
        )
        self.btn_retain.setEnabled(False)
        self.btn_retain.setVisible(self.contribution_service is not None)
        self.btn_retain.clicked.connect(self.open_retain_dialog)
        action_bar_secondary.addWidget(self.btn_retain)

        self.btn_reverse_retention = QPushButton("Estornar Retenção", self)
        self.btn_reverse_retention.setObjectName("secondaryBtn")
        self.btn_reverse_retention.setAccessibleName("Estornar a retenção da contribuição no acerto selecionado")
        self.btn_reverse_retention.setToolTip(
            "Devolve ao repasse do cooperado a contribuição retida por engano;\n"
            "a contribuição volta a ficar a cobrar. Não movimenta o caixa."
        )
        self.btn_reverse_retention.setEnabled(False)
        self.btn_reverse_retention.setVisible(self.contribution_service is not None)
        self.btn_reverse_retention.clicked.connect(self.open_reverse_retention_dialog)
        action_bar_secondary.addWidget(self.btn_reverse_retention)

        action_bar_secondary.addStretch(1)
        layout.addLayout(action_bar_secondary)

        # Cards de Caixa Realizado x Projetado (F03)
        cards_grid = QGridLayout()
        cards_grid.setSpacing(10)

        self.card_realized = StatCard(
            title="Caixa Realizado",
            value="R$ 0,00",
            subtitle="Saldo de hoje, sem os filtros",
            icon="finance",
            variant="default",
        )
        self.card_receivable = StatCard(
            title="A Receber",
            value="R$ 0,00",
            subtitle=RECEIVABLE_CARD_NOTE,
            icon="economic",
            variant="success",
        )
        self.card_payable = StatCard(
            title="A Pagar",
            value="R$ 0,00",
            subtitle="No horizonte, sem os filtros",
            icon="costs",
            variant="danger",
        )
        self.card_projected = StatCard(
            title="Caixa Projetado",
            value="R$ 0,00",
            subtitle="Caixa + a receber - a pagar, sem os filtros",
            icon="finance",
            variant="default",
        )

        cards_grid.addWidget(self.card_realized, 0, 0)
        cards_grid.addWidget(self.card_receivable, 0, 1)
        cards_grid.addWidget(self.card_payable, 0, 2)
        cards_grid.addWidget(self.card_projected, 0, 3)
        for col in range(4):
            cards_grid.setColumnStretch(col, 1)
        layout.addLayout(cards_grid)

        # Tabela de Títulos
        self.table = QTableWidget(0, 8)
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de títulos financeiros")
        self.table.setHorizontalHeaderLabels([
            "Vencimento",
            "Tipo",
            "Descrição",
            "Cooperado / Origem",
            "Original (R$)",
            "Baixado (R$)",
            "Em Aberto (R$)",
            "Situação",
        ])
        configure_responsive_table(
            self.table,
            {0: 96, 1: 88, 2: 200, 3: 155, 4: 108, 5: 108, 6: 108, 7: 120},
            fit_content_cols=(0, 1, 4, 5, 6, 7),
            stretch_col=2,
        )
        # R15: na janela estreita sobra coluna para rolar. Situação e Em Aberto ficam antes das que
        # podem esperar; muda só a ordem na tela, não o número das colunas.
        self.table.horizontalHeader().moveSection(7, 3)
        self.table.horizontalHeader().moveSection(7, 4)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_action_states)
        keep_rows_visible(self.table, 5)
        layout.addWidget(self.table, 1)

        self.empty_state = EmptyState(
            title="Nenhum título financeiro registrado",
            description=(
                "Cadastre contas a receber ou a pagar para controlar vencimentos, baixas e retenções."
            ),
            action_label="+ Novo Título",
            parent=self,
        )
        self.empty_state.action_triggered.connect(self.open_new_title_dialog)
        self.empty_state.setVisible(False)
        layout.addWidget(self.empty_state, 1)

        sales_title = QLabel("Vendas da cooperativa a receber")
        sales_title.setStyleSheet(f"font-weight: 600; color: {palette.text_primary};")
        layout.addWidget(sales_title)
        self.sales_note = QLabel(
            "O valor a receber dessas vendas é a própria venda: elas não viram título, para não contar duas vezes."
        )
        self.sales_note.setWordWrap(True)
        self.sales_note.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.sales_note)
        self.sales_table = QTableWidget(0, 6)
        self.sales_table.setAccessibleName("Tabela de vendas da cooperativa a receber")
        self.sales_table.setHorizontalHeaderLabels(
            ["Data", "Comprador", "Total (R$)", "Recebido (R$)", "A Receber (R$)", "Situação"]
        )
        configure_responsive_table(
            self.sales_table, {0: 96, 1: 200, 2: 108, 3: 108, 4: 108, 5: 120},
            fit_content_cols=(0, 2, 3, 4, 5), stretch_col=1,
        )
        self.sales_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.sales_table.verticalHeader().setVisible(False)
        self.sales_table.setMaximumHeight(160)
        keep_rows_visible(self.sales_table, 2)
        layout.addWidget(self.sales_table)

        self.status_bar = QLabel("Nenhum título carregado.")
        self.status_bar.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.status_bar)

    def _get_selected_title(self) -> FinancialTitleDTO | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _update_action_states(self) -> None:
        """Liga cada ação só quando ela vale; desligada, a dica diz por quê (Inc 150)."""
        can_write = SessionContext.has_permission(Permission.FINANCE_WRITE)
        set_action_state(self.btn_new_title, can_write, "Seu perfil de acesso não permite esta ação.")
        sel = self._get_selected_title()
        has_retention = bool(
            self.contribution_service is not None
            and sel is not None
            and can_reverse_retention_on(sel)
            and self.contribution_service.list_retentions_on_title(sel.id)
        )
        reasons = title_action_reasons(sel, can_write=can_write, has_retention=has_retention)
        for key, button in (
            ("settle", self.btn_settle),
            ("reverse", self.btn_reverse),
            ("cancel", self.btn_cancel_title),
            ("retain", self.btn_retain),
            ("reverse_retention", self.btn_reverse_retention),
        ):
            if key in ("retain", "reverse_retention") and self.contribution_service is None:
                button.setEnabled(False)
                continue
            set_action_state(button, not reasons[key], reasons[key])

    def _clear_data(self, status_text: str = "Nenhum título carregado.") -> None:
        self.current_titles = []
        self.sale_receivables = []
        self._member_labels = {}
        # Esvaziar a lista mudava a seleção, e a seleção consultava as retenções do título já sem operador
        # na sessão (achado 15, 25/12/2026). As ações são acertadas uma vez só, no fim, sem título escolhido.
        with QSignalBlocker(self.table):
            self.table.clearSelection()
            self.table.setRowCount(0)
        self.sales_table.clearSelection()
        self.sales_table.setRowCount(0)
        self.card_realized.update_value("R$ 0,00")
        self.card_receivable.update_value("R$ 0,00")
        self.card_payable.update_value("R$ 0,00")
        self.card_projected.update_value("R$ 0,00")
        self.status_bar.setText(status_text)
        self._update_action_states()

    def reset_session(self) -> None:
        """Limpa filtros, cards e tabelas de títulos ao encerrar ou trocar sessão."""
        self.period_combo.choose_silently(all_history=False)
        for widget in (self.type_combo, self.status_combo, self.overdue_check, self.horizon_combo):
            widget.blockSignals(True)
        try:
            self.type_combo.setCurrentIndex(0)
            self.status_combo.setCurrentIndex(0)
            self.overdue_check.setChecked(False)
            self.horizon_combo.setCurrentIndex(0)
        finally:
            for widget in (self.type_combo, self.status_combo, self.overdue_check, self.horizon_combo):
                widget.blockSignals(False)
        self._clear_data("Nenhum título carregado.")

    def clear_unread(self) -> None:
        self._clear_data("Não foi possível carregar os títulos financeiros no momento.")
        self.empty_state.setVisible(False)

    @reads_screen
    def refresh(self) -> None:
        if not SessionContext.has_permission(Permission.FINANCE_READ):
            self._clear_data("Seu perfil de acesso não permite consultar títulos financeiros.")
            return
        try:
            self._member_labels = self.member_service.member_labels()
        except Exception:
            self._member_labels = {}

        try:
            overdue_ref = date.today() if self.overdue_check.isChecked() else None
            raw_type = self.type_combo.currentData()
            raw_status = self.status_combo.currentData()
            self.current_titles = self.title_service.list_titles(
                title_type=TitleType(raw_type) if raw_type is not None else None,
                status=TitleStatus(raw_status) if raw_status is not None else None,
                overdue_as_of=overdue_ref,
                closed_since=self.period_combo.start(),
            )
            self._only_older_titles = (
                not self.current_titles
                and self.period_combo.start() is not None
                and bool(self.title_service.list_titles())
            )
            horizon_days = int(self.horizon_combo.currentData() or 30)
            proj = self.title_service.get_projected_cash_flow(horizon_days=horizon_days)
            self.card_realized.update_value(format_currency(proj.realized_balance))
            total_rec = proj.overdue_receivables + proj.upcoming_receivables
            total_pay = proj.overdue_payables + proj.upcoming_payables
            self.card_receivable.update_value(format_currency(total_rec))
            self.card_payable.update_value(format_currency(total_pay))
            self.card_projected.update_value(format_currency(proj.projected_balance))
        except CooperaDomainError:
            self._clear_data("Seu perfil de acesso não permite consultar títulos financeiros.")
            return

        self._populate_table()
        self._populate_sale_receivables()
        self._update_action_states()

    def _populate_sale_receivables(self) -> None:
        self.sale_receivables = self.title_service.list_sale_receivables()
        self.sales_table.setRowCount(len(self.sale_receivables))
        for row, r in enumerate(self.sale_receivables):
            cells = (
                r.sale_date.strftime("%d/%m/%Y"),
                r.buyer_name,
                format_currency(r.total_amount),
                format_currency(r.received_amount) if r.received_amount is not None else "A conferir",
                format_currency(r.remaining_amount) if r.remaining_amount is not None else "A conferir",
                code_labels.label(code_labels.PAYMENT_STATUS_LABELS, r.payment_status),
            )
            for col, txt in enumerate(cells):
                item = QTableWidgetItem(txt)
                if col in (2, 3, 4):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.sales_table.setItem(row, col, item)
        finalize_table_display(self.sales_table)
        self._update_receivable_card_note()

    def _update_receivable_card_note(self) -> None:
        """O card "A Receber" soma só títulos (R3); avisa quando há vendas a receber fora dele."""
        sub = getattr(self.card_receivable, "sub_label", None)
        if sub is None:
            return
        if not self.sale_receivables:
            sub.setText(RECEIVABLE_CARD_NOTE)
            sub.setToolTip(
                "Títulos em aberto que vencem até o fim do horizonte, mais os vencidos. "
                "Os filtros Tipo, Situação e Apenas vencidos mudam só a lista."
            )
            return
        if any(r.remaining_amount is None for r in self.sale_receivables):
            sub.setText("Só títulos, sem os filtros — há vendas a conferir")
            sub.setToolTip("Confira os saldos pendentes na seção de vendas antes de cobrar.")
            return
        total = sum((r.remaining_amount for r in self.sale_receivables), Decimal("0.00"))
        sub.setText("Só títulos, sem os filtros — vendas na seção abaixo")
        sub.setToolTip(
            f"Este card soma só títulos. As vendas da cooperativa a receber ({format_currency(total)}) "
            "aparecem na seção abaixo e não viram título, para não contar duas vezes."
        )

    def open_retain_dialog(self) -> None:
        sel = self._get_selected_title()
        if (
            self.contribution_service is None
            or not can_retain_on(sel)
            or not SessionContext.has_permission(Permission.FINANCE_WRITE)
        ):
            return
        dlg = RetainContributionDialog(self.contribution_service, sel, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
            if self._on_cash_changed:
                self._on_cash_changed()

    def open_reverse_retention_dialog(self) -> None:
        sel = self._get_selected_title()
        if (
            self.contribution_service is None
            or not can_reverse_retention_on(sel)
            or not SessionContext.has_permission(Permission.FINANCE_WRITE)
        ):
            return
        dlg = ReverseRetentionDialog(self.contribution_service, sel, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
            if self._on_cash_changed:
                self._on_cash_changed()

    def _populate_table(self) -> None:
        today = date.today()
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(self.current_titles))
            for row, t in enumerate(self.current_titles):
                due_item = QTableWidgetItem(t.due_date.strftime("%d/%m/%Y"))
                due_item.setData(Qt.ItemDataRole.UserRole, t)
                if (
                    t.status in (TitleStatus.OPEN, TitleStatus.PARTIALLY_SETTLED)
                    and t.due_date < today
                ):
                    due_item.setForeground(QColor(palette.expense_red))

                type_lbl = code_labels.label(code_labels.TITLE_TYPE_LABELS, t.title_type)
                type_item = QTableWidgetItem(type_lbl)
                type_item.setForeground(
                    QColor(palette.income_green if t.title_type == TitleType.RECEIVABLE else palette.expense_red)
                )

                # A descrição gravada já traz a parcela; só o título de venda particular, que tem a
                # descrição trocada na tela, precisa recebê-la aqui (C15).
                parcel_suffix = f" ({t.installment_number}/{t.total_installments})"
                description = t.description
                if t.total_installments > 1 and not description.endswith(parcel_suffix):
                    description += parcel_suffix
                desc_item = QTableWidgetItem(description)

                origin_lbl = code_labels.label(code_labels.TITLE_ORIGIN_LABELS, t.origin_type)
                member_lbl = self._member_labels.get(t.member_id or "", "")
                party_text = f"{member_lbl} — {origin_lbl}" if member_lbl else origin_lbl
                party_item = QTableWidgetItem(party_text)

                orig_item = QTableWidgetItem(format_currency(t.original_amount))
                orig_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                settled_item = QTableWidgetItem(format_currency(t.settled_amount))
                settled_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                open_item = QTableWidgetItem(format_currency(t.remaining_amount))
                open_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

                status_item = QTableWidgetItem(
                    code_labels.label(code_labels.TITLE_STATUS_LABELS, t.status)
                )
                if t.status == TitleStatus.SETTLED:
                    status_item.setForeground(QColor(palette.income_green))
                elif t.status == TitleStatus.CANCELLED:
                    status_item.setForeground(QColor(palette.text_muted))

                self.table.setItem(row, 0, due_item)
                self.table.setItem(row, 1, type_item)
                self.table.setItem(row, 2, desc_item)
                self.table.setItem(row, 3, party_item)
                self.table.setItem(row, 4, orig_item)
                self.table.setItem(row, 5, settled_item)
                self.table.setItem(row, 6, open_item)
                self.table.setItem(row, 7, status_item)
        finally:
            self.table.setUpdatesEnabled(True)
            finalize_table_display(self.table)

        n = len(self.current_titles)
        can_write = SessionContext.has_permission(Permission.FINANCE_WRITE)
        has_filter = (
            self.type_combo.currentData() is not None
            or self.status_combo.currentData() is not None
            or self.overdue_check.isChecked()
            or self._only_older_titles
        )
        self.table.setVisible(n > 0)
        self.empty_state.setVisible(n == 0)
        if n == 0:
            if has_filter:
                self.empty_state.title_label.setText("Nenhum título para os filtros atuais")
                self.empty_state.description_label.setText(
                    "Ajuste os filtros de tipo, situação, período ou vencidos para consultar outros títulos financeiros."
                )
            elif can_write:
                self.empty_state.title_label.setText("Nenhum título financeiro registrado")
                self.empty_state.description_label.setText(
                    "Cadastre contas a receber ou a pagar para controlar vencimentos, baixas e retenções."
                )
            else:
                self.empty_state.title_label.setText("Nenhum título financeiro registrado")
                self.empty_state.description_label.setText(
                    "Quando houver títulos financeiros cadastrados, eles aparecerão aqui."
                )
            if self.empty_state.action_button is not None:
                self.empty_state.action_button.setVisible(can_write and not has_filter)
        suffix = "encontrado" if n == 1 else "encontrados"
        self.status_bar.setText(f"{format_count(n)} {plural(n, 'título', 'títulos')} {suffix}.")

    def open_new_title_dialog(self) -> None:
        if not SessionContext.has_permission(Permission.FINANCE_WRITE):
            return
        try:
            members = self.member_service.list_members(include_inactive=False)
        except Exception:
            warn_not_read(self, "a lista de cooperados")
            return
        dlg = TitleDialog(self.title_service, members, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _party_of(self, title: FinancialTitleDTO) -> str:
        """O cooperado do título, com o que o separa de quem tem o mesmo nome. Vazio só se não há vínculo."""
        if not title.member_id:
            return ""
        return self._member_labels.get(title.member_id) or (
            f"não foi possível identificar o cooperado{id_mark(title.member_id)}"
        )

    def open_settle_dialog(self) -> None:
        sel = self._get_selected_title()
        if sel is None or not SessionContext.has_permission(Permission.FINANCE_WRITE):
            return
        dlg = SettleTitleDialog(self.title_service, sel, parent=self, party=self._party_of(sel))
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
            if callable(self._on_cash_changed):
                self._on_cash_changed()

    def reverse_last_settlement(self) -> None:
        sel = self._get_selected_title()
        if sel is None or not SessionContext.has_permission(Permission.FINANCE_WRITE):
            return
        watch = SaveWatch()
        try:
            settlements = self.title_service.list_settlements(sel.id)
            reversed_ids = {
                s.reversed_settlement_id for s in settlements if s.is_reversal and s.reversed_settlement_id
            }
            candidates = [s for s in settlements if not s.is_reversal and s.id not in reversed_ids]
            # S-24 (24/12/2026): a retenção tem botão próprio; sendo a última, impedia estornar a baixa anterior.
            payments = [s for s in candidates if not is_retention(s)]
            if not payments:
                QMessageBox.information(
                    self, "Sem Baixas Ativas",
                    "Não há baixa ativa disponível para estorno." if not candidates else
                    "Este título só tem retenção de contribuição. Para desfazê-la, use \"Estornar Retenção\".",
                )
                return
            last_settlement = payments[-1]
            while True:
                reason, ok = QInputDialog.getText(
                    self,
                    "Estornar Última Baixa",
                    f"Informe o motivo do estorno de {format_currency(last_settlement.amount)}:",
                )
                if not ok:
                    return
                if reason.strip():
                    break
                QMessageBox.warning(
                    self,
                    "Motivo Obrigatório",
                    "Informe o motivo do estorno para prosseguir.",
                )
            self.title_service.reverse_settlement(
                last_settlement.id,
                command_id=f"ui-rev-{uuid4()}",
                reason=reason.strip(),
            )
            self.refresh()
            if callable(self._on_cash_changed):
                self._on_cash_changed()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            report_failure(self, watch)

    def cancel_selected_title(self) -> None:
        sel = self._get_selected_title()
        if sel is None or not SessionContext.has_permission(Permission.FINANCE_WRITE):
            return
        while True:
            reason, ok = QInputDialog.getText(
                self,
                "Cancelar Título",
                in_lines(
                    f"Informe o motivo do cancelamento do título '{sel.description}' ("
                    + " · ".join(filter(None, [format_currency(sel.original_amount), self._party_of(sel)])) + "):"
                ),
            )
            if not ok:
                return
            if reason.strip():
                break
            QMessageBox.warning(
                self,
                "Motivo Obrigatório",
                "Informe o motivo do cancelamento do título para prosseguir.",
            )
        watch = SaveWatch()
        try:
            self.title_service.cancel_title(sel.id, reason=reason.strip())
            self.refresh()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            report_failure(self, watch)
