# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Painel de Contratos Comerciais e Oferta dos Produtores (Trilha B — F23 / F29)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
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
    QWidget,
)

from coopera.application import code_labels
from coopera.application.buyer_service import BuyerService
from coopera.application.contract_fulfillment_service import ContractFulfillmentService, same_unit
from coopera.application.contract_supply_service import ContractSupplyService
from coopera.application.dtos import (
    BuyerDTO,
    CommercialContractCreateDTO,
    CommercialContractDTO,
    ContractItemCreateDTO,
    ContractItemDTO,
    ContractItemSaleLinkDTO,
    MemberDTO,
    MemberSupplyCommitmentCreateDTO,
    MemberSupplyCommitmentDTO,
    ProductDTO,
)
from coopera.application.member_service import MemberService
from coopera.application.product_service import ProductService
from coopera.application.sale_service import SaleService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import ContractStatus, Permission, SaleStatus
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import (
    install_responsive_dialog_fit,
    keep_rows_visible,
    make_dialog_scrollable,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import reads_screen, report_failure
from coopera.presentation.components.searchable_combo import (
    configure_searchable_combo,
    resolve_combo_data,
)
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_date, format_quantity
from coopera.utils.validators import parse_decimal, parse_quantity

_STATUS_LABELS = code_labels.CONTRACT_STATUS_LABELS


def _quantity_or_review(quantity: Decimal | None, unit: str) -> str:
    return "Revisar unidade" if quantity is None else format_quantity(quantity, unit)


class LinkSaleItemDialog(QDialog):
    """Vincula um item de venda do mesmo comprador a um item de contrato (A05, R1).

    O contrato passa a ser cumprido pela quantidade aceita nas entregas dessa venda.
    """

    def __init__(
        self,
        fulfillment_service: ContractFulfillmentService,
        sale_service: SaleService,
        contract_item: ContractItemDTO,
        buyer_id: str,
        parent=None,
    ):
        super().__init__(parent)
        self.fulfillment_service = fulfillment_service
        self.contract_item = contract_item
        self.created_link: ContractItemSaleLinkDTO | None = None
        self._command_id = f"ui-link-{uuid4()}"
        self.setWindowTitle("Vincular Venda ao Contrato")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        info = QLabel(
            f"Item do contrato: {contract_item.product_name} ({contract_item.unit}).\n"
            "Aparecem as vendas deste comprador com o mesmo produto e unidade, ainda sem vínculo.\n"
            "Vincule antes da primeira entrega; o contrato será cumprido pelo que o comprador aceitar."
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        form = QFormLayout()
        self.sale_combo = QComboBox()
        self.sale_combo.setAccessibleName("Item de venda a vincular ao contrato")
        linked = fulfillment_service.list_linked_sale_item_ids()
        for sale in sale_service.list_sales_by_buyer(buyer_id):
            if sale.status == SaleStatus.CANCELLED:
                continue
            for it in sale.items:
                if it.id in linked or it.product_id != contract_item.product_id:
                    continue
                if not same_unit(it.unit, contract_item.unit):
                    continue
                self.sale_combo.addItem(
                    f"Venda de {format_date(sale.sale_date)} — {format_quantity(it.quantity, it.unit)}",
                    it.id,
                )
        form.addRow("Venda:", self.sale_combo)
        layout.addLayout(form)
        self.empty_label = QLabel("Nenhuma venda disponível para vincular a este item.")
        self.empty_label.setVisible(self.sale_combo.count() == 0)
        layout.addWidget(self.empty_label)
        bar = QHBoxLayout()
        bar.addStretch(1)
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.setDefault(False)
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(self.reject)
        bar.addWidget(btn_cancel)
        self.btn_save = QPushButton("Vincular")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(False)
        self.btn_save.setAutoDefault(False)
        self.btn_save.setEnabled(self.sale_combo.count() > 0)
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        layout.addLayout(bar)
        install_responsive_dialog_fit(self, preferred_width=500, min_width=380, min_height=220)

    def _on_save(self) -> None:
        sale_item_id = self.sale_combo.currentData()
        if not sale_item_id:
            return
        watch = SaveWatch()
        try:
            self.created_link = self.fulfillment_service.link_sale_item(
                command_id=self._command_id,
                contract_item_id=self.contract_item.id,
                sale_item_id=sale_item_id,
            )
            self.accept()
        except CooperaDomainError as exc:
            self._command_id = f"ui-link-{uuid4()}"
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class NewContractDialog(QDialog):
    """Cadastro de contrato comercial validando e salvando antes de fechar (Inc 193)."""

    def __init__(
        self,
        contract_service: ContractSupplyService,
        buyers: list[BuyerDTO],
        products: list[ProductDTO],
        parent=None,
    ):
        super().__init__(parent)
        self.contract_service = contract_service
        self.created_contract: CommercialContractDTO | None = None
        self.setWindowTitle("Novo Contrato / Compromisso Comercial")

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        form = QFormLayout()

        self.combo_buyer = QComboBox()
        for b in buyers:
            self.combo_buyer.addItem(b.name, b.id)
        configure_searchable_combo(
            self.combo_buyer,
            placeholder="Digite para buscar comprador...",
            accessible_name="Comprador do contrato",
        )
        form.addRow("Comprador:", self.combo_buyer)

        self.ed_title = QLineEdit()
        self.ed_title.setAccessibleName("Título do contrato")
        self.ed_title.setPlaceholderText("Ex.: Chamada PNAE 2026 — 1º Semestre")
        form.addRow("Título:", self.ed_title)

        self.ed_code = QLineEdit()
        self.ed_code.setAccessibleName("Código ou número do contrato")
        self.ed_code.setPlaceholderText("Código / Nº Contrato (opcional)")
        form.addRow("Código:", self.ed_code)

        self.dt_start = DateField(QDate.currentDate())
        self.dt_start.setAccessibleName("Data de início do contrato")
        form.addRow("Início:", self.dt_start)

        self.dt_end = DateField(QDate.currentDate().addMonths(3))
        self.dt_end.setAccessibleName("Prazo final do contrato")
        form.addRow("Prazo final:", self.dt_end)

        self.combo_prod = QComboBox()
        self.combo_prod.setAccessibleName("Produto do contrato")
        for p in products:
            self.combo_prod.addItem(f"{p.name} ({p.default_unit})", (p.id, p.default_unit))
        form.addRow("Produto:", self.combo_prod)

        self.ed_qty = QLineEdit()
        self.ed_qty.setAccessibleName("Meta de quantidade do contrato")
        self.ed_qty.setPlaceholderText("Ex.: 500,0")
        form.addRow("Meta de quantidade:", self.ed_qty)

        self.ed_price = QLineEdit()
        self.ed_price.setAccessibleName("Preço unitário acordado em reais")
        self.ed_price.setPlaceholderText("Opcional (deixe vazio se a fixar)")
        form.addRow("Preço unit. acordado (R$):", self.ed_price)

        layout.addLayout(form)

        bar = QHBoxLayout()
        bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setDefault(False)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Salvar")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(False)
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            bar,
            preferred_width=490,
            min_width=380,
            min_height=300,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )

    def _on_save(self) -> None:
        buyer_id, buyer_matched = resolve_combo_data(self.combo_buyer)
        if not buyer_matched or not buyer_id:
            QMessageBox.warning(self, "Atenção", "Selecione um comprador ativo da lista.")
            return

        raw_qty = self.ed_qty.text().strip()
        if not raw_qty:
            QMessageBox.warning(self, "Atenção", "Informe a meta de quantidade do contrato (ex.: 500,0).")
            return
        try:
            qty = parse_quantity(raw_qty)
        except ValueError as exc:
            QMessageBox.warning(self, "Atenção", f"{exc}\n\nInforme uma meta de quantidade válida (ex.: 500,0).")
            return

        raw_price = self.ed_price.text().strip()
        price: Decimal | None = None
        if raw_price:
            try:
                price = parse_decimal(raw_price)
            except ValueError as exc:
                QMessageBox.warning(
                    self,
                    "Atenção",
                    f"{exc}\n\nInforme um preço unitário válido em reais (ex.: 12,50) ou deixe em branco.",
                )
                return

        prod_data = self.combo_prod.currentData()
        if not isinstance(prod_data, tuple) or len(prod_data) != 2:
            QMessageBox.warning(self, "Atenção", "Selecione um produto ativo.")
            return
        pid, unit = prod_data
        if not dates_are_valid(self, self.dt_start, self.dt_end):
            return
        qs, qe = self.dt_start.date(), self.dt_end.date()

        watch = SaveWatch()
        try:
            self.created_contract = self.contract_service.create_contract(
                CommercialContractCreateDTO(
                    buyer_id=buyer_id,
                    title=self.ed_title.text(),
                    contract_code=self.ed_code.text(),
                    start_date=date(qs.year(), qs.month(), qs.day()),
                    end_date=date(qe.year(), qe.month(), qe.day()),
                    items=[
                        ContractItemCreateDTO(
                            product_id=pid,
                            committed_quantity=qty,
                            unit=unit,
                            agreed_unit_price=price,
                        )
                    ],
                )
            )
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


_OPEN_FOR_OFFERS = {ContractStatus.PROPOSAL.value, ContractStatus.ACTIVE.value}


def _status_text(contract: CommercialContractDTO) -> str:
    """DECISÃO D4 (23/12/2026): contrato cumprido sem venda vinculada é aceito, mas a tela diz isso."""
    label = _STATUS_LABELS.get(contract.status, contract.status)
    by_hand = [item for item in contract.items if item.manual_quantity]
    if contract.status != ContractStatus.FULFILLED.value or not by_hand:
        return label
    whole = all(item.manual_quantity >= item.delivered_quantity for item in contract.items)
    return f"{label} ({'informado à mão' if whole else 'parte informada à mão'})"


class ManualContractDeliveryDialog(QDialog):
    """Diálogo compacto para registrar entrega manual informando o saldo disponível (Inc 193)."""

    def __init__(
        self,
        contract_service: ContractSupplyService,
        item: ContractItemDTO,
        *,
        available_quantity: Decimal | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.contract_service = contract_service
        self.item = item
        self.available_quantity = (
            available_quantity if available_quantity is not None else item.remaining_quantity
        )
        self.updated_contract: CommercialContractDTO | None = None
        self.setWindowTitle("Registrar Entrega no Contrato")
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        avail_txt = format_quantity(self.available_quantity, item.unit)
        rem_txt = format_quantity(item.remaining_quantity, item.unit)
        if self.available_quantity < item.remaining_quantity:
            info_text = (
                f"Produto: {item.product_name}\n"
                f"Disponível para entrega manual: {avail_txt} "
                f"(faltam {rem_txt} no contrato; a diferença está comprometida em vendas vinculadas)."
            )
        else:
            info_text = (
                f"Produto: {item.product_name}\n"
                f"Disponível para entrega manual: {avail_txt}."
            )
        self.info_label = QLabel(info_text)
        self.info_label.setWordWrap(True)
        layout.addWidget(self.info_label)

        form = QFormLayout()
        self.ed_qty = QLineEdit()
        self.ed_qty.setAccessibleName(f"Quantidade entregue agora em {item.unit}")
        self.ed_qty.setPlaceholderText("Ex.: 20,0")
        form.addRow(f"Quantidade entregue agora ({item.unit}):", self.ed_qty)
        layout.addLayout(form)

        bar = QHBoxLayout()
        bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setDefault(False)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Salvar")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(False)
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        layout.addLayout(bar)
        install_responsive_dialog_fit(self, preferred_width=440, min_width=360, min_height=200)

    def _on_save(self) -> None:
        raw_qty = self.ed_qty.text().strip()
        if not raw_qty:
            QMessageBox.warning(self, "Atenção", "Informe a quantidade entregue agora.")
            return
        try:
            qty = parse_quantity(raw_qty)
        except ValueError as exc:
            QMessageBox.warning(self, "Atenção", f"{exc}\n\nInforme uma quantidade válida (ex.: 20,0).")
            return
        watch = SaveWatch()
        try:
            self.updated_contract = self.contract_service.record_item_delivery(self.item.id, qty)
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class NewMemberCommitmentDialog(QDialog):
    """Cadastro de oferta prevista de cooperado preservando dados em caso de erro (Inc 193)."""

    def __init__(
        self,
        contract_service: ContractSupplyService,
        members: list[MemberDTO],
        products: list[ProductDTO],
        *,
        contract: CommercialContractDTO | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.contract_service = contract_service
        self.products = products
        self.contract = contract
        self.created_commitment: MemberSupplyCommitmentDTO | None = None
        self.setWindowTitle("Nova Oferta Prevista de Cooperado")

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        form = QFormLayout()

        self.combo_member = QComboBox()
        for m in members:
            self.combo_member.addItem(m.label, m.id)
        configure_searchable_combo(
            self.combo_member,
            placeholder="Digite para buscar cooperado...",
            accessible_name="Cooperado da oferta prevista",
        )
        form.addRow("Cooperado:", self.combo_member)

        self.combo_contract = QComboBox()
        self.combo_contract.setAccessibleName("Contrato da oferta prevista")
        if contract is not None:
            self.combo_contract.addItem(contract.title, contract.id)
        self.combo_contract.addItem("Sem contrato", None)
        form.addRow("Para o contrato:", self.combo_contract)

        self.combo_prod = QComboBox()
        self.combo_prod.setAccessibleName("Produto da oferta prevista")
        form.addRow("Produto:", self.combo_prod)
        self.combo_contract.currentIndexChanged.connect(self._fill_products)
        self._fill_products()

        self.dt_exp = DateField(QDate.currentDate().addDays(7))
        self.dt_exp.setAccessibleName("Data prevista de entrega")
        form.addRow("Data prevista:", self.dt_exp)

        self.ed_qty = QLineEdit()
        self.ed_qty.setAccessibleName("Quantidade prevista da oferta")
        self.ed_qty.setPlaceholderText("Ex.: 120,0")
        form.addRow("Quantidade prevista:", self.ed_qty)

        layout.addLayout(form)

        bar = QHBoxLayout()
        bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setDefault(False)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Salvar")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(False)
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            bar,
            preferred_width=460,
            min_width=380,
            min_height=260,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )

    def _fill_products(self) -> None:
        """Oferta para um contrato só pode ser de produto que está nele (R31)."""
        wanted = None
        if self.contract is not None and self.combo_contract.currentData() is not None:
            wanted = {item.product_id for item in self.contract.items}
        self.combo_prod.clear()
        for p in self.products:
            if wanted is None or p.id in wanted:
                self.combo_prod.addItem(f"{p.name} ({p.default_unit})", (p.id, p.default_unit))

    def _on_save(self) -> None:
        member_id, member_matched = resolve_combo_data(self.combo_member)
        if not member_matched or not member_id:
            QMessageBox.warning(self, "Atenção", "Selecione um cooperado ativo da lista.")
            return

        raw_qty = self.ed_qty.text().strip()
        if not raw_qty:
            QMessageBox.warning(self, "Atenção", "Informe a quantidade prevista pelo cooperado (ex.: 120,0).")
            return
        try:
            qty = parse_quantity(raw_qty)
        except ValueError as exc:
            QMessageBox.warning(self, "Atenção", f"{exc}\n\nInforme uma quantidade prevista válida (ex.: 120,0).")
            return

        prod_data = self.combo_prod.currentData()
        if not isinstance(prod_data, tuple) or len(prod_data) != 2:
            QMessageBox.warning(self, "Atenção", "Selecione um produto ativo.")
            return
        pid, unit = prod_data
        if not dates_are_valid(self, self.dt_exp):
            return
        qd = self.dt_exp.date()

        watch = SaveWatch()
        try:
            self.created_commitment = self.contract_service.create_member_commitment(
                MemberSupplyCommitmentCreateDTO(
                    member_id=member_id,
                    product_id=pid,
                    expected_date=date(qd.year(), qd.month(), qd.day()),
                    expected_quantity=qty,
                    unit=unit,
                    contract_id=self.combo_contract.currentData(),
                )
            )
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class ContractsSupplyPanel(QWidget):
    """Aba Contratos & Oferta dentro de SalesView (F23 + F29)."""

    def __init__(
        self,
        contract_service: ContractSupplyService,
        buyer_service: BuyerService,
        product_service: ProductService,
        member_service: MemberService,
        parent=None,
        *,
        contract_fulfillment_service: ContractFulfillmentService | None = None,
        sale_service: SaleService | None = None,
    ):
        super().__init__(parent)
        self.contract_service = contract_service
        self.fulfillment_service = contract_fulfillment_service
        self.sale_service = sale_service
        self.buyer_service = buyer_service
        self.product_service = product_service
        self.member_service = member_service
        self._contracts: list[CommercialContractDTO] = []
        self._init_ui()
        guard_consult_mode(self.btn_new_contract, self.btn_link_sale, self.btn_new_offer)

    def _init_ui(self) -> None:
        layout = scrollable_page_layout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        bar = WrappingBar()
        bar.setSpacing(8)
        bar.addWidget(QLabel("Situação:"))
        self.status_combo = QComboBox()
        self.status_combo.setAccessibleName("Filtrar contratos por situação")
        self.status_combo.addItem("Ativos", ContractStatus.ACTIVE.value)
        self.status_combo.addItem("Todos", None)
        self.status_combo.addItem("Propostas", ContractStatus.PROPOSAL.value)
        self.status_combo.addItem("Cumpridos", ContractStatus.FULFILLED.value)
        self.status_combo.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.status_combo)
        bar.addStretch()

        self.btn_new_contract = QPushButton("+ Novo Contrato")
        self.btn_new_contract.setObjectName("primaryBtn")
        self.btn_new_contract.clicked.connect(self._on_new_contract)
        bar.addWidget(self.btn_new_contract)

        self.btn_link_sale = QPushButton("Vincular Venda", self)
        self.btn_link_sale.setObjectName("secondaryBtn")
        self.btn_link_sale.setAccessibleName("Vincular venda ao item de contrato selecionado")
        self.btn_link_sale.setToolTip(
            "Liga uma venda deste comprador ao item selecionado. O contrato passa a ser\n"
            "cumprido pela quantidade que o comprador aceitar nas entregas da venda."
        )
        self.btn_link_sale.clicked.connect(self._on_link_sale)
        self.btn_link_sale.setVisible(self.fulfillment_service is not None and self.sale_service is not None)
        bar.addWidget(self.btn_link_sale)

        self.btn_record_del = QPushButton("Entrega Manual")
        self.btn_record_del.setToolTip(
            "Cumprimento lançado à mão, para entregas feitas fora de uma venda do sistema.\n"
            "Não pode ocupar o que já está comprometido com vendas vinculadas."
        )
        self.btn_record_del.setObjectName("secondaryBtn")
        self.btn_record_del.clicked.connect(self._on_record_delivery)
        bar.addWidget(self.btn_record_del)

        self.btn_new_offer = QPushButton("+ Oferta Cooperado")
        self.btn_new_offer.setObjectName("secondaryBtn")
        self.btn_new_offer.clicked.connect(self._on_new_commitment)
        bar.addWidget(self.btn_new_offer)
        layout.addLayout(bar)

        self.table_contracts = QTableWidget()
        self.table_contracts.setAccessibleName("Tabela de contratos comerciais")
        self.table_contracts.setColumnCount(6)
        self.table_contracts.setHorizontalHeaderLabels(
            ["Contrato / Código", "Comprador", "Vigência", "Metas", "Cumprimento", "Situação"]
        )
        configure_responsive_table(
            self.table_contracts,
            {0: 150, 1: 130, 2: 115, 3: 165, 4: 80, 5: 80},
            fit_content_cols=(2, 4, 5),
            stretch_col=3,
        )
        self.table_contracts.setAlternatingRowColors(True)
        self.table_contracts.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_contracts.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_contracts.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table_contracts.verticalHeader().setVisible(False)
        self.table_contracts.itemSelectionChanged.connect(self._on_contract_selected)
        keep_rows_visible(self.table_contracts, 3)
        layout.addWidget(self.table_contracts, 2)

        lbl_items = QLabel("Itens do contrato selecionado: saldos pela entrega aceita")
        lbl_items.setStyleSheet(f"font-weight: 600; color: {palette.text_primary}; font-size: 12px;")
        layout.addWidget(lbl_items)
        self.table_items = QTableWidget()
        self.table_items.setAccessibleName("Tabela de saldos dos itens do contrato")
        self.table_items.setColumnCount(7)
        self.table_items.setHorizontalHeaderLabels(
            ["Produto", "Contratado", "Cumprido", "Comprometido", "A cumprir", "Disponível",
             "Recusado sem destino"]
        )
        self.table_items.horizontalHeaderItem(2).setToolTip("Aceito pelo comprador (e cumprimentos manuais).")
        self.table_items.horizontalHeaderItem(3).setToolTip(
            "Vendido em vendas vinculadas e ainda não aceito pelo comprador."
        )
        self.table_items.horizontalHeaderItem(5).setToolTip("Contratado − cumprido − comprometido.")
        configure_responsive_table(
            self.table_items,
            {0: 160, 1: 100, 2: 100, 3: 110, 4: 100, 5: 100, 6: 140},
            fit_content_cols=(1, 2, 3, 4, 5, 6),
            stretch_col=0,
        )
        self.table_items.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_items.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_items.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table_items.verticalHeader().setVisible(False)
        self.table_items.itemSelectionChanged.connect(self._update_buttons)
        keep_rows_visible(self.table_items, 2)
        layout.addWidget(self.table_items, 1)

        lbl_bal = QLabel("Balanço de Oferta (próximos 90 dias e promessas atrasadas até 30): No Armazém + A Chegar − Falta Entregar")
        lbl_bal.setStyleSheet(f"font-weight: 600; color: {palette.text_primary}; font-size: 12px;")
        lbl_bal.setWordWrap(True)
        layout.addWidget(lbl_bal)

        self.table_balance = QTableWidget()
        self.table_balance.setAccessibleName("Tabela de balanço de oferta por produto")
        self.table_balance.setColumnCount(5)
        self.table_balance.setHorizontalHeaderLabels(
            ["Produto", "Falta Entregar", "No Armazém", "A Chegar (Cooperados)", "Saldo de Oferta"]
        )
        for column, tip in enumerate((
            "Contratado menos o já entregue. Depois de vender, registre a entrega no contrato: até lá a quantidade aparece em falta.",
            "Estoque próprio mais custódia, hoje. Reservas não são descontadas.",
            "Oferta prevista pelos cooperados, menos o que eles já entregaram dela. Inclui promessa atrasada há até 30 dias.",
            "Verde: a oferta cobre os contratos. Vermelho: falta essa quantidade.",
        ), start=1):
            self.table_balance.horizontalHeaderItem(column).setToolTip(tip)
        configure_responsive_table(
            self.table_balance,
            {0: 170, 1: 130, 2: 120, 3: 110, 4: 120},
            fit_content_cols=(1, 2, 3, 4),
            stretch_col=0,
        )
        self.table_balance.setAlternatingRowColors(True)
        self.table_balance.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_balance.verticalHeader().setVisible(False)
        keep_rows_visible(self.table_balance, 2)
        layout.addWidget(self.table_balance, 1)

    def _selected_contract(self) -> CommercialContractDTO | None:
        row = self.table_contracts.currentRow()
        if 0 <= row < len(self._contracts):
            return self._contracts[row]
        return None

    def selected_contract_item(self) -> ContractItemDTO | None:
        c = self._selected_contract()
        rows = self.table_items.selectionModel().selectedRows() if self.table_items.selectionModel() else []
        if c is None or not rows:
            return None
        idx = rows[0].row()
        return c.items[idx] if 0 <= idx < len(c.items) else None

    def _on_contract_selected(self) -> None:
        self._fill_items()
        self._update_buttons()

    def _fill_items(self) -> None:
        c = self._selected_contract()
        items = c.items if c is not None else []
        self.table_items.setRowCount(len(items))
        for idx, it in enumerate(items):
            self.table_items.setItem(idx, 0, QTableWidgetItem(it.product_name))
            if self.fulfillment_service is not None:
                b = self.fulfillment_service.get_item_balances(it.id)
                values = (
                    b.contracted_quantity, b.fulfilled_quantity, b.pending_commitment_quantity,
                    b.unfulfilled_quantity, b.available_quantity, b.rejected_awaiting_destination_quantity,
                )
            else:
                values = (it.committed_quantity, it.delivered_quantity, None, it.remaining_quantity, None, None)
            for col, val in enumerate(values, start=1):
                cell = QTableWidgetItem("-" if val is None else format_quantity(val, it.unit))
                cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table_items.setItem(idx, col, cell)
        finalize_table_display(self.table_items)

    def _update_buttons(self) -> None:
        can_write = SessionContext.has_permission(Permission.SALES_WRITE)
        can_offer = SessionContext.has_any_permission(Permission.SALES_WRITE, Permission.PRODUCTION_WRITE)
        set_action_state(
            self.btn_new_contract,
            can_write,
            "" if can_write else "Seu perfil não tem permissão para criar contratos comerciais.",
        )
        set_action_state(
            self.btn_new_offer,
            can_offer,
            "" if can_offer else "Seu perfil não tem permissão para registrar ofertas de cooperados.",
        )

        c = self._selected_contract()
        active = c is not None and c.status == ContractStatus.ACTIVE.value
        item = self.selected_contract_item()

        can_del = can_write and active and item is not None
        if not can_write:
            del_reason = "Seu perfil não tem permissão para registrar entregas em contratos."
        elif c is None:
            del_reason = "Selecione um contrato ativo na tabela acima."
        elif not active:
            del_reason = "Só é possível registrar entrega manual em contratos com situação Ativo."
        elif item is None:
            del_reason = "Selecione um item do contrato na tabela de saldos para registrar a entrega manual."
        else:
            del_reason = ""
        set_action_state(self.btn_record_del, can_del, del_reason)

        can_link = (
            can_write
            and active
            and item is not None
            and self.fulfillment_service is not None
            and self.sale_service is not None
        )
        if not can_write:
            link_reason = "Seu perfil não tem permissão para vincular vendas a contratos."
        elif c is None:
            link_reason = "Selecione um contrato ativo na tabela acima."
        elif not active:
            link_reason = "Só é possível vincular vendas a contratos com situação Ativo."
        elif item is None:
            link_reason = "Selecione um item do contrato na tabela de saldos para vincular uma venda."
        elif self.fulfillment_service is None or self.sale_service is None:
            link_reason = "Serviço de vínculo com vendas indisponível nesta tela."
        else:
            link_reason = ""
        set_action_state(self.btn_link_sale, can_link, link_reason)

    @reads_screen
    def refresh(self) -> None:
        if not SessionContext.has_any_permission(Permission.SALES_READ, Permission.REPORT_VIEW):
            self._contracts = []
            self.table_contracts.setRowCount(0)
            self.table_items.setRowCount(0)
            self.table_balance.setRowCount(0)
            self._update_buttons()
            return
        st = self.status_combo.currentData()
        self._contracts = self.contract_service.list_contracts(status=st)

        self.table_contracts.setRowCount(len(self._contracts))
        for idx, c in enumerate(self._contracts):
            label = f"{c.title} ({c.contract_code})" if c.contract_code else c.title
            self.table_contracts.setItem(idx, 0, QTableWidgetItem(label))
            self.table_contracts.item(idx, 0).setData(Qt.ItemDataRole.UserRole, c.id)
            self.table_contracts.setItem(idx, 1, QTableWidgetItem(c.buyer_name))
            vig = (
                f"{format_date(c.start_date)} – {format_date(c.end_date)}"
                if c.end_date
                else f"A partir de {format_date(c.start_date)}"
            )
            self.table_contracts.setItem(idx, 2, QTableWidgetItem(vig))
            metas = "; ".join(
                f"{it.product_name}: {format_quantity(it.delivered_quantity, it.unit)} / {format_quantity(it.committed_quantity, it.unit)}"
                + (f" ({format_quantity(it.manual_quantity, it.unit)} informado à mão)" if it.manual_quantity else "")
                for it in c.items
            )
            self.table_contracts.setItem(idx, 3, QTableWidgetItem(metas))
            pct_item = QTableWidgetItem(f"{c.overall_fulfillment_pct:.2f}%".replace(".", ","))
            pct_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.table_contracts.setItem(idx, 4, pct_item)
            self.table_contracts.setItem(idx, 5, QTableWidgetItem(_status_text(c)))
        finalize_table_display(self.table_contracts)

        today = date.today()
        balances = self.contract_service.get_supply_overview(
            today - timedelta(days=30), today + timedelta(days=90)
        )
        self.table_balance.setRowCount(len(balances))
        for idx, b in enumerate(balances):
            self.table_balance.setItem(idx, 0, QTableWidgetItem(b.product_name))
            self.table_balance.setItem(idx, 1, QTableWidgetItem(format_quantity(b.contracted_remaining, b.unit)))
            self.table_balance.setItem(idx, 2, QTableWidgetItem(_quantity_or_review(b.in_stock, b.unit)))
            self.table_balance.setItem(idx, 3, QTableWidgetItem(format_quantity(b.member_planned_supply, b.unit)))
            gap_item = QTableWidgetItem(_quantity_or_review(b.supply_gap, b.unit))
            if b.supply_gap is not None:
                gap_item.setForeground(QColor(palette.income_green if b.supply_gap >= 0 else palette.expense_red))
            self.table_balance.setItem(idx, 4, gap_item)
        finalize_table_display(self.table_balance)
        self._fill_items()
        self._update_buttons()

    def _on_new_contract(self) -> None:
        buyers = self.buyer_service.list_buyers(include_inactive=False)
        products = self.product_service.list_products(include_inactive=False)
        if not buyers or not products:
            if not buyers and not products:
                msg = "Cadastre ao menos um comprador ativo e um produto ativo antes de criar um contrato."
            elif not buyers:
                msg = "Cadastre ao menos um comprador ativo antes de criar um contrato."
            else:
                msg = "Cadastre ao menos um produto ativo antes de criar um contrato."
            QMessageBox.warning(self, "Cadastros Necessários", msg)
            return

        dlg = NewContractDialog(self.contract_service, buyers, products, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _on_link_sale(self) -> None:
        c = self._selected_contract()
        item = self.selected_contract_item()
        if c is None or item is None or self.fulfillment_service is None or self.sale_service is None:
            return
        dlg = LinkSaleItemDialog(self.fulfillment_service, self.sale_service, item, c.buyer_id, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _on_record_delivery(self) -> None:
        item = self.selected_contract_item()
        if item is None:
            return
        available_qty: Decimal | None = None
        if self.fulfillment_service is not None:
            available_qty = self.fulfillment_service.get_item_balances(item.id).available_quantity
        dlg = ManualContractDeliveryDialog(
            self.contract_service,
            item,
            available_quantity=available_qty,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _on_new_commitment(self) -> None:
        members = self.member_service.list_members(include_inactive=False)
        products = self.product_service.list_products(include_inactive=False)
        if not members or not products:
            if not members and not products:
                msg = "Cadastre ao menos um cooperado ativo e um produto ativo antes de registrar uma oferta prevista."
            elif not members:
                msg = "Cadastre ao menos um cooperado ativo antes de registrar uma oferta prevista."
            else:
                msg = "Cadastre ao menos um produto ativo antes de registrar uma oferta prevista."
            QMessageBox.warning(self, "Cadastros Necessários", msg)
            return

        c = self._selected_contract()
        dlg = NewMemberCommitmentDialog(
            self.contract_service,
            members,
            products,
            contract=c if c is not None and c.status in _OPEN_FOR_OFFERS else None,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
