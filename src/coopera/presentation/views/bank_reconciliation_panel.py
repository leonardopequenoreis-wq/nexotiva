# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Painel de Conciliação Bancária Idempotente OFX/CSV (Trilha A — F02)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coopera.application import bank_reconciliation_service as recon_service_module
from coopera.application import code_labels
from coopera.application.bank_reconciliation_service import BankReconciliationService
from coopera.application.dtos import BankReconciliationSuggestionDTO, BankStatementEntryDTO
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError, ValidationError
from coopera.domain.value_objects import BankReconciliationStatus, Permission
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.empty_state import EmptyState
from coopera.presentation.components.responsive_layout import (
    install_responsive_dialog_fit,
    keep_rows_visible,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import reads_screen, report_failure
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_count, format_currency, format_date, plural

_STATUS_LABELS = code_labels.BANK_RECONCILIATION_STATUS_LABELS


class ReconcileMatchDialog(QDialog):
    """Diálogo de seleção de correspondência para conciliação bancária (Inc 194)."""

    def __init__(
        self,
        reconciliation_service: BankReconciliationService,
        entry: BankStatementEntryDTO,
        suggestions: list[BankReconciliationSuggestionDTO],
        parent=None,
    ):
        super().__init__(parent)
        self.reconciliation_service = reconciliation_service
        self.entry = entry
        self.reconciled_entry: BankStatementEntryDTO | None = None

        self.setWindowTitle("Conciliar Lançamento Bancário")
        self.setMinimumWidth(520)
        self.resize(540, 320)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        self.entry_label = QLabel(
            f"Extrato: {format_date(entry.occurred_on)} · {format_currency(entry.amount)} — {entry.description}"
        )
        # C-13 (Inc 184): a descrição vem do arquivo do banco; nunca é lida como HTML.
        self.entry_label.setTextFormat(Qt.TextFormat.PlainText)
        self.entry_label.setWordWrap(True)
        layout.addWidget(self.entry_label)

        self.list_widget = QListWidget()
        self.list_widget.setAccessibleName("Sugestões de lançamentos para conciliação")
        for s in suggestions:
            it = QListWidgetItem(
                f"{format_date(s.occurred_on)} · {format_currency(s.amount)} · {s.description} (±{s.days_diff}d)"
            )
            it.setData(Qt.ItemDataRole.UserRole, s)
            self.list_widget.addItem(it)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)
        layout.addWidget(self.list_widget)

        bar = QHBoxLayout()
        bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setDefault(False)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Conciliar")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(False)
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        layout.addLayout(bar)
        install_responsive_dialog_fit(self, preferred_width=540, preferred_height=340, min_width=400, min_height=240)

    def _on_save(self) -> None:
        cur = self.list_widget.currentItem()
        if cur is None:
            QMessageBox.warning(self, "Atenção", "Selecione um lançamento correspondente na lista.")
            return
        chosen: BankReconciliationSuggestionDTO = cur.data(Qt.ItemDataRole.UserRole)
        watch = SaveWatch()
        try:
            self.reconciled_entry = self.reconciliation_service.reconcile_entry(
                self.entry.id,
                transaction_id=chosen.target_id if chosen.target_kind == "TRANSACTION" else None,
                settlement_id=chosen.target_id if chosen.target_kind == "SETTLEMENT" else None,
            )
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class BankEntryReasonDialog(QDialog):
    """Diálogo compacto reutilizado para Ignorar e Desvincular itens do extrato (Inc 194)."""

    def __init__(
        self,
        *,
        title: str,
        prompt: str,
        confirm_label: str,
        entry: BankStatementEntryDTO,
        on_submit: Callable[[str], BankStatementEntryDTO],
        parent=None,
    ):
        super().__init__(parent)
        self._on_submit = on_submit
        self.updated_entry: BankStatementEntryDTO | None = None

        self.setWindowTitle(title)
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        self.entry_label = QLabel(
            f"Extrato: {format_date(entry.occurred_on)} · {format_currency(entry.amount)} — {entry.description}"
        )
        self.entry_label.setTextFormat(Qt.TextFormat.PlainText)
        self.entry_label.setWordWrap(True)
        layout.addWidget(self.entry_label)

        form = QFormLayout()
        self.reason_input = QLineEdit()
        self.reason_input.setAccessibleName(prompt)
        self.reason_input.setPlaceholderText("Informe o motivo (mínimo de 3 caracteres)")
        form.addRow(f"{prompt}:", self.reason_input)
        layout.addLayout(form)

        bar = QHBoxLayout()
        bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setDefault(False)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton(confirm_label)
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(False)
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        layout.addLayout(bar)
        install_responsive_dialog_fit(self, preferred_width=540, preferred_height=340, min_width=400, min_height=240)

    def _on_save(self) -> None:
        clean_reason = self.reason_input.text().strip()
        if len(clean_reason) < 3:
            QMessageBox.warning(
                self,
                "Motivo obrigatório",
                "Informe um motivo com pelo menos 3 caracteres para continuar.",
            )
            self.reason_input.setFocus()
            return
        watch = SaveWatch()
        try:
            self.updated_entry = self._on_submit(clean_reason)
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class BankReconciliationPanel(QWidget):
    """Aba de importação OFX/CSV e conciliação bancária dentro de FinanceView."""

    def __init__(
        self,
        reconciliation_service: BankReconciliationService,
        parent=None,
    ):
        super().__init__(parent)
        self.reconciliation_service = reconciliation_service
        self._entries: list[BankStatementEntryDTO] = []
        self._init_ui()
        guard_consult_mode(self.btn_import)

    def _init_ui(self) -> None:
        layout = scrollable_page_layout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        top_bar = WrappingBar()
        top_bar.setSpacing(8)

        lbl_status = QLabel("Situação:")
        self.status_combo = QComboBox()
        self.status_combo.setAccessibleName("Filtrar extrato bancário por situação")
        self.status_combo.addItem("Pendentes", BankReconciliationStatus.UNMATCHED.value)
        self.status_combo.addItem("Todos", None)
        self.status_combo.addItem("Conciliados", BankReconciliationStatus.MATCHED.value)
        self.status_combo.addItem("Ignorados", BankReconciliationStatus.IGNORED.value)
        self.status_combo.currentIndexChanged.connect(self.refresh)
        lbl_status.setBuddy(self.status_combo)
        top_bar.addWidget(lbl_status)
        top_bar.addWidget(self.status_combo)
        top_bar.addStretch()

        self.btn_import = QPushButton("Importar Extrato (OFX/CSV)")
        self.btn_import.setObjectName("primaryBtn")
        self.btn_import.setAccessibleName("Importar extrato bancário OFX ou CSV")
        self.btn_import.clicked.connect(self._on_import)
        top_bar.addWidget(self.btn_import)

        self.btn_match = QPushButton("Conciliar")
        self.btn_match.setObjectName("secondaryBtn")
        self.btn_match.clicked.connect(self._on_reconcile)
        top_bar.addWidget(self.btn_match)

        self.btn_ignore = QPushButton("Ignorar")
        self.btn_ignore.setObjectName("secondaryBtn")
        self.btn_ignore.clicked.connect(self._on_ignore)
        top_bar.addWidget(self.btn_ignore)

        self.btn_unmatch = QPushButton("Desvincular")
        self.btn_unmatch.setObjectName("secondaryBtn")
        self.btn_unmatch.clicked.connect(self._on_unmatch)
        top_bar.addWidget(self.btn_unmatch)

        layout.addLayout(top_bar)

        self.table = QTableWidget()
        self.table.setAccessibleName("Tabela de lançamentos de extrato bancário")
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels(
            ["Data", "Direção", "Valor", "Descrição", "Situação", "Observação / Origem"]
        )
        configure_responsive_table(
            self.table,
            {0: 84, 1: 72, 2: 96, 3: 220, 4: 86, 5: 130},
            fit_content_cols=(0, 1, 2, 4),
            stretch_col=3,
        )
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        keep_rows_visible(self.table, 4)
        layout.addWidget(self.table, 1)

        self.empty_state = EmptyState(
            title="Nenhum lançamento bancário importado",
            description=(
                "Importe um extrato bancário (OFX ou CSV) para conciliar com o fluxo de caixa da cooperativa."
            ),
            action_label="Importar Extrato",
            parent=self,
        )
        self.empty_state.action_triggered.connect(self._on_import)
        self.empty_state.setVisible(False)
        layout.addWidget(self.empty_state, 1)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.status_label)

    def _selected_entry(self) -> BankStatementEntryDTO | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._entries):
            return self._entries[row]
        return None

    def _update_buttons(self) -> None:
        can_write = SessionContext.has_permission(Permission.FINANCE_WRITE)
        set_action_state(
            self.btn_import,
            can_write,
            "" if can_write else "Seu perfil não tem permissão para importar extratos bancários.",
        )

        entry = self._selected_entry()
        if not can_write:
            perm_reason = "Seu perfil não tem permissão para conciliar ou alterar lançamentos do extrato."
            set_action_state(self.btn_match, False, perm_reason)
            set_action_state(self.btn_ignore, False, perm_reason)
            set_action_state(self.btn_unmatch, False, perm_reason)
            return

        if entry is None:
            set_action_state(self.btn_match, False, "Selecione um lançamento pendente na tabela para conciliar.")
            set_action_state(self.btn_ignore, False, "Selecione um lançamento pendente na tabela para ignorar.")
            set_action_state(
                self.btn_unmatch,
                False,
                "Selecione um lançamento conciliado ou ignorado na tabela para desvincular.",
            )
            return

        is_unmatched = entry.reconciliation_status == BankReconciliationStatus.UNMATCHED.value
        set_action_state(
            self.btn_match,
            is_unmatched,
            "" if is_unmatched else "Este lançamento já foi conciliado ou ignorado. Desvincule antes se precisar alterar.",
        )
        set_action_state(
            self.btn_ignore,
            is_unmatched,
            "" if is_unmatched else "Somente lançamentos com situação Pendente podem ser ignorados.",
        )
        set_action_state(
            self.btn_unmatch,
            not is_unmatched,
            "" if not is_unmatched else "Somente lançamentos conciliados ou ignorados podem ser desvinculados.",
        )

    def clear_unread(self) -> None:
        self._entries = []
        self.empty_state.setVisible(False)
        self.status_label.clear()

    @reads_screen
    def refresh(self) -> None:
        if not SessionContext.has_permission(Permission.FINANCE_READ):
            self._entries = []
            self.status_label.clear()
            self.table.setRowCount(0)
            self.table.setVisible(False)
            self.empty_state.title_label.setText("Conciliação bancária indisponível")
            self.empty_state.description_label.setText(
                "Seu perfil de acesso não permite consultar lançamentos bancários."
            )
            if self.empty_state.action_button is not None:
                self.empty_state.action_button.setVisible(False)
            self.empty_state.setVisible(True)
            self._update_buttons()
            return
        status_filter = self.status_combo.currentData()
        self._entries = self.reconciliation_service.list_entries(status=status_filter)

        self.table.setRowCount(len(self._entries))
        for idx, item in enumerate(self._entries):
            self.table.setItem(idx, 0, QTableWidgetItem(format_date(item.occurred_on)))
            self.table.item(idx, 0).setData(Qt.ItemDataRole.UserRole, item.id)
            dir_lbl = "Crédito" if item.direction == "CREDIT" else "Débito"
            dir_item = QTableWidgetItem(dir_lbl)
            dir_item.setForeground(
                QColor(palette.income_green if item.direction == "CREDIT" else palette.expense_red)
            )
            self.table.setItem(idx, 1, dir_item)

            amt_item = QTableWidgetItem(format_currency(item.amount))
            amt_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(idx, 2, amt_item)

            self.table.setItem(idx, 3, QTableWidgetItem(item.description))
            st_lbl = _STATUS_LABELS.get(item.reconciliation_status, item.reconciliation_status)
            self.table.setItem(idx, 4, QTableWidgetItem(st_lbl))
            origin = item.notes or item.source_filename or item.source_format
            self.table.setItem(idx, 5, QTableWidgetItem(origin))

        finalize_table_display(self.table)
        n = len(self._entries)
        can_write = SessionContext.has_permission(Permission.FINANCE_WRITE)
        has_filter = status_filter is not None
        has_any_entries = (
            bool(self.reconciliation_service.list_entries(status=None))
            if (n == 0 and has_filter)
            else n > 0
        )
        filtered_out = n == 0 and has_filter and has_any_entries
        self.table.setVisible(n > 0)
        self.empty_state.setVisible(n == 0)
        if n == 0:
            if filtered_out:
                self.empty_state.title_label.setText("Nenhum lançamento para o filtro selecionado")
                self.empty_state.description_label.setText(
                    "Altere o filtro de situação para visualizar outros lançamentos importados."
                )
            elif can_write:
                self.empty_state.title_label.setText("Nenhum lançamento bancário importado")
                self.empty_state.description_label.setText(
                    "Importe um extrato bancário (OFX ou CSV) para conciliar com o fluxo de caixa da cooperativa."
                )
            else:
                self.empty_state.title_label.setText("Nenhum lançamento bancário importado")
                self.empty_state.description_label.setText(
                    "Quando houver extratos bancários importados, eles aparecerão aqui."
                )
            if self.empty_state.action_button is not None:
                self.empty_state.action_button.setVisible(can_write and not filtered_out)
        self.status_label.setText(
            f"{format_count(n)} {plural(n, 'lançamento exibido', 'lançamentos exibidos')} na conciliação."
        )
        self._update_buttons()

    def _on_import(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Selecionar Extrato Bancário (OFX ou CSV)",
            "",
            "Extratos Bancários (*.ofx *.OFX *.csv *.CSV);;Todos os arquivos (*.*)",
        )
        if not file_path:
            return
        p = Path(file_path)
        ext = p.suffix.lower()
        fmt = "OFX" if ext == ".ofx" else "CSV"
        watch = SaveWatch()
        try:
            # S11 (Inc 157) e C-16 (Inc 184): a leitura para no limite, sem medir antes e ler depois.
            try:
                content = recon_service_module.read_statement_file(p)
            except ValidationError as exc:
                QMessageBox.warning(self, "Arquivo grande demais", str(exc))
                return
            if fmt == "CSV" and not self._confirm_all_income(content):
                return
            res = self.reconciliation_service.import_statement(
                content,
                source_format=fmt,
                source_filename=p.name,
            )
            QMessageBox.information(
                self,
                "Importação Concluída",
                f"Arquivo: {p.name} ({res.source_format})\n"
                f"Lançamentos lidos: {res.total_parsed}\n"
                f"Novos importados: {res.imported_count}\n"
                f"Duplicados ignorados: {res.skipped_duplicates}"
                + (f"\nLinhas de saldo ou total puladas: {res.skipped_balances}" if res.skipped_balances else "")
                + (
                    f"\n\n{res.skipped_unknown_account} dos duplicados foram comparados com uma importação que não "
                    "guardou a conta. Se a cooperativa tem mais de uma conta, confira no banco se não são lançamentos "
                    "de outra."
                    if res.skipped_unknown_account else ""
                ),
            )
            self.refresh()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            report_failure(self, watch)

    def _confirm_all_income(self, content: str) -> bool:
        """Sem sinal nem coluna de tipo, uma saída entraria como entrada: só importa com a confirmação."""
        doubtful = self.reconciliation_service.csv_income_to_confirm(content)
        if not doubtful:
            return True
        count = len(doubtful)
        shown = "\n".join(f"• {line[:90]}" for line in doubtful[:5]) + ("\n• …" if count > 5 else "")
        answer = QMessageBox.question(
            self,
            "Entrada ou saída?",
            f"O arquivo não diz se {plural(count, 'este lançamento é', f'estes {format_count(count)} lançamentos são')} entrada ou "
            f"saída:\n\n{shown}\n\nSe continuar, {plural(count, 'ele entra', 'eles entram')} como ENTRADA. Se houver "
            f"alguma saída, responda Não e baixe o extrato em OFX.\n\n{plural(count, 'É entrada', 'São entradas')} mesmo?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _on_reconcile(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        try:
            suggestions: list[BankReconciliationSuggestionDTO] = (
                self.reconciliation_service.suggest_matches(entry.id)
            )
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
            return

        if not suggestions:
            QMessageBox.information(
                self,
                "Nenhuma Sugestão Encontrada",
                "Não foi encontrado nenhum lançamento financeiro ou baixa de título não conciliado "
                "com o mesmo valor e data próxima (±3 dias). Registre primeiro no Fluxo de Caixa ou Títulos.",
            )
            return

        dlg = ReconcileMatchDialog(
            self.reconciliation_service,
            entry,
            suggestions,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _on_ignore(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        dlg = BankEntryReasonDialog(
            title="Ignorar Lançamento",
            prompt="Motivo para ignorar este item do extrato",
            confirm_label="Ignorar",
            entry=entry,
            on_submit=lambda reason: self.reconciliation_service.ignore_entry(entry.id, reason),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _on_unmatch(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        dlg = BankEntryReasonDialog(
            title="Desvincular Conciliação",
            prompt="Motivo para desfazer a conciliação deste lançamento",
            confirm_label="Desvincular",
            entry=entry,
            on_submit=lambda reason: self.reconciliation_service.unmatch_entry(entry.id, reason),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
