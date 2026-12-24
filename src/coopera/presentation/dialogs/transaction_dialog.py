# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo para registro de lançamentos de entradas e saídas financeiras."""

from datetime import date
from decimal import Decimal

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QTextEdit,
    QVBoxLayout,
)

from coopera.application import code_labels
from coopera.application.dtos import CategoryDTO, MemberDTO, TransactionCreateDTO, TransactionDTO
from coopera.domain.value_objects import PaymentMethod, TransactionType
from coopera.presentation.components.correction import (
    REASON_MISSING,
    reason_field,
    reason_is_missing,
)
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.money_date import guard_money_date
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.components.searchable_combo import (
    configure_searchable_combo,
    resolve_combo_data,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import NO_CATEGORY_LABEL
from coopera.utils.validators import parse_decimal


class TransactionDialog(QDialog):
    """Modal para inclusão de receita ou despesa financeira."""

    def __init__(
        self,
        categories: list[CategoryDTO],
        members: list[MemberDTO],
        parent=None,
        *,
        transaction: TransactionDTO | None = None,
    ):
        super().__init__(parent)
        self.transaction = transaction
        self.categories = categories
        self.members = members
        self.setWindowTitle(
            "Novo Lançamento Financeiro" if transaction is None else "Corrigir Lançamento Financeiro"
        )
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(14)

        # Cabeçalho
        title_lbl = QLabel(
            "Registrar Movimentação Financeira" if transaction is None else "Correção de Lançamento"
        )
        title_lbl.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.primary_dark};")
        layout.addWidget(title_lbl)

        # Formulário
        form_layout = QFormLayout()
        form_layout.setSpacing(12)

        # Seletor de Tipo (Entrada / Saída)
        type_box = QHBoxLayout()
        self.radio_entrada = QRadioButton("Entrada (Receita)")
        self.radio_entrada.setAccessibleName("Tipo de operação: Entrada (Receita)")
        self.radio_saida = QRadioButton("Saída (Despesa)")
        self.radio_saida.setAccessibleName("Tipo de operação: Saída (Despesa)")
        # Grupo explícito: antes de o layout entrar na janela, marcar um não desmarcaria o outro.
        type_group = QButtonGroup(self)
        type_group.addButton(self.radio_entrada)
        type_group.addButton(self.radio_saida)
        self.radio_entrada.setChecked(True)
        self.radio_entrada.toggled.connect(self._on_type_changed)
        type_box.addWidget(self.radio_entrada)
        type_box.addWidget(self.radio_saida)
        form_layout.addRow("Tipo de Operação *:", type_box)

        # Data
        self.date_input = DateField()
        self.date_input.setAccessibleName("Data do Movimento")
        self.date_input.setDate(QDate.currentDate())
        form_layout.addRow("Data do Movimento *:", self.date_input)
        # R5-06: sem data futura; aviso se cair num mês anterior.
        self.lbl_date_warning = guard_money_date(self.date_input)
        form_layout.addRow(self.lbl_date_warning)

        # Valor
        self.amount_input = QLineEdit()
        self.amount_input.setAccessibleName("Valor do Lançamento em Reais")
        self.amount_input.setPlaceholderText("Ex: 150,00 ou 1.250,50")
        form_layout.addRow("Valor (R$) *:", self.amount_input)

        # Categoria
        self.category_combo = QComboBox()
        self.category_combo.setAccessibleName("Categoria do Lançamento")
        form_layout.addRow("Categoria *:", self.category_combo)

        # Cooperado (Opcional, pesquisável por digitação sem acentos)
        self.member_combo = QComboBox()
        self.member_combo.addItem("Nenhum / Movimento Próprio da Cooperativa", None)
        for m in self.members:
            community = m.community or "Sem comunidade"
            if m.internal_code:
                label = f"{m.name} [{m.internal_code}] ({community})"
            elif m.cpf and len(m.cpf) >= 4:
                label = f"{m.name} [CPF •••{m.cpf[-4:]}] ({community})"
            else:
                label = f"{m.name} ({community})"
            self.member_combo.addItem(label, m.id)
        configure_searchable_combo(
            self.member_combo,
            placeholder="Digite para buscar cooperado...",
            accessible_name="Cooperado Vinculado",
        )
        self.member_combo.setCurrentIndex(0)
        form_layout.addRow("Cooperado Vinculado:", self.member_combo)

        # Forma de Pagamento
        _payment_labels = code_labels.PAYMENT_METHOD_LABELS  # fonte única (decisão D1)
        self.payment_combo = QComboBox()
        self.payment_combo.setAccessibleName("Forma de Pagamento")
        for pm in PaymentMethod:
            self.payment_combo.addItem(_payment_labels.get(pm.value, pm.value), pm)
        form_layout.addRow("Forma de Pagamento:", self.payment_combo)

        # Descrição
        self.desc_input = QLineEdit()
        self.desc_input.setAccessibleName("Descrição do Lançamento")
        self.desc_input.setPlaceholderText("Ex: Compra de sacaria")
        form_layout.addRow("Descrição *:", self.desc_input)

        # Observações
        self.notes_input = QTextEdit()
        self.notes_input.setAccessibleName("Observações do Lançamento")
        self.notes_input.setTabChangesFocus(True)
        self.notes_input.setPlaceholderText("Observações adicionais ou notas fiscais (opcional)")
        self.notes_input.setMaximumHeight(70)
        form_layout.addRow("Observações:", self.notes_input)

        self.reason_input = reason_field()
        if transaction is not None:
            form_layout.addRow("Motivo da correção *:", self.reason_input)

        layout.addLayout(form_layout)

        # U2 (Inc 224): listas com nomes longos (categorias, "Nenhum / Movimento Próprio da
        # Cooperativa", cooperado com comunidade) alargavam o formulário e abriam rolagem lateral.
        # Como na Nova Venda, a lista encolhe até 16 caracteres e mostra o nome inteiro ao abrir.
        for combo in (self.category_combo, self.member_combo, self.payment_combo):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(16)

        # Popula categorias iniciais
        self._update_categories()
        if transaction is not None:
            self._load(transaction)
        self._opened_with = self._form_state()

        # Botões
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.setObjectName("secondaryBtn")
        self.cancel_btn.setAutoDefault(False)
        self.cancel_btn.setDefault(False)
        self.cancel_btn.clicked.connect(self.reject)

        self.save_btn = QPushButton("Confirmar Lançamento" if transaction is None else "Salvar Correção")
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.setAutoDefault(False)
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
            min_height=300,
            body_margins=(24, 18, 24, 14),
            footer_margins=(24, 12, 24, 16),
        )

    def _load(self, tx: TransactionDTO) -> None:
        """Preenche o formulário com o lançamento a corrigir."""
        self.radio_saida.setChecked(tx.transaction_type == TransactionType.SAIDA)
        self.date_input.setDate(QDate(tx.transaction_date))
        self.amount_input.setText(tx.formatted_amount.removeprefix("R$ "))
        self.category_combo.setCurrentIndex(self.category_combo.findData(tx.category_id))
        self.member_combo.setCurrentIndex(max(0, self.member_combo.findData(tx.member_id)))
        self.payment_combo.setCurrentIndex(max(0, self.payment_combo.findData(tx.payment_method)))
        self.desc_input.setText(tx.description)
        self.notes_input.setPlainText(tx.notes or "")

    def _form_state(self) -> tuple:
        return (
            self.radio_entrada.isChecked(), self.date_input.date(), self.amount_input.text(),
            self.category_combo.currentIndex(), self.member_combo.currentText(),
            self.payment_combo.currentIndex(), self.desc_input.text(), self.notes_input.toPlainText(),
            self.reason_input.text(),
        )

    def reject(self) -> None:
        """C12: fechar com o formulário preenchido pergunta antes de descartar."""
        if self._form_state() != self._opened_with:
            reply = QMessageBox.question(
                self,
                "Descartar o lançamento?",
                "O que você preencheu ainda não foi gravado. Descartar?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        super().reject()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        """Impede envio acidental ao pressionar Enter em campos de edição/busca (E4-07)."""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            fw = self.focusWidget()
            if fw is self.save_btn:
                self._on_save()
            elif fw is self.cancel_btn:
                self.reject()
            event.accept()
            return
        super().keyPressEvent(event)

    def _on_type_changed(self) -> None:
        self._update_categories()

    def _update_categories(self) -> None:
        target_type = TransactionType.ENTRADA if self.radio_entrada.isChecked() else TransactionType.SAIDA
        self.category_combo.clear()
        filtered = [c for c in self.categories if c.category_type == target_type]
        for c in filtered:
            self.category_combo.addItem(c.name, c.id)
        # Nada escolhido de saída: a primeira da lista virava a categoria de quem não reparava no campo.
        self.category_combo.setPlaceholderText("Escolha a categoria")
        self.category_combo.setCurrentIndex(-1)
        if not filtered:
            self.category_combo.addItem(NO_CATEGORY_LABEL, None)
            self.category_combo.setCurrentIndex(0)

    def _resolve_selected_member(self) -> tuple[bool, str | None]:
        """Retorna (valido, member_id) conforme o item/texto atual do combo pesquisável."""
        member_id, matched = resolve_combo_data(self.member_combo)
        return matched, member_id

    def _on_save(self) -> None:
        valid_member, _ = self._resolve_selected_member()
        if not valid_member:
            QMessageBox.warning(
                self,
                "Atenção",
                "Selecione um cooperado válido da lista ou escolha 'Nenhum / Movimento Próprio da Cooperativa'.",
            )
            self.member_combo.setFocus()
            return

        desc = self.desc_input.text().strip()
        if not desc:
            QMessageBox.warning(self, "Atenção", "A descrição do lançamento é obrigatória.")
            self.desc_input.setFocus()
            return

        amt_str = self.amount_input.text().strip()
        if not amt_str:
            QMessageBox.warning(self, "Atenção", "Informe o valor do lançamento.")
            self.amount_input.setFocus()
            return

        try:
            val = parse_decimal(amt_str)
            if val <= Decimal("0.00"):
                QMessageBox.warning(self, "Atenção", "O valor deve ser maior que zero.")
                self.amount_input.setFocus()
                return
        except ValueError as exc:
            QMessageBox.warning(self, "Atenção", str(exc))
            self.amount_input.setFocus()
            return

        if self.category_combo.currentIndex() < 0:
            QMessageBox.warning(self, "Atenção", "Escolha a categoria do lançamento.")
            self.category_combo.setFocus()
            return

        if not dates_are_valid(self, self.date_input):
            return

        if self.transaction is not None and reason_is_missing(self.reason_input.text()):
            QMessageBox.warning(self, "Atenção", REASON_MISSING)
            self.reason_input.setFocus()
            return

        self.accept()

    def get_dto(self) -> TransactionCreateDTO:
        """Gera o DTO do lançamento financeiro."""
        qdate = self.date_input.date()
        tx_date = date(qdate.year(), qdate.month(), qdate.day())
        tx_type = TransactionType.ENTRADA if self.radio_entrada.isChecked() else TransactionType.SAIDA
        cat_id = self.category_combo.currentData()
        _, mem_id = self._resolve_selected_member()
        raw_pm = self.payment_combo.currentData()
        payment_method = PaymentMethod(raw_pm) if raw_pm is not None else PaymentMethod.DINHEIRO

        return TransactionCreateDTO(
            transaction_date=tx_date,
            description=self.desc_input.text().strip(),
            amount=self.amount_input.text().strip(),
            transaction_type=tx_type,
            category_id=cat_id,
            member_id=mem_id,
            payment_method=payment_method,
            notes=self.notes_input.toPlainText().strip() or None,
        )
