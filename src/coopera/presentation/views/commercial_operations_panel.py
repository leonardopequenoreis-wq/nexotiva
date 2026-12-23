# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Painel de Modalidades Comerciais (Mediação Direta e Venda Particular) (I2.3 — CND03 / §5.1)."""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal
from uuid import uuid4

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGridLayout,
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
from coopera.application.automatic_contribution_service import AutomaticContributionService
from coopera.application.buyer_service import BuyerService
from coopera.application.commercial_operation_service import CommercialOperationService
from coopera.application.contribution_service import ContributionService
from coopera.application.dtos import (
    BuyerDTO,
    CommercialOperationCreateDTO,
    CommercialOperationDeliveryCreateDTO,
    CommercialOperationDeliveryDTO,
    CommercialOperationDTO,
    ContributionAssessmentDTO,
    MemberDTO,
    ProductDTO,
)
from coopera.application.member_service import MemberService
from coopera.application.product_service import ProductService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.domain.calculations import calculate_line_amount
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import (
    CommercialModality,
    ContributionPolicyState,
    Permission,
)
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import (
    install_responsive_dialog_fit,
    keep_rows_visible,
    make_dialog_scrollable,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import (
    NOT_READ,
    plain_reason,
    reads_screen,
    report_failure,
)
from coopera.presentation.components.stat_card import StatCard
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_currency, format_member_display, format_quantity, plural
from coopera.utils.validators import parse_decimal, parse_quantity

logger = logging.getLogger(__name__)


class CommercialOperationDialog(QDialog):
    """Diálogo para registrar operação mediada (entrega direta) ou venda particular declarada."""

    def __init__(
        self,
        commercial_service: CommercialOperationService,
        members: list[MemberDTO],
        products: list[ProductDTO],
        buyers: list[BuyerDTO],
        contribution_service: ContributionService | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.commercial_service = commercial_service
        self.members = members
        self.products = products
        self.buyers = buyers
        self.contribution_service = contribution_service
        self.created_operation: CommercialOperationDTO | None = None
        self.setWindowTitle("Nova Operação Comercial (Mediação / Particular)")
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setSpacing(12)

        hint = QLabel(
            "Operações de Mediação Direta e Vendas Particulares não movimentam estoque físico "
            "nem lançam receita bruta no caixa da cooperativa."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)

        self.modality_combo = QComboBox()
        self.modality_combo.setAccessibleName("Modalidade da operação comercial")
        self.modality_combo.addItem(
            code_labels.label(code_labels.COMMERCIAL_MODALITY_LABELS, CommercialModality.MEDIATED_DIRECT),
            CommercialModality.MEDIATED_DIRECT,
        )
        if SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ):
            # Inc 160 (decisão 3): só quem pode ver venda particular pode registrá-la.
            self.modality_combo.addItem(
                code_labels.label(code_labels.COMMERCIAL_MODALITY_LABELS, CommercialModality.PRIVATE_MEMBER),
                CommercialModality.PRIVATE_MEMBER,
            )
        self.modality_combo.currentIndexChanged.connect(self._on_modality_changed)
        form.addRow("Modalidade*:", self.modality_combo)

        self.date_edit = DateField(QDate.currentDate())
        self.date_edit.setAccessibleName("Data da operação comercial")
        form.addRow("Data*:", self.date_edit)

        self.member_combo = QComboBox()
        self.member_combo.setAccessibleName("Cooperado da operação comercial")
        for m in self.members:
            self.member_combo.addItem(format_member_display(m.name, m.internal_code), m.id)
        form.addRow("Cooperado*:", self.member_combo)

        self.buyer_combo = QComboBox()
        self.buyer_combo.setEditable(True)
        self.buyer_combo.setAccessibleName("Comprador da operação comercial")
        self.buyer_combo.addItem("", None)
        for b in self.buyers:
            self.buyer_combo.addItem(b.name, b.id)
        form.addRow("Comprador*:", self.buyer_combo)

        self.product_combo = QComboBox()
        self.product_combo.setEditable(True)
        self.product_combo.setAccessibleName("Produto da operação comercial")
        self.product_combo.addItem("", None)
        for p in self.products:
            self.product_combo.addItem(p.name, p)
        self.product_combo.currentIndexChanged.connect(self._on_product_selected)
        form.addRow("Produto*:", self.product_combo)

        self.unit_input = QLineEdit("kg")
        self.unit_input.setAccessibleName("Unidade de medida da operação")
        form.addRow("Unidade*:", self.unit_input)

        self.qty_input = QLineEdit()
        self.qty_input.setAccessibleName("Quantidade negociada")
        self.qty_input.setPlaceholderText("Ex.: 50,000")
        form.addRow("Quantidade*:", self.qty_input)

        self.gross_input = QLineEdit()
        self.gross_input.setAccessibleName("Valor bruto negociado em reais")
        self.gross_input.setPlaceholderText("Ex.: 1200,00")
        form.addRow("Valor Bruto (R$)*:", self.gross_input)

        self.doc_input = QLineEdit()
        self.doc_input.setAccessibleName("Documento de referência da operação")
        self.doc_input.setPlaceholderText("Opcional: NF, recibo, contrato...")
        form.addRow("Documento Ref.:", self.doc_input)

        self.assess_check = QCheckBox("Apurar contribuição operacional conforme política vigente")
        self.assess_check.setAccessibleName("Apurar contribuição operacional para esta mediação")
        can_assess = (
            self.contribution_service is not None
            and SessionContext.has_permission(Permission.FINANCE_WRITE)
        )
        self.assess_check.setVisible(can_assess)
        self.assess_check.setChecked(can_assess)
        form.addRow("", self.assess_check)

        self.notes_input = QLineEdit()
        self.notes_input.setAccessibleName("Observações da operação comercial")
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

        self.btn_save = QPushButton("Registrar Operação")

        self.btn_save.setAutoDefault(False)
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.clicked.connect(self._on_save)
        btn_bar.addWidget(self.btn_save)

        make_dialog_scrollable(
            self,
            layout,
            btn_bar,
            preferred_width=520,
            min_width=380,
            min_height=300,
            body_margins=(20, 16, 20, 12),
            footer_margins=(20, 10, 20, 14),
        )

    def _on_product_selected(self) -> None:
        prod = self.product_combo.currentData()
        if isinstance(prod, ProductDTO) and prod.default_unit:
            self.unit_input.setText(prod.default_unit)

    def _on_modality_changed(self) -> None:
        raw_mod = self.modality_combo.currentData()
        is_mediated = (
            CommercialModality(raw_mod) == CommercialModality.MEDIATED_DIRECT
            if raw_mod is not None
            else False
        )
        can_assess = (
            self.contribution_service is not None
            and SessionContext.has_permission(Permission.FINANCE_WRITE)
        )
        self.assess_check.setVisible(can_assess and is_mediated)
        if not is_mediated:
            self.assess_check.setChecked(False)

    def _on_save(self) -> None:
        member_id = self.member_combo.currentData()
        if not member_id:
            QMessageBox.warning(self, "Dados Incompletos", "Selecione um cooperado ativo.")
            return
        if not dates_are_valid(self, self.date_edit):
            return
        watch = SaveWatch()
        try:
            qd = self.date_edit.date()
            op_date = date(qd.year(), qd.month(), qd.day())
            qty = parse_quantity(self.qty_input.text().strip())
            gross = parse_decimal(self.gross_input.text().strip())

            buyer_name = self.buyer_combo.currentText().strip()
            buyer_id = self.buyer_combo.currentData()
            if buyer_id is not None:
                matched_buyer = next((b for b in self.buyers if b.id == buyer_id), None)
                if matched_buyer is None or matched_buyer.name != buyer_name:
                    buyer_id = None

            product_name = self.product_combo.currentText().strip()
            prod_data = self.product_combo.currentData()
            product_id = (
                prod_data.id
                if isinstance(prod_data, ProductDTO) and prod_data.name == product_name
                else None
            )

            modality = CommercialModality(self.modality_combo.currentData())
            dto = CommercialOperationCreateDTO(
                command_id=f"ui-comm-{uuid4()}",
                modality=modality,
                operation_date=op_date,
                member_id=member_id,
                buyer_name=buyer_name,
                product_name=product_name,
                quantity=qty,
                unit=self.unit_input.text().strip(),
                gross_amount=gross,
                buyer_id=buyer_id,
                product_id=product_id,
                document_reference=self.doc_input.text().strip() or None,
                notes=self.notes_input.text().strip() or None,
            )
            op = self.commercial_service.record_operation(dto)
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
            return
        except ValueError as exc:
            QMessageBox.warning(self, "Confira os números", str(exc))
            return
        except Exception:
            if report_failure(self, watch):
                self.accept()
            return

        # Daqui em diante a operação está gravada: o formulário sempre fecha, para ninguém lançar de novo.
        self.created_operation = op
        if (
            modality == CommercialModality.MEDIATED_DIRECT
            and self.assess_check.isChecked()
            and self.contribution_service is not None
        ):
            self._assess_recorded(op)
        self.accept()

    def _assess_recorded(self, op: CommercialOperationDTO) -> None:
        """Apura a contribuição da operação já gravada; se não der, diz as duas coisas e deixa tentar de novo."""
        while True:
            watch = SaveWatch()
            try:
                self.contribution_service.assess_contribution(
                    command_id=f"ui-assess-{op.id}",  # o mesmo em toda tentativa: não apura duas vezes
                    modality=CommercialModality.MEDIATED_DIRECT,
                    operation_type="CommercialOperation",
                    operation_id=op.id,
                    operation_date=op.operation_date,
                    base_amount=op.gross_amount,
                    member_id=op.member_id,
                    notes=op.document_reference,
                )
                return
            except Exception as exc:
                if watch.saved():
                    return
                reply = QMessageBox.question(
                    self,
                    "Contribuição não apurada",
                    "A operação foi gravada, mas a contribuição não foi apurada.\n\n"
                    f"{plain_reason(exc, 'Houve uma falha inesperada.')}\n\n"
                    "Tentar apurar de novo? Não lance a operação outra vez.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return


def _qdate(widget: DateField) -> date:
    qd = widget.date()
    return date(qd.year(), qd.month(), qd.day())


def _rate_text(rate: Decimal | None) -> str:
    return f"{rate:.2f}%".replace(".", ",") if rate is not None else ""


class OperationDeliveryFormDialog(QDialog):
    """Registra uma entrega da operação mediada com o aceite do comprador (A05, Q2).

    A contribuição do cooperado é apurada nesta entrega aceita (aceito × preço × percentual da data);
    sem preço, fica "Pendente de preço" até a confirmação.
    """

    def __init__(self, service: AutomaticContributionService, operation: CommercialOperationDTO, parent=None):
        super().__init__(parent)
        self.service = service
        self.operation = operation
        self.created_delivery: CommercialOperationDeliveryDTO | None = None
        self._command_id = f"ui-opdel-{uuid4()}"
        self.setWindowTitle("Registrar Entrega da Operação Mediada")
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        self.date_edit = DateField(QDate.currentDate())
        self.date_edit.setAccessibleName("Data da entrega ao comprador")
        form.addRow("Data*:", self.date_edit)
        self.delivered_input = QLineEdit()
        self.delivered_input.setAccessibleName("Quantidade entregue ao comprador")
        self.delivered_input.setPlaceholderText(f"Em {operation.unit}")
        form.addRow("Entregue*:", self.delivered_input)
        self.accepted_input = QLineEdit()
        self.accepted_input.setAccessibleName("Quantidade aceita pelo comprador")
        self.accepted_input.setPlaceholderText("O que não for aceito fica com o cooperado")
        form.addRow("Aceito*:", self.accepted_input)
        self.price_input = QLineEdit()
        self.price_input.setAccessibleName("Preço unitário confirmado")
        self.price_input.setPlaceholderText("Em branco se o preço ainda não foi confirmado")
        form.addRow("Preço unitário (R$):", self.price_input)
        self.doc_input = QLineEdit()
        self.doc_input.setAccessibleName("Documento da entrega")
        form.addRow("Documento:", self.doc_input)
        layout.addLayout(form)
        self.preview_label = QLabel()
        self.preview_label.setWordWrap(True)
        self.preview_label.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.preview_label)
        for w in (self.accepted_input, self.price_input):
            w.textChanged.connect(self._update_preview)
        self.date_edit.dateChanged.connect(self._update_preview)
        bar = QHBoxLayout()
        bar.addStretch(1)
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setAutoDefault(False)
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.clicked.connect(self.reject)
        bar.addWidget(btn_cancel)
        self.btn_save = QPushButton("Registrar Entrega")
        self.btn_save.setAutoDefault(False)
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            bar,
            preferred_width=480,
            min_width=380,
            min_height=280,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )
        self._update_preview()

    def _update_preview(self) -> None:
        """Mostra a contribuição prevista, sem gravar (só a entrega aceita apura)."""
        try:
            accepted = parse_quantity(self.accepted_input.text().strip() or "0")
        except Exception:
            self.preview_label.setText("Informe a quantidade aceita para ver a contribuição prevista.")
            return
        if self.date_edit.problem():
            self.preview_label.setText("Confira a data para ver a contribuição prevista.")
            return
        price_txt = self.price_input.text().strip()
        if not price_txt:
            self.preview_label.setText(
                "Entrega sem preço confirmado: a contribuição ficará pendente de preço."
            )
            return
        try:
            price = parse_decimal(price_txt)
            # Mesmo arredondamento da gravação (meio para cima); o padrão do Decimal daria 0,04 em 0,045.
            base = calculate_line_amount(accepted, price)
        except (ValueError, ArithmeticError):
            self.preview_label.setText("Preço inválido.")
            return
        try:
            pv = self.service.preview_contribution(self.operation.modality, _qdate(self.date_edit), base)
        except Exception as exc:  # o preço está certo: o que falhou foi a consulta (R40)
            self.preview_label.setText(
                plain_reason(exc, "Não foi possível calcular a contribuição prevista agora.")
            )
            return
        if pv.policy_state == ContributionPolicyState.UNCONFIGURED or pv.estimated_amount is None:
            self.preview_label.setText(
                f"Base {format_currency(base)}. Sem política de contribuição configurada para esta data."
            )
            return
        self.preview_label.setText(
            f"Base {format_currency(base)} × {_rate_text(pv.applied_rate_percent)} "
            f"({pv.policy_name or 'política'}) = contribuição prevista de {format_currency(pv.estimated_amount)}."
        )

    def _on_save(self) -> None:
        if not dates_are_valid(self, self.date_edit):
            return
        watch = SaveWatch()
        try:
            price_txt = self.price_input.text().strip()
            dto = CommercialOperationDeliveryCreateDTO(
                command_id=self._command_id,
                operation_id=self.operation.id,
                delivery_date=_qdate(self.date_edit),
                delivered_quantity=parse_quantity(self.delivered_input.text().strip()),
                accepted_quantity=parse_quantity(self.accepted_input.text().strip()),
                unit_price=parse_decimal(price_txt) if price_txt else None,
                document_reference=self.doc_input.text().strip() or None,
            )
            self.created_delivery = self.service.register_operation_delivery(dto)
            self.accept()
        except CooperaDomainError as exc:
            self._command_id = f"ui-opdel-{uuid4()}"
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except ValueError as exc:
            QMessageBox.warning(self, "Valor inválido", str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class ConfirmDeliveryPriceDialog(QDialog):
    """Confirma o preço de uma entrega aceita e conclui a contribuição pendente (uma vez só)."""

    def __init__(self, service: AutomaticContributionService, delivery: CommercialOperationDeliveryDTO, parent=None):
        super().__init__(parent)
        self.service = service
        self.delivery = delivery
        self.updated_delivery: CommercialOperationDeliveryDTO | None = None
        self.setWindowTitle("Confirmar Preço da Entrega")
        self.setMinimumWidth(400)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        info = QLabel(
            f"Entrega de {delivery.delivery_date.strftime('%d/%m/%Y')}: "
            f"{format_quantity(delivery.accepted_quantity, delivery.unit)} aceitos.\n"
            "A contribuição usa a política vigente na data da entrega."
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        form = QFormLayout()
        self.price_input = QLineEdit()
        self.price_input.setAccessibleName("Preço unitário confirmado")
        self.price_input.setPlaceholderText("Ex.: 10,00")
        form.addRow("Preço unitário (R$)*:", self.price_input)
        layout.addLayout(form)
        bar = QHBoxLayout()
        bar.addStretch(1)
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setAutoDefault(False)
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.clicked.connect(self.reject)
        bar.addWidget(btn_cancel)
        self.btn_save = QPushButton("Confirmar Preço")
        self.btn_save.setAutoDefault(False)
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        layout.addLayout(bar)
        install_responsive_dialog_fit(self, preferred_width=420, min_width=360, min_height=200)

    def _on_save(self) -> None:
        watch = SaveWatch()
        try:
            self.updated_delivery = self.service.confirm_operation_delivery_price(
                self.delivery.id, parse_decimal(self.price_input.text().strip())
            )
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except ValueError as exc:
            QMessageBox.warning(self, "Valor inválido", str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class OperationDeliveriesDialog(QDialog):
    """Entregas aceitas de uma operação mediada e a contribuição apurada em cada uma."""

    def __init__(
        self,
        service: AutomaticContributionService,
        operation: CommercialOperationDTO,
        *,
        contribution_service: ContributionService | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.service = service
        self.operation = operation
        self.contribution_service = contribution_service
        self.deliveries: list[CommercialOperationDeliveryDTO] = []
        self.setWindowTitle(f"Entregas — {operation.product_name} para {operation.buyer_name}")
        self.resize(760, 420)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 16)
        self.balance_label = QLabel()
        layout.addWidget(self.balance_label)
        bar = QHBoxLayout()
        can_write = SessionContext.has_permission(Permission.SALES_WRITE)
        self.btn_new = QPushButton("+ Registrar Entrega")
        self.btn_new.setObjectName("primaryBtn")
        self.btn_new.setAccessibleName("Registrar entrega da operação mediada")
        set_action_state(
            self.btn_new,
            can_write,
            "Seu perfil de acesso não permite registrar entregas.",
        )
        self.btn_new.clicked.connect(self._open_new)
        bar.addWidget(self.btn_new)
        self.btn_confirm_price = QPushButton("Confirmar Preço")
        self.btn_confirm_price.setObjectName("secondaryBtn")
        self.btn_confirm_price.setAccessibleName("Confirmar preço da entrega selecionada")
        self.btn_confirm_price.clicked.connect(self._open_confirm)
        bar.addWidget(self.btn_confirm_price)
        bar.addStretch(1)
        layout.addLayout(bar)
        self.table = QTableWidget(0, 6)
        self.table.setAccessibleName("Tabela de entregas da operação mediada")
        self.table.setHorizontalHeaderLabels(["Data", "Entregue", "Aceito", "Recusado", "Preço", "Contribuição"])
        configure_responsive_table(
            self.table, {0: 94, 1: 105, 2: 105, 3: 105, 4: 100, 5: 200},
            fit_content_cols=(0, 1, 2, 3, 4), stretch_col=5,
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.table, 1)
        note = QLabel("A parte recusada fica com o cooperado; a cooperativa não a recebe em estoque.")
        note.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(note)
        self.refresh()
        install_responsive_dialog_fit(
            self,
            preferred_width=760,
            preferred_height=440,
            min_width=520,
            min_height=340,
        )

    def _assessments(self) -> dict[str, ContributionAssessmentDTO] | None:
        """Contribuições por entrega; ``None`` quando não deu para ler (diferente de não haver)."""
        if self.contribution_service is None or not SessionContext.has_permission(Permission.FINANCE_READ):
            return {}
        try:
            rows = self.contribution_service.list_assessments(member_id=self.operation.member_id)
        except Exception:
            logger.exception("Falha ao ler as contribuições da operação.")
            return None
        return {a.operation_id: a for a in rows if a.operation_type == "CommercialOperationDelivery"}

    @staticmethod
    def _contribution_text(a: ContributionAssessmentDTO | None) -> str:
        if a is None:
            return "—"
        if a.policy_state == ContributionPolicyState.UNCONFIGURED:
            return "Sem política configurada"
        status = code_labels.label(code_labels.CONTRIBUTION_STATUS_LABELS, a.status)
        if a.status.value == "PENDING_PRICE":
            return status
        return f"{format_currency(a.computed_amount)} — {status}"

    def refresh(self) -> None:
        self.deliveries = self.service.list_operation_deliveries(self.operation.id)
        assessments = self._assessments()
        delivered = sum((d.delivered_quantity for d in self.deliveries), Decimal("0.000"))
        self.balance_label.setText(
            f"Entregue: {format_quantity(delivered)} de {format_quantity(self.operation.quantity, self.operation.unit)} "
            f"da operação."
        )
        self.table.setRowCount(len(self.deliveries))
        for row, d in enumerate(self.deliveries):
            cells = [
                d.delivery_date.strftime("%d/%m/%Y"),
                format_quantity(d.delivered_quantity, d.unit),
                format_quantity(d.accepted_quantity, d.unit),
                format_quantity(d.rejected_quantity, d.unit),
                format_currency(d.unit_price) if d.unit_price is not None else "A confirmar",
                self._contribution_text(assessments.get(d.id)),
            ]
            for col, txt in enumerate(cells):
                self.table.setItem(row, col, QTableWidgetItem(txt))
        finalize_table_display(self.table)
        self._update_buttons()

    def selected_delivery(self) -> CommercialOperationDeliveryDTO | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        idx = rows[0].row()
        return self.deliveries[idx] if 0 <= idx < len(self.deliveries) else None

    def _update_buttons(self) -> None:
        can_write = SessionContext.has_permission(Permission.SALES_WRITE)
        set_action_state(
            self.btn_new,
            can_write,
            "Seu perfil de acesso não permite registrar entregas.",
        )
        d = self.selected_delivery()
        if not can_write:
            reason = "Seu perfil de acesso não permite confirmar preço de entregas."
        elif d is None:
            reason = "Selecione uma entrega na tabela primeiro."
        elif d.unit_price is not None:
            reason = "O preço desta entrega já foi confirmado."
        elif d.accepted_quantity <= 0:
            reason = "Apenas entregas com quantidade aceita maior que zero permitem confirmar preço."
        else:
            reason = ""
        set_action_state(self.btn_confirm_price, not reason, reason)

    def _open_new(self) -> None:
        if OperationDeliveryFormDialog(self.service, self.operation, parent=self).exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _open_confirm(self) -> None:
        d = self.selected_delivery()
        if d is None:
            return
        if ConfirmDeliveryPriceDialog(self.service, d, parent=self).exec() == QDialog.DialogCode.Accepted:
            self.refresh()


class CommercialOperationsPanel(QWidget):
    """Aba de Negociações Mediadas e Vendas Particulares (privadas ocultas por padrão)."""

    def __init__(
        self,
        commercial_service: CommercialOperationService,
        member_service: MemberService,
        product_service: ProductService,
        buyer_service: BuyerService,
        contribution_service: ContributionService | None = None,
        parent=None,
        *,
        automatic_contribution_service: AutomaticContributionService | None = None,
    ):
        super().__init__(parent)
        self.automatic_contribution_service = automatic_contribution_service
        self.commercial_service = commercial_service
        self.member_service = member_service
        self.product_service = product_service
        self.buyer_service = buyer_service
        self.contribution_service = contribution_service
        self.current_operations: list[CommercialOperationDTO] = []
        self._member_labels: dict[str, str] = {}
        self._init_ui()

    def _init_ui(self) -> None:
        layout = scrollable_page_layout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        # Linha 1: Filtros (vendas particulares desmarcadas por padrão — CND03 / §5.1)
        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)

        member_lbl = QLabel("Cooperado:")
        member_lbl.setStyleSheet(f"font-weight: 600; color: {palette.text_primary};")
        filter_bar.addWidget(member_lbl)

        self.member_filter_combo = QComboBox()
        self.member_filter_combo.setAccessibleName("Filtrar operações comerciais por cooperado")
        self.member_filter_combo.setMinimumWidth(180)
        self.member_filter_combo.addItem("Todos os Cooperados", None)
        self.member_filter_combo.currentIndexChanged.connect(self._load_operations)
        member_lbl.setBuddy(self.member_filter_combo)
        filter_bar.addWidget(self.member_filter_combo, 1)

        self.include_private_check = QCheckBox("Incluir vendas particulares do cooperado")
        self.include_private_check.setChecked(False)
        self.include_private_check.setAccessibleName("Incluir registros privados do cooperado na listagem")
        self.include_private_check.stateChanged.connect(self._load_operations)
        filter_bar.addWidget(self.include_private_check)

        filter_bar.addStretch(1)
        layout.addLayout(filter_bar)

        # Linha 2: Ações
        action_bar = QHBoxLayout()
        action_bar.setSpacing(8)

        self.btn_new_op = QPushButton("+ Nova Operação Mediada / Particular")
        self.btn_new_op.setObjectName("primaryBtn")
        self.btn_new_op.setAccessibleName("Registrar nova operação comercial mediada ou particular")
        self.btn_new_op.clicked.connect(self.open_new_operation_dialog)
        action_bar.addWidget(self.btn_new_op)

        self.btn_deliveries = QPushButton("Entregas e Aceite", self)
        self.btn_deliveries.setObjectName("secondaryBtn")
        self.btn_deliveries.setAccessibleName("Ver e registrar entregas da operação mediada selecionada")
        self.btn_deliveries.setToolTip(
            "Entregas ao comprador, quanto ele aceitou e o preço confirmado.\n"
            "A contribuição do cooperado é apurada em cada entrega aceita."
        )
        self.btn_deliveries.setEnabled(False)
        self.btn_deliveries.setVisible(self.automatic_contribution_service is not None)
        self.btn_deliveries.clicked.connect(self.open_deliveries_dialog)
        action_bar.addWidget(self.btn_deliveries)

        action_bar.addStretch(1)

        self.btn_refresh = QPushButton("Atualizar")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh)
        action_bar.addWidget(self.btn_refresh)
        layout.addLayout(action_bar)

        # Cards resumo
        cards = QGridLayout()
        cards.setSpacing(10)
        self.card_count = StatCard(
            title="OPERAÇÕES LISTADAS",
            value="0",
            icon="sales",
            border_color="#059669",
        )
        self.card_gross = StatCard(
            title="VALOR BRUTO DECLARADO",
            value="R$ 0,00",
            subtitle="Sem efeito no caixa próprio",
            icon="finance",
            border_color="#0B5FA5",
        )
        cards.addWidget(self.card_count, 0, 0)
        cards.addWidget(self.card_gross, 0, 1)
        cards.setColumnStretch(0, 1)
        cards.setColumnStretch(1, 1)
        layout.addLayout(cards)

        # Tabela
        self.table = QTableWidget(0, 7)
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de operações comerciais mediadas e particulares")
        self.table.setHorizontalHeaderLabels([
            "Data",
            "Modalidade",
            "Cooperado",
            "Comprador",
            "Produto",
            "Quantidade",
            "Valor Bruto (R$)",
        ])
        configure_responsive_table(
            self.table,
            {0: 88, 1: 180, 2: 145, 3: 130, 4: 120, 5: 95, 6: 125},
            fit_content_cols=(0, 5, 6),
            stretch_col=2,
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_selection_buttons)
        keep_rows_visible(self.table, 4)
        layout.addWidget(self.table, 1)

        self.status_bar = QLabel("Vendas particulares ficam ocultas por padrão.")
        self.status_bar.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.status_bar)

    def _clear_data(self, status_text: str = "Nenhuma operação carregada.") -> None:
        self.current_operations = []
        self._member_labels = {}
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.card_count.update_value("0")
        self.card_gross.update_value("R$ 0,00")
        self.status_bar.setText(status_text)
        self._update_selection_buttons()

    def reset_session(self) -> None:
        """Limpa filtros, checkbox de particulares e tabela ao encerrar ou trocar sessão."""
        self.include_private_check.blockSignals(True)
        self.member_filter_combo.blockSignals(True)
        try:
            self.include_private_check.setChecked(False)
            self.member_filter_combo.clear()
            self.member_filter_combo.addItem("Todos os Cooperados", None)
        finally:
            self.include_private_check.blockSignals(False)
            self.member_filter_combo.blockSignals(False)
        set_action_state(
            self.btn_new_op,
            False,
            "Seu perfil de acesso não permite registrar operações comerciais.",
        )
        self._clear_data("Nenhuma operação carregada.")

    def clear_unread(self) -> None:
        self._clear_data("Não foi possível carregar as operações comerciais no momento.")

    @reads_screen
    def refresh(self) -> None:
        can_write = SessionContext.has_permission(Permission.SALES_WRITE)
        set_action_state(
            self.btn_new_op,
            can_write,
            "Seu perfil de acesso não permite registrar operações comerciais.",
        )
        can_see_private = SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ)
        if not can_see_private and self.include_private_check.isChecked():
            self.include_private_check.blockSignals(True)
            self.include_private_check.setChecked(False)
            self.include_private_check.blockSignals(False)
        self.include_private_check.setVisible(can_see_private)
        if not SessionContext.has_any_permission(Permission.SALES_READ, Permission.FINANCE_READ):
            self._clear_data("Seu perfil de acesso não permite consultar operações comerciais.")
            return

        current_member_id = self.member_filter_combo.currentData()
        self.member_filter_combo.blockSignals(True)
        try:
            self.member_filter_combo.clear()
            self.member_filter_combo.addItem("Todos os Cooperados", None)
            members = self.member_service.list_members(include_inactive=True)
            self._member_labels = {}
            for m in members:
                lbl = format_member_display(m.name, m.internal_code)
                self._member_labels[m.id] = lbl
                self.member_filter_combo.addItem(lbl, m.id)
            if current_member_id is not None:
                idx = self.member_filter_combo.findData(current_member_id)
                if idx >= 0:
                    self.member_filter_combo.setCurrentIndex(idx)
        except Exception:
            self._member_labels = {}
        finally:
            self.member_filter_combo.blockSignals(False)

        self._load_operations()

    @reads_screen
    def _load_operations(self) -> None:
        if not SessionContext.has_any_permission(Permission.SALES_READ, Permission.FINANCE_READ):
            self._clear_data("Seu perfil de acesso não permite consultar operações comerciais.")
            return
        can_see_private = SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ)
        include_private = can_see_private and self.include_private_check.isChecked()
        try:
            self.current_operations = self.commercial_service.list_operations(
                member_id=self.member_filter_combo.currentData(),
                include_private=include_private,
            )
        except CooperaDomainError:
            self._clear_data("Seu perfil de acesso não permite consultar estas operações comerciais.")
            return

        total_gross = sum((op.gross_amount for op in self.current_operations), Decimal("0.00"))
        self.card_count.update_value(str(len(self.current_operations)))
        self.card_gross.update_value(format_currency(total_gross))

        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(self.current_operations))
            for row, op in enumerate(self.current_operations):
                date_item = QTableWidgetItem(op.operation_date.strftime("%d/%m/%Y"))
                date_item.setData(Qt.ItemDataRole.UserRole, op)
                mod_item = QTableWidgetItem(
                    code_labels.label(code_labels.COMMERCIAL_MODALITY_LABELS, op.modality)
                )
                member_item = QTableWidgetItem(self._member_labels.get(op.member_id, op.member_id))
                buyer_item = QTableWidgetItem(op.buyer_name)
                prod_item = QTableWidgetItem(op.product_name)
                qty_text = format_quantity(op.quantity, op.unit)
                qty_item = QTableWidgetItem(qty_text)
                qty_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                gross_item = QTableWidgetItem(format_currency(op.gross_amount))
                gross_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

                self.table.setItem(row, 0, date_item)
                self.table.setItem(row, 1, mod_item)
                self.table.setItem(row, 2, member_item)
                self.table.setItem(row, 3, buyer_item)
                self.table.setItem(row, 4, prod_item)
                self.table.setItem(row, 5, qty_item)
                self.table.setItem(row, 6, gross_item)
        finally:
            self.table.setUpdatesEnabled(True)
            finalize_table_display(self.table)

        if not can_see_private:
            privacy_note = "exibindo apenas operações mediadas da cooperativa."
        elif include_private:
            privacy_note = "incluindo registros particulares."
        else:
            privacy_note = "vendas particulares ocultas por padrão."
        n = len(self.current_operations)
        self.status_bar.setText(
            f"{n} {plural(n, 'operação', 'operações')} — {privacy_note}"
        )
        self._update_selection_buttons()

    def selected_operation(self) -> CommercialOperationDTO | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _update_selection_buttons(self) -> None:
        op = self.selected_operation()
        if self.automatic_contribution_service is None:
            reason = "Serviço de entregas indisponível nesta tela."
        elif op is None:
            reason = "Selecione uma operação mediada na tabela primeiro."
        elif op.modality != CommercialModality.MEDIATED_DIRECT:
            reason = "Entregas e aceite se aplicam apenas a negociações mediadas."
        else:
            reason = ""
        can_write = SessionContext.has_permission(Permission.SALES_WRITE)
        enabled_tip = (
            "Entregas ao comprador, quanto ele aceitou e o preço confirmado.\n"
            "A contribuição do cooperado é apurada em cada entrega aceita."
            if can_write
            else "Consultar entregas ao comprador, aceites e contribuições apuradas."
        )
        self.btn_deliveries.setProperty("actionHelpText", enabled_tip)
        set_action_state(self.btn_deliveries, not reason, reason)

    def open_deliveries_dialog(self) -> None:
        op = self.selected_operation()
        if op is None or self.automatic_contribution_service is None:
            return
        if op.modality != CommercialModality.MEDIATED_DIRECT:
            return
        OperationDeliveriesDialog(
            self.automatic_contribution_service, op,
            contribution_service=self.contribution_service, parent=self,
        ).exec()

    def open_new_operation_dialog(self) -> None:
        if not SessionContext.has_permission(Permission.SALES_WRITE):
            return
        try:
            members = self.member_service.list_members(include_inactive=False)
            products = self.product_service.list_products(include_inactive=False)
            buyers = self.buyer_service.list_buyers(include_inactive=False)
        except Exception as exc:
            QMessageBox.critical(self, "Erro", f"Não foi possível carregar os cadastros. {plain_reason(exc, NOT_READ)}")
            return
        if not members:
            QMessageBox.information(
                self,
                "Sem Cooperados Ativos",
                "Cadastre ao menos um cooperado ativo antes de registrar uma operação comercial.",
            )
            return
        dlg = CommercialOperationDialog(
            self.commercial_service,
            members,
            products,
            buyers,
            contribution_service=self.contribution_service,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
