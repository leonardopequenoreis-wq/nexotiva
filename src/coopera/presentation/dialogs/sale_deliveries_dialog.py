# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo de Entregas Parciais e Devoluções de Venda (I3 — F24)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from html import escape
from uuid import uuid4

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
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
    QVBoxLayout,
)

from coopera.application import code_labels
from coopera.application.automatic_contribution_service import (
    NO_PRICE,
    SOLD_AT_ONCE,
    AutomaticContributionService,
)
from coopera.application.dtos import (
    MissingOriginDTO,
    SaleDeliveryCreateDTO,
    SaleDeliveryDTO,
    SaleDTO,
    SaleItemDeliverySummaryDTO,
    SaleItemOriginDTO,
    StockReservationDTO,
)
from coopera.application.member_service import MemberService
from coopera.application.sale_delivery_service import SaleDeliveryService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.application.stock_reservation_service import StockReservationService
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError, DeliveredElsewhereError
from coopera.domain.value_objects import (
    Permission,
    RejectionDestination,
    SaleDeliveryType,
    StockReservationStatus,
)
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.correction import ask_reason
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import (
    install_responsive_dialog_fit,
    make_dialog_scrollable,
)
from coopera.presentation.components.screen_feedback import (
    refresh_after_save,
    report_failure,
    try_save,
)
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_currency, format_quantity
from coopera.utils.validators import parse_quantity


def _qty(value: Decimal, unit: str) -> str:
    """Mesmo formato de quantidade do restante do sistema (ex.: ``1.200,0 kg``)."""
    return format_quantity(value, unit)


def _qdate(widget: DateField) -> date:
    qd = widget.date()
    return date(qd.year(), qd.month(), qd.day())


