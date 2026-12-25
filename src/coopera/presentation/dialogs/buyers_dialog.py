# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Lista de compradores, para cadastrar, corrigir e inativar (R32)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from coopera.application.buyer_service import BuyerService
from coopera.application.dtos import BuyerDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import Permission
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.responsive_layout import install_responsive_dialog_fit
from coopera.presentation.components.screen_feedback import (
    finish_correction,
    load_screen,
    refresh_after_save,
    try_save,
)
from coopera.presentation.dialogs.buyer_dialog import BuyerDialog
from coopera.utils.formatting import format_document

_COLUMNS = ("Nome", "Tipo", "CPF / CNPJ", "Telefone", "Situação")


class BuyersDialog(QDialog):
    """Compradores ativos e inativos. Nada é apagado: quem sai fica inativo, com as vendas dele."""

    def __init__(self, buyer_service: BuyerService, parent=None):
        super().__init__(parent)
        self.buyer_service = buyer_service
        self.buyers: list[BuyerDTO] = []
        self.setWindowTitle("Compradores")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        hint = QLabel("Selecione um comprador para corrigir os dados ou mudar a situação dele.")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setAccessibleName("Tabela de compradores")
        self.table.setHorizontalHeaderLabels(_COLUMNS)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setTabKeyNavigation(False)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update_actions)
        self.table.doubleClicked.connect(lambda _index: self._edit())
        layout.addWidget(self.table, 1)

        bar = QHBoxLayout()
        self.btn_new = self._button("Novo comprador", self._new, "primaryBtn")
        self.btn_edit = self._button("Editar", self._edit)
        self.btn_toggle = self._button("Inativar", self._toggle)
        close = self._button("Fechar", self.accept)
        for button in (self.btn_new, self.btn_edit, self.btn_toggle):
            bar.addWidget(button)
        guard_consult_mode(self.btn_new, self.btn_edit, self.btn_toggle)
        bar.addStretch(1)
        bar.addWidget(close)
        layout.addLayout(bar)
        install_responsive_dialog_fit(self, preferred_width=760, min_width=520, min_height=360)
        self.refresh()

    @staticmethod
    def _button(text: str, action, name: str = "secondaryBtn") -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.setAutoDefault(False)
        button.clicked.connect(lambda _checked=False: action())
        return button

    def selected(self) -> BuyerDTO | None:
        rows = self.table.selectionModel().selectedRows()
        return self.buyers[rows[0].row()] if rows else None

    def refresh(self, keep: str | None = None) -> bool:
        """Recarrega a lista; se não conseguir ler, esvazia a tabela e avisa na própria janela."""
        return load_screen(self, lambda: self._load(keep))

    def _load(self, keep: str | None) -> None:
        self.buyers = self.buyer_service.list_buyers(include_inactive=True)
        self.table.clearSelection()
        self.table.setRowCount(len(self.buyers))
        for row, buyer in enumerate(self.buyers):
            values = (
                buyer.name, buyer.type_label, format_document(buyer.document) or "-", buyer.phone or "-",
                "Ativo" if buyer.is_active else "Inativo",
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                if not buyer.is_active:
                    cell.setForeground(Qt.GlobalColor.darkGray)
                self.table.setItem(row, column, cell)
            if buyer.id == keep:
                self.table.selectRow(row)
        self._update_actions()

    def _update_actions(self) -> None:
        can_write, buyer = SessionContext.has_permission(Permission.SALES_WRITE), self.selected()
        no_profile = "Seu perfil de acesso não permite alterar compradores."
        set_action_state(self.btn_new, can_write, no_profile)
        reason = no_profile if not can_write else "Selecione um comprador na tabela."
        for button in (self.btn_edit, self.btn_toggle):
            set_action_state(button, can_write and buyer is not None, reason)
        self.btn_toggle.setText("Reativar" if buyer is not None and not buyer.is_active else "Inativar")

    def _new(self) -> None:
        dialog = BuyerDialog(parent=self)
        while dialog.exec() == QDialog.DialogCode.Accepted:
            if try_save(self, lambda: self.buyer_service.create_buyer(dialog.get_create_dto()), refused="Aviso"):
                refresh_after_save(self, self.refresh)
                return

    def _edit(self) -> None:
        buyer = self.selected()
        if buyer is None or not self.btn_edit.isEnabled():
            return
        dialog = BuyerDialog(buyer, parent=self)
        while dialog.exec() == QDialog.DialogCode.Accepted:
            saved = try_save(
                self,
                lambda: self.buyer_service.update_buyer(dialog.get_update_dto(), expected_version=buyer.version),
                refused="Aviso",
            )
            if finish_correction(self, saved, lambda: self.refresh(keep=buyer.id)):
                return

    def _toggle(self) -> None:
        buyer = self.selected()
        if buyer is None:
            return
        if buyer.is_active:
            answer = QMessageBox.question(
                self,
                "Inativar comprador",
                f"Deseja inativar '{buyer.name}'?\n\nEle deixa de aparecer em novas vendas. As vendas, os contratos e "
                "os valores a receber dele continuam guardados.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            change = self.buyer_service.deactivate_buyer
        else:
            change = self.buyer_service.activate_buyer
        saved = try_save(self, change, buyer.id, refused="Aviso", expected_version=buyer.version)
        finish_correction(self, saved, lambda: self.refresh(keep=buyer.id))
