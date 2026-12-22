# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo de cadastro e edição de produtos do catálogo."""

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
    QTextEdit,
    QVBoxLayout,
)

from coopera.application.dtos import ProductCreateDTO, ProductDTO, ProductUpdateDTO
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.styles.palette import palette

CATEGORIAS_PADRAO = [
    "Agroflorestal",
    "Fruticultura / Extrativismo",
    "Produtos Não Madeireiros",
    "Óleos e Resinas",
    "Meliponicultura",
    "Viveiro / Restauração",
    "Artesanato e Fibras",
    "Outro",
]

UNIDADES_PADRAO = ["kg", "lata", "saca", "litro", "muda", "cento", "dúzia", "unidade"]


class ProductDialog(QDialog):
    """Modal para cadastro e edição de produto."""

    def __init__(self, product: ProductDTO | None = None, parent=None, *, lock_unit: bool = False):
        super().__init__(parent)
        self.product = product
        self._lock_unit = lock_unit
        self.setWindowTitle("Editar Produto" if product else "Novo Produto")
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(14)

        title_lbl = QLabel("Ficha do Produto" if product else "Cadastrar Produto")
        title_lbl.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.primary_dark};")
        layout.addWidget(title_lbl)

        form_layout = QFormLayout()
        form_layout.setSpacing(12)

        self.name_input = QLineEdit()
        self.name_input.setAccessibleName("Nome do Produto")
        self.name_input.setPlaceholderText("Ex: Farinha de Mandioca, Mel, Laranja, Castanha...")

        self.code_input = QLineEdit()
        self.code_input.setAccessibleName("Código ou Identificador do Produto")
        self.code_input.setPlaceholderText("Ex: PRD-001 (opcional)")

        self.category_combo = QComboBox()
        self.category_combo.setEditable(True)
        self.category_combo.setAccessibleName("Categoria do Produto")
        if self.category_combo.lineEdit() is not None:
            self.category_combo.lineEdit().setAccessibleName("Categoria do Produto")
        for cat in CATEGORIAS_PADRAO:
            self.category_combo.addItem(cat)

        self.unit_combo = QComboBox()
        self.unit_combo.setEditable(True)
        self.unit_combo.setAccessibleName("Unidade Padrão do Produto")
        if self.unit_combo.lineEdit() is not None:
            self.unit_combo.lineEdit().setAccessibleName("Unidade Padrão do Produto")
        for u in UNIDADES_PADRAO:
            self.unit_combo.addItem(u)

        self.active_check = QCheckBox("Produto Ativo")
        self.active_check.setAccessibleName("Produto Ativo")
        self.active_check.setChecked(True)

        self.notes_input = QTextEdit()
        self.notes_input.setAccessibleName("Observações do Produto")
        self.notes_input.setTabChangesFocus(True)
        self.notes_input.setPlaceholderText("Especificações, variedade ou observações (opcional)")
        self.notes_input.setMaximumHeight(70)

        form_layout.addRow("Nome do Produto *:", self.name_input)
        form_layout.addRow("Código / Identificador:", self.code_input)
        form_layout.addRow("Categoria:", self.category_combo)
        form_layout.addRow("Unidade Padrão *:", self.unit_combo)
        form_layout.addRow("Situação:", self.active_check)
        if product is None:
            form_layout.setRowVisible(self.active_check, False)
        form_layout.addRow("Observações:", self.notes_input)

        layout.addLayout(form_layout)

        if product:
            self._fill_data(product)
        if self._lock_unit:
            self.unit_combo.setEnabled(False)
            self.unit_combo.setToolTip(
                "A unidade padrão não pode ser alterada após existirem movimentações ou registros operacionais."
            )

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.setObjectName("secondaryBtn")
        self.cancel_btn.setAutoDefault(False)
        self.cancel_btn.setDefault(False)
        self.cancel_btn.clicked.connect(self.reject)

        self.save_btn = QPushButton("Salvar Produto")
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._on_save)

        btn_layout.addWidget(self.cancel_btn)
        btn_layout.addWidget(self.save_btn)

        make_dialog_scrollable(
            self,
            layout,
            btn_layout,
            preferred_width=470,
            min_width=360,
            min_height=280,
            body_margins=(24, 18, 24, 14),
            footer_margins=(24, 12, 24, 16),
        )

    def _fill_data(self, p: ProductDTO) -> None:
        self.name_input.setText(p.name)
        if p.code:
            self.code_input.setText(p.code)
        idx_cat = self.category_combo.findText(p.category)
        if idx_cat >= 0:
            self.category_combo.setCurrentIndex(idx_cat)
        else:
            self.category_combo.setEditText(p.category)

        idx_u = self.unit_combo.findText(p.default_unit)
        if idx_u >= 0:
            self.unit_combo.setCurrentIndex(idx_u)
        else:
            self.unit_combo.setEditText(p.default_unit)

        self.active_check.setChecked(p.is_active)
        if p.notes:
            self.notes_input.setPlainText(p.notes)

    def _on_save(self) -> None:
        name = self.name_input.text().strip()
        if not name:
            QMessageBox.warning(self, "Atenção", "O nome do produto é obrigatório.")
            self.name_input.setFocus()
            return
        unit = self.unit_combo.currentText().strip()
        if not unit:
            QMessageBox.warning(self, "Atenção", "A unidade de medida é obrigatória.")
            self.unit_combo.setFocus()
            return

        self.accept()

    def get_create_dto(self) -> ProductCreateDTO:
        return ProductCreateDTO(
            name=self.name_input.text().strip(),
            code=self.code_input.text().strip() or None,
            category=self.category_combo.currentText().strip(),
            default_unit=self.unit_combo.currentText().strip().lower(),
            notes=self.notes_input.toPlainText().strip() or None,
        )

    def get_update_dto(self) -> ProductUpdateDTO:
        if not self.product:
            raise ValueError("Produto não informado para atualização.")
        return ProductUpdateDTO(
            id=self.product.id,
            name=self.name_input.text().strip(),
            code=self.code_input.text().strip() or None,
            category=self.category_combo.currentText().strip(),
            default_unit=self.unit_combo.currentText().strip().lower(),
            is_active=self.active_check.isChecked(),
            notes=self.notes_input.toPlainText().strip() or None,
        )