class SaleDeliveryEventDialog(QDialog):
    """Diálogo para registrar uma entrega parcial ou devolução de um item da venda."""

    def __init__(
        self,
        delivery_service: SaleDeliveryService,
        sale: SaleDTO,
        delivery_type: SaleDeliveryType,
        active_reservations: list[StockReservationDTO] | None = None,
        parent=None,
        *,
        automatic_contribution_service: AutomaticContributionService | None = None,
        member_service: MemberService | None = None,
    ):
        super().__init__(parent)
        self.automatic_contribution_service = automatic_contribution_service
        self.member_service = member_service
        self.delivery_service = delivery_service
        self.sale = sale
        self.delivery_type = delivery_type
        self.active_reservations = active_reservations or []
        self.created_event: SaleDeliveryDTO | None = None
        title = (
            "Registrar Entrega Parcial"
            if delivery_type == SaleDeliveryType.DELIVERY
            else "Registrar Devolução de Venda"
        )
        self.setWindowTitle(title)
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(8)

        self.item_combo = QComboBox()
        self.item_combo.setAccessibleName("Item da venda")
        for it in self.sale.items:
            self.item_combo.addItem(f"{it.product_name} ({it.formatted_quantity})", it)
        form.addRow("Item*:", self.item_combo)

        self.qty_input = QLineEdit()
        self.qty_input.setAccessibleName("Quantidade da entrega ou devolução")
        self.qty_input.setPlaceholderText("Ex.: 10,000")
        form.addRow("Quantidade*:", self.qty_input)

        # A05 (R1): o contrato e a contribuição seguem a quantidade aceita pelo comprador.
        self.accepted_input = QLineEdit()
        self.accepted_input.setAccessibleName("Quantidade aceita pelo comprador")
        self.accepted_input.setPlaceholderText("Deixe em branco se o aceite ainda não veio")
        self.accepted_input.setToolTip(
            "Quanto o comprador aceitou desta entrega. O que não for aceito fica como recusado,\n"
            "aguardando destino (volta ao estoque ou perda). Pode ser registrado depois."
        )
        if self.delivery_type == SaleDeliveryType.DELIVERY:
            form.addRow("Quantidade aceita:", self.accepted_input)
        else:
            self.accepted_input.setVisible(False)

        self.date_edit = DateField(QDate.currentDate())
        self.date_edit.setAccessibleName("Data da entrega ou devolução")
        form.addRow("Data*:", self.date_edit)

        self.res_combo = QComboBox()
        self.res_combo.setAccessibleName("Reserva de estoque a consumir")
        self._show_reservations_of_item()
        self.item_combo.currentIndexChanged.connect(lambda _index: self._show_reservations_of_item())
        if self.delivery_type == SaleDeliveryType.DELIVERY and self.active_reservations:
            form.addRow("Consumir Reserva:", self.res_combo)
        else:
            self.res_combo.setVisible(False)

        self.doc_input = QLineEdit()
        self.doc_input.setAccessibleName("Documento de referência da entrega ou devolução")
        self.doc_input.setPlaceholderText("Ex.: Romaneio #03, Termo de Devolução...")
        form.addRow("Documento Ref.:", self.doc_input)

        self.notes_input = QLineEdit()
        self.notes_input.setAccessibleName("Observações da entrega ou devolução")
        self.notes_input.setPlaceholderText("Observações opcionais...")
        form.addRow("Observações:", self.notes_input)

        layout.addLayout(form)

        # DECISÃO D1 (23/12/2026, responsável pelo produto): reduz a contribuição, não o valor da venda.
        self.value_notice = QLabel(
            "O produto volta ao estoque, e a contribuição do cooperado cai na mesma proporção. O valor da venda "
            "não muda: continua em "
            f"{format_currency(self.sale.total_amount)}. Se o comprador não vai pagar pelo que devolveu, "
            "cancele a venda e registre outra com a quantidade certa."
        )
        self.value_notice.setWordWrap(True)
        self.value_notice.setVisible(self.delivery_type == SaleDeliveryType.RETURN)
        layout.addWidget(self.value_notice)

        btn_bar = QHBoxLayout()
        btn_bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        btn_bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Confirmar")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setAutoDefault(False)
        self.btn_save.setDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        btn_bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            btn_bar,
            preferred_width=460,
            min_width=380,
            min_height=280,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )

    def _show_reservations_of_item(self) -> None:
        """Só as reservas do produto escolhido que são deste comprador ou de ninguém (L-03 e S-07)."""
        item = self.item_combo.currentData()
        self.res_combo.clear()
        self.res_combo.addItem("Não vincular a reserva", None)
        for r in self.active_reservations:
            if item is None or r.product_id != item.product_id or r.buyer_id not in (None, self.sale.buyer_id):
                continue
            owner = self.sale.buyer_name if r.buyer_id else "sem comprador definido"
            until = f", até {r.expires_on:%d/%m/%Y}" if r.expires_on else ""
            self.res_combo.addItem(f"{r.reference_type} — {_qty(r.quantity, r.unit)} ({owner}{until})", r.id)

    def _on_save(self) -> None:
        item = self.item_combo.currentData()
        if item is None:
            return
        qty_txt = self.qty_input.text().strip()
        if not qty_txt:
            QMessageBox.warning(
                self,
                "Quantidade Obrigatória",
                "Informe a quantidade da entrega ou devolução (ex.: 10,000).",
            )
            self.qty_input.setFocus()
            return
        try:
            qty = parse_quantity(qty_txt)
            if qty <= Decimal("0.000"):
                raise ValueError("A quantidade deve ser maior que zero.")
        except ValueError as exc:
            QMessageBox.warning(
                self,
                "Quantidade Inválida",
                f"{exc}\n\nInforme uma quantidade numérica válida maior que zero (ex.: 10,000).",
            )
            self.qty_input.setFocus()
            return

        accepted_txt = self.accepted_input.text().strip()
        accepted = None
        if accepted_txt and self.delivery_type == SaleDeliveryType.DELIVERY:
            try:
                accepted = parse_quantity(accepted_txt)
                if accepted < Decimal("0.000"):
                    raise ValueError("A quantidade aceita não pode ser negativa.")
            except ValueError as exc:
                QMessageBox.warning(
                    self,
                    "Quantidade Aceita Inválida",
                    f"{exc}\n\nInforme uma quantidade aceita válida maior ou igual a zero ou deixe em branco.",
                )
                self.accepted_input.setFocus()
                return

        if not dates_are_valid(self, self.date_edit):
            return
        watch = SaveWatch()
        try:
            qd = self.date_edit.date()
            dto = SaleDeliveryCreateDTO(
                command_id=f"ui-del-{uuid4()}",
                sale_id=self.sale.id,
                sale_item_id=item.id,
                delivery_type=self.delivery_type,
                quantity=qty,
                delivery_date=date(qd.year(), qd.month(), qd.day()),
                document_reference=self.doc_input.text().strip() or None,
                notes=self.notes_input.text().strip() or None,
                reservation_id=self.res_combo.currentData()
                if self.delivery_type == SaleDeliveryType.DELIVERY
                else None,
                accepted_quantity=accepted,
            )
            if self.delivery_type == SaleDeliveryType.DELIVERY and self.automatic_contribution_service is not None:
                missing = self.automatic_contribution_service.missing_origin_on_first_delivery(
                    item.id, dto.delivery_date
                )
                if missing is not None and not self._deliver_without_origin(item, missing):
                    return
            try:
                self.created_event = self.delivery_service.record_event(dto)
            except DeliveredElsewhereError as exc:
                if not SessionContext.has_permission(Permission.SYNC_RESOLVE_CONFLICT):
                    raise
                why = ask_reason(
                    self, "Repor o que se Perdeu", f"{exc}\n\nSe entregar assim, o produto sai do estoque de novo.",
                    action="Registrar Entrega",
                )
                if why is None:
                    return
                self.created_event = self.delivery_service.record_event(replace(dto, replacement_reason=why))
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


    def _deliver_without_origin(self, item, missing: MissingOriginDTO) -> bool:
        """Avisa o que ficará sem contribuição. O que foi digitado continua na janela para quem voltar."""
        quantity = format_quantity(missing.quantity, missing.unit)
        whole = missing.quantity == missing.ordered_quantity
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Falta informar a origem")
        box.setText(
            f"{item.product_name}: {quantity} "
            + ("deste item não têm" if whole else f"dos {format_quantity(missing.ordered_quantity, missing.unit)} deste "
               "item não têm")
            + " cooperado de origem informado."
        )
        box.setInformativeText(
            f"Há uma contribuição de {missing.rate_percent:.2f}%".replace(".", ",") + " em vigor na data desta entrega. "
            "Ela só é "
            f"apurada sobre o que tem origem: {quantity} ficarão sem contribuição de nenhum cooperado, mesmo que o "
            "aceite do comprador venha depois.\n\n"
            "Esta é a primeira entrega do item. Depois dela, a origem não pode mais ser informada.\n\n"
            "Se esse produto é da própria cooperativa, pode entregar assim."
        )
        fill = None
        if self.member_service is not None:
            fill = box.addButton("Informar a Origem", QMessageBox.ButtonRole.ActionRole)
        go_on = box.addButton("Entregar Sem Origem", QMessageBox.ButtonRole.DestructiveRole)
        back = box.addButton("Voltar", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(fill or back)
        box.setEscapeButton(back)
        box.exec()
        if fill is not None and box.clickedButton() is fill:
            origins = SaleItemOriginsDialog(
                self.automatic_contribution_service, self.delivery_service, self.sale,
                member_service=self.member_service, parent=self,
            )
            origins.item_combo.setCurrentIndex(self.item_combo.currentIndex())
            origins.exec()
            return False  # volta à entrega, com tudo digitado, para conferir e confirmar
        return box.clickedButton() is go_on


class DeliveryAcceptanceDialog(QDialog):
    """Registra depois o aceite do comprador numa entrega gravada sem aceite (A05, R1)."""

    def __init__(self, delivery_service: SaleDeliveryService, event: SaleDeliveryDTO, parent=None):
        super().__init__(parent)
        self.delivery_service = delivery_service
        self.delivery = event
        self.updated_event: SaleDeliveryDTO | None = None
        self.setWindowTitle("Registrar Aceite do Comprador")
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        info = QLabel(
            f"Entrega de {_qty(event.quantity, event.unit)} em {event.delivery_date.strftime('%d/%m/%Y')}.\n"
            "O que não for aceito fica como recusado, aguardando destino."
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        form = QFormLayout()
        self.accepted_input = QLineEdit()
        self.accepted_input.setAccessibleName("Quantidade aceita pelo comprador")
        self.accepted_input.setPlaceholderText("Ex.: 180,000")
        form.addRow("Quantidade aceita*:", self.accepted_input)
        layout.addLayout(form)
        bar = QHBoxLayout()
        bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bar.addWidget(self.btn_cancel)
        self.btn_save = QPushButton("Registrar Aceite")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setAutoDefault(False)
        self.btn_save.setDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            bar,
            preferred_width=440,
            min_width=360,
            min_height=220,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )

    def _on_save(self) -> None:
        raw = self.accepted_input.text().strip()
        if not raw:
            QMessageBox.warning(
                self,
                "Quantidade Obrigatória",
                "Informe a quantidade aceita pelo comprador (ex.: 180,000).",
            )
            self.accepted_input.setFocus()
            return
        watch = SaveWatch()
        try:
            accepted = parse_quantity(raw)
            self.updated_event = self.delivery_service.register_acceptance(self.delivery.id, accepted)
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except ValueError as exc:
            QMessageBox.warning(self, "Quantidade inválida", str(exc))
            self.accepted_input.setFocus()
        except Exception:
            if report_failure(self, watch):
                self.accept()


class RejectionDestinationDialog(QDialog):
    """Registra o destino de parte da quantidade recusada pelo comprador (A05, R1)."""

    def __init__(self, delivery_service: SaleDeliveryService, event: SaleDeliveryDTO, parent=None):
        super().__init__(parent)
        self.delivery_service = delivery_service
        self.delivery = event
        self.updated_event: SaleDeliveryDTO | None = None
        self._command_id = f"ui-rej-{uuid4()}"
        self.setWindowTitle("Destino da Quantidade Recusada")
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        rejected = event.rejected_quantity or Decimal("0.000")
        info = QLabel(
            f"Recusado pelo comprador: {_qty(rejected, event.unit)}. "
            "Devolvido ao estoque gera entrada no estoque; perda ou descarte não."
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        form = QFormLayout()
        self.dest_combo = QComboBox()
        self.dest_combo.setAccessibleName("Destino da quantidade recusada")
        for dest in (RejectionDestination.RETURNED_TO_STOCK, RejectionDestination.LOSS_OR_DISCARD):
            self.dest_combo.addItem(
                code_labels.label(code_labels.REJECTION_DESTINATION_LABELS, dest), dest
            )
        form.addRow("Destino*:", self.dest_combo)
        # Campo editável: valor exato (3 casas, sem separador de milhar) para o produtor ajustar.
        self.qty_input = QLineEdit(format_quantity(rejected))
        self.qty_input.setAccessibleName("Quantidade destinada")
        form.addRow("Quantidade*:", self.qty_input)
        self.date_edit = DateField(QDate.currentDate())
        self.date_edit.setAccessibleName("Data da destinação")
        form.addRow("Data*:", self.date_edit)
        self.notes_input = QLineEdit()
        self.notes_input.setAccessibleName("Observações da destinação")
        form.addRow("Observações:", self.notes_input)
        layout.addLayout(form)
        bar = QHBoxLayout()
        bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bar.addWidget(self.btn_cancel)
        self.btn_save = QPushButton("Registrar Destino")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setAutoDefault(False)
        self.btn_save.setDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            bar,
            preferred_width=460,
            min_width=380,
            min_height=280,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )

    def _on_save(self) -> None:
        raw = self.qty_input.text().strip()
        if not raw:
            QMessageBox.warning(
                self,
                "Quantidade Obrigatória",
                "Informe a quantidade destinada da recusa.",
            )
            self.qty_input.setFocus()
            return
        if not dates_are_valid(self, self.date_edit):
            return
        watch = SaveWatch()
        try:
            qty = parse_quantity(raw)
            # Cada tentativa com dados diferentes usa um comando novo; repetir o clique não duplica.
            self.updated_event = self.delivery_service.register_rejection_destination(
                command_id=self._command_id,
                delivery_id=self.delivery.id,
                destination=RejectionDestination(self.dest_combo.currentData()),
                quantity=qty,
                destination_date=_qdate(self.date_edit),
                notes=self.notes_input.text().strip(),
            )
            self.accept()
        except CooperaDomainError as exc:
            self._command_id = f"ui-rej-{uuid4()}"
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except ValueError as exc:
            QMessageBox.warning(self, "Quantidade inválida", str(exc))
            self.qty_input.setFocus()
        except Exception:
            if report_failure(self, watch):
                self.accept()


class SaleItemOriginsDialog(QDialog):
    """Origem do produto (cooperado) de cada item da venda da cooperativa (A05, Q1).

    Só a parte aceita com origem identificada gera contribuição do cooperado; a prova é uma
    autorização de custódia ativa ou uma fixação confirmada do próprio cooperado e produto.
    """

    def __init__(
        self,
        automatic_service: AutomaticContributionService,
        delivery_service: SaleDeliveryService,
        sale: SaleDTO,
        *,
        member_service: MemberService,
        parent=None,
    ):
        super().__init__(parent)
        self.service = automatic_service
        self.delivery_service = delivery_service
        self.sale = sale
        self.created_origin: SaleItemOriginDTO | None = None
        self.origins: list[SaleItemOriginDTO] = []
        self._command_id = f"ui-origin-{uuid4()}"
        self._members = member_service.member_labels()
        self.setWindowTitle(f"Origem do Produto — {sale.buyer_name} ({sale.formatted_date})")
        self.resize(640, 480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 16)
        self.intro_label = QLabel(
            "Informe de qual cooperado vem o produto vendido. Só a parte aceita com origem "
            "identificada gera contribuição do cooperado; o restante fica sem origem identificada."
        )
        self.intro_label.setWordWrap(True)
        layout.addWidget(self.intro_label)
        top = QFormLayout()
        self.item_combo = QComboBox()
        self.item_combo.setAccessibleName("Item da venda")
        for it in sale.items:
            self.item_combo.addItem(f"{it.product_name} ({it.formatted_quantity})", it)
        self.item_combo.currentIndexChanged.connect(self.refresh)
        top.addRow("Item:", self.item_combo)
        layout.addLayout(top)
        self.status_label = QLabel()
        layout.addWidget(self.status_label)
        self.table = QTableWidget(0, 3)
        self.table.setAccessibleName("Tabela de origens do item de venda")
        self.table.setHorizontalHeaderLabels(["Cooperado", "Quantidade", "Prova"])
        configure_responsive_table(self.table, {0: 200, 1: 110, 2: 220}, fit_content_cols=(1,), stretch_col=2)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_withdraw)
        layout.addWidget(self.table, 1)
        form = QFormLayout()
        self.member_combo = QComboBox()
        self.member_combo.setAccessibleName("Cooperado de origem")
        self.member_combo.addItem("Escolha o cooperado...", None)
        for m in member_service.list_members(include_inactive=False):
            self.member_combo.addItem(m.label, m.id)
        self.member_combo.currentIndexChanged.connect(self._fill_proofs)
        form.addRow("Cooperado*:", self.member_combo)
        self.qty_input = QLineEdit()
        self.qty_input.setAccessibleName("Quantidade com esta origem")
        form.addRow("Quantidade*:", self.qty_input)
        self.proof_combo = QComboBox()
        self.proof_combo.setAccessibleName("Custódia ou fixação que prova a origem")
        form.addRow("Prova*:", self.proof_combo)
        layout.addLayout(form)
        self.hint_label = QLabel()
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.hint_label)
        bar = QHBoxLayout()
        self.btn_withdraw = QPushButton("Retirar Origem")
        self.btn_withdraw.setObjectName("secondaryBtn")
        self.btn_withdraw.setAccessibleName("Retirar a origem selecionada na tabela")
        self.btn_withdraw.clicked.connect(self._on_withdraw)
        bar.addWidget(self.btn_withdraw)
        bar.addStretch(1)
        self.btn_register = QPushButton("Registrar Origem")
        self.btn_register.setObjectName("primaryBtn")
        self.btn_register.setAccessibleName("Registrar origem identificada do item de venda")
        self.btn_register.clicked.connect(self._on_register)
        bar.addWidget(self.btn_register)
        guard_consult_mode(self.btn_register)
        btn_close = QPushButton("Fechar")
        btn_close.setObjectName("secondaryBtn")
        btn_close.clicked.connect(self.accept)
        bar.addWidget(btn_close)
        layout.addLayout(bar)
        self.refresh()
        install_responsive_dialog_fit(
            self,
            preferred_width=640,
            preferred_height=480,
            min_width=480,
            min_height=340,
        )

    def _item(self):
        return self.item_combo.currentData()

    def _item_has_deliveries(self) -> bool:
        item = self._item()
        if item is None:
            return False
        return any(e.sale_item_id == item.id for e in self.delivery_service.list_deliveries(self.sale.id))

    def refresh(self) -> None:
        item = self._item()
        if item is None:
            return
        self.origins = self.service.list_sale_item_origins(item.id)
        self.table.setRowCount(len(self.origins))
        for row, o in enumerate(self.origins):
            proof = "Custódia" if o.custody_authorization_id else "Fixação de preço"
            for col, txt in enumerate(
                (self._members.get(o.member_id, o.member_id), format_quantity(o.quantity, o.unit), proof)
            ):
                self.table.setItem(row, col, QTableWidgetItem(txt))
        finalize_table_display(self.table)
        st = self.service.get_sale_item_origin_status(item.id)
        unit = item.unit or ""
        self.status_label.setText(
            f"Aceito e não devolvido: {format_quantity(st.accepted_quantity, unit)} — com origem identificada: "
            f"{format_quantity(st.identified_quantity, unit)} — sem origem identificada: "
            f"{format_quantity(st.unidentified_quantity, unit)}"
        )
        self._fill_proofs()

    def _fill_proofs(self) -> None:
        item = self._item()
        member_id = self.member_combo.currentData()
        self.proof_combo.clear()
        if item is not None and member_id:
            for p in self.service.list_origin_proofs(member_id=member_id, product_id=item.product_id):
                what = "Custódia" if p.kind == "custody" else "Fixação"
                self.proof_combo.addItem(
                    f"{what} de {p.proof_date.strftime('%d/%m/%Y')} — sobram "
                    f"{format_quantity(p.available_quantity, p.unit)} de {format_quantity(p.total_quantity, p.unit)}",
                    (p.kind, p.id),
                )
        self._update_state()
        self._update_withdraw()

    def selected_origin(self) -> SaleItemOriginDTO | None:
        row = self.table.currentRow()
        return self.origins[row] if self.table.selectedItems() and 0 <= row < len(self.origins) else None

    def _update_withdraw(self) -> None:
        if not SessionContext.has_permission(Permission.SALES_WRITE):
            reason = "Seu perfil de acesso não permite retirar origem de vendas."
        elif self._item_has_deliveries() and not SessionContext.has_permission(Permission.SYNC_RESOLVE_CONFLICT):
            reason = "Este item já tem entrega: só Gestor ou Administrador pode retirar a origem."
        elif self.selected_origin() is None:
            reason = "Selecione na tabela a origem que quer retirar."
        else:
            reason = ""
        set_action_state(self.btn_withdraw, not reason, reason)

    def _on_withdraw(self) -> None:
        origin = self.selected_origin()
        if origin is None:
            return
        late = (
            "\n\nEste item já tem entrega: a parte que o comprador aceitou continua valendo, e não será possível "
            "informar outra origem. O que for entregue depois fica sem contribuição."
            if self._item_has_deliveries()
            else "\n\nDepois você pode informar a origem certa."
        )
        name = self._members.get(origin.member_id, "Cooperado não encontrado")
        reason = ask_reason(
            self,
            "Retirar Origem",
            f"{name}: {format_quantity(origin.quantity, origin.unit)}.{late}",
            action="Retirar Origem",
        )
        if reason is not None and try_save(
            self, self.service.withdraw_sale_item_origin, origin.id, reason=reason, refused="A origem não foi retirada"
        ):
            refresh_after_save(self, self.refresh)

    def _update_state(self) -> None:
        can_write = SessionContext.has_permission(Permission.SALES_WRITE)
        delivered = self._item_has_deliveries()
        item = self._item()
        at_once = item is not None and self.service.was_sold_at_once(item.id)
        has_proof = self.proof_combo.count() > 0
        if not can_write:
            reason = "Seu perfil de acesso não permite registrar origem de vendas."
            self.hint_label.setText("")
        elif at_once:
            reason = "Esta venda saiu inteira do estoque ao ser gravada; a origem só vale em venda entregue depois, em partes."
            self.hint_label.setText(SOLD_AT_ONCE)
        elif item is not None and item.unit_price <= 0:
            reason = "Este item foi vendido por R$ 0,00: não há contribuição a calcular."
            self.hint_label.setText(NO_PRICE)
        elif delivered:
            reason = "Este item já tem entrega registrada; a origem só pode ser informada antes da primeira entrega."
            self.hint_label.setText(
                "Este item já tem entrega: a origem só pode ser registrada antes da primeira entrega."
            )
        elif not self.member_combo.currentData():
            reason = "Selecione um cooperado e a prova de custódia ou fixação."
            self.hint_label.setText("")
        elif not has_proof:
            reason = "Este cooperado não tem produto liberado que ainda possa ser informado como origem."
            self.hint_label.setText(
                "Este cooperado não tem produto liberado disponível: ou nada foi liberado em Estoque → Custódia, ou "
                "tudo já é origem de outra venda."
            )
        else:
            reason = ""
            self.hint_label.setText("")
        set_action_state(self.btn_register, not reason, reason)

    def _on_register(self) -> None:
        item = self._item()
        member_id = self.member_combo.currentData()
        proof = self.proof_combo.currentData()
        if item is None or not member_id or not proof:
            return
        kind, proof_id = proof
        watch = SaveWatch()
        try:
            self.created_origin = self.service.register_sale_item_origin(
                command_id=self._command_id,
                sale_item_id=item.id,
                member_id=member_id,
                quantity=parse_quantity(self.qty_input.text().strip()),
                custody_authorization_id=proof_id if kind == "custody" else None,
                price_fixation_id=proof_id if kind == "fixation" else None,
            )
            self._command_id = f"ui-origin-{uuid4()}"
            self.qty_input.clear()
            self.refresh()
        except CooperaDomainError as exc:
            self._command_id = f"ui-origin-{uuid4()}"
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except ValueError as exc:
            QMessageBox.warning(self, "Quantidade inválida", str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class SaleDeliveriesDialog(QDialog):
    """Gerencia entregas parciais, devoluções e saldo pendente de uma venda."""

    def __init__(
        self,
        delivery_service: SaleDeliveryService,
        sale: SaleDTO,
        reservation_service: StockReservationService | None = None,
        parent=None,
        *,
        automatic_contribution_service: AutomaticContributionService | None = None,
        member_service: MemberService | None = None,
    ):
        super().__init__(parent)
        self.automatic_contribution_service = automatic_contribution_service
        self.member_service = member_service
        self.delivery_service = delivery_service
        self.sale = sale
        self.reservation_service = reservation_service
        self._product_names = {it.product_id: it.product_name for it in sale.items}
        self.summaries: list[SaleItemDeliverySummaryDTO] = []
        self.events: list[SaleDeliveryDTO] = []
        self.setWindowTitle(f"Entregas e Devoluções — {sale.buyer_name} ({sale.formatted_date})")
        # Inc 138: largura para as 7 colunas sem rolagem lateral; janela pode ser maximizada.
        self.resize(1080, 620)
        self.setMinimumSize(560, 360)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self._init_ui()
        self.refresh()
        install_responsive_dialog_fit(
            self,
            preferred_width=1080,
            preferred_height=620,
            min_width=560,
            min_height=360,
        )

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(10)

        header = QLabel(
            f"<b>Comprador:</b> {escape(self.sale.buyer_name)} — "
            f"<b>Data:</b> {escape(self.sale.formatted_date)} "
            f"— <b>Total:</b> {escape(self.sale.formatted_total)}"
        )
        header.setStyleSheet(f"font-size: 13.5px; color: {palette.text_primary};")
        layout.addWidget(header)

        action_bar = QHBoxLayout()
        action_bar.setSpacing(8)
        can_write = SessionContext.has_permission(Permission.SALES_WRITE)

        self.btn_delivery = QPushButton("+ Registrar Entrega")
        self.btn_delivery.setObjectName("primaryBtn")
        self.btn_delivery.setAccessibleName("Registrar entrega parcial desta venda")
        self.btn_delivery.setEnabled(can_write)
        self.btn_delivery.clicked.connect(lambda: self._open_event_dialog(SaleDeliveryType.DELIVERY))
        action_bar.addWidget(self.btn_delivery)

        self.btn_return = QPushButton("+ Registrar Devolução")
        self.btn_return.setObjectName("secondaryBtn")
        self.btn_return.setAccessibleName("Registrar devolução de item desta venda")
        self.btn_return.setEnabled(can_write)
        self.btn_return.clicked.connect(lambda: self._open_event_dialog(SaleDeliveryType.RETURN))
        action_bar.addWidget(self.btn_return)
        action_bar.addStretch(1)
        self.btn_refresh = QPushButton("Atualizar")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh)
        action_bar.addWidget(self.btn_refresh)
        layout.addLayout(action_bar)

        # Segunda linha (Inc 138): o que o comprador fez com a entrega e de onde veio o produto.
        action_bar = QHBoxLayout()
        action_bar.setSpacing(6)

        self.btn_acceptance = QPushButton("Registrar Aceite")
        self.btn_acceptance.setObjectName("secondaryBtn")
        self.btn_acceptance.setAccessibleName("Registrar aceite do comprador na entrega selecionada")
        self.btn_acceptance.setEnabled(False)
        self.btn_acceptance.clicked.connect(self._open_acceptance_dialog)
        action_bar.addWidget(self.btn_acceptance)

        self.btn_undo_acceptance = QPushButton("Desfazer Aceite")
        self.btn_undo_acceptance.setObjectName("secondaryBtn")
        self.btn_undo_acceptance.setAccessibleName("Desfazer o aceite da entrega selecionada")
        self.btn_undo_acceptance.setEnabled(False)
        self.btn_undo_acceptance.clicked.connect(self._undo_acceptance)
        action_bar.addWidget(self.btn_undo_acceptance)

        self.btn_destination = QPushButton("Destino da Recusa")
        self.btn_destination.setObjectName("secondaryBtn")
        self.btn_destination.setAccessibleName("Registrar destino da quantidade recusada na entrega selecionada")
        self.btn_destination.setEnabled(False)
        self.btn_destination.clicked.connect(self._open_destination_dialog)
        action_bar.addWidget(self.btn_destination)

        self.btn_origins = QPushButton("Origem do Produto")
        self.btn_origins.setObjectName("secondaryBtn")
        self.btn_origins.setAccessibleName("Informar de qual cooperado vem o produto vendido")
        self.btn_origins.setToolTip(
            "De qual cooperado vem o produto desta venda. Só a parte aceita com origem\n"
            "identificada gera contribuição do cooperado. Registre antes da primeira entrega."
        )
        self.btn_origins.setVisible(
            self.automatic_contribution_service is not None and self.member_service is not None
        )
        self.btn_origins.clicked.connect(self._open_origins_dialog)
        action_bar.addWidget(self.btn_origins)
        guard_consult_mode(self.btn_delivery, self.btn_return, self.btn_acceptance, self.btn_destination)

        action_bar.addStretch(1)
        layout.addLayout(action_bar)

        lbl_sum = QLabel("Resumo por Item")
        lbl_sum.setStyleSheet(f"font-weight: 700; color: {palette.text_primary};")
        layout.addWidget(lbl_sum)

        self.summary_table = QTableWidget(0, 7)
        self.summary_table.setTabKeyNavigation(False)
        self.summary_table.setAccessibleName("Tabela de resumo de entregas por item")
        self.summary_table.setHorizontalHeaderLabels([
            "Produto",
            "Contratado",
            "Aceito",
            "Devolvido",
            "Líquido",
            "Pendente",
            "Recusado",
        ])
        configure_responsive_table(
            self.summary_table,
            {0: 190, 1: 105, 2: 105, 3: 105, 4: 105, 5: 105, 6: 105},
            fit_content_cols=(1, 2, 3, 4, 5, 6),
            stretch_col=0,
        )
        self.summary_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.summary_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.summary_table.verticalHeader().setVisible(False)
        layout.addWidget(self.summary_table, 1)

        self.summary_note = QLabel(
            "Aceito é o que ficou com o comprador; sem aceite registrado, vale a quantidade entregue. "
            "Do estoque sai tudo o que foi levado, aceito e recusado. O recusado só volta ao estoque pelo "
            "Destino da Recusa; a devolução volta quando é registrada. "
            "Líquido é o aceito menos o devolvido."
        )
        self.summary_note.setWordWrap(True)
        self.summary_note.setStyleSheet(f"color: {palette.text_muted};")
        layout.addWidget(self.summary_note)
        self.elsewhere_note = QLabel()
        self.elsewhere_note.setWordWrap(True)
        self.elsewhere_note.setObjectName("deliveriesElsewhereNote")
        self.elsewhere_note.setStyleSheet(f"color: {palette.expense_red};")
        layout.addWidget(self.elsewhere_note)

        lbl_ev = QLabel("Histórico de Entregas e Devoluções")
        lbl_ev.setStyleSheet(f"font-weight: 700; color: {palette.text_primary};")
        layout.addWidget(lbl_ev)

        self.events_table = QTableWidget(0, 7)
        self.events_table.setTabKeyNavigation(False)
        self.events_table.setAccessibleName("Tabela de histórico de entregas e devoluções")
        self.events_table.setHorizontalHeaderLabels([
            "Data",
            "Evento",
            "Produto",
            "Quantidade",
            "Documento Ref.",
            "Aceito",
            "Recusa",
        ])
        configure_responsive_table(
            self.events_table,
            {0: 94, 1: 105, 2: 150, 3: 110, 4: 130, 5: 110, 6: 180},
            fit_content_cols=(0, 1, 3, 5),
            stretch_col=6,
        )
        self.events_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.events_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.events_table.verticalHeader().setVisible(False)
        self.events_table.itemSelectionChanged.connect(self._update_event_actions)
        layout.addWidget(self.events_table, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.btn_close = QPushButton("Fechar")
        self.btn_close.setObjectName("primaryBtn")
        self.btn_close.clicked.connect(self.accept)
        footer.addWidget(self.btn_close)
        layout.addLayout(footer)

    def refresh(self) -> None:
        self.summaries = self.delivery_service.get_delivery_summary(self.sale.id)
        self.events = self.delivery_service.list_deliveries(self.sale.id)

        self.summary_table.setRowCount(len(self.summaries))
        for row, s in enumerate(self.summaries):
            self.summary_table.setItem(
                row, 0, QTableWidgetItem(self._product_names.get(s.product_id, s.product_id))
            )
            for col, val in (
                (1, s.ordered_quantity),
                (2, s.delivered_quantity),
                (3, s.returned_quantity),
                (4, s.net_delivered_quantity),
                (5, s.pending_quantity),
                (6, s.rejected_quantity),
            ):
                it = QTableWidgetItem(_qty(val, s.unit))
                it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.summary_table.setItem(row, col, it)
        finalize_table_display(self.summary_table)
        elsewhere = {s.product_id: s for s in self.summaries if s.elsewhere_quantity}
        self.elsewhere_note.setText("\n".join(
            f"{self._product_names.get(s.product_id, s.product_id)}: {_qty(abs(s.elsewhere_quantity), s.unit)} desta "
            f"venda {'saíram' if s.elsewhere_quantity > 0 else 'voltaram'} por outra estação, ou por esta antes de uma "
            "restauração. Não aparecem na lista daqui, mas já estão descontados."
            + (f" Somando as linhas deste produto, faltam entregar {_qty(s.product_pending_quantity, s.unit)}."
               if sum(line.product_id == s.product_id for line in self.summaries) > 1 else "")
            for s in elsewhere.values()
        ))
        self.elsewhere_note.setVisible(bool(elsewhere))

        self.events_table.setRowCount(len(self.events))
        for row, ev in enumerate(self.events):
            self.events_table.setItem(row, 0, QTableWidgetItem(ev.delivery_date.strftime("%d/%m/%Y")))
            ev_it = QTableWidgetItem(
                code_labels.label(code_labels.SALE_DELIVERY_TYPE_LABELS, ev.delivery_type)
            )
            ev_it.setForeground(
                QColor(
                    palette.income_green
                    if ev.delivery_type == SaleDeliveryType.DELIVERY
                    else palette.expense_red
                )
            )
            self.events_table.setItem(row, 1, ev_it)
            self.events_table.setItem(
                row, 2, QTableWidgetItem(self._product_names.get(ev.product_id, ev.product_id))
            )
            q_it = QTableWidgetItem(_qty(ev.quantity, ev.unit))
            q_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.events_table.setItem(row, 3, q_it)
            self.events_table.setItem(row, 4, QTableWidgetItem(ev.document_reference or "-"))
            self.events_table.setItem(row, 5, QTableWidgetItem(self._accepted_text(ev)))
            self.events_table.setItem(row, 6, QTableWidgetItem(self._rejection_text(ev)))
        finalize_table_display(self.events_table)
        self._update_event_actions()

    @staticmethod
    def _accepted_text(ev: SaleDeliveryDTO) -> str:
        if ev.delivery_type != SaleDeliveryType.DELIVERY:
            return "-"
        if ev.accepted_quantity is None:
            return "Não registrado"
        return _qty(ev.accepted_quantity, ev.unit)

    @staticmethod
    def _rejection_text(ev: SaleDeliveryDTO) -> str:
        if not ev.rejected_quantity or ev.rejected_quantity <= 0:
            return "-"
        status = code_labels.label(
            code_labels.REJECTION_DESTINATION_LABELS,
            ev.rejection_destination or RejectionDestination.PENDING,
        )
        return f"{_qty(ev.rejected_quantity, ev.unit)} — {status}"

    def selected_event(self) -> SaleDeliveryDTO | None:
        rows = self.events_table.selectionModel().selectedRows() if self.events_table.selectionModel() else []
        if not rows:
            return None
        idx = rows[0].row()
        return self.events[idx] if 0 <= idx < len(self.events) else None

    def _update_event_actions(self) -> None:
        ev = self.selected_event()
        can_write = SessionContext.has_permission(Permission.SALES_WRITE)
        no_profile = "Seu perfil de acesso não permite esta ação."
        set_action_state(self.btn_delivery, can_write, no_profile)
        set_action_state(self.btn_return, can_write, no_profile)

        is_delivery = ev is not None and ev.delivery_type == SaleDeliveryType.DELIVERY
        if not can_write:
            acc_reason = no_profile
            dest_reason = no_profile
        elif ev is None:
            acc_reason = "Selecione uma entrega na tabela de histórico."
            dest_reason = "Selecione uma entrega na tabela de histórico."
        elif not is_delivery:
            acc_reason = "O aceite se aplica somente a entregas, não a devoluções."
            dest_reason = "O destino de recusa se aplica somente a entregas."
        else:
            acc_reason = (
                "Esta entrega já possui aceite registrado."
                if ev.accepted_quantity is not None
                else ""
            )
            if not (ev.rejected_quantity and ev.rejected_quantity > 0):
                dest_reason = "Esta entrega não possui quantidade recusada pendente de destino."
            elif ev.rejection_destination == RejectionDestination.DESTINED:
                dest_reason = "A quantidade recusada desta entrega já recebeu destino."
            else:
                dest_reason = ""

        if not SessionContext.has_permission(Permission.SYNC_RESOLVE_CONFLICT):
            undo_reason = "Só Gestor ou Administrador desfaz um aceite."
        elif ev is None:
            undo_reason = "Selecione uma entrega na tabela de histórico."
        else:
            undo_reason = "" if is_delivery and ev.accepted_quantity is not None else "Não há aceite para desfazer."
        set_action_state(self.btn_undo_acceptance, not undo_reason, undo_reason)
        set_action_state(self.btn_acceptance, not acc_reason, acc_reason)
        set_action_state(self.btn_destination, not dest_reason, dest_reason)

    def _open_origins_dialog(self) -> None:
        if self.automatic_contribution_service is None or self.member_service is None:
            return
        SaleItemOriginsDialog(
            self.automatic_contribution_service, self.delivery_service, self.sale,
            member_service=self.member_service, parent=self,
        ).exec()

    def _open_acceptance_dialog(self) -> None:
        ev = self.selected_event()
        if ev is None or not SessionContext.has_permission(Permission.SALES_WRITE):
            return
        if DeliveryAcceptanceDialog(self.delivery_service, ev, parent=self).exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _undo_acceptance(self) -> None:
        ev = self.selected_event()
        if ev is None or not SessionContext.has_permission(Permission.SYNC_RESOLVE_CONFLICT):
            return
        reason = ask_reason(
            self,
            "Desfazer Aceite",
            f"Entrega de {_qty(ev.quantity, ev.unit)} em {ev.delivery_date.strftime('%d/%m/%Y')}, "
            f"com {_qty(ev.accepted_quantity, ev.unit)} aceitos.\n\n"
            "O contrato deixa de contar esta entrega, e a contribuição que nasceu dela é cancelada.\n"
            "O produto continua com o comprador, e o estoque não muda.",
            action="Desfazer Aceite",
        )
        if reason is not None and try_save(
            self, self.delivery_service.undo_acceptance, ev.id, reason=reason, refused="O aceite não foi desfeito"
        ):
            refresh_after_save(self, self.refresh)

    def _open_destination_dialog(self) -> None:
        ev = self.selected_event()
        if ev is None or not SessionContext.has_permission(Permission.SALES_WRITE):
            return
        if RejectionDestinationDialog(self.delivery_service, ev, parent=self).exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _open_event_dialog(self, delivery_type: SaleDeliveryType) -> None:
        if not SessionContext.has_permission(Permission.SALES_WRITE):
            return
        active_res: list[StockReservationDTO] = []
        if delivery_type == SaleDeliveryType.DELIVERY and self.reservation_service is not None:
            try:
                active_res = self.reservation_service.list_reservations(
                    status=StockReservationStatus.ACTIVE
                )
            except Exception:
                active_res = []
        dlg = SaleDeliveryEventDialog(
            self.delivery_service,
            self.sale,
            delivery_type,
            active_reservations=active_res,
            parent=self,
            automatic_contribution_service=self.automatic_contribution_service,
            member_service=self.member_service,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
