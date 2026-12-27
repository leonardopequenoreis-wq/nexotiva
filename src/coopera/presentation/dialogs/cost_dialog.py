# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo para lançamento e edição de custos de produção."""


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

from coopera.application.dtos import (
    ProductDTO,
    ProductionCostCreateDTO,
    ProductionCostDTO,
    ProductionCostUpdateDTO,
)
from coopera.domain.value_objects import AllocationMethod, CostCategory
from coopera.presentation.components.correction import (
    REASON_MISSING,
    reason_field,
    reason_is_missing,
)
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.components.searchable_combo import (
    configure_searchable_combo,
    resolve_combo_data,
)
from coopera.presentation.components.text_limit import limit_text, show_saved_text
from coopera.presentation.styles.palette import palette
from coopera.utils.validators import parse_decimal

# Mapeamentos legíveis em pt-BR
_CATEGORY_LABELS = {
    CostCategory.INPUTS: "Insumos",
    CostCategory.PACKAGING: "Embalagens",
    CostCategory.TRANSPORT: "Transporte",
    CostCategory.LABOR: "Mão de Obra",
    CostCategory.OTHER_DIRECT: "Outros Diretos",
    CostCategory.INDIRECT: "Custo Indireto (Rateio)",
}

_ALLOCATION_LABELS = {
    AllocationMethod.DIRECT: "Direto (alocado a produto específico)",
    AllocationMethod.PROPORTIONAL: "Proporcional (rateado pela receita)",
}


