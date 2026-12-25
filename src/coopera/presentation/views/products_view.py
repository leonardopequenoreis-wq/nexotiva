# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Visão de gestão do Catálogo de Produtos da Sociobiodiversidade."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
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

from coopera.application.dtos import ProductDTO
from coopera.application.product_service import ProductService
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import Permission
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.empty_state import EmptyState
from coopera.presentation.components.screen_feedback import (
    finish_correction,
    reads_screen,
    refresh_after_save,
    try_save,
)
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.dialogs.product_dialog import ProductDialog
from coopera.presentation.styles.palette import palette


class ProductsView(QWidget):
    """Tela de catálogo de produtos florestais, agroflorestais e extrativistas."""

    def __init__(self, product_service: ProductService, parent=None):
        super().__init__(parent)
        self.product_service = product_service
        self.current_products: list[ProductDTO] = []
        self._init_ui()
        guard_consult_mode(self.btn_new, self.btn_edit)

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(16)

        # Toolbar
        toolbar = QHBoxLayout()
        toolbar.setSpacing(12)

        self.search_input = QLineEdit()
        self.search_input.setAccessibleName("Pesquisar produtos por nome, código ou categoria")
        self.search_input.setPlaceholderText("Pesquisar produtos por nome, código ou categoria...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._on_search_changed)
        toolbar.addWidget(self.search_input, 3)

        self.active_only_check = QCheckBox("Apenas ativos")
        self.active_only_check.setAccessibleName("Filtrar apenas produtos ativos")
        self.active_only_check.setChecked(True)
        self.active_only_check.stateChanged.connect(self._on_search_changed)
        toolbar.addWidget(self.active_only_check)

        toolbar.addStretch(1)

        self.btn_new = QPushButton("+ Novo Produto")
        self.btn_new.setObjectName("primaryBtn")
        self.btn_new.clicked.connect(self.open_new_product_dialog)

        self.btn_edit = QPushButton("Editar")
        self.btn_edit.setObjectName("secondaryBtn")
        self.btn_edit.clicked.connect(self.open_edit_product_dialog)

        self.btn_refresh = QPushButton("Atualizar")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh)

        toolbar.addWidget(self.btn_new)
        toolbar.addWidget(self.btn_edit)
        toolbar.addWidget(self.btn_refresh)
        layout.addLayout(toolbar)

        # Table
        self.table = QTableWidget(0, 6)
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela do catálogo de produtos")
        self.table.setHorizontalHeaderLabels([
            "Código",
            "Nome do Produto",
            "Categoria",
            "Unidade Padrão",
            "Situação",
            "Observações",
        ])
        configure_responsive_table(
            self.table,
            {0: 84, 1: 185, 2: 145, 3: 118, 4: 82, 5: 140},
            fit_content_cols=(0, 3, 4),
            stretch_col=1,
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.doubleClicked.connect(lambda _index: self.btn_edit.click())
        self.table.itemSelectionChanged.connect(self._update_buttons_state)

        layout.addWidget(self.table, 1)

        self.empty_state = EmptyState(
            title="Nenhum produto cadastrado ainda",
            description=(
                "Cadastre os produtos da cooperativa para registrar colheitas, recebimentos, estoque e vendas."
            ),
            action_label="+ Novo Produto",
            parent=self,
        )
        self.empty_state.action_triggered.connect(self.open_new_product_dialog)
        self.empty_state.setVisible(False)
        layout.addWidget(self.empty_state, 1)

        self.status_bar = QLabel("Carregando produtos...")
        self.status_bar.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.status_bar)

    def clear_unread(self) -> None:
        self.current_products = []
        self.empty_state.setVisible(False)
        self.status_bar.setText("Produtos não carregados.")
        self._update_buttons_state()

    @reads_screen
    def _on_search_changed(self) -> None:
        q = self.search_input.text().strip()
        active = self.active_only_check.isChecked()
        self.current_products = self.product_service.search_products(q, active_only=active)
        self._populate_table()

    @reads_screen
    def refresh(self) -> None:
        self._on_search_changed()

    def _populate_table(self) -> None:
        self.table.setRowCount(0)
        for row, p in enumerate(self.current_products):
            self.table.insertRow(row)

            item_code = QTableWidgetItem(p.code or "-")
            item_name = QTableWidgetItem(p.name)
            item_cat = QTableWidgetItem(p.category)
            item_unit = QTableWidgetItem(p.default_unit)
            item_status = QTableWidgetItem(p.status_label)
            item_notes = QTableWidgetItem(p.notes or "-")

            if p.is_active:
                item_status.setForeground(QColor(palette.income_green))
            else:
                item_status.setForeground(QColor(palette.text_muted))

            item_code.setData(Qt.ItemDataRole.UserRole, p.id)
            self.table.setItem(row, 0, item_code)
            self.table.setItem(row, 1, item_name)
            item_cat.setToolTip(item_cat.text())
            item_notes.setToolTip(item_notes.text())
            self.table.setItem(row, 2, item_cat)
            self.table.setItem(row, 3, item_unit)
            self.table.setItem(row, 4, item_status)
            self.table.setItem(row, 5, item_notes)

        finalize_table_display(self.table)
        count = len(self.current_products)
        has_filter = bool(self.search_input.text().strip()) or not self.active_only_check.isChecked()
        can_write = SessionContext.has_permission(Permission.PRODUCTION_WRITE)
        self.table.setVisible(count > 0)
        self.empty_state.setVisible(count == 0)
        if count == 0:
            if has_filter:
                self.empty_state.title_label.setText("Nenhum produto encontrado para o filtro atual")
                self.empty_state.description_label.setText(
                    "Ajuste o termo de busca ou marque/desmarque 'Somente ativos' para ver outros produtos."
                )
            elif can_write:
                self.empty_state.title_label.setText("Nenhum produto cadastrado ainda")
                self.empty_state.description_label.setText(
                    "Cadastre os produtos da cooperativa para registrar colheitas, recebimentos, estoque e vendas."
                )
            else:
                self.empty_state.title_label.setText("Nenhum produto cadastrado ainda")
                self.empty_state.description_label.setText(
                    "Quando houver produtos cadastrados no catálogo, eles aparecerão aqui."
                )
            if self.empty_state.action_button is not None:
                self.empty_state.action_button.setVisible(can_write and not has_filter)
        self.status_bar.setText(
            f"Produtos encontrados: {count}" if count else ""
        )
        self._update_buttons_state()

    def _get_selected_product(self) -> ProductDTO | None:
        sel = self.table.selectionModel().selectedRows()
        if not sel:
            return None
        idx = sel[0].row()
        return self.current_products[idx] if 0 <= idx < len(self.current_products) else None

    def _update_buttons_state(self) -> None:
        has_sel = self._get_selected_product() is not None
        can_write = SessionContext.has_permission(Permission.PRODUCTION_WRITE)
        no_profile = "Seu perfil de acesso não permite esta ação."
        set_action_state(self.btn_new, can_write, no_profile)
        edit_reason = (
            no_profile
            if not can_write
            else ("" if has_sel else "Selecione um produto na tabela para editar.")
        )
        set_action_state(self.btn_edit, not edit_reason, edit_reason)

    def open_new_product_dialog(self) -> None:
        if not SessionContext.has_permission(Permission.PRODUCTION_WRITE):
            return
        dialog = ProductDialog(parent=self)
        while dialog.exec():
            dto = dialog.get_create_dto()
            if try_save(self, self.product_service.create_product, dto, refused="Erro ao Cadastrar"):
                QMessageBox.information(self, "Sucesso", f"Produto '{dto.name}' cadastrado!")
                refresh_after_save(self, self.refresh)
                break

    def open_edit_product_dialog(self) -> None:
        if not SessionContext.has_permission(Permission.PRODUCTION_WRITE):
            return
        p = self._get_selected_product()
        if not p:
            return
        dialog = ProductDialog(
            product=p,
            parent=self,
            lock_unit=self.product_service.has_operational_history(p.id),
        )
        while dialog.exec():
            dto = dialog.get_update_dto()
            saved = try_save(
                self, self.product_service.update_product, dto, refused="Erro ao Atualizar", expected_version=p.version
            )
            if saved:
                QMessageBox.information(self, "Sucesso", "Produto atualizado com sucesso!")
            if finish_correction(self, saved, self.refresh):
                break
