# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Formulário incompleto explica o que falta, continua aberto e não grava nada.

Cada formulário é preenchido aos poucos, como uma pessoa faria: a cada tentativa de salvar, confere-se
o aviso mostrado. No fim, com tudo certo, ele aceita.
"""

from __future__ import annotations

import os
from decimal import Decimal

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QMessageBox,
)

from coopera.application import dtos as d  # noqa: E402
from coopera.domain.value_objects import (  # noqa: E402
    AllocationMethod,
    BuyerType,
    CostCategory,
    SaleDeliveryType,
    TransactionType,
    UserRole,
)
from coopera.presentation.dialogs.buyer_dialog import BuyerDialog  # noqa: E402
from coopera.presentation.dialogs.cost_dialog import CostDialog  # noqa: E402
from coopera.presentation.dialogs.inventory_dialog import InventoryDialog  # noqa: E402
from coopera.presentation.dialogs.product_dialog import ProductDialog  # noqa: E402
from coopera.presentation.dialogs.production_dialog import ProductionDialog  # noqa: E402
from coopera.presentation.dialogs.sale_deliveries_dialog import (  # noqa: E402
    DeliveryAcceptanceDialog,
    RejectionDestinationDialog,
    SaleDeliveriesDialog,
    SaleDeliveryEventDialog,
    SaleItemOriginsDialog,
)
from coopera.presentation.dialogs.sale_dialog import SaleDialog  # noqa: E402
from coopera.presentation.dialogs.sale_payments_dialog import ReasonDialog  # noqa: E402
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog  # noqa: E402
from coopera.presentation.dialogs.user_form_dialog import UserFormDialog  # noqa: E402
from coopera.presentation.views.commercial_operations_panel import (
    CommercialOperationDialog,  # noqa: E402
)
from coopera.presentation.views.contribution_panel import ContributionPolicyDialog  # noqa: E402
from coopera.presentation.views.titles_panel import SettleTitleDialog, TitleDialog  # noqa: E402
from tests.integration import test_refused_commands_leave_no_trace as scenario  # noqa: E402

w = scenario.w
DAY = scenario.DAY


@pytest.fixture
def warnings(monkeypatch):
    seen: list[str] = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda _p, _title, text="", *_a: seen.append(text))
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    QApplication.instance() or QApplication([])
    return seen


def _fill(form, values: dict) -> None:
    for name, value in values.items():
        field = getattr(form, name)
        if isinstance(field, QCheckBox):
            field.setChecked(value)
        elif isinstance(field, QComboBox) and isinstance(value, int):
            field.setCurrentIndex(value)
        elif isinstance(field, QComboBox):
            field.setCurrentIndex(-1)
            field.setEditText(value)
        elif hasattr(field, "setPlainText"):
            field.setPlainText(value)
        else:
            field.setText(value)


def _members(w):
    return w.s.member_service.list_members()


def _products(w):
    return w.s.product_service.list_products()


# nome: (como abrir, botão de salvar, [(o que a pessoa preenche, aviso esperado ou None quando aceita)])
FORMS = {
    "produto": (lambda w: ProductDialog(), "save_btn", [
        ({}, "O nome do produto é obrigatório."), ({"name_input": "Cupuaçu", "unit_combo": ""}, "A unidade de medida é obrigatória."), ({"unit_combo": "kg"}, None)]),
    "comprador": (lambda w: BuyerDialog(), "save_btn", [
        ({}, "O nome ou razão social do comprador é obrigatório."), ({"name_input": "Feirante"}, "Escolha o tipo de comprador."), ({"type_combo": 1}, None)]),
    "custo": (lambda w: CostDialog(_products(w)), "*_on_confirm", [
        ({}, "Informe a descrição do custo."), ({"description_input": "Adubo"}, "Informe o valor do custo."), ({"amount_input": "abc"}, "“abc” não é um número"), ({"amount_input": "0"}, "O valor deve ser maior que zero."),
        ({"amount_input": "10,00", "allocation_combo": 0, "product_combo": 1}, None)]),
    "colheita": (lambda w: ProductionDialog(_members(w), _products(w)), "save_btn", [
        ({"member_combo": "Ninguém"}, "Selecione um cooperado válido da lista."), ({"member_combo": 1, "product_combo": 0, "quantity_input": ""}, "Informe a quantidade produzida."),
        ({"quantity_input": "abc"}, "“abc” não é um número"), ({"quantity_input": "0"}, "A quantidade deve ser maior que zero."), ({"quantity_input": "10", "unit_input": ""}, "Informe a unidade de medida."),
        ({"unit_input": "kg", "price_input": "-1"}, "Informe um preço unitário válido maior ou igual a zero"), ({"price_input": "abc"}, "Informe um preço unitário válido maior ou igual a zero"),
        ({"price_input": "", "total_input": "-5"}, "Informe um valor total válido maior ou igual a zero"), ({"total_input": "x"}, "Informe um valor total válido maior ou igual a zero"), ({"total_input": ""}, None)]),
    "lançamento": (lambda w: TransactionDialog(w.s.finance_service.list_categories(), _members(w)), "save_btn", [
        ({"member_combo": "Ninguém"}, "Selecione um cooperado válido da lista ou escolha 'Nenhum /"), ({"member_combo": 0}, "A descrição do lançamento é obrigatória."), ({"desc_input": "Venda na feira"}, "Informe o valor do lançamento."),
        ({"amount_input": "abc"}, "“abc” não é um número"), ({"amount_input": "0,125"}, "use no máximo 2 casas depois da vírgula"), ({"amount_input": "0"}, "O valor deve ser maior que zero."), ({"amount_input": "10,00"}, "Escolha a categoria do lançamento."), ({"category_combo": 0}, None)]),
    "movimento de estoque": (lambda w: InventoryDialog(_products(w)), "save_btn", [
        ({}, "Selecione o tipo de operação"), ({"type_combo": 1}, "Informe uma quantidade válida maior que zero."),
        ({"qty_input": "abc"}, "Informe uma quantidade válida maior que zero."), ({"qty_input": "0"}, "Informe uma quantidade válida maior que zero."), ({"qty_input": "5", "cost_input": "abc"}, "Informe um custo por unidade válido maior ou igual a zero"),
        ({"cost_input": "-1"}, "Informe um custo por unidade válido maior ou igual a zero"), ({"cost_input": "2,50"}, None)]),
    "operador": (lambda w: UserFormDialog(), "btn_save", [
        ({}, "Por favor, informe o nome completo do operador."), ({"input_full_name": "Maria"}, "Por favor, informe o nome de usuário (login)."), ({"input_username": "maria"}, "Por favor, selecione o perfil de acesso do operador antes de"), ({"combo_role": 1, "input_password": "curta"}, "A senha inicial deve possuir no mínimo 10 caracteres."),
        ({"input_password": "frase-sintetica-1", "input_confirm": "outra"}, "A confirmação de senha não confere."),
        ({"input_confirm": "frase-sintetica-1"}, None)]),
    "venda": (lambda w: SaleDialog(w.s.buyer_service.list_buyers(), _products(w)), "save_btn", [
        ({"buyer_combo": "Ninguém"}, "Cadastre ou selecione um comprador."), ({"buyer_combo": 0}, "Adicione pelo menos um item à venda antes de confirmar.")]),
    "título": (lambda w: TitleDialog(w.s.title_service, _members(w)), "btn_save", [
        ({}, "Informe a descrição do título financeiro."), ({"desc_input": "Frete"}, "Informe o valor total do título"), ({"amount_input": "abc"}, "Informe um valor total válido maior que zero"), ({"amount_input": "0"}, "Informe um valor total válido maior que zero"),
        ({"amount_input": "50,00"}, None)]),
    "baixa de título": (lambda w: SettleTitleDialog(w.s.title_service, w.s.title_service.get_title(w.title.id)), "btn_confirm", [
        ({"amount_input": ""}, "Informe o valor da baixa"), ({"amount_input": "abc"}, "Informe um valor de baixa válido maior que zero"), ({"amount_input": "0"}, "Informe um valor de baixa válido maior que zero"),
        ({"amount_input": "999,00"}, "O valor informado (R$ 999,00) excede o saldo em aberto do tí"), ({"amount_input": "10,00"}, None)]),
    "política de contribuição": (lambda w: ContributionPolicyDialog(w.s.contribution_service), "btn_save", [
        ({}, "Percentual inválido: o campo está vazio."), ({"name_input": "Nova", "rate_input": "abc"}, "“abc” não é um número"), ({"rate_input": "101"}, "O percentual de contribuição deve estar entre 0,00% e 100,00"),
        ({"exempt_check": True, "has_end_check": True, "modality_combo": 1}, None)]),
    "operação mediada": (lambda w: CommercialOperationDialog(
        w.s.commercial_operation_service, _members(w), _products(w), w.s.buyer_service.list_buyers()), "btn_save", [
        ({}, "Quantidade inválida: o campo está vazio."), ({"buyer_combo": "Feirante"}, "Quantidade inválida: o campo está vazio."), ({"qty_input": "abc", "gross_input": "10"}, "Quantidade inválida: “abc” não é um número"),
        ({"qty_input": "5", "gross_input": "abc"}, "Valor monetário inválido: “abc” não é um número"), ({"gross_input": "10,00"}, "Informe comprador, produto e unidade da operação comercial."), ({"product_combo": 1, "member_combo": 0, "buyer_combo": 1}, None)]),
    "entrega da venda": (lambda w: SaleDeliveryEventDialog(
        w.s.sale_delivery_service, w.sale, SaleDeliveryType.DELIVERY,
        w.s.stock_reservation_service.list_reservations()), "btn_save", [
        ({}, "Informe a quantidade da entrega ou devolução"), ({"qty_input": "abc"}, "Informe uma quantidade numérica válida maior que zero"), ({"qty_input": "0"}, "Informe uma quantidade numérica válida maior que zero"), ({"qty_input": "5", "accepted_input": "x"}, "Informe uma quantidade aceita válida maior ou igual a zero o"),
        ({"accepted_input": "-1"}, "Informe uma quantidade aceita válida maior ou igual a zero o"), ({"accepted_input": "9"}, "A quantidade aceita"), ({"accepted_input": "5"}, None)]),
    "devolução da venda": (lambda w: w.s.sale_delivery_service.register_acceptance(w.delivery.id, 15) and SaleDeliveryEventDialog(
        w.s.sale_delivery_service, w.sale, SaleDeliveryType.RETURN), "btn_save", [
        ({"qty_input": "9999"}, "Quantidade devolvida"), ({"qty_input": "1"}, None)]),
    "aceite da entrega": (lambda w: DeliveryAcceptanceDialog(w.s.sale_delivery_service, w.delivery), "btn_save", [
        ({}, "Informe a quantidade aceita pelo comprador"), ({"accepted_input": "abc"}, "Quantidade inválida: “abc” não é um número"), ({"accepted_input": "999"}, "A quantidade aceita"), ({"accepted_input": "15"}, None)]),
    "motivo do estorno": (lambda w: ReasonDialog("Estornar", "Explique", with_receipt=True), "btn_confirm", [
        ({}, "Informe o motivo antes de confirmar."), ({"reason_input": "Cheque devolvido", "receipt_input": "R-1"}, None)]),
}


@pytest.mark.parametrize("name", sorted(FORMS))
def test_form_explains_and_only_accepts_when_complete(w, warnings, name):
    build, button, steps = FORMS[name]
    w.s.finance_service.record_transaction(  # sem dinheiro em caixa, a baixa perguntaria antes
        d.TransactionCreateDTO(DAY, "Saldo inicial", "1000", TransactionType.ENTRADA))
    form = build(w)
    seen, before = [], scenario._counts()
    for values, _expected in steps:
        _fill(form, values)
        warnings.clear()
        if button.startswith("*"):
            getattr(form, button[1:])()
        else:
            getattr(form, button).click()
        accepted = form.result() == QDialog.DialogCode.Accepted
        seen.append(None if accepted else " / ".join(warnings))
        if not accepted:
            assert scenario._counts() == before, f"{name}: gravou com {values}"
    for (values, expected), shown in zip(steps, seen, strict=True):
        assert (shown is None) == (expected is None), f"{name}, com {values}: {shown}"
        assert expected is None or expected in shown, f"{name}, com {values}: {shown}"


def test_product_form_shows_the_registered_data(w, warnings):
    unusual = d.ProductDTO("1", "Mel", code="M1", category="Apicultura", default_unit="pote", notes="Safra curta")
    form = ProductDialog(unusual, lock_unit=True)
    assert (form.name_input.text(), form.category_combo.currentText(), form.unit_combo.currentText()) == (
        "Mel", "Apicultura", "pote",
    )
    dto = form.get_update_dto()
    assert (dto.id, dto.code, dto.default_unit, dto.notes, dto.is_active) == ("1", "M1", "pote", "Safra curta", True)
    common = ProductDialog(d.ProductDTO("2", "Cacau"))
    assert common.get_update_dto().code is None
    with pytest.raises(ValueError, match="não informado"):
        ProductDialog().get_update_dto()


def test_cost_form_shows_the_registered_data(w, warnings):
    direct = d.ProductionCostDTO(
        "1", CostCategory.OTHER_DIRECT, AllocationMethod.DIRECT, "Adubo", Decimal("12.50"), DAY,
        product_id=w.cocoa.id, notes="Nota 1",
    )
    form = CostDialog(_products(w), direct)
    assert (form.description_input.text(), form.amount_input.text(), form.product_combo.currentData()) == (
        "Adubo", "12,50", w.cocoa.id,
    )
    form._on_confirm()
    assert form.result() != QDialog.DialogCode.Accepted and "motivo" in warnings.pop()
    form.reason_input.setText("Nota trocada")
    form._on_confirm()
    assert form.result() == QDialog.DialogCode.Accepted and warnings == []
    shared = d.ProductionCostDTO("2", CostCategory.INDIRECT, AllocationMethod.PROPORTIONAL, "Luz", Decimal(5), DAY)
    assert not CostDialog(_products(w), shared).product_combo.isEnabled()


def test_buyer_and_user_forms_show_the_registered_data(w, warnings):
    form = BuyerDialog(w.buyer)
    assert form.name_input.text() == w.buyer.name and form.type_combo.currentData() == BuyerType.INSTITUCIONAL
    user = d.UserDTO(id="1", username="maria", full_name="Maria", role=UserRole.FINANCEIRO)
    edit = UserFormDialog(user)
    assert edit.combo_role.currentData() == UserRole.FINANCEIRO
    edit.btn_save.click()
    assert edit.result() == QDialog.DialogCode.Accepted


def test_sale_form_builds_the_items_and_asks_before_discarding(w, warnings, monkeypatch):
    form = SaleDialog(w.s.buyer_service.list_buyers(), _products(w))
    messages = []
    for quantity, price in (("abc", "1"), ("0", "1"), ("5", "abc"), ("5", "-1")):
        form.qty_input.setText(quantity)
        form.price_input.setText(price)
        warnings.clear()
        form.add_item_btn.click()
        messages.append(bool(warnings))
    assert messages == [True, True, True, True] and form.items_data == []
    form.qty_input.setText("5")
    form.price_input.setText("2,00")
    form.add_item_btn.click()
    assert len(form.items_data) == 1 and form._compute_total() == Decimal("10.00")

    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.No)
    form.save_btn.click()  # pergunta antes de confirmar; "Não" mantém aberta
    assert form.result() == QDialog.DialogCode.Rejected and len(form.items_data) == 1
    form._remove_item(9)
    assert len(form.items_data) == 1
    form._remove_item(0)
    assert form.items_data == []
    QTest.keyClick(form, Qt.Key.Key_Return)  # Enter sem item não confirma a venda
    assert form.result() == QDialog.DialogCode.Rejected


def test_deliveries_window_offers_only_what_the_sale_allows(w, warnings, monkeypatch):
    opened = []
    monkeypatch.setattr(QDialog, "exec", lambda dialog: opened.append(type(dialog).__name__) or QDialog.DialogCode.Accepted)
    w.s.sale_delivery_service.register_acceptance(w.delivery.id, Decimal(15))
    window = SaleDeliveriesDialog(
        w.s.sale_delivery_service, w.sale, w.s.stock_reservation_service,
        automatic_contribution_service=w.s.automatic_contribution_service, member_service=w.s.member_service,
    )
    window.events_table.selectRow(0)
    origins = SaleItemOriginsDialog(
        w.s.automatic_contribution_service, w.s.sale_delivery_service, w.sale, member_service=w.s.member_service,
    )
    origins.member_combo.setCurrentIndex(origins.member_combo.findText("Produtora Ana", Qt.MatchFlag.MatchContains))
    assert origins.proof_combo.count() >= 2  # a liberação e a fixação do cooperado servem de comprovante
    for button in (window.btn_delivery, window.btn_return, window.btn_acceptance, window.btn_destination, window.btn_origins):
        button.setEnabled(True)
        button.click()
    assert opened == [
        "SaleDeliveryEventDialog", "SaleDeliveryEventDialog", "DeliveryAcceptanceDialog", "RejectionDestinationDialog",
        "SaleItemOriginsDialog",
    ]
    destination = RejectionDestinationDialog(
        w.s.sale_delivery_service, w.s.sale_delivery_service.list_deliveries(w.sale.id)[0]
    )
    destination.qty_input.setText("")
    destination.btn_save.click()
    destination.qty_input.setText("abc")
    destination.btn_save.click()
    assert len(warnings) == 2
    destination.qty_input.setText("5")
    destination.btn_save.click()
    assert destination.result() == QDialog.DialogCode.Accepted


