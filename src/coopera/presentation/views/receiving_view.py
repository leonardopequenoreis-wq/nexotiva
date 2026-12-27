# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Fila de conferência e consulta de lotes em custódia."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import uuid4

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from coopera.application import code_labels
from coopera.application.receiving_contracts import (
    ReceivingDecisionDTO,
    ReceivingDTO,
    ReceivingProposalDTO,
)
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import CooperaDomainError, ValidationError
from coopera.domain.receiving import ReceivingStatus
from coopera.domain.value_objects import Permission
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.correction import in_lines
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.export_paths import default_export_path
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.components.screen_feedback import (
    file_reason,
    reads_screen,
    report_failure,
    warn_not_read,
)
from coopera.presentation.components.table_utils import configure_responsive_table
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.styles.palette import palette
from coopera.presentation.views.logistics_panel import LogisticsPanel
from coopera.presentation.views.quality_inspection_panel import QualityInspectionPanel
from coopera.utils.formatting import distinct_labels, format_quantity
from coopera.utils.validators import parse_quantity

STATUS_LABELS = code_labels.RECEIVING_STATUS_LABELS  # fonte única (decisão D1)


def _field(form: QFormLayout, label: str, widget: QWidget, *, required: bool = False) -> QWidget:
    """Adiciona a linha; ``required`` mostra o asterisco como nas outras telas (U6, Inc 222).

    O nome acessível fica sem o asterisco: ``_quantity`` o usa na mensagem "Informe …".
    """
    if not isinstance(widget, QLabel):  # num texto pronto, o nome acessível cobriria o conteúdo: "Cooperado titular"
        widget.setAccessibleName(label)
    if isinstance(widget, QComboBox):
        # Lista larga: a origem "Lote 14 Santa Maria" aparecia cortada como "Lote 14".
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, widget.sizePolicy().verticalPolicy())
    form.addRow(f"{label} *" if required else label, widget)
    return widget


@dataclass(frozen=True)
class ReceivingPrefill:
    """Valores sugeridos para "Registrar entrega" a partir de uma colheita apontada (Inc 223).

    Só preenche o formulário: o peso continua sendo medido na chegada e nada liga os dois registros no
    banco (sem mudança de esquema). A ligação fica na observação, para quem conferir saber a origem.
    """

    member_id: str
    product_id: str
    occurred_on: date
    origin_hint: str | None
    note: str


def prefill_from_production(record) -> ReceivingPrefill:
    """Monta a sugestão de entrega a partir de um ``ProductionRecordDTO``."""
    lot = (record.lot_or_location or "").strip() or None
    note = f"Colheita apontada em {record.formatted_date}: {record.formatted_quantity}"
    if lot:
        note += f" ({lot})"
    return ReceivingPrefill(
        member_id=record.member_id,
        product_id=record.product_id,
        occurred_on=record.production_date,
        origin_hint=lot,
        note=(note + ".")[:500],
    )


def missing_proposal_fields(member_id, origin_id, product) -> list[str]:
    """Campos obrigatórios ainda vazios do registro de entrega, na ordem da tela (U6, Inc 222)."""
    missing = []
    if not member_id:
        missing.append("o cooperado")
    if not origin_id:
        missing.append("a origem (use \"Nova origem\" se a lista estiver vazia)")
    if not product:
        missing.append("o produto")
    return missing


def _quantity(field: QLineEdit) -> Decimal:
    if not field.text().strip():
        raise ValidationError(f"Informe {field.accessibleName().lower()}.")
    return parse_quantity(field.text())


def _readonly_display(value: str) -> QLabel:
    """Campo somente leitura com quebra de linha para exibir nomes, origens e produtos extensos."""
    lbl = QLabel(value)
    lbl.setWordWrap(True)
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
    lbl.setMinimumWidth(240)
    lbl.setStyleSheet(
        f"QLabel {{ background-color: {palette.bg_main}; border: 1px solid {palette.border}; "
        f"border-radius: 6px; padding: 6px 10px; color: {palette.text_primary}; }}"
    )
    return lbl


