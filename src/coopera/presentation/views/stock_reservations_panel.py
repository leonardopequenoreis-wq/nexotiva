# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Painel de Reservas de Estoque Físico (I3 — F14)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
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
from coopera.application.buyer_service import BuyerService
from coopera.application.dtos import (
    BuyerDTO,
    ProductDTO,
    StockReservationCreateDTO,
    StockReservationDTO,
)
from coopera.application.product_service import ProductService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.application.stock_reservation_service import StockReservationService
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import Permission, StockReservationStatus
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.empty_state import EmptyState
from coopera.presentation.components.responsive_layout import (
    keep_rows_visible,
    make_dialog_scrollable,
)
from coopera.presentation.components.screen_feedback import reads_screen, report_failure
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_count, format_quantity, plural
from coopera.utils.validators import parse_quantity


class StockReservationDialog(QDialog):
    """Diálogo para criar reserva sobre saldo próprio livre."""

    def __init__(
        self,
        reservation_service: StockReservationService,
        products: list[ProductDTO],
        buyers: list[BuyerDTO],
        parent=None,
    ):
        super().__init__(parent)
        self.reservation_service = reservation_service
        self.products = products
        self.buyers = buyers
        self.created_reservation: StockReservationDTO | None = None
        self.setWindowTitle("Nova Reserva de Estoque")
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(8)

        self.product_combo = QComboBox()
        self.product_combo.setAccessibleName("Produto a reservar")
        for p in self.products:
            self.product_combo.addItem(f"{p.name} ({p.default_unit})", p)
        form.addRow("Produto*:", self.product_combo)

        self.qty_input = QLineEdit()
        self.qty_input.setAccessibleName("Quantidade a reservar")
        self.qty_input.setPlaceholderText("Ex.: 30,000")
        form.addRow("Quantidade*:", self.qty_input)

        self.buyer_combo = QComboBox()
        self.buyer_combo.setAccessibleName("Comprador vinculado à reserva")
        self.buyer_combo.addItem("Sem comprador vinculado", None)
        for b in self.buyers:
            self.buyer_combo.addItem(b.name, b.id)
        form.addRow("Comprador:", self.buyer_combo)

        self.ref_input = QLineEdit("CONTRATO")
        self.ref_input.setAccessibleName("Tipo de referência da reserva")
        form.addRow("Referência:", self.ref_input)

        self.has_exp_check = QCheckBox("Definir data de validade")
        self.has_exp_check.setAccessibleName("Definir data de validade da reserva")
        self.has_exp_check.toggled.connect(lambda c: self.exp_date.setEnabled(c))
        form.addRow("", self.has_exp_check)

        self.exp_date = DateField(QDate.currentDate().addDays(15))
        self.exp_date.setEnabled(False)
        self.exp_date.setAccessibleName("Data de validade da reserva")
        form.addRow("Validade:", self.exp_date)

        self.notes_input = QLineEdit()
        self.notes_input.setAccessibleName("Observações da reserva")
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

        self.btn_save = QPushButton("Criar Reserva")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setAutoDefault(False)
        self.btn_save.setDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        btn_bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            btn_bar,
            preferred_width=470,
            min_width=380,
            min_height=280,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )

    def _on_save(self) -> None:
        prod = self.product_combo.currentData()
        if not isinstance(prod, ProductDTO):
            QMessageBox.warning(self, "Dados Incompletos", "Selecione um produto ativo.")
            return
        qty_txt = self.qty_input.text().strip()
        if not qty_txt:
            QMessageBox.warning(
                self,
                "Quantidade Obrigatória",
                "Informe a quantidade a reservar (ex.: 30,000).",
            )
            self.qty_input.setFocus()
            return
        try:
            qty = parse_quantity(qty_txt)
            if qty <= Decimal("0.000"):
                raise ValueError("A quantidade não pode ser zero nem negativa.")
        except ValueError as exc:
            QMessageBox.warning(
                self,
                "Quantidade Inválida",
                f"{exc}\n\nInforme uma quantidade válida maior que zero (ex.: 30,000).",
            )
            self.qty_input.setFocus()
            return

        if not dates_are_valid(self, self.exp_date):
            return

        watch = SaveWatch()
        try:
            exp = None
            if self.has_exp_check.isChecked():
                qd = self.exp_date.date()
                exp = date(qd.year(), qd.month(), qd.day())
            dto = StockReservationCreateDTO(
                command_id=f"ui-res-{uuid4()}",
                product_id=prod.id,
                quantity=qty,
                unit=prod.default_unit,
                reference_type=self.ref_input.text().strip() or "CONTRATO",
                buyer_id=self.buyer_combo.currentData(),
                expires_on=exp,
                notes=self.notes_input.text().strip() or None,
            )
            self.created_reservation = self.reservation_service.create_reservation(dto)
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class StockReservationsPanel(QWidget):
    """Aba de Reservas de Estoque no módulo de Estoque."""

    def __init__(
        self,
        reservation_service: StockReservationService,
        product_service: ProductService,
        buyer_service: BuyerService | None = None,
        on_stock_changed=None,
        parent=None,
    ):
        super().__init__(parent)
        self.reservation_service = reservation_service
        self.product_service = product_service
        self.buyer_service = buyer_service
        self._on_stock_changed = on_stock_changed
        self.current_rows: list[StockReservationDTO] = []
        self._product_labels: dict[str, str] = {}
        self._buyer_labels: dict[str, str] = {}
        self._init_ui()
        guard_consult_mode(self.btn_new_res)

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        action_bar = QHBoxLayout()
        action_bar.setSpacing(8)

        self.btn_new_res = QPushButton("+ Nova Reserva")
        self.btn_new_res.setObjectName("primaryBtn")
        self.btn_new_res.setAccessibleName("Criar nova reserva de estoque")
        self.btn_new_res.clicked.connect(self.open_new_dialog)
        action_bar.addWidget(self.btn_new_res)

        self.btn_release = QPushButton("Liberar Reserva")
        self.btn_release.setObjectName("secondaryBtn")
        self.btn_release.setAccessibleName("Liberar reserva de estoque selecionada")
        self.btn_release.setEnabled(False)
        self.btn_release.clicked.connect(self.release_selected)
        action_bar.addWidget(self.btn_release)

        action_bar.addStretch(1)

        self.btn_refresh = QPushButton("Atualizar")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh)
        action_bar.addWidget(self.btn_refresh)
        layout.addLayout(action_bar)

        self.table = QTableWidget(0, 6)
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de reservas de estoque")
        self.table.setHorizontalHeaderLabels([
            "Produto",
            "Quantidade",
            "Referência",
            "Comprador",
            "Validade",
            "Situação",
        ])
        configure_responsive_table(
            self.table,
            {0: 145, 1: 96, 2: 112, 3: 135, 4: 86, 5: 90},
            fit_content_cols=(1, 4, 5),
            stretch_col=0,
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_actions)
        keep_rows_visible(self.table, 4)
        layout.addWidget(self.table, 1)

        self.empty_state = EmptyState(
            title="Nenhuma reserva de estoque registrada",
            description=(
                "Reserve lotes do estoque próprio para pedidos ou contratos antes da entrega."
            ),
            action_label="+ Nova Reserva",
            parent=self,
        )
        self.empty_state.action_triggered.connect(self.open_new_dialog)
        self.empty_state.setVisible(False)
        layout.addWidget(self.empty_state, 1)

        self.status_bar = QLabel("Nenhuma reserva carregada.")
        self.status_bar.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.status_bar)

    def _can_write(self) -> bool:
        return SessionContext.has_any_permission(Permission.INVENTORY_WRITE, Permission.SALES_WRITE)

    def _selected_res(self) -> StockReservationDTO | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        it = self.table.item(row, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def _update_actions(self) -> None:
        can_w = self._can_write()
        no_profile = "Seu perfil de acesso não permite esta ação."
        set_action_state(self.btn_new_res, can_w, no_profile)
        sel = self._selected_res()
        if not can_w:
            rel_reason = no_profile
        elif sel is None:
            rel_reason = "Selecione uma reserva na tabela para liberar."
        elif sel.status == StockReservationStatus.EXPIRED:
            rel_reason = "Esta reserva venceu e já liberou o estoque."
        elif sel.status != StockReservationStatus.ACTIVE:
            rel_reason = "Somente reservas ativas podem ser liberadas."
        else:
            rel_reason = ""
        set_action_state(self.btn_release, not rel_reason, rel_reason)

    def _clear_data(self, status_text: str = "Nenhuma reserva carregada.") -> None:
        self.current_rows = []
        self._product_labels = {}
        self._buyer_labels = {}
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.table.setVisible(False)
        self.empty_state.title_label.setText("Nenhuma reserva de estoque disponível")
        self.empty_state.description_label.setText(status_text)
        if self.empty_state.action_button is not None:
            self.empty_state.action_button.setVisible(False)
        self.empty_state.setVisible(True)
        self.status_bar.setText(status_text)
        self._update_actions()

    def reset_session(self) -> None:
        """Limpa tabela, seleções e caches de compradores ao encerrar ou trocar sessão."""
        self._clear_data("Nenhuma reserva carregada.")

    def clear_unread(self) -> None:
        self._clear_data("Não foi possível carregar as reservas de estoque no momento.")
        self.empty_state.setVisible(False)

    @reads_screen
    def refresh(self) -> None:
        if not SessionContext.has_any_permission(Permission.INVENTORY_READ, Permission.SALES_READ):
            self._clear_data("Seu perfil de acesso não permite consultar reservas de estoque.")
            return
        can_read_sales = SessionContext.has_permission(Permission.SALES_READ)
        try:
            self._product_labels = {
                p.id: p.name for p in self.product_service.list_products(include_inactive=True)
            }
            if self.buyer_service is not None and can_read_sales:
                self._buyer_labels = {
                    b.id: b.name for b in self.buyer_service.list_buyers(include_inactive=True)
                }
            else:
                self._buyer_labels = {}
            self.current_rows = self.reservation_service.list_reservations()
        except CooperaDomainError:
            self._clear_data("Seu perfil de acesso não permite consultar estas reservas.")
            return

        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(self.current_rows))
            for row, r in enumerate(self.current_rows):
                p_it = QTableWidgetItem(self._product_labels.get(r.product_id, r.product_id))
                p_it.setData(Qt.ItemDataRole.UserRole, r)
                q_it = QTableWidgetItem(format_quantity(r.quantity, r.unit))
                q_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                ref_it = QTableWidgetItem(r.reference_type)
                if not r.buyer_id:
                    buyer_label = "-"
                elif can_read_sales:
                    buyer_label = self._buyer_labels.get(r.buyer_id, "-")
                else:
                    buyer_label = "Restrito"
                b_it = QTableWidgetItem(buyer_label)
                exp_it = QTableWidgetItem(r.expires_on.strftime("%d/%m/%Y") if r.expires_on else "Sem prazo")
                st_it = QTableWidgetItem(
                    code_labels.label(code_labels.STOCK_RESERVATION_STATUS_LABELS, r.status)
                )
                if r.status == StockReservationStatus.ACTIVE:
                    st_it.setForeground(QColor(palette.income_green))
                else:
                    st_it.setForeground(QColor(palette.text_muted))
                self.table.setItem(row, 0, p_it)
                self.table.setItem(row, 1, q_it)
                self.table.setItem(row, 2, ref_it)
                self.table.setItem(row, 3, b_it)
                self.table.setItem(row, 4, exp_it)
                self.table.setItem(row, 5, st_it)
        finally:
            self.table.setUpdatesEnabled(True)
            finalize_table_display(self.table)

        n = len(self.current_rows)
        can_write = self._can_write()
        self.table.setVisible(n > 0)
        self.empty_state.setVisible(n == 0)
        if n == 0:
            self.empty_state.title_label.setText("Nenhuma reserva de estoque registrada")
            if can_write:
                self.empty_state.description_label.setText(
                    "Reserve lotes do estoque próprio para pedidos ou contratos antes da entrega."
                )
            else:
                self.empty_state.description_label.setText(
                    "Quando houver reservas de estoque registradas, elas aparecerão aqui."
                )
            if self.empty_state.action_button is not None:
                self.empty_state.action_button.setVisible(can_write)
        self.status_bar.setText(f"{format_count(n)} {plural(n, 'reserva registrada', 'reservas registradas')}.")
        self._update_actions()

    def open_new_dialog(self) -> None:
        if not self._can_write():
            return
        products = self.product_service.list_products(include_inactive=False)
        buyers = (
            self.buyer_service.list_buyers(include_inactive=False)
            if self.buyer_service is not None and SessionContext.has_permission(Permission.SALES_READ)
            else []
        )
        if not products:
            QMessageBox.information(
                self,
                "Sem Produtos Ativos",
                "Cadastre ao menos um produto ativo antes de criar uma reserva.",
            )
            return
        dlg = StockReservationDialog(self.reservation_service, products, buyers, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
            if callable(self._on_stock_changed):
                self._on_stock_changed()

    def release_selected(self) -> None:
        sel = self._selected_res()
        if sel is None or not self._can_write():
            return
        reason, ok = QInputDialog.getText(
            self,
            "Liberar Reserva de Estoque",
            "Motivo da liberação (opcional):",
        )
        if not ok:
            return
        watch = SaveWatch()
        try:
            self.reservation_service.release_reservation(sel.id, reason=reason.strip())
            self.refresh()
            if callable(self._on_stock_changed):
                self._on_stock_changed()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            report_failure(self, watch)
