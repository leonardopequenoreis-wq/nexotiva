# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo para registro de vendas de safras e contratos de fornecimento."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from PySide6.QtCore import QDate, QModelIndex, QSize, QSortFilterProxyModel, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
)
from shiboken6 import isValid

from coopera.application.dtos import (
    BuyerDTO,
    ProductDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
)
from coopera.domain.value_objects import PaymentStatus
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_currency
from coopera.utils.validators import fold_search_text, parse_decimal, parse_quantity


class _AccentInsensitiveBuyerProxyModel(QSortFilterProxyModel):
    """Filtra compradores ignorando acento e caixa sem alterar a grafia cadastrada."""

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


class _AccentInsensitiveBuyerCompleter(QCompleter):
    """Completer que filtra compradores ignorando acentos preservando a grafia."""

    def __init__(self, proxy_model: _AccentInsensitiveBuyerProxyModel, parent=None) -> None:
        super().__init__(proxy_model, parent)
        self._proxy = proxy_model
        self.setFilterMode(Qt.MatchFlag.MatchContains)
        self.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)

    def setCompletionPrefix(self, prefix: str) -> None:  # noqa: N802
        self._proxy.set_query(prefix)
        super().setCompletionPrefix("")


class SaleDialog(QDialog):
    """Modal interativo para registro de venda com múltiplos produtos."""

    def __init__(
        self,
        buyers: list[BuyerDTO],
        products: list[ProductDTO],
        parent=None,
    ):
        super().__init__(parent)
        self.buyers = buyers
        self.products = products
        self.setWindowTitle("Nova Venda / Comercialização")
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(10)
        layout.setContentsMargins(0, 0, 0, 0)

        title_lbl = QLabel("Registrar Nova Venda de Produtos")
        title_lbl.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.primary_dark};")
        layout.addWidget(title_lbl)

        # Cabeçalho da Venda: Comprador, Data e Status de Pagamento
        header_layout = QHBoxLayout()
        header_layout.setSpacing(12)

        # Comprador
        buyer_vbox = QVBoxLayout()
        buyer_lbl = QLabel("Comprador / Cliente *:")
        buyer_lbl.setStyleSheet("font-weight: 600; color: #334155;")
        self.buyer_combo = QComboBox()
        self.buyer_combo.setEditable(True)
        self.buyer_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.buyer_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.buyer_combo.setMinimumContentsLength(16)
        self.buyer_combo.setPlaceholderText("Selecione ou digite o comprador...")
        self.buyer_combo.setAccessibleName("Comprador ou cliente da venda")
        for b in self.buyers:
            self.buyer_combo.addItem(f"{b.name} ({b.type_label})", b)
        buyer_proxy = _AccentInsensitiveBuyerProxyModel(self)
        buyer_proxy.setSourceModel(self.buyer_combo.model())
        buyer_completer = _AccentInsensitiveBuyerCompleter(buyer_proxy, self)
        self.buyer_combo.setCompleter(buyer_completer)
        self._buyer_proxy = buyer_proxy
        self.buyer_combo.setCurrentIndex(-1)
        if self.buyer_combo.lineEdit() is not None:
            self.buyer_combo.lineEdit().setPlaceholderText("Digite para buscar comprador...")
            self.buyer_combo.lineEdit().setAccessibleName("Buscar comprador ou cliente da venda")
            self.buyer_combo.lineEdit().textChanged.connect(buyer_proxy.set_query)
        self.buyer_combo.currentIndexChanged.connect(self._reset_buyer_cursor)
        self.buyer_combo.activated.connect(self._reset_buyer_cursor)
        buyer_completer.activated[str].connect(self._on_buyer_completer_activated)
        buyer_lbl.setBuddy(self.buyer_combo)
        buyer_vbox.addWidget(buyer_lbl)
        buyer_vbox.addWidget(self.buyer_combo)
        header_layout.addLayout(buyer_vbox, stretch=2)

        # Data da Venda
        date_vbox = QVBoxLayout()
        date_lbl = QLabel("Data da Venda *:")
        date_lbl.setStyleSheet("font-weight: 600; color: #334155;")
        self.date_input = DateField()
        self.date_input.setDate(QDate.currentDate())
        self.date_input.setAccessibleName("Data da venda")
        date_lbl.setBuddy(self.date_input)
        date_vbox.addWidget(date_lbl)
        date_vbox.addWidget(self.date_input)
        header_layout.addLayout(date_vbox, stretch=1)

        # Status Financeiro
        pay_vbox = QVBoxLayout()
        pay_lbl = QLabel("Status de Pagamento:")
        pay_lbl.setStyleSheet("font-weight: 600; color: #334155;")
        self.payment_status_combo = QComboBox()
        self.payment_status_combo.setAccessibleName("Status de pagamento da venda")
        self.payment_status_combo.addItem("Aguardando Pagamento", PaymentStatus.PENDING)
        self.payment_status_combo.addItem("Pago Integralmente", PaymentStatus.PAID)
        self.payment_status_combo.setToolTip(
            "Pago Integralmente grava uma baixa do total em \"Baixas\" (sem lançamento no caixa). "
            "Para receber uma parcela, escolha Aguardando Pagamento e registre o valor após a venda."
        )
        pay_lbl.setBuddy(self.payment_status_combo)
        pay_vbox.addWidget(pay_lbl)
        pay_vbox.addWidget(self.payment_status_combo)
        header_layout.addLayout(pay_vbox, stretch=1)

        layout.addLayout(header_layout)

        # Seção de Itens da Venda
        items_title = QLabel("Itens Comercializados")
        items_title.setStyleSheet("font-weight: bold; color: #1E293B; margin-top: 8px;")
        layout.addWidget(items_title)

        # Formulário para adicionar item
        item_add_layout = QHBoxLayout()
        item_add_layout.setSpacing(8)

        self.prod_combo = QComboBox()
        self.prod_combo.setAccessibleName("Produto do item da venda")
        self.prod_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.prod_combo.setMinimumContentsLength(16)
        for p in self.products:
            self.prod_combo.addItem(f"{p.name} ({p.default_unit})", p)
        self.prod_combo.currentIndexChanged.connect(self._on_product_selected)
        self.prod_combo.currentTextChanged.connect(self.prod_combo.setToolTip)
        self.prod_combo.setToolTip(self.prod_combo.currentText())
        product_label = QLabel("Produto:")
        product_label.setBuddy(self.prod_combo)
        product_row = QHBoxLayout()
        product_row.addWidget(product_label)
        product_row.addWidget(self.prod_combo, 1)
        layout.addLayout(product_row)

        self.unit_lbl = QLabel("kg")
        self.unit_lbl.setStyleSheet(f"color: {palette.text_muted}; font-weight: 600;")

        self.qty_input = QLineEdit()
        self.qty_input.setAccessibleName("Quantidade do item da venda")
        self.qty_input.setPlaceholderText("Ex.: 10,500")
        self.qty_input.setToolTip("Use vírgula para casas decimais (até 3 casas, ex.: 0,125).")
        self.qty_input.setFixedWidth(96)

        self.price_input = QLineEdit()
        self.price_input.setAccessibleName("Preço unitário do item em reais")
        self.price_input.setPlaceholderText("Preço R$")
        self.price_input.setFixedWidth(96)

        self.add_item_btn = QPushButton("+ Adicionar")
        self.add_item_btn.setObjectName("primaryBtn")
        self.add_item_btn.setAutoDefault(False)
        self.add_item_btn.setDefault(False)
        self.add_item_btn.setAccessibleName("Adicionar item à venda")
        self.add_item_btn.clicked.connect(self._on_add_item)

        quantity_label = QLabel("Quantidade:")
        quantity_label.setBuddy(self.qty_input)
        item_add_layout.addWidget(quantity_label)
        item_add_layout.addWidget(self.qty_input)
        item_add_layout.addWidget(self.unit_lbl)
        price_label = QLabel("Preço por unidade (R$):")
        price_label.setBuddy(self.price_input)
        item_add_layout.addWidget(price_label)
        item_add_layout.addWidget(self.price_input)
        item_add_layout.addStretch()
        item_add_layout.addWidget(self.add_item_btn)

        layout.addLayout(item_add_layout)

        # Tabela de Itens adicionados
        self.table = QTableWidget()
        self.table.verticalHeader().setVisible(False)
        self.table.setAccessibleName("Tabela de itens da venda")
        self.table.setTabKeyNavigation(False)
        self.table.setMinimumHeight(115)
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["Produto", "Quantidade", "Preço Unit.", "Subtotal (R$)", "Ação"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(4, 70)
        layout.addWidget(self.table, stretch=1)

        # Total Geral
        total_layout = QHBoxLayout()
        total_layout.setContentsMargins(0, 6, 0, 4)
        total_layout.addStretch()

        self.total_label = QLabel("Total da Venda: R$ 0,00")
        self.total_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.total_label.setMinimumHeight(36)
        self.total_label.setStyleSheet(f"""
            font-size: 15px;
            font-weight: bold;
            color: {palette.primary_dark};
            background-color: #ECFDF5;
            padding: 6px 14px;
            border-radius: 6px;
            border: 1px solid {palette.primary};
        """)
        total_layout.addWidget(self.total_label)
        layout.addLayout(total_layout)

        # Observações
        self.notes_input = QTextEdit()
        self.notes_input.setTabChangesFocus(True)
        self.notes_input.setAccessibleName("Observações da venda")
        self.notes_input.setPlaceholderText("Observações adicionais, nota fiscal ou dados de entrega...")
        self.notes_input.setMaximumHeight(44)
        notes_lbl = QLabel("Observações:")
        notes_lbl.setBuddy(self.notes_input)
        layout.addWidget(notes_lbl)
        layout.addWidget(self.notes_input)

        # Entrega em partes: é também o caminho para registrar o aceite do comprador.
        self.in_parts_check = QCheckBox("Entregar depois, em partes")
        self.in_parts_check.setAccessibleName("Entregar esta venda depois, em partes")
        self.in_parts_check.setToolTip(
            "Marque se o produto ainda não saiu, ou se você quer registrar o que o comprador aceitou.\n"
            "O estoque só baixa em cada entrega registrada em \"Entregas\"."
        )
        self.in_parts_check.toggled.connect(
            lambda on: self.save_btn.setText("Confirmar Venda" if on else "Confirmar Venda e Dar Baixa")
        )
        layout.addWidget(self.in_parts_check)

        # Botões Rodapé
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.setObjectName("secondaryBtn")
        self.cancel_btn.setAutoDefault(False)
        self.cancel_btn.setDefault(False)
        self.cancel_btn.clicked.connect(self._cancel_requested)

        self.save_btn = QPushButton("Confirmar Venda e Dar Baixa")
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._on_save)

        btn_layout.addWidget(self.cancel_btn)
        btn_layout.addWidget(self.save_btn)

        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            btn_layout,
            preferred_width=730,
            preferred_height=550,
            min_width=500,
            min_height=360,
            body_margins=(20, 12, 20, 8),
            footer_margins=(20, 10, 20, 12),
        )
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.resize(730, 550)

        self.items_data: list[SaleItemCreateDTO] = []
        self._on_product_selected()

    def _apply_buyer_cursor_home(self) -> None:
        if not isValid(self) or not isValid(self.buyer_combo):
            return
        le = self.buyer_combo.lineEdit()
        if le is None or not isValid(le):
            return
        idx = self.buyer_combo.currentIndex()
        if idx >= 0 and le.text() == self.buyer_combo.itemText(idx):
            le.setCursorPosition(0)

    def _reset_buyer_cursor(self, *_args) -> None:
        self._apply_buyer_cursor_home()
        QTimer.singleShot(0, self._apply_buyer_cursor_home)

    def _on_buyer_completer_activated(self, selected_text: str) -> None:
        idx = self.buyer_combo.findText(selected_text, Qt.MatchFlag.MatchFixedString)
        if idx >= 0:
            self.buyer_combo.setCurrentIndex(idx)
            self._reset_buyer_cursor()

    def _on_product_selected(self) -> None:
        p: ProductDTO | None = self.prod_combo.currentData()
        if p:
            self.unit_lbl.setText(p.default_unit)

    def _on_add_item(self) -> None:
        p: ProductDTO | None = self.prod_combo.currentData()
        if not p:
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

        try:
            price = parse_decimal(self.price_input.text())
            if price < Decimal("0.00"):
                raise ValueError("O preço não pode ser negativo.")
        except ValueError as exc:
            QMessageBox.warning(self, "Entrada Inválida", f"{exc}\n\nInforme um preço unitário válido.")
            self.price_input.setFocus()
            return

        item = SaleItemCreateDTO(
            product_id=p.id,
            quantity=qty,
            unit=p.default_unit,
            unit_price=price,
        )
        self.items_data.append(item)
        self._refresh_table()

        # Limpar campos
        self.qty_input.clear()
        self.price_input.clear()
        self.qty_input.setFocus()

    def _remove_item(self, row: int) -> None:
        if 0 <= row < len(self.items_data):
            self.items_data.pop(row)
            self._refresh_table()

    def _refresh_table(self) -> None:
        self.table.setRowCount(len(self.items_data))
        total = Decimal("0.00")

        for row, it in enumerate(self.items_data):
            # Achar produto
            prod = next((p for p in self.products if p.id == it.product_id), None)
            p_name = prod.name if prod else "Produto"

            qty = Decimal(str(it.quantity))
            price = Decimal(str(it.unit_price))
            sub = (qty * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            total += sub

            self.table.setItem(row, 0, QTableWidgetItem(p_name))
            qty_ptbr = f"{qty:,.3f}".replace(",", "_").replace(".", ",").replace("_", ".")
            self.table.setItem(row, 1, QTableWidgetItem(f"{qty_ptbr} {it.unit}"))
            self.table.setItem(row, 2, QTableWidgetItem(format_currency(price)))
            self.table.setItem(row, 3, QTableWidgetItem(format_currency(sub)))

            del_btn = QPushButton()
            del_btn.setIcon(load_sidebar_icon("close", color=palette.expense_red, size=14))
            del_btn.setIconSize(QSize(14, 14))
            del_btn.setToolTip(f"Remover item {p_name}")
            del_btn.setAccessibleName(f"Remover item {p_name}")
            del_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: #FEE2E2;
                    color: {palette.expense_red};
                    border: 1px solid {palette.expense_red};
                    border-radius: 3px;
                    font-weight: bold;
                }}
                QPushButton:hover {{ background-color: #FCA5A5; }}
                QPushButton:focus {{ border: 2px solid {palette.border_focus}; }}
            """)
            del_btn.clicked.connect(lambda _, r=row: self._remove_item(r))
            self.table.setCellWidget(row, 4, del_btn)

        self.total_label.setText(f"Total da Venda: {format_currency(total)}")

    def keyPressEvent(self, event) -> None:  # noqa: N802
        """Enter nos campos do item adiciona item; confirmação final exige clique explícito (E4-07)."""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            fw = self.focusWidget()
            if fw in (self.qty_input, self.price_input, self.prod_combo, self.add_item_btn):
                self._on_add_item()
                event.accept()
                return
            if fw is self.save_btn:
                self._on_save()
                event.accept()
                return
            if fw is self.cancel_btn:
                self._cancel_requested()
                event.accept()
                return
            if isinstance(fw, QPushButton):
                fw.click()
                event.accept()
                return
            if not self._resolve_selected_buyer():
                QMessageBox.warning(self, "Aviso", "Cadastre ou selecione um comprador.")
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self._cancel_requested()
            event.accept()
            return
        super().keyPressEvent(event)

    def _discard_confirmed(self) -> bool:
        """U11 (Inc 224): venda com itens incluídos só é descartada depois de perguntar (foco em "Não")."""
        if not self.items_data or not self.isVisible():
            return True
        count = len(self.items_data)
        item_word = "item incluído" if count == 1 else "itens incluídos"
        answer = QMessageBox.question(
            self,
            "Descartar a venda?",
            f"A venda tem {count} {item_word} e ainda não foi registrada.\n\n"
            "Deseja descartar a venda? Os itens serão perdidos.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _cancel_requested(self) -> None:
        """Cancelar e Esc, pedidos pela pessoa: perguntam antes de descartar itens."""
        if self._discard_confirmed():
            self.reject()

    def closeEvent(self, event) -> None:  # noqa: N802 - API do Qt
        """O X da janela (evento espontâneo) pergunta; o fechamento pedido pelo programa, não."""
        if event.spontaneous() and not self._discard_confirmed():
            event.ignore()
            return
        super().closeEvent(event)

    def _resolve_selected_buyer(self) -> BuyerDTO | None:
        text = self.buyer_combo.currentText().strip()
        if not text:
            return None
        cur_idx = self.buyer_combo.currentIndex()
        if cur_idx >= 0 and self.buyer_combo.itemText(cur_idx).strip().lower() == text.lower():
            data = self.buyer_combo.itemData(cur_idx)
            return data if isinstance(data, BuyerDTO) else None
        idx = self.buyer_combo.findText(text, Qt.MatchFlag.MatchFixedString)
        if idx >= 0:
            data = self.buyer_combo.itemData(idx)
            return data if isinstance(data, BuyerDTO) else None
        folded = fold_search_text(text)
        for i in range(self.buyer_combo.count()):
            if fold_search_text(self.buyer_combo.itemText(i)) == folded:
                data = self.buyer_combo.itemData(i)
                return data if isinstance(data, BuyerDTO) else None
        return None

    def _compute_total(self) -> Decimal:
        total = Decimal("0.00")
        for it in self.items_data:
            qty = Decimal(str(it.quantity))
            price = Decimal(str(it.unit_price))
            total += (qty * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return total

    def _on_save(self) -> None:
        buyer: BuyerDTO | None = self._resolve_selected_buyer()
        if not buyer:
            QMessageBox.warning(self, "Aviso", "Cadastre ou selecione um comprador.")
            return

        if not self.items_data:
            QMessageBox.warning(self, "Itens Obrigatórios", "Adicione pelo menos um item à venda antes de confirmar.")
            return

        if self.qty_input.text().strip() or self.price_input.text().strip():
            reply = QMessageBox.question(
                self,
                "Item não adicionado",
                "Há um item digitado que não foi adicionado à venda. Para incluí-lo, volte e clique em Adicionar.\n\n"
                "Continuar sem ele?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        if not dates_are_valid(self, self.date_input):
            return

        total = self._compute_total()
        count = len(self.items_data)
        item_word = "item" if count == 1 else "itens"
        reply = QMessageBox.question(
            self,
            "Confirmar Venda",
            f"Confirma o registro da venda para {buyer.name}?\n\n"
            f"Quantidade de itens: {count} {item_word}\n"
            f"Total da venda: {format_currency(total)}\n\n"
            + (
                "O estoque não baixa agora: registre cada entrega em \"Entregas\"."
                if self.in_parts_check.isChecked()
                else "O estoque será baixado imediatamente."
            )
            + (
                "\n\nO valor recebido não entra no caixa sozinho: lance também no Financeiro."
                if self.payment_status_combo.currentData() == PaymentStatus.PAID
                else ""
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.accept()

    def get_create_dto(self) -> SaleCreateDTO:
        buyer = self._resolve_selected_buyer()
        if buyer is None:
            raise ValueError("Comprador selecionado inválido.")
        qdate = self.date_input.date()
        s_date = date(qdate.year(), qdate.month(), qdate.day())

        return SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=s_date,
            items=self.items_data,
            payment_status=PaymentStatus(self.payment_status_combo.currentData()),
            notes=self.notes_input.toPlainText().strip() or None,
        )
