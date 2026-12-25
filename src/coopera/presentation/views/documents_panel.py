# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Painel de Documentos e Pendências Operacionais (Trilha A — CND10)."""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from coopera.application import code_labels
from coopera.application.document_service import COMMON_DOC_TYPES, DocumentService
from coopera.application.dtos import OperationalDocumentCreateDTO, OperationalDocumentDTO
from coopera.application.member_service import MemberService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import DocumentEntityType, DocumentStatus, Permission
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import (
    keep_rows_visible,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import reads_screen, report_failure
from coopera.presentation.components.searchable_combo import (
    configure_searchable_combo,
    resolve_combo_data,
)
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_count, format_date, plural

_ENTITY_LABELS = code_labels.DOCUMENT_ENTITY_LABELS

_STATUS_LABELS = code_labels.DOCUMENT_STATUS_LABELS


class DocumentsPanel(QWidget):
    """Aba de controle documental e pendências (CAF/DAP, NF, contratos, atas)."""

    def __init__(
        self,
        document_service: DocumentService,
        member_service: MemberService,
        parent=None,
    ):
        super().__init__(parent)
        self.document_service = document_service
        self.member_service = member_service
        self._docs: list[OperationalDocumentDTO] = []
        self._init_ui()
        guard_consult_mode(self.btn_new)

    def _init_ui(self) -> None:
        layout = scrollable_page_layout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        bar = WrappingBar()
        bar.setSpacing(8)

        bar.addWidget(QLabel("Vínculo:"))
        self.entity_filter = QComboBox()
        self.entity_filter.setAccessibleName("Filtrar documentos por vínculo")
        self.entity_filter.addItem("Todos", None)
        for k, lbl in _ENTITY_LABELS.items():
            self.entity_filter.addItem(lbl, k)
        self.entity_filter.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.entity_filter)

        self.chk_only_alerts = QCheckBox("Somente pendências / vencimentos")
        self.chk_only_alerts.stateChanged.connect(self.refresh)
        bar.addWidget(self.chk_only_alerts)
        bar.addStretch()

        self.btn_new = QPushButton("+ Novo Documento")
        self.btn_new.setObjectName("primaryBtn")
        self.btn_new.clicked.connect(self._on_new_document)
        bar.addWidget(self.btn_new)

        self.btn_validate = QPushButton("Marcar Validado")
        self.btn_validate.setObjectName("secondaryBtn")
        self.btn_validate.clicked.connect(lambda: self._on_change_status(DocumentStatus.VALIDATED))
        bar.addWidget(self.btn_validate)

        self.btn_delete = QPushButton("Remover")
        self.btn_delete.setObjectName("secondaryBtn")
        self.btn_delete.clicked.connect(self._on_delete)
        bar.addWidget(self.btn_delete)

        layout.addLayout(bar)

        self.table = QTableWidget()
        self.table.setAccessibleName("Tabela de documentos e pendências operacionais")
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels(
            ["Vínculo", "Tipo", "Título / Descrição", "Referência", "Validade", "Situação"]
        )
        configure_responsive_table(
            self.table,
            {0: 120, 1: 125, 2: 195, 3: 100, 4: 86, 5: 90},
            fit_content_cols=(1, 4, 5),
            stretch_col=2,
        )
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        keep_rows_visible(self.table, 4)
        layout.addWidget(self.table)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.status_label)

    def _selected_doc(self) -> OperationalDocumentDTO | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._docs):
            return self._docs[row]
        return None

    def _update_buttons(self) -> None:
        can_w = self.document_service.can_write()
        set_action_state(
            self.btn_new,
            can_w,
            reason="Seu perfil não tem permissão para registrar documentos.",
        )
        doc = self._selected_doc()
        if not can_w:
            validate_reason = "Seu perfil não tem permissão para validar documentos."
            delete_reason = "Seu perfil não tem permissão para remover documentos."
        elif doc is None:
            validate_reason = "Selecione um documento na tabela para validar."
            delete_reason = "Selecione um documento na tabela para remover."
        elif not self.document_service.can_write(doc.entity_type):
            can_w = False
            validate_reason = "Seu perfil não tem permissão para validar documentos deste vínculo."
            delete_reason = "Seu perfil não tem permissão para remover documentos deste vínculo."
        else:
            validate_reason = "O documento selecionado já está validado."
            delete_reason = ""

        set_action_state(
            self.btn_validate,
            can_w and doc is not None and doc.status != DocumentStatus.VALIDATED.value,
            reason=validate_reason,
        )
        set_action_state(
            self.btn_delete,
            can_w and doc is not None,
            reason=delete_reason,
        )

    def clear_unread(self) -> None:
        self._docs = []
        self.status_label.clear()
        self._update_buttons()

    @reads_screen
    def refresh(self) -> None:
        if not SessionContext.has_any_permission(
            Permission.MEMBER_READ, Permission.SALES_READ, Permission.FINANCE_READ, Permission.REPORT_VIEW
        ):
            self.table.setRowCount(0)
            self.clear_unread()
            return
        etype = self.entity_filter.currentData()
        only_alerts = self.chk_only_alerts.isChecked()
        self._docs = self.document_service.list_documents(
            entity_type=etype,
            only_alerts=only_alerts,
        )

        members = {}
        if any(doc.entity_type == DocumentEntityType.MEMBER.value for doc in self._docs) and SessionContext.has_permission(
            Permission.MEMBER_READ
        ):
            members = self.member_service.member_labels()
        self.table.setRowCount(len(self._docs))
        for idx, doc in enumerate(self._docs):
            entity_txt = f"{_ENTITY_LABELS.get(doc.entity_type, doc.entity_type)}: {members.get(doc.entity_id or '', doc.entity_label)}"
            self.table.setItem(idx, 0, QTableWidgetItem(entity_txt))
            self.table.item(idx, 0).setData(Qt.ItemDataRole.UserRole, doc.id)
            self.table.setItem(idx, 1, QTableWidgetItem(doc.doc_type))
            self.table.setItem(idx, 2, QTableWidgetItem(doc.title))
            self.table.setItem(idx, 3, QTableWidgetItem(doc.reference_code or "—"))
            exp_txt = format_date(doc.expires_on) if doc.expires_on else "—"
            exp_item = QTableWidgetItem(exp_txt)
            exp_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if doc.is_expired:
                exp_item.setForeground(QColor(palette.expense_red))
            elif doc.is_expiring_soon:
                exp_item.setForeground(QColor(palette.warning_amber))
            self.table.setItem(idx, 4, exp_item)

            st_lbl = _STATUS_LABELS.get(doc.status, doc.status)
            if doc.is_expired and doc.status != DocumentStatus.EXPIRED.value:
                st_lbl = f"{st_lbl} (Vencido)"
            st_item = QTableWidgetItem(st_lbl)
            if doc.is_expired or doc.status == DocumentStatus.PENDING.value:
                st_item.setForeground(QColor(palette.warning_amber))
            elif doc.status == DocumentStatus.VALIDATED.value:
                st_item.setForeground(QColor(palette.income_green))
            self.table.setItem(idx, 5, st_item)

        finalize_table_display(self.table)
        n = len(self._docs)
        self.status_label.setText(f"{format_count(n)} {plural(n, 'documento listado', 'documentos listados')}.")
        self._update_buttons()

    def _on_new_document(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Registrar Documento / Pendência")
        dlg.resize(460, 360)
        form = QFormLayout(dlg)

        combo_entity = QComboBox()
        combo_entity.setAccessibleName("Vínculo do documento")
        for label, etype in (
            ("Cooperativa (Institucional)", DocumentEntityType.COOPERATIVE),
            ("Cooperado", DocumentEntityType.MEMBER),
        ):
            if self.document_service.can_write(etype):
                combo_entity.addItem(label, etype.value)
        for_members = self.document_service.can_write(DocumentEntityType.MEMBER)
        form.addRow("Vínculo:", combo_entity)

        combo_member = QComboBox()
        combo_member.addItem("Selecione um cooperado...", None)
        members = self.member_service.list_members(include_inactive=False) if for_members else []
        for m in members:
            combo_member.addItem(m.label, m.id)
        configure_searchable_combo(
            combo_member,
            placeholder="Digite para buscar cooperado...",
            accessible_name="Cooperado vinculado ao documento",
        )
        combo_member.setEnabled(combo_entity.currentData() == DocumentEntityType.MEMBER.value)
        combo_entity.currentIndexChanged.connect(
            lambda: combo_member.setEnabled(combo_entity.currentData() == DocumentEntityType.MEMBER.value)
        )
        if for_members:
            form.addRow("Cooperado:", combo_member)

        combo_type = QComboBox()
        combo_type.setEditable(True)
        combo_type.setAccessibleName("Tipo do documento")
        if combo_type.lineEdit() is not None:
            combo_type.lineEdit().setAccessibleName("Tipo do documento")
        for dt in COMMON_DOC_TYPES:
            combo_type.addItem(dt)
        form.addRow("Tipo:", combo_type)

        ed_title = QLineEdit()
        ed_title.setAccessibleName("Título do documento")
        ed_title.setPlaceholderText("Ex.: CAF ativo safra 2026 / Ata AGE")
        form.addRow("Título:", ed_title)

        ed_ref = QLineEdit()
        ed_ref.setAccessibleName("Referência ou protocolo do documento")
        ed_ref.setPlaceholderText("Número, protocolo ou chave (opcional)")
        form.addRow("Referência:", ed_ref)

        combo_status = QComboBox()
        combo_status.setAccessibleName("Situação do documento")
        for k, lbl in _STATUS_LABELS.items():
            combo_status.addItem(lbl, k)
        form.addRow("Situação:", combo_status)

        chk_exp = QCheckBox("Possui data de validade")
        chk_exp.setAccessibleName("Possui data de validade")
        dt_exp = DateField(QDate.currentDate().addMonths(6))
        dt_exp.setAccessibleName("Data de validade do documento")
        if dt_exp.lineEdit() is not None:
            dt_exp.lineEdit().setAccessibleName("Data de validade do documento")
        dt_exp.setEnabled(False)
        chk_exp.toggled.connect(dt_exp.setEnabled)
        form.addRow(chk_exp, dt_exp)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.setDefault(False)
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(dlg.reject)
        btn_save = QPushButton("Salvar")
        btn_save.setObjectName("primaryBtn")
        btn_save.setDefault(False)
        btn_save.setAutoDefault(False)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        form.addRow(btn_row)

        def _handle_save() -> None:
            etype = combo_entity.currentData()
            entity_id = None
            if etype == DocumentEntityType.MEMBER.value:
                member_id, matched = resolve_combo_data(combo_member)
                if not matched or not member_id:
                    QMessageBox.warning(
                        dlg,
                        "Cooperado não selecionado",
                        "Selecione um cooperado válido da lista antes de salvar.",
                    )
                    combo_member.setFocus()
                    return
                entity_id = member_id

            if not ed_title.text().strip():
                QMessageBox.warning(
                    dlg,
                    "Título obrigatório",
                    "Informe o título do documento antes de salvar.",
                )
                ed_title.setFocus()
                return

            if not dates_are_valid(dlg, dt_exp):
                return
            qexp = dt_exp.date()
            expires_on = date(qexp.year(), qexp.month(), qexp.day()) if chk_exp.isChecked() else None
            watch = SaveWatch()
            try:
                self.document_service.create_document(
                    OperationalDocumentCreateDTO(
                        entity_type=etype,
                        entity_id=entity_id,
                        doc_type=combo_type.currentText(),
                        title=ed_title.text(),
                        reference_code=ed_ref.text(),
                        status=combo_status.currentData(),
                        expires_on=expires_on,
                    )
                )
            except CooperaDomainError as exc:
                QMessageBox.warning(dlg, domain_error_title(exc), str(exc))
                return
            except Exception:
                if report_failure(dlg, watch):
                    dlg.accept()
                return
            dlg.accept()
            self.refresh()

        btn_save.clicked.connect(_handle_save)
        dlg.exec()

    def _on_change_status(self, new_status: DocumentStatus) -> None:
        doc = self._selected_doc()
        if doc is None:
            return
        watch = SaveWatch()
        try:
            self.document_service.update_status(doc.id, new_status)
            self.refresh()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            report_failure(self, watch)

    def _on_delete(self) -> None:
        doc = self._selected_doc()
        if doc is None:
            return
        reply = QMessageBox.question(
            self,
            "Remover Documento",
            f"Deseja remover o registro '{doc.title}' da lista ativa?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        watch = SaveWatch()
        try:
            self.document_service.delete_document(doc.id, reason="Remoção solicitada na tela de documentos")
            self.refresh()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            report_failure(self, watch)
