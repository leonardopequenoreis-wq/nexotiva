# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo para registro avulso de movimentação de estoque (perdas, quebras e ajustes)."""

from decimal import Decimal

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from coopera.application.dtos import InventoryMovementCreateDTO, ProductDTO
from coopera.domain.value_objects import MovementType
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.styles.palette import palette
from coopera.utils.validators import parse_decimal, parse_quantity

MOVEMENT_OPTIONS = [
    (MovementType.EXIT_LOSS, "Perda / Quebra / Deterioração"),
    (MovementType.EXIT_INVENTORY_ADJUSTMENT, "Ajuste de Estoque (Saída / Falta)"),
    (MovementType.ENTRY_INVENTORY_ADJUSTMENT, "Ajuste de Estoque (Entrada / Sobra)"),
    (MovementType.ENTRY_PRODUCTION, "Entrada Direta de Produção"),
]


class InventoryDialog(QDialog):
    """Modal para registrar ajuste físico, perda ou quebra de produto em estoque."""

    def __init__(self, products: list[ProductDTO], parent=None):
        super().__init__(parent)
        self.products = products
        self.setWindowTitle("Movimentação / Ajuste de Estoque")
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(14)

        title_lbl = QLabel("Apontamento de Estoque Físico")
        title_lbl.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.primary_dark};")
        layout.addWidget(title_lbl)

        form_layout = QFormLayout()
        form_layout.setSpacing(12)

        # Produto
        self.prod_combo = QComboBox()
        self.prod_combo.setAccessibleName("Produto para Movimentação de Estoque")
        for p in self.products:
            self.prod_combo.addItem(f"{p.name} ({p.default_unit})", p)
        self.prod_combo.currentIndexChanged.connect(self._on_product_changed)
        form_layout.addRow("Produto *:", self.prod_combo)

        # Tipo de Movimento
        self.type_combo = QComboBox()
        self.type_combo.setAccessibleName("Tipo de Operação de Estoque")
        # Sem tipo escolhido de antemão: um Enter na quantidade gravava "Perda" sem querer (J-E18).
        self.type_combo.addItem("Selecione o tipo de operação", None)
        for m_type, label in MOVEMENT_OPTIONS:
            self.type_combo.addItem(label, m_type)
        form_layout.addRow("Tipo de Operação *:", self.type_combo)

        # Data: sem ela o estoque inicial entrava com a data de hoje, depois das vendas já lançadas
        self.date_input = DateField()
        self.date_input.setAccessibleName("Data da Movimentação")
        self.date_input.setDate(QDate.currentDate())
        self.date_input.setToolTip(
            "Dia em que aconteceu. No estoque inicial, use uma data anterior à primeira venda lançada."
        )
        form_layout.addRow("Data *:", self.date_input)

        # Quantidade
        qty_layout = QHBoxLayout()
        self.qty_input = QLineEdit()
        self.qty_input.setAccessibleName("Quantidade da Movimentação")
        self.qty_input.setPlaceholderText("Ex: 10,500 (use vírgula para decimais)")
        self.qty_input.setToolTip("Use vírgula para casas decimais (até 3 casas, ex.: 0,125).")
        self.unit_label = QLabel("kg")
        self.unit_label.setStyleSheet(f"color: {palette.text_muted}; font-weight: 600;")
        qty_layout.addWidget(self.qty_input)
        qty_layout.addWidget(self.unit_label)
        form_layout.addRow("Quantidade *:", qty_layout)

        # Custo Unitário Opcional
        self.cost_input = QLineEdit()
        self.cost_input.setAccessibleName("Custo por unidade em reais")
        self.cost_input.setPlaceholderText("Ex: 12,00 (opcional)")
        form_layout.addRow("Custo por unidade (R$):", self.cost_input)

        # Motivo / Observações
        self.notes_input = QTextEdit()
        self.notes_input.setAccessibleName("Motivo ou Detalhes da Movimentação")
        self.notes_input.setTabChangesFocus(True)
        self.notes_input.setPlaceholderText("Motivo da perda, conferência de inventário físico, etc.")
        self.notes_input.setMaximumHeight(70)
        form_layout.addRow("Motivo / Detalhes:", self.notes_input)

        layout.addLayout(form_layout)

        # Botões
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.setObjectName("secondaryBtn")
        self.cancel_btn.setAutoDefault(False)
        self.cancel_btn.setDefault(False)
        self.cancel_btn.clicked.connect(self.reject)

        self.save_btn = QPushButton("Salvar Movimentação")
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._on_save)

        btn_layout.addWidget(self.cancel_btn)
        btn_layout.addWidget(self.save_btn)

        make_dialog_scrollable(
            self,
            layout,
            btn_layout,
            preferred_width=500,
            min_width=380,
            min_height=280,
            body_margins=(24, 18, 24, 14),
            footer_margins=(24, 12, 24, 16),
        )

        self._on_product_changed()

    def _on_product_changed(self) -> None:
        p: ProductDTO | None = self.prod_combo.currentData()
        if p:
            self.unit_label.setText(p.default_unit)

    def _on_save(self) -> None:
        if not self.prod_combo.currentData():
            QMessageBox.warning(self, "Aviso", "Selecione um produto.")
            return

        if self.type_combo.currentData() is None:
            QMessageBox.warning(self, "Aviso", "Selecione o tipo de operação: perda, ajuste ou entrada.")
            self.type_combo.setFocus()
            return

        try:
            qty = parse_quantity(self.qty_input.text())
            if qty <= Decimal("0.000"):
                raise ValueError("A quantidade não pode ser zero nem negativa.")
        except ValueError as exc:
            QMessageBox.warning(
                self, "Entrada Inválida", f"{exc}\n\nInforme uma quantidade válida maior que zero."
            )
            self.qty_input.setFocus()
            return

        cost_txt = self.cost_input.text().strip()
        if cost_txt:
            try:
                cost = parse_decimal(cost_txt)
                if cost < Decimal("0.00"):
                    raise ValueError("O custo não pode ser negativo.")
            except ValueError as exc:
                QMessageBox.warning(
                    self,
                    "Entrada Inválida",
                    f"{exc}\n\nInforme um custo por unidade válido maior ou igual a zero (ex.: 12,00) ou deixe o campo em branco.",
                )
                self.cost_input.setFocus()
                return

        if not dates_are_valid(self, self.date_input):
            return

        self.accept()

    def get_create_dto(self) -> InventoryMovementCreateDTO:
        p: ProductDTO = self.prod_combo.currentData()
        cost_txt = self.cost_input.text().strip()
        cost = parse_decimal(cost_txt) if cost_txt else None

        return InventoryMovementCreateDTO(
            product_id=p.id,
            movement_type=MovementType(self.type_combo.currentData()),
            quantity=parse_quantity(self.qty_input.text()),
            unit=p.default_unit,
            unit_cost=cost,
            movement_date=self.date_input.date().toPython(),
            notes=self.notes_input.toPlainText().strip() or None,
        )