class _ExplicitDialog(QDialog):
    """O operador confirma pelo botão focado ou por clique."""

    def __init__(
        self,
        title: str,
        action: str,
        submit,
        parent: QWidget,
        *,
        destructive: bool = False,
        preferred_width: int = 560,
        min_width: int = 440,
        min_height: int = 280,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")
        self.form = QFormLayout()
        self.form.setSpacing(10)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        btn_bar = QHBoxLayout()
        btn_bar.setSpacing(8)
        btn_bar.addStretch(1)

        self.cancel = QPushButton("Cancelar")
        self.cancel.setObjectName("secondaryBtn")
        self.cancel.setAutoDefault(False)
        self.cancel.setDefault(False)
        self.cancel.clicked.connect(self.reject)
        btn_bar.addWidget(self.cancel)

        self.action_btn = QPushButton(action)
        self.action_btn.setObjectName("dangerBtn" if destructive else "primaryBtn")
        self.action_btn.setAutoDefault(False)
        self.action_btn.setDefault(False)
        self.action_btn.clicked.connect(submit)
        btn_bar.addWidget(self.action_btn)

        self.scroll_area = make_dialog_scrollable(
            self,
            self.form,
            btn_bar,
            preferred_width=preferred_width,
            min_width=min_width,
            min_height=min_height,
            body_margins=(20, 16, 20, 12),
            footer_margins=(20, 10, 20, 16),
        )

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            focused = self.focusWidget()
            if isinstance(focused, QPushButton):
                focused.click()
            event.accept()
            return
        super().keyPressEvent(event)


class _ProposalDialog(_ExplicitDialog):
    def __init__(self, view, previous=None, prefill: ReceivingPrefill | None = None):
        super().__init__("Registrar entrega", "Registrar para conferência", self._submit, view)
        self.view = view
        self.previous = previous
        self._harvest_origin: str | None = None  # origem anotada na colheita, quando a entrega nasce dela
        self.member = _field(self.form, "Cooperado", QComboBox(), required=True)
        members = [
            member
            for member in view.members.list_members(include_inactive=previous is not None)
            if member.is_active or member.id == previous.member_id
        ]
        self.member.addItem("Escolha o cooperado...", None)  # achado 9: nunca o primeiro da lista
        for member in members:
            self.member.addItem(member.label, member.id)
        self.origin = _field(self.form, "Origem", QComboBox(), required=True)
        add_origin = QPushButton("Nova origem")
        add_origin.setAutoDefault(False)
        add_origin.clicked.connect(self._new_origin)
        self.form.addRow("", add_origin)
        # C4 (22/12/2026): a origem da colheita sem cadastro nunca é trocada por outra em silêncio.
        self.origin_hint = QLabel()
        self.origin_hint.setTextFormat(Qt.TextFormat.PlainText)
        self.origin_hint.setWordWrap(True)
        self.origin_hint.setAccessibleName("Aviso sobre a origem da colheita")
        self.origin_hint.setStyleSheet(f"color: {palette.text_primary}; font-size: 12px;")
        self._unmatched_origin = ""
        self.form.addRow("", self.origin_hint)
        self.form.setRowVisible(self.origin_hint, False)
        self.origin.currentIndexChanged.connect(self._origin_changed)
        self.product = _field(self.form, "Produto e unidade", QComboBox(), required=True)
        for product in view.products.list_products():
            self.product.addItem(
                f"{product.name} ({product.default_unit})", (product.id, product.default_unit)
            )
        self.occurred = _field(self.form, "Data da entrega", DateField(QDate.currentDate()), required=True)
        self.occurred.setMaximumDate(QDate.currentDate().addDays(1))
        self.mode = _field(self.form, "Tipo de medição", QComboBox())
        for mode_code in ("WEIGHED", "DIRECT"):
            self.mode.addItem(code_labels.MEASUREMENT_MODE_LABELS[mode_code], mode_code)
        self.gross = _field(self.form, "Peso bruto", QLineEdit(), required=True)
        self.tare = _field(self.form, "Tara", QLineEdit("0"))
        self.measured = _field(self.form, "Quantidade medida", QLineEdit(), required=True)
        self.notes = _field(self.form, "Observação", QLineEdit())
        self.notes.setMaxLength(500)
        self.member.currentIndexChanged.connect(self._refresh_origins)
        self.mode.currentIndexChanged.connect(self._refresh_measurement)
        self.command_id = str(uuid4())
        self.receipt_id = str(uuid4())
        if previous is not None:
            self.member.setCurrentIndex(self.member.findData(previous.member_id))
            self.member.setEnabled(False)
        self._refresh_origins()
        self._refresh_measurement()
        if previous is not None:
            self._apply_previous(previous)
        elif prefill is not None:
            self._apply_prefill(prefill)

    def _apply_previous(self, previous: ReceivingDTO) -> None:
        """A correção parte da origem, do produto e da data da entrega original, não do primeiro da lista."""
        self.origin.setPlaceholderText("Escolha a origem")
        self.origin.setCurrentIndex(self.origin.findText(previous.origin_description, Qt.MatchFlag.MatchExactly))
        self.product.setPlaceholderText("Escolha o produto")
        label = f"{previous.product_name} ({previous.unit})"
        self.product.setCurrentIndex(self.product.findText(label, Qt.MatchFlag.MatchExactly))
        self.occurred.setDate(QDate(previous.occurred_on.year, previous.occurred_on.month, previous.occurred_on.day))

    def _apply_prefill(self, prefill: ReceivingPrefill) -> None:
        """Preenche o que a colheita já diz; o peso fica em branco para ser medido na chegada."""
        member_index = self.member.findData(prefill.member_id)
        if member_index >= 0:
            self.member.setCurrentIndex(member_index)  # recarrega as origens do cooperado
        for index in range(self.product.count()):
            data = self.product.itemData(index)
            if data and data[0] == prefill.product_id:
                self.product.setCurrentIndex(index)
                break
        occurred = QDate(prefill.occurred_on.year, prefill.occurred_on.month, prefill.occurred_on.day)
        if occurred <= self.occurred.maximumDate():
            self.occurred.setDate(occurred)
        self._harvest_origin = (prefill.origin_hint or "").strip()
        self._apply_origin_hint(self._harvest_origin)
        self.notes.setText(prefill.note)

    def _apply_origin_hint(self, hint: str) -> None:
        """Escolhe a origem só quando não há dúvida; senão deixa em branco e explica o que fazer."""
        wanted = hint.casefold()
        matches = [i for i in range(self.origin.count()) if self.origin.itemText(i).strip().casefold() == wanted]
        if len(matches) == 1:
            self.origin.setCurrentIndex(matches[0])
            return
        if not hint and self.origin.count() <= 1:
            return
        self.origin.setPlaceholderText("Escolha a origem")
        self.origin.setCurrentIndex(-1)
        if not hint:
            text = "A colheita foi anotada sem origem. Escolha uma da lista ou use \"Nova origem\"."
        elif matches:
            text = f"Há mais de uma origem chamada \"{hint}\". Escolha a certa na lista."
        else:
            self._unmatched_origin = hint
            text = (
                f"A colheita foi anotada em \"{hint}\", que ainda não está nas origens deste cooperado. "
                "Escolha uma da lista ou use \"Nova origem\" para cadastrar."
            )
        self.origin_hint.setText(text)
        self.form.setRowVisible(self.origin_hint, True)

    def _origin_changed(self, index: int) -> None:
        if index >= 0:
            self._unmatched_origin = ""
            self.form.setRowVisible(self.origin_hint, False)

    def _refresh_origins(self):
        self.origin.setPlaceholderText("")  # com texto de ajuda, o Qt não escolhe o primeiro item sozinho
        self.origin.clear()
        member_id = self.member.currentData()
        if member_id:
            for origin in self.view.service.list_origins(member_id):
                self.origin.addItem(origin.description, origin.id)
        # Trocar o cooperado e voltar não pode escolher outra origem em silêncio (juiz, 22/12/2026).
        if self._harvest_origin is not None:
            self._apply_origin_hint(self._harvest_origin)

    def _refresh_measurement(self):
        weighed = self.mode.currentData() == "WEIGHED"
        self.form.setRowVisible(self.gross, weighed)
        self.form.setRowVisible(self.tare, weighed)
        self.form.setRowVisible(self.measured, not weighed)

    def _new_origin(self):
        member_id = self.member.currentData()
        if not member_id:
            QMessageBox.warning(
                self,
                "Origem da produção",
                "Selecione um cooperado ativo antes de cadastrar uma nova origem.",
            )
            return
        text, ok = QInputDialog.getText(
            self, "Nova origem", "Nome da unidade produtiva ou comunidade", text=self._unmatched_origin
        )
        if ok:
            watch = SaveWatch()
            try:
                origin = self.view.service.create_origin(member_id, text)
                self._refresh_origins()
                self.origin.setCurrentIndex(self.origin.findData(origin.id))
            except (ValueError, CooperaDomainError) as exc:
                QMessageBox.warning(self, "Origem da produção", str(exc))
            except Exception:
                report_failure(self, watch)

    def _confirm_same_day(self, product_id: str, unit: str) -> bool:
        """Pergunta antes de gravar outra entrega igual em cooperado, produto e dia."""
        day = self.occurred.date().toPython()
        already = self.view.service.same_day_deliveries(
            self.member.currentData(), product_id, day
        )
        if not already:
            return True
        amounts = ", ".join(format_quantity(quantity, unit) for quantity in already)
        reply = QMessageBox.question(
            self,
            "Esta entrega já foi registrada?",
            f"{self.member.currentText()} já tem entrega de {self.product.currentText()} em {day:%d/%m/%Y}: "
            f"{amounts}.\n\nSe é a mesma entrega, não registre de novo: o estoque ficaria com produto que não "
            "existe.\n\nÉ outra entrega, do mesmo dia?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _submit(self):
        if not dates_are_valid(self, self.occurred):
            return
        watch = SaveWatch()
        try:
            product = self.product.currentData()
            missing = missing_proposal_fields(self.member.currentData(), self.origin.currentData(), product)
            if missing:
                raise ValidationError("Falta escolher " + ", ".join(missing) + ".")
            product_id, unit = product
            mode = self.mode.currentData()
            weighed = mode == "WEIGHED"
            if not self._confirm_same_day(product_id, unit):
                return
            self.view.service.submit_proposal(
                ReceivingProposalDTO(
                    command_id=self.command_id,
                    receipt_id=self.receipt_id,
                    member_id=self.member.currentData(),
                    origin_id=self.origin.currentData(),
                    product_id=product_id,
                    unit=unit,
                    measurement_mode=mode,
                    occurred_on=self.occurred.date().toPython(),
                    gross_quantity=_quantity(self.gross) if weighed else None,
                    tare_quantity=_quantity(self.tare) if weighed else None,
                    measured_quantity=None if weighed else _quantity(self.measured),
                    notes=self.notes.text(),
                    previous_receipt_id=self.previous.id if self.previous else None,
                )
            )
            self.accept()
        except (ValueError, CooperaDomainError) as exc:
            QMessageBox.warning(self, "Recebimento", str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class _DecisionDialog(_ExplicitDialog):
    def __init__(self, view, receipt, *, reverse: bool = False, reject: bool = False):
        title = (
            "Estornar recebimento"
            if reverse
            else "Recusar entrega"
            if reject
            else "Conferir entrega"
        )
        super().__init__(
            title,
            title,
            self._submit,
            view,
            destructive=(reverse or reject),
            preferred_width=560,
            min_width=440,
            min_height=300,
        )
        self.view = view
        self.receipt = receipt
        self.reverse = reverse
        self.reject_delivery = reject
        self.amount = None
        self.summary_fields: dict[str, QLabel] = {}
        quality = getattr(view, "quality_inspection_service", None)
        if reverse and quality is not None and quality.is_rejected(receipt.id):
            self.form.addRow(QLabel(in_lines(
                "Esta entrega tem laudo reprovado. Se o produto voltou para o cooperado, pode estornar. Se ele continua "
                "aqui e só os dados estão errados, estorne e depois use Corrigir: numa entrega registrada de novo, o "
                "laudo deixa de valer.", 70)))
        member_label = self._member_display_label(view, receipt)
        for label, value in (
            ("Cooperado titular", member_label),
            ("Origem", receipt.origin_description),
            ("Produto", receipt.product_name),
            ("Data da entrega", receipt.occurred_on.strftime("%d/%m/%Y")),
            ("Quantidade líquida", self._format_amount(receipt.net_quantity)),
        ):
            display = _readonly_display(value)
            _field(self.form, label, display)
            display.setAccessibleDescription(value)
            self.summary_fields[label] = display
        if not (reverse or reject):
            self.amount = _field(
                self.form,
                "Quantidade aceita",
                QLineEdit(format_quantity(receipt.net_quantity)),
            )
        if not reverse:
            self.refused = _field(self.form, "Quantidade recusada", _readonly_display(""))
            self.summary_fields["Quantidade recusada"] = self.refused
            if self.amount is not None:
                self.amount.textChanged.connect(self._refresh_refused)
            self._refresh_refused()
        self.reason = _field(self.form, "Motivo", QLineEdit())
        self.reason.setMaxLength(500)

        self.btn_details = QPushButton("Detalhes ▸")
        self.btn_details.setCheckable(True)
        self.btn_details.setAutoDefault(False)
        self.btn_details.setDefault(False)
        self.btn_details.setAccessibleName("Mostrar ou ocultar detalhes técnicos do recebimento")
        self.btn_details.toggled.connect(self._toggle_details)
        self.form.addRow("", self.btn_details)

        self.details_widget = QWidget(self)
        details_row = QHBoxLayout(self.details_widget)
        details_row.setContentsMargins(0, 0, 0, 0)
        details_row.setSpacing(6)
        self.receipt_id_field = QLineEdit(receipt.id)
        self.receipt_id_field.setReadOnly(True)
        self.receipt_id_field.setAccessibleName("Identificador do recebimento para conferência")
        self.btn_copy_id = QPushButton("Copiar")
        self.btn_copy_id.setAutoDefault(False)
        self.btn_copy_id.setDefault(False)
        self.btn_copy_id.setAccessibleName("Copiar identificador do recebimento")
        self.btn_copy_id.clicked.connect(self._copy_receipt_id)
        details_row.addWidget(self.receipt_id_field, 1)
        details_row.addWidget(self.btn_copy_id)
        self.form.addRow("Identificador:", self.details_widget)
        self.form.setRowVisible(self.details_widget, False)

        self.command_id = str(uuid4())

    @staticmethod
    def _member_display_label(view, receipt) -> str:
        return view.member_labels([receipt]).get(receipt.member_id, receipt.member_name)

    def _toggle_details(self, checked: bool) -> None:
        self.form.setRowVisible(self.details_widget, checked)
        self.btn_details.setText("Ocultar detalhes ▾" if checked else "Detalhes ▸")

    def _copy_receipt_id(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.receipt.id)

    def _format_amount(self, value: Decimal) -> str:
        return format_quantity(value, self.receipt.unit)

    def _refresh_refused(self):
        try:
            accepted = _quantity(self.amount) if self.amount is not None else Decimal("0.000")
            refused = self.receipt.net_quantity - accepted
            if accepted < 0 or refused < 0:
                raise ValidationError("Quantidade incompatível.")
            self.refused.setText(self._format_amount(refused))
        except (ValidationError, ValueError):
            self.refused.setText("Confira a quantidade aceita")
        self.refused.setAccessibleDescription(self.refused.text())

    def _submit(self):
        watch = SaveWatch()
        try:
            if self.reverse:
                self.view.service.reverse(
                    self.receipt.id,
                    self.command_id,
                    self.receipt.version,
                    self.reason.text(),
                )
            elif self.reject_delivery:
                self.view.service.reject(
                    self.receipt.id,
                    self.command_id,
                    self.receipt.version,
                    self.reason.text(),
                )
            else:
                self.view.service.confirm(
                    ReceivingDecisionDTO(
                        self.receipt.id,
                        self.command_id,
                        self.receipt.version,
                        _quantity(self.amount),
                        self.reason.text(),
                    )
                )
            self.accept()
        except (ValueError, CooperaDomainError) as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class ReceivingView(QWidget):
    def __init__(
        self,
        service,
        members,
        products,
        parent=None,
        *,
        logistics_service=None,
        quality_inspection_service=None,
    ):
        super().__init__(parent)
        self.service = service
        self.members = members
        self.products = products
        self.logistics_service = logistics_service
        self.quality_inspection_service = quality_inspection_service
        self.logistics_panel: LogisticsPanel | None = None
        self.quality_panel: QualityInspectionPanel | None = None
        self.rows = []
        outer = QVBoxLayout(self)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        queue = QWidget()
        layout = QVBoxLayout(queue)
        self.tabs.addTab(queue, "Entregas")
        self._build_position_tab()
        if self.logistics_service is not None:
            self.logistics_panel = LogisticsPanel(
                self.logistics_service, self.members, self.products, parent=self
            )
            self.tabs.addTab(self.logistics_panel, "Coleta && Expedição")
        if self.quality_inspection_service is not None:
            self.quality_panel = QualityInspectionPanel(
                self.quality_inspection_service, self.products, self.members, parent=self
            )
            self.tabs.addTab(self.quality_panel, "Qualidade")
        self.tabs.currentChanged.connect(self._tab_changed)
        actions = WrappingBar()
        self.register = QPushButton("Registrar entrega")
        self.correct = QPushButton("Corrigir")
        self.confirm = QPushButton("Conferir")
        self.reject = QPushButton("Recusar")
        self.receipt = QPushButton("Salvar comprovante")
        self.reverse = QPushButton("Estornar")
        for button, callback in (
            (self.register, self.open_new_dialog),
            (self.correct, self._correct),
            (self.confirm, self._decide),
            (self.reject, self._reject),
            (self.receipt, self._export),
            (self.reverse, self._reverse),
        ):
            button.clicked.connect(callback)
            actions.addWidget(button, 1)
        guard_consult_mode(self.register, self.correct, self.confirm, self.reject, self.reverse)
        layout.addLayout(actions)
        self.filter = QComboBox()
        self.filter.setAccessibleName("Filtrar recebimentos")
        self.filter.addItem("A conferir", True)
        self.filter.addItem("Todos os recebimentos", False)
        self.filter.currentIndexChanged.connect(self.refresh)
        filter_row = QHBoxLayout()
        filter_label = QLabel("Mostrar:")
        filter_label.setBuddy(self.filter)
        filter_row.addWidget(filter_label)
        filter_row.addWidget(self.filter, 1)
        layout.addLayout(filter_row)
        self.scope_banner = QLabel("Você está vendo as entregas registradas por você.")
        self.scope_banner.setWordWrap(True)
        self.scope_banner.setAccessibleName("Aviso de recorte das entregas exibidas")
        self.scope_banner.setStyleSheet(
            "background-color: #EBF5EE; color: #16472C; border: 1px solid #B7DEC6; "
            "border-radius: 6px; padding: 6px 10px; font-size: 12px; font-weight: 600;"
        )
        self.scope_banner.setVisible(False)
        layout.addWidget(self.scope_banner)
        custody_legend = QLabel(
            "Entregas aceitas ficam em custódia (produto guardado em nome do cooperado). "
            "Para vender, libere em Estoque → Custódia → Autorizar Liberação."
        )
        custody_legend.setWordWrap(True)
        custody_legend.setStyleSheet("color: #475569; font-size: 12px;")
        layout.addWidget(custody_legend)
        # U6 (Inc 222): confirmação na própria tela depois de registrar, conferir, recusar ou estornar.
        self.feedback_label = QLabel()
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setAccessibleName("Resultado da última ação em Recebimentos")
        self.feedback_label.setStyleSheet(
            "background-color: #EBF5EE; color: #16472C; border: 1px solid #B7DEC6; "
            "border-radius: 6px; padding: 6px 10px; font-size: 12px; font-weight: 600;"
        )
        self.feedback_label.setVisible(False)
        layout.addWidget(self.feedback_label)
        self.table = QTableWidget(0, 6)
        self.table.verticalHeader().setVisible(False)
        self.table.setAccessibleName("Recebimentos e saldos em custódia")
        self.table.setHorizontalHeaderLabels(
            ["Entrega", "Cooperado", "Produto", "Líquido", "Saldo em custódia", "Situação"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._update_actions)
        configure_responsive_table(
            self.table, {0: 92, 1: 145, 2: 120, 3: 80, 4: 135, 5: 105}, stretch_col=1
        )
        layout.addWidget(self.table)
        self._update_actions()

    def _build_position_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        bar = QHBoxLayout()
        self.position_summary = QLabel()
        self.position_summary.setWordWrap(True)
        self.position_summary.setAccessibleName("Resumo da posição em custódia")
        bar.addWidget(self.position_summary, 1)
        self.export_position = QPushButton("Exportar posição")
        self.export_position.setAccessibleName("Exportar posição em custódia para planilha")
        self.export_position.clicked.connect(self._export_position)
        bar.addWidget(self.export_position)
        layout.addLayout(bar)
        self.position_warning = QLabel()
        self.position_warning.setTextFormat(Qt.TextFormat.PlainText)
        self.position_warning.setWordWrap(True)
        self.position_warning.setAccessibleName("Aviso de diferença entre a custódia e o estoque")
        self.position_warning.setStyleSheet(
            "background-color: #FEF3C7; color: #7C2D12; border: 1px solid #F59E0B; "
            "border-radius: 6px; padding: 6px 10px; font-size: 12px;"
        )
        self.position_warning.setVisible(False)
        layout.addWidget(self.position_warning)
        self.position_table = QTableWidget(0, 6)
        self.position_table.verticalHeader().setVisible(False)
        self.position_table.setAccessibleName("Saldo em custódia por produto, cooperado e origem")
        self.position_table.setHorizontalHeaderLabels(
            ["Produto", "Cooperado", "Origem", "Entregas", "Saldo em custódia", "Última entrega"]
        )
        self.position_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.position_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        configure_responsive_table(
            self.position_table, {0: 120, 1: 150, 2: 130, 3: 75, 4: 135, 5: 100}, stretch_col=1
        )
        layout.addWidget(self.position_table)
        self.positions = []
        self.tabs.addTab(tab, "Posição em custódia")

    def _tab_changed(self, index: int) -> None:
        if index == 0:  # um recebimento gerado na aba Coleta precisa aparecer aqui
            self.refresh()
        elif index == 1:
            self.refresh_position()
        elif self.logistics_panel is not None and self.tabs.widget(index) is self.logistics_panel:
            self.logistics_panel.refresh()
        elif self.quality_panel is not None and self.tabs.widget(index) is self.quality_panel:
            self.quality_panel.refresh()

    def clear_unread(self) -> None:
        self.rows = []
        self.positions = []
        self.position_summary.setText("Total em custódia: —")
        self.position_warning.setVisible(False)
        self._update_actions()

    @reads_screen
    def refresh_position(self) -> None:
        allowed = SessionContext.has_permission(Permission.RECEIVING_READ)
        self.positions = self.service.custody_position() if allowed else []
        self.position_table.setRowCount(len(self.positions))
        members = self.member_labels(self.positions) if self.positions else {}
        for row, position in enumerate(self.positions):
            amount = format_quantity(position.quantity, position.unit)
            if position.conflicts:
                amount += f" · {position.conflicts} em conciliação"
            values = (
                f"{position.product_name} ({position.unit})",
                members.get(position.member_id, position.member_name),
                position.origin_description,
                str(position.deliveries),
                amount,
                position.last_on.strftime("%d/%m/%Y"),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column in (3, 4):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if column == 4:
                    item.setToolTip(
                        f"Aceito: {format_quantity(position.accepted, position.unit)}\n"
                        f"Liberado para venda: {format_quantity(position.released, position.unit)}\n"
                        f"Em custódia: {format_quantity(position.quantity, position.unit)}"
                    )
                self.position_table.setItem(row, column, item)
        totals = self.service.summarize_custody(self.positions)
        products = distinct_labels((p.product_id, p.product_name) for p in totals)
        self.position_summary.setText(
            "Total em custódia: "
            + "; ".join(
                f"{products[p.product_id]} " + format_quantity(p.quantity, p.unit)
                for p in totals
            )
            if totals
            else "Nenhuma entrega aceita em custódia."
        )
        differences = self.service.custody_differences() if allowed else []
        self.position_warning.setText(
            "Confira a custódia: "
            + "; ".join(
                f"{d.product_name} soma {format_quantity(d.members_quantity, d.unit)} por cooperado, mas o "
                f"Estoque tem {format_quantity(d.stock_quantity, d.unit)}"
                for d in differences
            )
            + ". Pode haver liberação sem entrega que a cubra ou feita em outra estação. "
            "Veja Estoque → Custódia."
            if differences
            else ""
        )
        self.position_warning.setVisible(bool(differences))
        can_export = SessionContext.has_permission(Permission.REPORT_EXPORT)
        if not can_export:
            export_reason = "Seu perfil de acesso não permite exportar a posição em custódia."
        elif not self.positions:
            export_reason = "Não há entregas aceitas em custódia para exportar."
        else:
            export_reason = ""
        set_action_state(self.export_position, not export_reason, export_reason)

    def _export_position(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar posição em custódia",
            default_export_path("posicao-custodia.xlsx"),
            "Planilha (*.xlsx)",
        )
        if path:
            try:
                self.service.export_custody_position(path)
            except (OSError, ValueError, CooperaDomainError) as exc:
                QMessageBox.warning(self, "Posição em custódia", file_reason(exc))

    def reset_session(self) -> None:
        """Limpa filtros, abas internas, tabelas e avisos de recebimentos ao encerrar ou trocar sessão."""
        self.tabs.setCurrentIndex(0)
        self.filter.blockSignals(True)
        try:
            self.filter.setCurrentIndex(0)
        finally:
            self.filter.blockSignals(False)
        self.rows = []
        self.positions = []
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.position_table.clearSelection()
        self.position_table.setRowCount(0)
        self.position_summary.setText("Nenhuma entrega aceita em custódia.")
        self.position_warning.setText("")
        self.position_warning.setVisible(False)
        self.scope_banner.setVisible(False)
        set_action_state(
            self.export_position,
            False,
            "Não há entregas aceitas em custódia para exportar.",
        )
        if self.logistics_panel is not None:
            self.logistics_panel._points = []
            self.logistics_panel._schedules = []
            self.logistics_panel.table_points.clearSelection()
            self.logistics_panel.table_points.setRowCount(0)
            self.logistics_panel.table_schedules.clearSelection()
            self.logistics_panel.table_schedules.setRowCount(0)
            self.logistics_panel._update_buttons()
        if self.quality_panel is not None:
            self.quality_panel._items = []
            self.quality_panel.verdict_combo.blockSignals(True)
            try:
                self.quality_panel.verdict_combo.setCurrentIndex(0)
            finally:
                self.quality_panel.verdict_combo.blockSignals(False)
            self.quality_panel.table.clearSelection()
            self.quality_panel.table.setRowCount(0)
            self.quality_panel._update_buttons()
        self._update_actions()

    @reads_screen
    def refresh(self) -> None:
        current_idx = self.tabs.currentIndex()
        current_widget = self.tabs.widget(current_idx)
        if current_idx == 1:
            self.refresh_position()
        elif self.logistics_panel is not None and current_widget is self.logistics_panel:
            self.logistics_panel.refresh()
        elif self.quality_panel is not None and current_widget is self.quality_panel:
            self.quality_panel.refresh()
        can_read = SessionContext.has_permission(Permission.RECEIVING_READ)
        can_decide = SessionContext.has_permission(Permission.RECEIVING_DECIDE)
        self.scope_banner.setVisible(can_read and not can_decide)
        self.rows = (
            self.service.list_receipts(pending=bool(self.filter.currentData()))
            if can_read
            else []
        )
        self.table.setRowCount(len(self.rows))
        members = self.member_labels(self.rows) if self.rows else {}
        for row, receipt in enumerate(self.rows):
            values = (
                receipt.occurred_on.strftime("%d/%m/%Y"),
                members.get(receipt.member_id, receipt.member_name),
                receipt.product_name,
                format_quantity(receipt.net_quantity, receipt.unit),
                format_quantity(receipt.custody_balance, receipt.unit),
                "Correções concorrentes" if receipt.has_correction_conflict else "Em conciliação" if receipt.has_conflict else STATUS_LABELS[receipt.status],
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(
                    f"{value}\nOrigem: {receipt.origin_description}\nRecebimento: {receipt.id}"
                )
                self.table.setItem(row, column, item)
        self.table.clearSelection()
        self._update_actions()

    def member_labels(self, records=()) -> dict[str, str]:
        """O nome de cada cooperado como nas outras telas.

        Sem ler o cadastro, homônimos de ``records`` ainda se distinguem pelo começo do identificador.
        """
        labels = distinct_labels((record.member_id, record.member_name) for record in records)
        try:
            return {**labels, **(self.members.member_labels() if self.members is not None else {})}
        except CooperaDomainError:
            return labels

    def _selected(self):
        rows = self.table.selectionModel().selectedRows()
        return self.rows[rows[0].row()] if rows else None

    def _update_actions(self):
        """Liga cada ação só quando ela vale; desligada, a dica diz por quê (Inc 150)."""
        row = self._selected()
        decide = SessionContext.has_permission(Permission.RECEIVING_DECIDE)
        submit = SessionContext.has_permission(Permission.RECEIVING_SUBMIT)
        no_profile = "Seu perfil de acesso não permite esta ação."
        no_row = "Selecione uma entrega na tabela."
        in_review = "Esta entrega está em conciliação; resolva a conciliação antes."
        accepted = (ReceivingStatus.ACCEPTED, ReceivingStatus.PARTIALLY_ACCEPTED)

        def reason(allowed: bool, review_blocks: bool, state_ok: bool, state_reason: str) -> str:
            if not allowed:
                return no_profile
            if row is None:
                return no_row
            if review_blocks:
                return in_review
            return "" if state_ok else state_reason

        set_action_state(self.register, submit, no_profile)
        checks = (
            (self.confirm, decide, bool(row and row.requires_review),
             bool(row and row.status == ReceivingStatus.PENDING),
             "Só entregas «A conferir» podem ser conferidas."),
            (self.reject, decide, bool(row and row.has_conflict),
             bool(row and row.status == ReceivingStatus.PENDING),
             "Só entregas «A conferir» podem ser recusadas."),
            (self.correct, submit, bool(row and row.requires_review),
             bool(row and row.status in (ReceivingStatus.REJECTED, ReceivingStatus.REVERSED)),
             "Só entregas recusadas ou estornadas podem ser corrigidas."),
            (self.receipt, True, bool(row and row.requires_review), True, ""),
            (self.reverse, decide, bool(row and row.has_conflict),
             bool(row and row.status in accepted),
             "Só entregas aceitas podem ser estornadas."),
        )
        for button, allowed, review_blocks, state_ok, state_reason in checks:
            why = reason(allowed, review_blocks, state_ok, state_reason)
            set_action_state(button, not why, why)

    def open_new_dialog(self, *, prefill: ReceivingPrefill | None = None):
        # Só por nome: ``clicked`` envia um bool, que chegava aqui como se fosse a colheita e quebrava
        # o botão "Registrar entrega" (22/12/2026).
        if not SessionContext.has_permission(Permission.RECEIVING_SUBMIT):
            return
        members = self.members.list_members(include_inactive=False) if self.members is not None else []
        if not members:
            QMessageBox.warning(
                self,
                "Cooperado Necessário",
                "Cadastre ao menos um cooperado ativo antes de registrar uma entrega.",
            )
            return
        products = self.products.list_products(include_inactive=False) if self.products is not None else []
        if not products:
            QMessageBox.warning(
                self,
                "Produto Necessário",
                "Cadastre ao menos um produto ativo no catálogo antes de registrar uma entrega.",
            )
            return
        self._run_dialog(
            _ProposalDialog(self, prefill=prefill),
            "Entrega registrada. Ela aparece em \"A conferir\" até ser conferida.",
        )

    def _correct(self):
        if row := self._selected():
            self._run_dialog(
                _ProposalDialog(self, previous=row), "Correção registrada. Ela aguarda conferência."
            )

    def _run_dialog(self, dialog, success_message: str = ""):
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
            if success_message:
                self.feedback_label.setText(success_message)
                self.feedback_label.setAccessibleDescription(success_message)
                self.feedback_label.setVisible(True)

    def _decide(self):
        if row := self._selected():
            self._run_dialog(
                _DecisionDialog(self, row),
                "Entrega conferida. A quantidade aceita está em custódia, em nome do cooperado; "
                "veja em \"Posição em custódia\".",
            )

    def _reject(self):
        if row := self._selected():
            self._run_dialog(_DecisionDialog(self, row, reject=True), "Entrega recusada.")

    def _reverse(self):
        if row := self._selected():
            try:
                dialog = _DecisionDialog(self, row, reverse=True)
            except CooperaDomainError as exc:
                QMessageBox.warning(self, "Recebimento", str(exc))
            except Exception:
                warn_not_read(self, "o laudo desta entrega")
            else:
                self._run_dialog(dialog, "Recebimento estornado.")

    def _export(self):
        if row := self._selected():
            path, _ = QFileDialog.getSaveFileName(
                self,
                "Salvar comprovante",
                default_export_path(f"recebimento-{row.id[:8]}.pdf"),
                "PDF (*.pdf)",
            )
            if path:
                try:
                    self.service.export_receipt(row.id, path)
                except (OSError, ValueError, CooperaDomainError) as exc:
                    QMessageBox.warning(self, "Comprovante de recebimento", file_reason(exc))
