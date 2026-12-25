# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Conferência em lote da unidade de movimentos anteriores à revisão 010."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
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
    QVBoxLayout,
)

from coopera.application.dtos import LegacyUnitPendingDTO
from coopera.application.inventory_service import InventoryService
from coopera.application.save_watch import SaveWatch
from coopera.domain.exceptions import CooperaDomainError
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.responsive_layout import install_responsive_dialog_fit
from coopera.presentation.components.screen_feedback import (
    reads_screen,
    refresh_after_save,
    report_failure,
)
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.utils.formatting import format_count, plural


def _local_day(value) -> str:
    return value.astimezone().strftime("%d/%m/%Y") if value.tzinfo else value.strftime("%d/%m/%Y")


class LegacyUnitDialog(QDialog):
    """Lista produtos com histórico sem unidade e confirma um produto por vez."""

    def __init__(self, service: InventoryService, parent=None):
        super().__init__(parent)
        self.service = service
        self.pending: list[LegacyUnitPendingDTO] = []
        self.regularized = 0
        self.setWindowTitle("Unidade do histórico de estoque")
        self.resize(760, 520)
        layout = QVBoxLayout(self)
        intro = QLabel(
            "Os registros abaixo foram gravados antes de o sistema guardar a unidade de cada "
            "movimento. Enquanto houver saídas sem unidade, o produto não pode ter novas saídas. "
            "Confira em documento (livro de estoque, romaneios ou notas) e confirme a unidade de "
            "cada produto."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.table = QTableWidget(0, 4)
        self.table.verticalHeader().setVisible(False)
        self.table.setAccessibleName("Produtos com histórico sem unidade")
        self.table.setHorizontalHeaderLabels(
            ["Produto", "Unidade do cadastro", "Registros sem unidade", "Período de registro"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        # Títulos nunca cortados; as colunas se ajustam ao conteúdo e a do produto
        # ocupa a sobra de espaço.
        configure_responsive_table(
            self.table,
            {0: 180, 1: 100, 2: 100, 3: 170},
            fit_content_cols=(0, 1, 2, 3),
            stretch_col=0,
        )
        self.table.itemSelectionChanged.connect(self._selection_changed)
        layout.addWidget(self.table)

        form = QFormLayout()
        self.unit = QComboBox()
        self.unit.setAccessibleName("Unidade confirmada")
        form.addRow("Unidade confirmada", self.unit)
        self.evidence = QLineEdit()
        self.evidence.setMaxLength(500)
        self.evidence.setAccessibleName("Documento ou evidência consultada")
        self.evidence.setPlaceholderText("Ex.: Livro de estoque 2025, folhas 1 a 40")
        form.addRow("Documento ou evidência", self.evidence)
        self.confirmed = QCheckBox()
        self.confirmed.setAccessibleName("Confirmação da conferência")
        form.addRow("", self.confirmed)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.close_button = QPushButton("Fechar")
        self.close_button.setAutoDefault(False)
        self.close_button.clicked.connect(self.accept)
        self.apply_button = QPushButton("Regularizar produto")
        self.apply_button.setAutoDefault(False)
        self.apply_button.clicked.connect(self._apply)
        buttons.addWidget(self.close_button)
        buttons.addWidget(self.apply_button)
        layout.addLayout(buttons)
        guard_consult_mode(self.apply_button)
        self.confirmed.toggled.connect(self._update_actions)
        self.evidence.textChanged.connect(self._update_actions)
        self.unit.currentIndexChanged.connect(self._update_actions)
        self.load()
        install_responsive_dialog_fit(
            self,
            preferred_width=760,
            preferred_height=520,
            min_width=500,
            min_height=360,
        )

    def load(self) -> None:
        self.pending = self.service.legacy_unit_report()
        self.table.setRowCount(len(self.pending))
        for row, item in enumerate(self.pending):
            period = f"{_local_day(item.first_recorded_at)} a {_local_day(item.last_recorded_at)}"
            for column, value in enumerate(
                (item.product_name, item.product_unit, str(item.movement_count), period)
            ):
                cell = QTableWidgetItem(value)
                if column == 2:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row, column, cell)
        finalize_table_display(self.table)
        self.table.clearSelection()
        self._selection_changed()

    def clear_unread(self) -> None:
        """Leitura que falhou: sem lista antiga na tela, não há como confirmar um produto pela contagem velha."""
        self.pending = []
        self.table.setRowCount(0)
        self._selection_changed()

    @reads_screen
    def reload(self) -> None:
        self.load()

    def _selected(self) -> LegacyUnitPendingDTO | None:
        rows = self.table.selectionModel().selectedRows()
        return self.pending[rows[0].row()] if rows else None

    def _selection_changed(self) -> None:
        item = self._selected()
        self.unit.clear()
        self.confirmed.setChecked(False)
        if item is None:
            self.confirmed.setText("Selecione um produto na lista.")
        else:
            # A unidade não vem pré-selecionada: o operador escolhe o que o documento mostra.
            self.unit.addItem("Selecione a unidade do documento", None)
            for unit in item.accepted_units:
                self.unit.addItem(unit, unit)
            self.confirmed.setText(
                f"Conferi que os {format_count(item.movement_count)} registros de {item.product_name} "
                "estão na unidade escolhida."
            )
        self._update_actions()

    def _update_actions(self) -> None:
        set_action_state(
            self.apply_button,
            bool(
                self._selected()
                and self.unit.currentData()
                and self.evidence.text().strip()
                and self.confirmed.isChecked()
            ),
        )

    def _apply(self) -> None:
        item = self._selected()
        if item is None or not self.apply_button.isEnabled():
            return
        watch = SaveWatch()
        try:
            count = self.service.regularize_legacy_units_for_product(
                item.product_id,
                self.unit.currentData(),
                self.evidence.text(),
                expected_count=item.movement_count,
            )
        except CooperaDomainError as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            self.reload()
            return
        except Exception:
            report_failure(self, watch)
            return
        self.regularized += count
        QMessageBox.information(
            self,
            self.windowTitle(),
            self.regularized_text(count, item.product_name, self.unit.currentData()),
        )
        refresh_after_save(self, self.reload)

    @staticmethod
    def regularized_text(count: int, product_name: str, unit: str) -> str:
        """Confirmação da regularização, concordando com o número de registros."""
        what = plural(count, "registro", "registros")
        done = plural(count, "regularizado", "regularizados")
        return f"{count} {what} de {product_name} {done} em {unit}."