class CostDialog(QDialog):
    """Modal para lançar ou editar um custo de produção."""

    def __init__(
        self,
        products: list[ProductDTO],
        cost_dto: ProductionCostDTO | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._products = products
        self._editing = cost_dto
        self.result_create: ProductionCostCreateDTO | None = None
        self.result_update: ProductionCostUpdateDTO | None = None

        title = "Editar Custo de Produção" if cost_dto else "Lançar Custo de Produção"
        self.setWindowTitle(title)
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(14)

        # Cabeçalho
        title_lbl = QLabel(title)
        title_lbl.setStyleSheet(
            f"font-size: 16px; font-weight: bold; color: {palette.primary_dark};"
        )
        layout.addWidget(title_lbl)

        # Formulário
        form = QFormLayout()
        form.setSpacing(12)

        # Categoria
        self.category_combo = QComboBox()
        self.category_combo.setAccessibleName("Categoria do Custo")
        for cat, label in _CATEGORY_LABELS.items():
            self.category_combo.addItem(label, cat)
        self.category_combo.currentIndexChanged.connect(self._on_category_changed)
        form.addRow("Categoria *:", self.category_combo)

        # Método de alocação
        self.allocation_combo = QComboBox()
        self.allocation_combo.setAccessibleName("Método de Alocação do Custo")
        for alloc, label in _ALLOCATION_LABELS.items():
            self.allocation_combo.addItem(label, alloc)
        self.allocation_combo.currentIndexChanged.connect(self._on_allocation_changed)
        form.addRow("Alocação *:", self.allocation_combo)

        # Produto (habilitado apenas para direto, com busca sem acentos)
        self.product_combo = QComboBox()
        self.product_combo.addItem("— Selecione o produto —", None)
        for p in products:
            self.product_combo.addItem(p.name, p.id)
        configure_searchable_combo(
            self.product_combo,
            placeholder="Digite para buscar produto...",
            accessible_name="Produto Associado ao Custo",
        )
        self.product_combo.setCurrentIndex(0)
        self._product_row_label = QLabel("Produto *:")
        self._product_row_label.setBuddy(self.product_combo)
        form.addRow(self._product_row_label, self.product_combo)

        # Descrição
        self.description_input = QLineEdit()
        self.description_input.setAccessibleName("Descrição do Custo")
        self.description_input.setPlaceholderText("Ex: Compra de embalagens kraft 500g")
        limit_text(self.description_input)
        form.addRow("Descrição *:", self.description_input)

        # Valor
        self.amount_input = QLineEdit()
        self.amount_input.setAccessibleName("Valor do Custo em Reais")
        self.amount_input.setPlaceholderText("Ex: 250,00")
        form.addRow("Valor (R$) *:", self.amount_input)

        # Data
        self.date_input = DateField()
        self.date_input.setAccessibleName("Data do Custo")
        self.date_input.setDate(QDate.currentDate())
        form.addRow("Data do Custo *:", self.date_input)

        # Observações
        self.notes_input = QTextEdit()
        self.notes_input.setAccessibleName("Observações do Custo")
        self.notes_input.setTabChangesFocus(True)
        self.notes_input.setPlaceholderText("Observações adicionais (opcional)")
        self.notes_input.setMaximumHeight(80)
        form.addRow("Observações:", self.notes_input)

        self.reason_input = reason_field()
        if self._editing:
            form.addRow("Motivo da correção *:", self.reason_input)

        layout.addLayout(form)

        # Botões
        btn_box = QHBoxLayout()
        btn_box.addStretch()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.setAutoDefault(False)
        btn_cancel.setDefault(False)
        btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(btn_cancel)

        label_ok = "Salvar Alterações" if cost_dto else "Lançar Custo"
        btn_ok = QPushButton(label_ok)
        btn_ok.setObjectName("primaryBtn")
        btn_ok.setAutoDefault(False)
        btn_ok.setDefault(False)
        btn_ok.clicked.connect(self._on_confirm)
        btn_box.addWidget(btn_ok)

        make_dialog_scrollable(
            self,
            layout,
            btn_box,
            preferred_width=520,
            min_width=380,
            min_height=300,
            body_margins=(24, 18, 24, 14),
            footer_margins=(24, 12, 24, 16),
        )

        # Preenche campos se editando
        if cost_dto:
            self._fill_from_dto(cost_dto)

        # Estado inicial do produto combo
        self._on_allocation_changed()

    # ------------------------------------------------------------------
    # Auxiliares de UI
    # ------------------------------------------------------------------

    def _on_category_changed(self) -> None:
        """Sugere método de alocação ao mudar categoria."""
        cat = CostCategory(self.category_combo.currentData())
        if cat == CostCategory.INDIRECT:
            idx = self.allocation_combo.findData(AllocationMethod.PROPORTIONAL)
            self.allocation_combo.setCurrentIndex(idx)
        else:
            idx = self.allocation_combo.findData(AllocationMethod.DIRECT)
            self.allocation_combo.setCurrentIndex(idx)
        self._on_allocation_changed()

    def _on_allocation_changed(self) -> None:
        """Habilita/desabilita seletor de produto conforme alocação."""
        alloc = AllocationMethod(self.allocation_combo.currentData())
        is_direct = alloc == AllocationMethod.DIRECT
        self.product_combo.setEnabled(is_direct)
        self._product_row_label.setText("Produto *:" if is_direct else "Produto:")
        if not is_direct:
            self.product_combo.setCurrentIndex(0)

    def _fill_from_dto(self, dto: ProductionCostDTO) -> None:
        idx = self.category_combo.findData(dto.category)
        if idx >= 0:
            self.category_combo.setCurrentIndex(idx)
        idx = self.allocation_combo.findData(dto.allocation_method)
        if idx >= 0:
            self.allocation_combo.setCurrentIndex(idx)
        if dto.product_id:
            idx = self.product_combo.findData(dto.product_id)
            if idx < 0:
                # Produto já inativado: continua na lista só deste custo, para ele poder ser corrigido (M4).
                self.product_combo.addItem(f"{dto.product_name or 'Produto'} (inativo)", dto.product_id)
                idx = self.product_combo.count() - 1
            self.product_combo.setCurrentIndex(idx)
        show_saved_text(self.description_input, dto.description)
        self.amount_input.setText(str(dto.amount).replace(".", ","))
        q_date = QDate(dto.cost_date.year, dto.cost_date.month, dto.cost_date.day)
        self.date_input.setDate(q_date)
        if dto.notes:
            self.notes_input.setPlainText(dto.notes)
        self._on_allocation_changed()

    # ------------------------------------------------------------------
    # Validação e resultado
    # ------------------------------------------------------------------

    def _on_confirm(self) -> None:
        """Valida os dados e armazena o DTO resultado."""
        category = CostCategory(self.category_combo.currentData())
        allocation = AllocationMethod(self.allocation_combo.currentData())
        description = self.description_input.text().strip()
        amount_raw = self.amount_input.text().strip()
        notes = self.notes_input.toPlainText().strip() or None

        # Produto
        if self.product_combo.isEnabled():
            product_id, product_matched = resolve_combo_data(self.product_combo)
        else:
            product_id, product_matched = None, True

        # Validações básicas
        if not description:
            QMessageBox.warning(self, "Campo obrigatório", "Informe a descrição do custo.")
            return
        if not amount_raw:
            QMessageBox.warning(self, "Campo obrigatório", "Informe o valor do custo.")
            return
        try:
            amount = parse_decimal(amount_raw)
        except ValueError as exc:
            QMessageBox.warning(self, "Valor inválido", str(exc))
            self.amount_input.setFocus()
            return
        if amount <= 0:
            QMessageBox.warning(self, "Valor inválido", "O valor deve ser maior que zero.")
            return
        if allocation == AllocationMethod.DIRECT and (not product_matched or not product_id):
            QMessageBox.warning(
                self,
                "Produto obrigatório",
                "Para custo direto, selecione um produto válido da lista.",
            )
            return

        if not dates_are_valid(self, self.date_input):
            return
        cost_date = self.date_input.date().toPython()

        if self._editing and reason_is_missing(self.reason_input.text()):
            QMessageBox.warning(self, "Campo obrigatório", REASON_MISSING)
            self.reason_input.setFocus()
            return

        if self._editing:
            self.result_update = ProductionCostUpdateDTO(
                id=self._editing.id,
                category=category,
                allocation_method=allocation,
                description=description,
                amount=amount,
                cost_date=cost_date,
                product_id=product_id,
                notes=notes,
            )
        else:
            self.result_create = ProductionCostCreateDTO(
                category=category,
                allocation_method=allocation,
                description=description,
                amount=amount,
                cost_date=cost_date,
                product_id=product_id,
                notes=notes,
            )
        self.accept()
