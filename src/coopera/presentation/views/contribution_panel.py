# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Painel de Política Livre de Contribuição Operacional (I2.2 — CND04 / D07).

Diretriz vinculante D07: não existe percentual fixo obrigatório nem padrão de 15%.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coopera.application import code_labels
from coopera.application.contribution_service import ContributionService
from coopera.application.dtos import (
    ContributionAssessmentDTO,
    ContributionPolicyCreateDTO,
    ContributionPolicyDTO,
)
from coopera.application.member_service import MemberService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import (
    CommercialModality,
    ContributionAssessmentStatus,
    ContributionPolicyState,
    Permission,
)
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import (
    keep_rows_visible,
    make_dialog_scrollable,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import reads_screen, report_failure
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_currency, format_member_display
from coopera.utils.validators import parse_percent

MODALITY_OPTIONS: list[tuple[str, str]] = [
    ("Todas as modalidades", "ALL"),
    (
        code_labels.label(code_labels.COMMERCIAL_MODALITY_LABELS, CommercialModality.COOP_LED),
        CommercialModality.COOP_LED.value,
    ),
    (
        code_labels.label(code_labels.COMMERCIAL_MODALITY_LABELS, CommercialModality.MEDIATED_DIRECT),
        CommercialModality.MEDIATED_DIRECT.value,
    ),
]


def _modality_label(code: str) -> str:
    if code == "ALL":
        return "Todas as modalidades"
    return code_labels.label(code_labels.COMMERCIAL_MODALITY_LABELS, code)


class ContributionPolicyDialog(QDialog):
    """Diálogo para configurar política livre de contribuição (0,00% explícito ou taxa livre)."""

    def __init__(self, contribution_service: ContributionService, parent=None):
        super().__init__(parent)
        self.contribution_service = contribution_service
        self.created_policy: ContributionPolicyDTO | None = None
        self.setWindowTitle("Nova Política de Contribuição")
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        hint = QLabel(
            "A cooperativa define livremente sua regra de contribuição (ou isenção explícita de 0,00%). "
            "Alterações futuras nunca modificam apurações históricas já gravadas."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)

        self.name_input = QLineEdit()
        self.name_input.setAccessibleName("Nome da política de contribuição")
        self.name_input.setPlaceholderText("Ex.: Regra Assembleia 2026, Isenção Safra Inicial...")
        form.addRow("Nome*:", self.name_input)

        self.modality_combo = QComboBox()
        self.modality_combo.setAccessibleName("Modalidade aplicável à política")
        for lbl, val in MODALITY_OPTIONS:
            self.modality_combo.addItem(lbl, val)
        form.addRow("Modalidade:", self.modality_combo)

        self.exempt_check = QCheckBox("Definir isenção explícita (0,00%)")
        self.exempt_check.setAccessibleName("Definir isenção explícita de zero por cento")
        self.exempt_check.toggled.connect(self._on_exempt_toggled)
        form.addRow("", self.exempt_check)

        self.rate_input = QLineEdit()
        self.rate_input.setAccessibleName("Percentual de contribuição livre")
        self.rate_input.setPlaceholderText("Informe o percentual escolhido (ex.: 0,00 ou 5,00)")
        form.addRow("Percentual (%)*:", self.rate_input)

        self.from_date = DateField(QDate.currentDate())
        self.from_date.setAccessibleName("Data inicial de vigência")
        form.addRow("Vigência Início:", self.from_date)

        self.has_end_check = QCheckBox("Definir data final de vigência")
        self.has_end_check.setAccessibleName("Definir data final de vigência")
        self.has_end_check.toggled.connect(self._on_end_toggled)
        form.addRow("", self.has_end_check)

        self.to_date = DateField(QDate.currentDate().addMonths(12))
        self.to_date.setEnabled(False)
        self.to_date.setAccessibleName("Data final de vigência")
        form.addRow("Vigência Fim:", self.to_date)

        self.doc_input = QLineEdit()
        self.doc_input.setAccessibleName("Documento de referência da política")
        self.doc_input.setPlaceholderText("Ex.: Ata AGO nº 04/2026 (opcional)")
        form.addRow("Documento Ref.:", self.doc_input)

        self.notes_input = QLineEdit()
        self.notes_input.setAccessibleName("Observações da política")
        self.notes_input.setPlaceholderText("Observações opcionais...")
        form.addRow("Observações:", self.notes_input)

        layout.addLayout(form)

        btn_bar = QHBoxLayout()
        btn_bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.clicked.connect(self.reject)
        btn_bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Salvar Política")

        self.btn_save.setAutoDefault(False)
        self.btn_save.setObjectName("primaryBtn")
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

    def _on_exempt_toggled(self, checked: bool) -> None:
        if checked:
            self.rate_input.setText("0,00")
            self.rate_input.setEnabled(False)
        else:
            self.rate_input.setEnabled(True)
            if self.rate_input.text().strip() in ("0", "0,00", "0.00"):
                self.rate_input.clear()

    def _on_end_toggled(self, checked: bool) -> None:
        self.to_date.setEnabled(checked)

    def _on_save(self) -> None:
        if not dates_are_valid(self, self.from_date, self.to_date):
            return
        watch = SaveWatch()
        try:
            rate = Decimal("0.00") if self.exempt_check.isChecked() else parse_percent(self.rate_input.text().strip())
            fq = self.from_date.date()
            eff_from = date(fq.year(), fq.month(), fq.day())
            eff_to = None
            if self.has_end_check.isChecked():
                tq = self.to_date.date()
                eff_to = date(tq.year(), tq.month(), tq.day())

            dto = ContributionPolicyCreateDTO(
                name=self.name_input.text().strip(),
                applicable_modality=self.modality_combo.currentData(),
                rate_percent=rate,
                effective_from=eff_from,
                effective_to=eff_to,
                reference_document=self.doc_input.text().strip() or None,
                notes=self.notes_input.text().strip() or None,
            )
            self.created_policy = self.contribution_service.create_policy(dto)
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except ValueError as exc:
            QMessageBox.warning(self, "Confira o percentual", str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class ContributionPolicyPanel(QWidget):
    """Aba de gestão de políticas livres de contribuição e histórico de apurações."""

    def __init__(
        self,
        contribution_service: ContributionService,
        member_service: MemberService,
        on_title_created=None,
        parent=None,
    ):
        super().__init__(parent)
        self.contribution_service = contribution_service
        self.member_service = member_service
        self._on_title_created = on_title_created
        self.current_policies: list[ContributionPolicyDTO] = []
        self.current_assessments: list[ContributionAssessmentDTO] = []
        self._member_labels: dict[str, str] = {}
        self._init_ui()

    def _init_ui(self) -> None:
        layout = scrollable_page_layout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        # Banner de status vigente (deixa explícito os 3 estados sem percentual obrigatório)
        self.status_banner = QFrame()
        self.status_banner.setObjectName("contributionBanner")
        self.status_banner.setStyleSheet(
            f"QFrame#contributionBanner {{ background-color: {palette.bg_card}; "
            f"border: 1px solid {palette.border}; border-radius: 8px; padding: 8px 12px; }}"
        )
        banner_layout = QVBoxLayout(self.status_banner)
        banner_layout.setContentsMargins(8, 6, 8, 6)
        banner_layout.setSpacing(2)

        self.lbl_vigente_title = QLabel("Política vigente hoje: verificando...")
        # R5-04 (resíduo do C-13): o nome da política é digitado pelo usuário.
        self.lbl_vigente_title.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_vigente_title.setWordWrap(True)
        self.lbl_vigente_title.setStyleSheet(f"font-weight: 700; color: {palette.text_primary}; font-size: 13px;")
        banner_layout.addWidget(self.lbl_vigente_title)

        self.lbl_vigente_sub = QLabel(
            "Sem percentual obrigatório: a cooperativa pode operar sem política configurada, "
            "com isenção explícita (0,00%) ou com alíquota livre."
        )
        self.lbl_vigente_sub.setWordWrap(True)
        self.lbl_vigente_sub.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        banner_layout.addWidget(self.lbl_vigente_sub)
        layout.addWidget(self.status_banner)

        # Barra de ações de políticas
        action_bar = WrappingBar()
        action_bar.setSpacing(8)

        self.btn_new_policy = QPushButton("+ Nova Política")
        self.btn_new_policy.setObjectName("primaryBtn")
        self.btn_new_policy.setAccessibleName("Cadastrar nova política de contribuição")
        self.btn_new_policy.clicked.connect(self.open_new_policy_dialog)
        action_bar.addWidget(self.btn_new_policy)

        self.btn_close_policy = QPushButton("Encerrar Vigência")
        self.btn_close_policy.setObjectName("secondaryBtn")
        self.btn_close_policy.setAccessibleName("Encerrar vigência da política selecionada")
        self.btn_close_policy.setEnabled(False)
        self.btn_close_policy.clicked.connect(self.close_selected_policy)
        action_bar.addWidget(self.btn_close_policy)

        self.btn_recognize = QPushButton("Reconhecer e Emitir Título")
        self.btn_recognize.setObjectName("secondaryBtn")
        self.btn_recognize.setAccessibleName("Reconhecer apuração selecionada e emitir título a receber")
        self.btn_recognize.setEnabled(False)
        self.btn_recognize.clicked.connect(self.recognize_selected_assessment)
        action_bar.addWidget(self.btn_recognize)

        action_bar.addStretch(1)

        self.btn_refresh = QPushButton("Atualizar")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh)
        action_bar.addWidget(self.btn_refresh)
        layout.addLayout(action_bar)

        # Tabela 1: Políticas cadastradas
        lbl_pol = QLabel("Políticas Cadastradas (Vigências)")
        lbl_pol.setStyleSheet(f"font-weight: 700; color: {palette.text_primary};")
        layout.addWidget(lbl_pol)

        self.policies_table = QTableWidget(0, 6)
        self.policies_table.setTabKeyNavigation(False)
        self.policies_table.setAccessibleName("Tabela de políticas de contribuição")
        self.policies_table.setHorizontalHeaderLabels([
            "Nome",
            "Modalidade",
            "Estado / Alíquota",
            "Início",
            "Fim",
            "Documento Ref.",
        ])
        configure_responsive_table(
            self.policies_table,
            {0: 180, 1: 185, 2: 145, 3: 94, 4: 94, 5: 150},
            fit_content_cols=(2, 3, 4),
            stretch_col=0,
        )
        self.policies_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.policies_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.policies_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.policies_table.verticalHeader().setVisible(False)
        self.policies_table.itemSelectionChanged.connect(self._update_action_states)
        keep_rows_visible(self.policies_table, 3)
        layout.addWidget(self.policies_table, 1)

        # Tabela 2: Apurações históricas (snapshots imutáveis)
        lbl_ass = QLabel("Contribuições Apuradas (não mudam se a política mudar depois)")
        lbl_ass.setStyleSheet(f"font-weight: 700; color: {palette.text_primary};")
        layout.addWidget(lbl_ass)

        self.assessments_table = QTableWidget(0, 7)
        self.assessments_table.setTabKeyNavigation(False)
        self.assessments_table.setAccessibleName("Tabela de apurações de contribuição")
        self.assessments_table.setHorizontalHeaderLabels([
            "Data",
            "Cooperado",
            "Modalidade",
            "Base (R$)",
            "Regra Aplicada",
            "Valor (R$)",
            "Situação",
        ])
        configure_responsive_table(
            self.assessments_table,
            {0: 94, 1: 165, 2: 170, 3: 105, 4: 135, 5: 105, 6: 105},
            fit_content_cols=(0, 3, 4, 5, 6),
            stretch_col=1,
        )
        self.assessments_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.assessments_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.assessments_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.assessments_table.verticalHeader().setVisible(False)
        self.assessments_table.itemSelectionChanged.connect(self._update_action_states)
        keep_rows_visible(self.assessments_table, 3)
        layout.addWidget(self.assessments_table, 1)

    def _get_selected_policy(self) -> ContributionPolicyDTO | None:
        row = self.policies_table.currentRow()
        if row < 0:
            return None
        item = self.policies_table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _get_selected_assessment(self) -> ContributionAssessmentDTO | None:
        row = self.assessments_table.currentRow()
        if row < 0:
            return None
        item = self.assessments_table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _update_action_states(self) -> None:
        can_write = SessionContext.has_permission(Permission.FINANCE_WRITE)
        no_profile = "Seu perfil de acesso não permite alterar políticas ou contribuições."
        set_action_state(self.btn_new_policy, can_write, no_profile)

        sel_pol = self._get_selected_policy()
        if not can_write:
            close_reason = no_profile
        elif sel_pol is None:
            close_reason = "Selecione uma política na tabela para encerrar a vigência."
        elif not sel_pol.is_active:
            close_reason = "Esta política já está encerrada."
        else:
            close_reason = ""
        set_action_state(self.btn_close_policy, not close_reason, close_reason)

        sel_ass = self._get_selected_assessment()
        if not can_write:
            rec_reason = no_profile
        elif sel_ass is None:
            rec_reason = "Selecione uma apuração na tabela para reconhecer."
        elif sel_ass.policy_state == ContributionPolicyState.UNCONFIGURED:
            rec_reason = "Apurações sem política configurada não podem ser reconhecidas."
        elif sel_ass.status != ContributionAssessmentStatus.CALCULATED:
            rec_reason = "Somente apurações com situação 'Calculada' podem ser reconhecidas."
        else:
            rec_reason = ""
        set_action_state(self.btn_recognize, not rec_reason, rec_reason)

    def _clear_data(self, title_text: str = "Políticas e contribuições não carregadas.") -> None:
        self.current_policies = []
        self.current_assessments = []
        self._member_labels = {}
        self.policies_table.clearSelection()
        self.policies_table.setRowCount(0)
        self.assessments_table.clearSelection()
        self.assessments_table.setRowCount(0)
        self.lbl_vigente_title.setText(title_text)
        self._update_action_states()

    def reset_session(self) -> None:
        """Limpa políticas, apurações e seleções ao encerrar ou trocar sessão."""
        self._clear_data("Políticas e contribuições não carregadas.")

    def clear_unread(self) -> None:
        self._clear_data("Não foi possível carregar as políticas de contribuição no momento.")

    @reads_screen
    def refresh(self) -> None:
        if not SessionContext.has_permission(Permission.FINANCE_READ):
            self._clear_data("Seu perfil de acesso não permite consultar políticas e contribuições.")
            return
        try:
            members = self.member_service.list_members(include_inactive=True)
            self._member_labels = {
                m.id: format_member_display(m.name, m.internal_code) for m in members
            }
        except Exception:
            self._member_labels = {}

        try:
            state, active_pol = self.contribution_service.resolve_policy(
                CommercialModality.MEDIATED_DIRECT, date.today()
            )
            if state == ContributionPolicyState.UNCONFIGURED:
                self.lbl_vigente_title.setText(
                    "Situação vigente hoje (Mediação): Não configurada (nenhuma contribuição aplicada)"
                )
            elif state == ContributionPolicyState.EXEMPT_ZERO:
                self.lbl_vigente_title.setText(
                    f"Situação vigente hoje: Isenta (0,00%) — {active_pol.name if active_pol else ''}"
                )
            else:
                rate_str = f"{active_pol.rate_percent:.2f}%".replace(".", ",") if active_pol else ""
                self.lbl_vigente_title.setText(
                    f"Situação vigente hoje: {rate_str} — {active_pol.name if active_pol else ''}"
                )

            self.current_policies = self.contribution_service.list_policies()
            self.current_assessments = self.contribution_service.list_assessments()
        except CooperaDomainError:
            self._clear_data("Seu perfil de acesso não permite consultar políticas e contribuições.")
            return

        self._populate_policies()
        self._populate_assessments()
        self._update_action_states()

    def _populate_policies(self) -> None:
        self.policies_table.setUpdatesEnabled(False)
        try:
            self.policies_table.setRowCount(len(self.current_policies))
            for row, p in enumerate(self.current_policies):
                name_item = QTableWidgetItem(p.name)
                name_item.setData(Qt.ItemDataRole.UserRole, p)
                mod_item = QTableWidgetItem(_modality_label(p.applicable_modality))
                if p.rate_percent == Decimal("0.00"):
                    rate_text = "Isenta (0,00%)"
                else:
                    rate_text = f"{p.rate_percent:.2f}%".replace(".", ",")
                if not p.is_active:
                    rate_text += " [Encerrada]"
                rate_item = QTableWidgetItem(rate_text)
                if not p.is_active:
                    rate_item.setForeground(QColor(palette.text_muted))
                from_item = QTableWidgetItem(p.effective_from.strftime("%d/%m/%Y"))
                to_item = QTableWidgetItem(p.effective_to.strftime("%d/%m/%Y") if p.effective_to else "Indeterminada")
                doc_item = QTableWidgetItem(p.reference_document or "-")

                self.policies_table.setItem(row, 0, name_item)
                self.policies_table.setItem(row, 1, mod_item)
                self.policies_table.setItem(row, 2, rate_item)
                self.policies_table.setItem(row, 3, from_item)
                self.policies_table.setItem(row, 4, to_item)
                self.policies_table.setItem(row, 5, doc_item)
        finally:
            self.policies_table.setUpdatesEnabled(True)
            finalize_table_display(self.policies_table)

    def _populate_assessments(self) -> None:
        self.assessments_table.setUpdatesEnabled(False)
        try:
            self.assessments_table.setRowCount(len(self.current_assessments))
            for row, a in enumerate(self.current_assessments):
                date_item = QTableWidgetItem(a.operation_date.strftime("%d/%m/%Y"))
                date_item.setData(Qt.ItemDataRole.UserRole, a)
                member_item = QTableWidgetItem(self._member_labels.get(a.member_id or "", "-"))
                mod_item = QTableWidgetItem(
                    code_labels.label(code_labels.COMMERCIAL_MODALITY_LABELS, a.modality)
                )
                base_item = QTableWidgetItem(format_currency(a.base_amount))
                base_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

                if a.policy_state == ContributionPolicyState.UNCONFIGURED:
                    rule_text = "Não configurada"
                elif a.policy_state == ContributionPolicyState.EXEMPT_ZERO:
                    rule_text = "Isenta (0,00%)"
                else:
                    rate_s = (
                        f"{a.applied_rate_percent:.2f}%".replace(".", ",")
                        if a.applied_rate_percent is not None
                        else "-"
                    )
                    rule_text = f"{rate_s} ({a.policy_name or 'Política'})"
                rule_item = QTableWidgetItem(rule_text)

                val_item = QTableWidgetItem(format_currency(a.computed_amount))
                val_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

                st_item = QTableWidgetItem(
                    code_labels.label(code_labels.CONTRIBUTION_STATUS_LABELS, a.status)
                )
                if a.status == ContributionAssessmentStatus.RECOGNIZED:
                    st_item.setForeground(QColor(palette.income_green))

                self.assessments_table.setItem(row, 0, date_item)
                self.assessments_table.setItem(row, 1, member_item)
                self.assessments_table.setItem(row, 2, mod_item)
                self.assessments_table.setItem(row, 3, base_item)
                self.assessments_table.setItem(row, 4, rule_item)
                self.assessments_table.setItem(row, 5, val_item)
                self.assessments_table.setItem(row, 6, st_item)
        finally:
            self.assessments_table.setUpdatesEnabled(True)
            finalize_table_display(self.assessments_table)

    def open_new_policy_dialog(self) -> None:
        if not SessionContext.has_permission(Permission.FINANCE_WRITE):
            return
        dlg = ContributionPolicyDialog(self.contribution_service, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def close_selected_policy(self) -> None:
        sel = self._get_selected_policy()
        if sel is None or not SessionContext.has_permission(Permission.FINANCE_WRITE):
            return
        confirm = QMessageBox.question(
            self,
            "Encerrar Vigência",
            f"Deseja encerrar a vigência da política '{sel.name}' na data de hoje ({date.today().strftime('%d/%m/%Y')})?\n"
            "Apurações históricas anteriores permanecerão intactas.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        watch = SaveWatch()
        try:
            eff_to = max(date.today(), sel.effective_from)
            self.contribution_service.close_policy(sel.id, effective_to=eff_to)
            self.refresh()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            report_failure(self, watch)

    def recognize_selected_assessment(self) -> None:
        sel = self._get_selected_assessment()
        if sel is None or not SessionContext.has_permission(Permission.FINANCE_WRITE):
            return
        emit_title = sel.computed_amount > Decimal("0.00")
        msg = (
            f"Reconhecer esta apuração de {format_currency(sel.computed_amount)} e emitir título a receber?"
            if emit_title
            else "Reconhecer esta apuração isenta (R$ 0,00)?"
        )
        confirm = QMessageBox.question(
            self,
            "Reconhecer Contribuição",
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        watch = SaveWatch()
        try:
            self.contribution_service.recognize_assessment(
                sel.id,
                create_receivable_title=emit_title,
            )
            self.refresh()
            if callable(self._on_title_created):
                self._on_title_created()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            report_failure(self, watch)
