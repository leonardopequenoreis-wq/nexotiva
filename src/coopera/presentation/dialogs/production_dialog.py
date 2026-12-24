# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo para apontamento das colheitas dos cooperados (não movimenta estoque; Inc 223)."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from PySide6.QtCore import QDate, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QCompleter,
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
    MemberDTO,
    ProductDTO,
    ProductionRecordCreateDTO,
    ProductionRecordDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.calculations import calculate_line_amount
from coopera.domain.value_objects import Permission
from coopera.presentation.components.correction import (
    REASON_MISSING,
    reason_field,
    reason_is_missing,
)
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_currency, format_quantity
from coopera.utils.validators import fold_search_text, parse_decimal, parse_quantity


def _money_text(value: Decimal | None) -> str:
    return "" if value is None else format_currency(value).removeprefix("R$ ")


class _AccentInsensitiveMemberProxyModel(QSortFilterProxyModel):
    """Filtra cooperados ignorando acento e caixa sem alterar o texto exibido."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._query = ""

    def set_query(self, text: str) -> None:
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self._query = fold_search_text(text)
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self._query = fold_search_text(text)
            self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:  # noqa: N802
        if not self._query:
            return True
        idx = self.sourceModel().index(source_row, 0, source_parent)
        return self._query in fold_search_text(str(idx.data() or ""))


class _AccentInsensitiveMemberCompleter(QCompleter):
    """Completer que direciona o prefixo digitado ao filtro tolerante a acentos."""

    def __init__(self, proxy_model: _AccentInsensitiveMemberProxyModel, parent=None) -> None:
        super().__init__(proxy_model, parent)
        self._proxy = proxy_model
        self.setFilterMode(Qt.MatchFlag.MatchContains)
        self.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)

    def setCompletionPrefix(self, prefix: str) -> None:  # noqa: N802
        self._proxy.set_query(prefix)
        super().setCompletionPrefix("")


class ProductionDialog(QDialog):
    """Modal para apontar a colheita de um cooperado.

    Inc 223: os textos falam em "colheita". "Entrega" fica só em Recebimentos, onde o produto é pesado
    e entra no armazém; a mistura dos dois nomes fazia o usuário esperar saldo de venda daqui (U1).
    """

    def __init__(
        self,
        members: list[MemberDTO],
        products: list[ProductDTO],
        parent=None,
        *,
        record: ProductionRecordDTO | None = None,
    ):
        super().__init__(parent)
        self.record = record
        self.members = members
        self.products = products
        self.setWindowTitle("Registrar Colheita" if record is None else "Corrigir Colheita")
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(14)

        title_lbl = QLabel("Apontamento de Colheita" if record is None else "Correção de Colheita")
        title_lbl.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.primary_dark};")
        layout.addWidget(title_lbl)

        form_layout = QFormLayout()
        form_layout.setSpacing(12)

        # Cooperado (pesquisável por digitação; inicia vazio para evitar seleção acidental)
        self.member_combo = QComboBox()
        self.member_combo.setEditable(True)
        self.member_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.member_combo.setAccessibleName("Cooperado Produtor")
        for m in self.members:
            community = m.community or "Sem comunidade"
            if m.internal_code:
                label = f"{m.name} [{m.internal_code}] ({community})"
            elif m.cpf and len(m.cpf) >= 4:
                label = f"{m.name} [CPF •••{m.cpf[-4:]}] ({community})"
            else:
                label = f"{m.name} ({community})"
            self.member_combo.addItem(label, m)
        member_proxy = _AccentInsensitiveMemberProxyModel(self)
        member_proxy.setSourceModel(self.member_combo.model())
        member_completer = _AccentInsensitiveMemberCompleter(member_proxy, self)
        self.member_combo.setCompleter(member_completer)
        self._member_proxy = member_proxy
        self.member_combo.setCurrentIndex(-1)
        if self.member_combo.lineEdit() is not None:
            self.member_combo.lineEdit().setPlaceholderText("Digite para buscar cooperado...")
            self.member_combo.lineEdit().setAccessibleName("Buscar Cooperado Produtor")
            self.member_combo.lineEdit().textChanged.connect(member_proxy.set_query)
        form_layout.addRow("Cooperado Produtor *:", self.member_combo)

        # Produto
        self.product_combo = QComboBox()
        self.product_combo.setAccessibleName("Produto Colhido")
        for p in self.products:
            label = f"{p.name} [{p.category}]"
            self.product_combo.addItem(label, p)
        self.product_combo.currentIndexChanged.connect(self._on_product_changed)
        form_layout.addRow("Produto Colhido *:", self.product_combo)

        # Data
        self.date_input = DateField()
        self.date_input.setAccessibleName("Data da Colheita")
        self.date_input.setDate(QDate.currentDate())
        form_layout.addRow("Data da Colheita *:", self.date_input)

        # Quantidade e Unidade em linha horizontal
        qty_box = QHBoxLayout()
        self.quantity_input = QLineEdit()
        self.quantity_input.setAccessibleName("Quantidade Colhida")
        # U2 (Inc 224): exemplo curto, que cabe no campo; a regra da vírgula fica na dica.
        self.quantity_input.setPlaceholderText("Ex: 120,5")
        self.quantity_input.setToolTip("Use vírgula para decimais. Ex: 120 ou 45,500")
        self.quantity_input.setToolTip("Use vírgula para casas decimais (até 3 casas, ex.: 0,125).")
        self.quantity_input.textChanged.connect(self._recalc_total)

        self.unit_input = QLineEdit()
        self.unit_input.setAccessibleName("Unidade de Medida")
        self.unit_input.setPlaceholderText("Ex: kg")
        self.unit_input.setToolTip("A unidade vem do cadastro do produto.")
        self.unit_input.setReadOnly(True)
        self.unit_input.setFixedWidth(100)

        qty_box.addWidget(self.quantity_input, 2)
        qty_box.addWidget(self.unit_input, 1)
        form_layout.addRow("Quantidade / Unidade *:", qty_box)

        # Lote / Comunidade / SAF
        self.location_input = QLineEdit()
        self.location_input.setAccessibleName("Origem, SAF ou Talhão")
        self.location_input.setPlaceholderText("Ex: Lote 14, Área Produtiva Norte...")
        form_layout.addRow("Origem / SAF / Talhão:", self.location_input)

        # Preço Unitário e Valor Total
        val_box = QHBoxLayout()
        self.price_input = QLineEdit()
        self.price_input.setAccessibleName("Preço Unitário em Reais")
        self.price_input.setPlaceholderText("R$ por unidade")
        self.price_input.setToolTip("Preço por unidade, em reais (opcional)")
        self.price_input.textChanged.connect(self._recalc_total)

        self.total_input = QLineEdit()
        self.total_input.setAccessibleName("Valor Total Estimado em Reais")
        self.total_input.setPlaceholderText("Calculado")
        self._total_typed = False
        self.total_input.textEdited.connect(self._on_total_edited)
        self.total_input.setToolTip("Valor total estimado: quantidade × preço por unidade")
        if record is not None and not SessionContext.has_permission(Permission.FINANCE_READ):
            for field in (self.price_input, self.total_input):
                field.setPlaceholderText("Em branco: não muda")
                field.setToolTip("Seu perfil não vê preços. Deixe em branco para manter o que já está gravado.")

        val_box.addWidget(self.price_input)
        val_box.addWidget(self.total_input)
        form_layout.addRow("Preço Unit. / Total (R$):", val_box)

        # Observações
        self.notes_input = QTextEdit()
        self.notes_input.setAccessibleName("Observações da Colheita")
        self.notes_input.setTabChangesFocus(True)
        self.notes_input.setPlaceholderText("Grau de maturação, qualidade, umidade, observações...")
        self.notes_input.setMaximumHeight(65)
        form_layout.addRow("Observações:", self.notes_input)

        self.reason_input = reason_field()
        if record is not None:
            form_layout.addRow("Motivo da correção *:", self.reason_input)

        layout.addLayout(form_layout)

        # U2 (Inc 224): nomes longos de cooperado e produto não alargam a janela (rolagem lateral).
        for combo in (self.member_combo, self.product_combo):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(16)

        # Sincroniza campos com seleção inicial. U15 (Inc 224): a origem não vem mais preenchida com a
        # comunidade do cooperado; quem digitava o lote juntava os dois textos ("Santa Marialote 14").
        self._on_product_changed()
        if record is not None:
            self._load(record)

        # Botões
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.setObjectName("secondaryBtn")
        self.cancel_btn.setAutoDefault(False)
        self.cancel_btn.setDefault(False)
        self.cancel_btn.clicked.connect(self.reject)

        self.save_btn = QPushButton("Registrar Colheita" if record is None else "Salvar Correção")
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._on_save)

        btn_layout.addWidget(self.cancel_btn)
        btn_layout.addWidget(self.save_btn)

        make_dialog_scrollable(
            self,
            layout,
            btn_layout,
            preferred_width=520,
            min_width=380,
            min_height=300,
            body_margins=(24, 18, 24, 14),
            footer_margins=(24, 12, 24, 16),
        )

    def _load(self, record: ProductionRecordDTO) -> None:
        """Preenche o formulário com a colheita a corrigir."""
        self.member_combo.setCurrentIndex(next((i for i, m in enumerate(self.members) if m.id == record.member_id), -1))
        self.product_combo.setCurrentIndex(
            next((i for i, p in enumerate(self.products) if p.id == record.product_id), -1)
        )
        self.date_input.setDate(QDate(record.production_date))
        self.quantity_input.setText(format_quantity(record.quantity))
        self.unit_input.setText(record.unit)
        product = self.product_combo.currentData()
        # Colheita antiga em outra unidade: aqui dá para passar para a unidade do produto.
        self.unit_input.setReadOnly(bool(product) and record.unit.casefold() == product.default_unit.casefold())
        self.location_input.setText(record.lot_or_location or "")
        self.price_input.setText(_money_text(record.unit_price))
        self.total_input.setText(_money_text(record.total_value))
        self._total_typed = record.total_value is not None and record.unit_price is None
        self.notes_input.setPlainText(record.notes or "")

    def _resolve_selected_member(self) -> MemberDTO | None:
        text = self.member_combo.currentText().strip()
        if not text:
            return None
        cur_idx = self.member_combo.currentIndex()
        if cur_idx >= 0 and self.member_combo.itemText(cur_idx).strip().lower() == text.lower():
            data = self.member_combo.itemData(cur_idx)
            return data if isinstance(data, MemberDTO) else None
        idx = self.member_combo.findText(text, Qt.MatchFlag.MatchFixedString)
        if idx >= 0:
            data = self.member_combo.itemData(idx)
            return data if isinstance(data, MemberDTO) else None
        return None

    def _on_product_changed(self) -> None:
        product: ProductDTO | None = self.product_combo.currentData()
        if product:
            self.unit_input.setText(product.default_unit)

    def _recalc_total(self) -> None:
        qty_str = self.quantity_input.text().strip()
        price_str = self.price_input.text().strip()
        if not qty_str or not price_str:
            if not self._total_typed:  # A7: não apaga o total que a pessoa digitou
                self.total_input.clear()
            return
        try:
            qty = parse_quantity(qty_str)
            price = parse_decimal(price_str)
            if (
                not qty.is_finite()
                or not price.is_finite()
                or qty <= Decimal("0.000")
                or price < Decimal("0.00")
            ):
                self.total_input.clear()
                return
            total = calculate_line_amount(qty, price)
            self._total_typed = False
            self.total_input.setText(f"{total:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."))
        except ValueError:
            self.total_input.clear()

    def _on_total_edited(self, text: str) -> None:
        self._total_typed = bool(text.strip())

    def _total_matches_price(self) -> bool:
        """Com preço e total diferentes entre si, pergunta qual vale antes de gravar (A7)."""
        price, total = self.price_input.text().strip(), self.total_input.text().strip()
        if not price or not total:
            return True
        expected = (parse_quantity(self.quantity_input.text()) * parse_decimal(price)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        if parse_decimal(total) == expected:
            return True
        reply = QMessageBox.question(
            self,
            "Confira o total",
            f"Quantidade × preço dá {format_currency(expected)}, mas o total informado é "
            f"{format_currency(parse_decimal(total))}.\n\nGravar mesmo assim?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            self.total_input.setFocus()
        return reply == QMessageBox.StandardButton.Yes

    def _on_save(self) -> None:
        member = self._resolve_selected_member()
        if not member:
            QMessageBox.warning(self, "Atenção", "Selecione um cooperado válido da lista.")
            self.member_combo.setFocus()
            return

        product = self.product_combo.currentData()
        if not product:
            QMessageBox.warning(self, "Atenção", "Selecione o produto colhido.")
            return

        qty_str = self.quantity_input.text().strip()
        if not qty_str:
            QMessageBox.warning(self, "Atenção", "Informe a quantidade produzida.")
            self.quantity_input.setFocus()
            return

        try:
            qty = parse_quantity(qty_str)
            if qty <= Decimal("0.000"):
                QMessageBox.warning(self, "Atenção", "A quantidade deve ser maior que zero.")
                self.quantity_input.setFocus()
                return
        except ValueError as exc:
            QMessageBox.warning(self, "Atenção", str(exc))
            self.quantity_input.setFocus()
            return

        unit = self.unit_input.text().strip()
        if not unit:
            QMessageBox.warning(self, "Atenção", "Informe a unidade de medida.")
            self.unit_input.setFocus()
            return

        price_str = self.price_input.text().strip()
        if price_str:
            try:
                price = parse_decimal(price_str)
                if price < Decimal("0.00"):
                    raise ValueError("O preço não pode ser negativo.")
            except ValueError as exc:
                QMessageBox.warning(
                    self,
                    "Preço Inválido",
                    f"{exc}\n\nInforme um preço unitário válido maior ou igual a zero (ex.: 5,50) ou deixe o campo em branco.",
                )
                self.price_input.setFocus()
                return

        total_str = self.total_input.text().strip()
        if total_str:
            try:
                total = parse_decimal(total_str)
                if total < Decimal("0.00"):
                    raise ValueError("O valor total não pode ser negativo.")
            except ValueError as exc:
                QMessageBox.warning(
                    self,
                    "Valor Total Inválido",
                    f"{exc}\n\nInforme um valor total válido maior ou igual a zero (ex.: 662,75) ou deixe o campo em branco.",
                )
                self.total_input.setFocus()
                return
        if not dates_are_valid(self, self.date_input):
            return
        if not self._total_matches_price():
            return
        if self.record is not None and reason_is_missing(self.reason_input.text()):
            QMessageBox.warning(self, "Atenção", REASON_MISSING)
            self.reason_input.setFocus()
            return

        self.accept()

    def get_dto(self) -> ProductionRecordCreateDTO:
        member = self._resolve_selected_member()
        if member is None:
            raise ValueError("Cooperado selecionado inválido.")
        product: ProductDTO = self.product_combo.currentData()
        qdate = self.date_input.date()
        p_date = date(qdate.year(), qdate.month(), qdate.day())

        return ProductionRecordCreateDTO(
            production_date=p_date,
            member_id=member.id,
            product_id=product.id,
            quantity=self.quantity_input.text().strip(),
            unit=self.unit_input.text().strip().lower(),
            lot_or_location=self.location_input.text().strip() or None,
            unit_price=self.price_input.text().strip() or None,
            total_value=self.total_input.text().strip() or None,
            notes=self.notes_input.toPlainText().strip() or None,
        )
