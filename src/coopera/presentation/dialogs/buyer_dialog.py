# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo de cadastro e edição de compradores/clientes."""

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

from coopera.application.dtos import BuyerCreateDTO, BuyerDTO, BuyerUpdateDTO
from coopera.domain.value_objects import BuyerType
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.styles.palette import palette

BUYER_TYPE_OPTIONS = [
    (BuyerType.INSTITUCIONAL, "Institucional (PAA, PNAE)"),
    (BuyerType.PUBLICO, "Público (Prefeituras, Secretarias)"),
    (BuyerType.AGROINDUSTRIA, "Agroindústria"),
    (BuyerType.DISTRIBUIDOR, "Distribuidor Regional"),
    (BuyerType.MERCADO, "Mercado / Supermercado"),
    (BuyerType.ATACADISTA, "Atacadista"),
    (BuyerType.FEIRANTE, "Feirante"),
    (BuyerType.INDUSTRIA_ALIMENTOS, "Indústria Alimentícia"),
    (BuyerType.INDUSTRIA_COSMETICOS, "Indústria de Cosméticos / Fitoterápicos"),
    (BuyerType.OUTRO_PRIVADO, "Privado / Outros"),
]


class BuyerDialog(QDialog):
    """Modal para cadastro e edição de comprador."""

    def __init__(self, buyer: BuyerDTO | None = None, parent=None):
        super().__init__(parent)
        self.buyer = buyer
        self.setWindowTitle("Editar Comprador" if buyer else "Novo Comprador")
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(14)

        title_lbl = QLabel("Ficha do Comprador" if buyer else "Cadastrar Comprador / Cliente")
        title_lbl.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.primary_dark};")
        layout.addWidget(title_lbl)

        form_layout = QFormLayout()
        form_layout.setSpacing(12)

        self.name_input = QLineEdit()
        self.name_input.setAccessibleName("Nome ou Razão Social do Comprador")
        self.name_input.setPlaceholderText("Razão Social ou Nome do Comprador...")

        self.type_combo = QComboBox()
        self.type_combo.setAccessibleName("Tipo de Comprador")
        self.type_combo.addItem("Selecione o tipo", None)
        for b_type, label in BUYER_TYPE_OPTIONS:
            self.type_combo.addItem(label, b_type)

        self.doc_input = QLineEdit()
        self.doc_input.setAccessibleName("CPF ou CNPJ do Comprador")
        self.doc_input.setPlaceholderText("CPF ou CNPJ...")

        self.phone_input = QLineEdit()
        self.phone_input.setAccessibleName("Telefone do Comprador")
        self.phone_input.setPlaceholderText("(91) 99999-9999")

        self.email_input = QLineEdit()
        self.email_input.setAccessibleName("E-mail do Comprador")
        self.email_input.setPlaceholderText("compras@empresa.com.br")

        self.address_input = QLineEdit()
        self.address_input.setAccessibleName("Endereço do Comprador")
        self.address_input.setPlaceholderText("Endereço comercial ou município...")

        self.notes_input = QTextEdit()
        self.notes_input.setAccessibleName("Observações do Comprador")
        self.notes_input.setTabChangesFocus(True)
        self.notes_input.setPlaceholderText("Condições de entrega, prazos negociados, etc.")
        self.notes_input.setMaximumHeight(70)

        form_layout.addRow("Nome / Razão Social *:", self.name_input)
        form_layout.addRow("Tipo de Comprador *:", self.type_combo)
        form_layout.addRow("CPF / CNPJ:", self.doc_input)
        form_layout.addRow("Telefone:", self.phone_input)
        form_layout.addRow("E-mail:", self.email_input)
        form_layout.addRow("Endereço:", self.address_input)
        form_layout.addRow("Observações:", self.notes_input)
        # Decisão de produto (14/12/2026): buyers ainda não possui coluna notes; ocultar sem migração.
        form_layout.setRowVisible(self.notes_input, False)

        if buyer:
            self.active_check = QCheckBox("Comprador Ativo")
            self.active_check.setAccessibleName("Comprador Ativo")
            self.active_check.setChecked(buyer.is_active)
            form_layout.addRow("", self.active_check)

        layout.addLayout(form_layout)

        # Botões
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.setObjectName("secondaryBtn")
        self.cancel_btn.setAutoDefault(False)
        self.cancel_btn.setDefault(False)
        self.cancel_btn.clicked.connect(self.reject)

        self.save_btn = QPushButton("Salvar Comprador")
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

        if buyer:
            self._fill_data(buyer)

    def _fill_data(self, buyer: BuyerDTO) -> None:
        self.name_input.setText(buyer.name)
        self.doc_input.setText(buyer.document or "")
        self.phone_input.setText(buyer.phone or "")
        self.email_input.setText(buyer.email or "")
        self.address_input.setText(buyer.address or "")
        self.notes_input.setPlainText(buyer.notes or "")

        for i in range(self.type_combo.count()):
            if self.type_combo.itemData(i) == buyer.buyer_type:
                self.type_combo.setCurrentIndex(i)
                break

    def _on_save(self) -> None:
        name = self.name_input.text().strip()
        if not name:
            QMessageBox.warning(self, "Campo Obrigatório", "O nome ou razão social do comprador é obrigatório.")
            self.name_input.setFocus()
            return
        if self.type_combo.currentData() is None:
            QMessageBox.warning(self, "Campo Obrigatório", "Escolha o tipo de comprador.")
            self.type_combo.setFocus()
            return

        self.accept()

    def get_create_dto(self) -> BuyerCreateDTO:
        return BuyerCreateDTO(
            name=self.name_input.text().strip(),
            buyer_type=BuyerType(self.type_combo.currentData()),
            document=self.doc_input.text().strip() or None,
            phone=self.phone_input.text().strip() or None,
            email=self.email_input.text().strip() or None,
            address=self.address_input.text().strip() or None,
            notes=self.notes_input.toPlainText().strip() or None,
        )

    def get_update_dto(self) -> BuyerUpdateDTO:
        assert self.buyer is not None  # noqa: S101 - estreitamento de tipo; só chamado no modo edição
        return BuyerUpdateDTO(
            id=self.buyer.id,
            name=self.name_input.text().strip(),
            buyer_type=BuyerType(self.type_combo.currentData()),
            document=self.doc_input.text().strip() or None,
            phone=self.phone_input.text().strip() or None,
            email=self.email_input.text().strip() or None,
            address=self.address_input.text().strip() or None,
            is_active=self.active_check.isChecked(),
            notes=self.notes_input.toPlainText().strip() or None,
        )
