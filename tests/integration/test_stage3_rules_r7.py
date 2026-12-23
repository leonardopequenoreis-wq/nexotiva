# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Etapa 3 da revisão de 23/12/2026: reservas, cadastros, extrato, contratos e travas do serviço (R24–R32, R37)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox
from sqlalchemy import text

from coopera.application.bank_reconciliation_service import read_statement_file
from coopera.application.books_check_service import BooksCheckService
from coopera.application.dtos import (
    BuyerCreateDTO,
    BuyerUpdateDTO,
    CommercialOperationCreateDTO,
    ContributionPolicyCreateDTO,
    MemberCreateDTO,
    MemberSupplyCommitmentCreateDTO,
    MemberUpdateDTO,
    PriceFixationCreateDTO,
    ProductionCostUpdateDTO,
    ProductionRecordCreateDTO,
    QualityInspectionCreateDTO,
    SaleDeliveryCreateDTO,
    StockReservationCreateDTO,
    TransactionCreateDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.domain.bank_statement import parse_csv_content, read_csv_statement
from coopera.domain.exceptions import DuplicateEntityError, ValidationError
from coopera.domain.value_objects import (
    AllocationMethod,
    BankEntryDirection,
    BankReconciliationStatus,
    BuyerType,
    CommercialModality,
    CostCategory,
    SaleDeliveryType,
    StockReservationStatus,
    TransactionType,
)
from coopera.infrastructure.database.connection import get_session_factory
from tests.integration.test_owner_decisions_r7 import _Shop

D = Decimal
TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)


def _id() -> str:
    return str(uuid4())


def _run(sql: str, **values) -> None:
    with get_session_factory()() as session:
        session.execute(text(sql), values)
        session.commit()


@pytest.fixture
def shop(db_session):
    app = QApplication.instance() or QApplication([])
    made = _Shop()
    made.svcs.finance_service.ensure_default_categories()
    for modality in ("COOP_LED", "MEDIATED_DIRECT"):
        made.svcs.contribution_service.create_policy(
            ContributionPolicyCreateDTO(
                f"Regra {modality}", modality, D(5), TODAY - timedelta(days=5), reference_document="Ata"
            )
        )
    made.cocoa = made.product("Cacau")
    yield made
    app.processEvents()


# ------------------------------------------------------------------ R24: reserva vencida libera o estoque
def _reserve(shop, quantity="100", expires=TODAY):
    return shop.svcs.stock_reservation_service.create_reservation(
        StockReservationCreateDTO(_id(), shop.cocoa, D(quantity), expires_on=expires, unit="kg")
    )


def test_an_expired_reservation_frees_the_stock_by_itself(shop):
    shop.stock_up(shop.cocoa, "100")
    kept = _reserve(shop)
    free = lambda: shop.svcs.inventory_service.get_product_balance(shop.cocoa).available_balance  # noqa: E731
    assert free() == D(0), "vale até o fim do dia do prazo"
    _run("UPDATE stock_reservations SET expires_on = :d", d=str(YESTERDAY))

    assert free() == D(100)
    [listed] = [b for b in shop.svcs.inventory_service.get_stock_position() if b.product_id == shop.cocoa]
    assert listed.available_balance == D(100)
    service = shop.svcs.stock_reservation_service
    assert [r.status for r in service.list_reservations()] == [StockReservationStatus.EXPIRED]
    assert service.list_reservations(status=StockReservationStatus.ACTIVE) == []
    assert [r.id for r in service.list_reservations(status=StockReservationStatus.EXPIRED)] == [kept.id]
    with pytest.raises(ValidationError, match="venceu em"):
        service.release_reservation(kept.id)
    assert BooksCheckService().run().problems == 0
    shop.sell_on(shop.cocoa, "10", "5", TODAY)
    assert BooksCheckService().run().problems == 0


def test_an_expired_reservation_is_not_consumed_by_a_delivery(shop):
    shop.stock_up(shop.cocoa, "20")
    kept = _reserve(shop, "10")
    sale = shop.sell_on(shop.cocoa, "10", "5", TODAY, later=True)
    _run("UPDATE stock_reservations SET expires_on = :d", d=str(YESTERDAY))
    with pytest.raises(ValidationError, match="venceu em"):
        shop.svcs.sale_delivery_service.record_event(
            SaleDeliveryCreateDTO(
                _id(), sale.id, sale.items[0].id, SaleDeliveryType.DELIVERY, D(10), TODAY, reservation_id=kept.id
            )
        )


def test_a_reservation_is_not_born_expired(shop):
    shop.stock_up(shop.cocoa, "10")
    with pytest.raises(ValidationError, match="não pode ser anterior a hoje"):
        _reserve(shop, "5", YESTERDAY)


# ------------------------------------------------------------------ R25: aviso ao inativar
def test_what_the_member_still_has_open(shop):
    account = shop.svcs.member_account_service
    assert account.open_matters(shop.member).lines == ()
    shop.deliver(shop.cocoa, "10")
    release = shop.release(shop.cocoa, "4")
    shop.svcs.price_fixation_service.create_fixation(
        PriceFixationCreateDTO(
            _id(), shop.member, shop.cocoa, TODAY, D(4), D(5), unit="kg", custody_authorization_id=release.id
        )
    )
    shop.release(shop.cocoa, "1")
    said = "\n".join(account.open_matters(shop.member).lines)
    assert "1,0 kg de Cacau liberados para venda sem preço fixado" in said
    _run("UPDATE products SET name = 'Cacau fino' WHERE id = :i", i=shop.cocoa)
    _run("UPDATE price_fixations SET unit = 'KG'")
    renamed = "\n".join(account.open_matters(shop.member).lines)
    assert renamed == said.replace("Cacau", "Cacau fino"), "o preço já fixado não volta como pendente"
    assert "5,0 kg de Cacau" in said and "R$ 20,00" in said


def test_the_screen_warns_before_deactivating(shop, monkeypatch):
    from coopera.presentation.views.members_view import MembersView

    shop.deliver(shop.cocoa, "10")
    view = MembersView(shop.svcs.member_service, member_account_service=shop.svcs.member_account_service)
    view.refresh()
    view.table.selectRow(next(i for i, m in enumerate(view.current_members) if m.id == shop.member))
    asked: list[str] = []

    def answer(_parent, _title, message, *_rest):
        asked.append(message)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", staticmethod(answer))
    view.toggle_member_status()
    assert "10,0 kg de Cacau" in asked[0]
    assert shop.svcs.member_service.get_member(shop.member).is_active
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    view.toggle_member_status()
    assert not shop.svcs.member_service.get_member(shop.member).is_active, "avisa, mas não proíbe"


# ------------------------------------------------------------------ R26: corrigir entrega de quem saiu
def test_a_reversed_delivery_of_an_inactive_member_can_be_corrected(shop):
    service = shop.svcs.receiving_service
    first = shop.deliver(shop.cocoa, "10")
    service.reverse(first.id, _id(), service.get(first.id).version, "peso errado")
    shop.svcs.member_service.deactivate_member(shop.member)
    proposal = ReceivingProposalDTO(
        command_id=_id(), receipt_id=_id(), member_id=shop.member, origin_id=shop.origin, product_id=shop.cocoa,
        unit="kg", measurement_mode="DIRECT", occurred_on=TODAY, measured_quantity=D(9),
    )
    with pytest.raises(ValidationError, match="cooperado ativo"):
        service.submit_proposal(proposal)
    fixed = service.submit_proposal(replace(proposal, previous_receipt_id=first.id))
    done = service.confirm(ReceivingDecisionDTO(fixed.id, _id(), fixed.version, D(9)))
    assert done.accepted_quantity == D(9)


# ------------------------------------------------------------------ R27: código interno
def test_two_members_never_share_the_internal_code(shop):
    service = shop.svcs.member_service
    first = service.create_member(MemberCreateDTO(name="Ana Um", internal_code="c-001"))
    service.deactivate_member(first.id)
    with pytest.raises(DuplicateEntityError, match="Ana Um"):
        service.create_member(MemberCreateDTO(name="Bia Dois", internal_code=" C-001 "))
    other = service.create_member(MemberCreateDTO(name="Bia Dois", internal_code="C-002"))
    with pytest.raises(DuplicateEntityError, match="C-001"):
        service.update_member(MemberUpdateDTO(id=other.id, name="Bia Dois", internal_code="C-001"))
    _run("UPDATE members SET internal_code = 'c-001' WHERE id = :i", i=other.id)
    kept = service.update_member(MemberUpdateDTO(id=other.id, name="Bia", internal_code="c-001", phone="91999990000"))
    assert kept.phone == "91999990000", "repetição antiga não impede corrigir o telefone"


# ------------------------------------------------------------------ R28 e R29: extrato em CSV
@pytest.mark.parametrize(
    ("header", "row", "amount", "direction"),
    [
        ("Data;Historico;Valor Bloqueado;Valor", "PIX;7,00;33,00", "33.00", "CREDIT"),
        ("Data;Historico;Saldo (valor);Valor (R$)", "PIX;900,00;-33,00", "33.00", "DEBIT"),
        ("Data;Histórico;Crédito;Débito", "PIX;50,00;", "50.00", "CREDIT"),
        ("Data;Histórico;Crédito;Débito", "Tarifa;;5,00", "5.00", "DEBIT"),
        ("Data;Histórico;Débito (R$);Crédito (R$)", "Tarifa;-5,00;0,00", "5.00", "DEBIT"),
        ("Data;Histórico;Valor;Débito/Crédito", "Tarifa;5,00;D", "5.00", "DEBIT"),
        ("Data;Lançamento;Valor Crédito;Valor Débito", "Tarifa;;5,00", "5.00", "DEBIT"),
        ("Data;Doc/Data;Histórico;Tipo;Valor", "9;PIX;C;5,00", "5.00", "CREDIT"),
        ("Conta;Data_Mov;Nr_Doc;Historico;Valor;Deb_Cred", "9;TARIFA;5.00;D", "5.00", "DEBIT"),
        ("Data;Histórico;Valor;Tipo", "Tarifa;5,00;DÉB", "5.00", "DEBIT"),
        ("Data;Histórico;Valor;Natureza", "Tarifa;5,00;Db", "5.00", "DEBIT"),
        ("Data;Histórico;Valor;Sinal", "Tarifa;5,00;-", "5.00", "DEBIT"),
        ("Data;Histórico;Valor;Movimentação", "Tarifa;5,00;Débito", "5.00", "DEBIT"),
        ("Data;Histórico;Valor (Crédito/Débito);Tipo", "Tarifa;100,00;D", "100.00", "DEBIT"),
        ("Data;Histórico;Valor", "Tarifa;5,00 D", "5.00", "DEBIT"),
        ("Data;Histórico;Crédito;Débito", "Estorno;-9,00;", "9.00", "DEBIT"),
        ("Data;Histórico;Valor Tarifa;Valor Lançamento", "PIX;1,00;-9,00", "9.00", "DEBIT"),
        ("Data;Histórico;Cred.;Deb.", "Tarifa;;9,00", "9.00", "DEBIT"),
        ("Data;Histórico;Valor;Tipo", "Tarifa;5,00;D - Débito", "5.00", "DEBIT"),
        ("Data;Memo;Amount;Type", "Fee;5.00;DEBIT", "5.00", "DEBIT"),
        ("Data;Histórico;Vlr. (R$)", "Tarifa;-5,00", "5.00", "DEBIT"),
        ("Data;Tipo;Natureza;Valor", "PIX;D;5,00", "5.00", "DEBIT"),
        ("Data;Conta Débito;Conta Crédito;Valor", ";1234;5,00", "5.00", "CREDIT"),
        ("Data Balancete;Histórico;Valor;Data", "Tarifa;5,00;{d}", "5.00", "CREDIT"),
    ],
)
def test_the_statement_reads_the_right_column(header, row, amount, direction):
    day = f"{TODAY:%d/%m/%Y}"
    first = "01/01/2020" if header.startswith("Data Balancete") else day
    line = f"001;{day};{row}" if header.startswith("Conta") else f"{first};{row.format(d=day)}"
    [entry] = parse_csv_content(f"{header}\n{line}\n")
    assert (entry.amount, entry.direction, entry.occurred_on) == (D(amount), BankEntryDirection(direction), TODAY)


def test_the_statement_refuses_what_it_cannot_tell():
    day = f"{TODAY:%d/%m/%Y}"
    with pytest.raises(ValidationError, match="crédito e em débito"):
        parse_csv_content(f"Data;Histórico;Crédito;Débito\n{day};PIX;50,00;5,00\n")
    with pytest.raises(ValidationError, match="Valor"):
        parse_csv_content(f"Data;Histórico;Valor Bloqueado\n{day};PIX;50,00\n")


@pytest.mark.parametrize("header", ["Data;Valor;Valor", "Data;Valor Pago;Valor Original", "Data;Crédito;Crédito;Débito"])
def test_the_statement_does_not_guess_between_two_columns(header):
    with pytest.raises(ValidationError, match="mais de uma"):
        parse_csv_content(f"{header}\n{TODAY:%d/%m/%Y};1,00;2,00;\n")


@pytest.mark.parametrize(
    ("header", "line", "reason"),
    [
        ("Data;Histórico;Valor;Crédito;Débito", "{d};Tarifa;-100,00;;", "Crédito e Débito estão vazios"),
        ("Data;Histórico;Valor", ";Tarifa;-100,00", "não tem data"),
        ("Data,Histórico,Valor", "{d},PIX,100,50", "mais dados do que colunas"),
        ("Data,Histórico,Valor,", "{d},PIX,-1234,56", "mais dados do que colunas"),
        ("Data;Tipo;Natureza;Valor", "{d};Crédito;D;5,00", "uma coluna diz crédito"),
    ],
)
def test_no_amount_is_lost_in_silence(header, line, reason):
    with pytest.raises(ValidationError, match=reason):
        parse_csv_content(f"{header}\n{line.format(d=f'{TODAY:%d/%m/%Y}')}\n")


def test_only_the_lines_without_a_side_are_doubtful():
    day = f"{TODAY:%d/%m/%Y}"
    read = lambda *lines: read_csv_statement(  # noqa: E731
        "Data;Histórico;Valor;Tipo\n" + "\n".join(f"{day};{line}" for line in lines)
    ).side_unknown
    assert [r.description for r in read("Tarifa;1,00;D", "Saque;9,00;Saque", "Estorno;-5,00;C")] == ["Saque"]
    assert read("Tarifa;-1,00;Tarifa", "PIX;9,00;PIX") == [], "o arquivo usa sinal"
    assert read("Tarifa;1,00;D;", "PIX;9,00;C;") == []


def test_balance_lines_are_not_money():
    day = f"{TODAY:%d/%m/%Y}"
    lines = [
        "00/00/0000;Saldo Anterior;1.234,56", f"{day};Tarifa;-100,00", f"{day};S A L D O;1.134,56",
        f"{day};Saldo do dia;1.134,56", f"{day};Saldo da venda 12;10,00", f"{day};Total;44,00",
        f"{day};SALDO ANTERIOR EM 30/11;1,00", f"{day};SALDO FINAL DO DIA;1,00", f"{day};SDO ANTERIOR;1,00",
        f"{day};SALDO TOTAL DISPONÍVEL DIA;1,00", f"{day};SALDO APLIC AUT MAIS;1,00", f"{day};SUBTOTAL;1,00",
    ]
    read = read_csv_statement("Data;Histórico;Valor\n" + "\n".join(lines))
    assert [(r.description, r.amount) for r in read.rows] == [("Tarifa", D(100)), ("Saldo da venda 12", D(10))]
    assert (read.skipped_balances, read.side_unknown) == (10, [])


def test_a_windows_file_keeps_the_debits(tmp_path):
    path = tmp_path / "extrato.csv"
    day = f"{TODAY:%d/%m/%Y}"
    path.write_bytes(f"Data;Lançamento;Valor Crédito;Valor Débito\n{day};PIX;50,00;\n{day};Tarifa mês;;100,00\n".encode("cp1252"))
    rows = parse_csv_content(read_statement_file(path))
    assert [(r.description, r.amount, r.direction.value) for r in rows] == [
        ("PIX", D(50), "CREDIT"), ("Tarifa mês", D(100), "DEBIT"),
    ]


@pytest.mark.parametrize(("body", "asks"), [("PIX;50,00;", True), ("PIX;50,00;X", True), ("PIX;50,00;C", False), ("PIX;-50,00;", False)])
def test_the_screen_asks_when_nothing_tells_income_from_expense(shop, monkeypatch, tmp_path, body, asks):
    from PySide6.QtWidgets import QFileDialog

    from coopera.presentation.views.bank_reconciliation_panel import BankReconciliationPanel

    path = tmp_path / "extrato.csv"
    path.write_text(f"Data;Histórico;Valor;Tipo\n{TODAY:%d/%m/%Y};{body}\n", encoding="utf-8")
    asked: list[str] = []
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(path), "")))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda _p, _t, message, *_r: asked.append(message) or QMessageBox.StandardButton.No),
    )
    panel = BankReconciliationPanel(shop.svcs.bank_reconciliation_service)
    panel._on_import()
    assert bool(asked) is asks
    assert len(shop.svcs.bank_reconciliation_service.list_entries()) == (0 if asks else 1)


def test_city_is_not_taken_for_the_document_number():
    rows = parse_csv_content(f"Data;Cidade;Validade;Valor\n{TODAY:%d/%m/%Y};Acará;x;50,00\n")
    assert rows[0].external_fitid is None


# ------------------------------------------------------------------ R30: unidade da colheita
def _harvest(shop, unit):
    return ProductionRecordCreateDTO(
        production_date=TODAY, member_id=shop.member, product_id=shop.cocoa, quantity=D(10), unit=unit
    )


def test_harvest_uses_the_unit_of_the_product(shop):
    service = shop.svcs.production_service
    with pytest.raises(ValidationError, match="medido em kg"):
        service.record_production(_harvest(shop, "saca"))
    saved = service.record_production(_harvest(shop, "KG"))
    assert saved.unit == "KG", "a grafia digitada fica; as somas não diferenciam maiúsculas"
    _run("UPDATE production_records SET unit = 'saca'")
    kept = service.correct_production(saved.id, replace(_harvest(shop, "saca"), quantity=D(12)), reason="peso")
    assert (kept.quantity, kept.unit) == (D(12), "saca"), "a colheita antiga ainda pode ser corrigida"
    fixed = service.correct_production(saved.id, replace(_harvest(shop, "kg"), quantity=D(720)), reason="unidade")
    assert fixed.unit == "kg"


def test_the_harvest_form_does_not_let_the_unit_be_typed(shop):
    from coopera.presentation.dialogs.production_dialog import ProductionDialog

    members, products = shop.svcs.member_service.list_members(), shop.svcs.product_service.list_products()
    assert ProductionDialog(members, products).unit_input.isReadOnly()


# ------------------------------------------------------------------ R31: contratos
def test_a_contract_fulfilled_without_a_sale_says_so(shop):
    from coopera.presentation.views.contracts_supply_panel import ContractsSupplyPanel

    service = shop.svcs.contract_supply_service
    item = shop.contract(shop.cocoa, "100")
    done = service.record_item_delivery(item, D(100))
    assert done.items[0].manual_quantity == D(100)
    panel = ContractsSupplyPanel(
        service, shop.svcs.buyer_service, shop.svcs.product_service, shop.svcs.member_service,
        contract_fulfillment_service=shop.svcs.contract_fulfillment_service, sale_service=shop.svcs.sale_service,
    )
    panel.status_combo.setCurrentIndex(1)
    panel.refresh()
    assert "informado à mão" in panel.table_contracts.item(0, 3).text()
    assert "informado à mão" in panel.table_contracts.item(0, 5).text()


def test_an_offer_must_fit_the_contract(shop):
    service = shop.svcs.contract_supply_service
    item = shop.contract(shop.cocoa, "100")
    contract = service.list_contracts()[0].id
    honey = shop.product("Mel")
    offer = lambda product: service.create_member_commitment(  # noqa: E731
        MemberSupplyCommitmentCreateDTO(shop.member, product, TODAY + timedelta(days=3), D(5), "kg", contract)
    )
    with pytest.raises(ValidationError, match="não está neste contrato"):
        offer(honey)
    offer(shop.cocoa)
    service.record_item_delivery(item, D(100))
    with pytest.raises(ValidationError, match="já foi cumprido"):
        offer(shop.cocoa)


# ------------------------------------------------------------------ R32: comprador
def test_a_buyer_can_be_corrected_and_deactivated_on_screen(shop, monkeypatch):
    from coopera.presentation.dialogs import buyers_dialog
    from coopera.presentation.dialogs.buyers_dialog import BuyersDialog

    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    service = shop.svcs.buyer_service
    screen = BuyersDialog(service)
    screen.table.selectRow(next(i for i, b in enumerate(screen.buyers) if b.id == shop.buyer))

    def type_phone(dialog):
        dialog.phone_input.setText("(91) 98888-0000")
        return dialog.DialogCode.Accepted

    monkeypatch.setattr(buyers_dialog.BuyerDialog, "exec", type_phone)
    screen.btn_edit.click()
    assert service.get_buyer(shop.buyer).phone == "(91) 98888-0000"
    screen.btn_toggle.click()
    assert not service.get_buyer(shop.buyer).is_active
    assert screen.selected().id == shop.buyer, "a seleção continua no mesmo comprador"
    screen.btn_toggle.click()
    assert service.get_buyer(shop.buyer).is_active


def test_a_repeated_document_says_who_has_it(shop):
    service = shop.svcs.buyer_service
    first = service.create_buyer(BuyerCreateDTO("Feira Um", BuyerType.FEIRANTE, document="11222333000181"))
    service.deactivate_buyer(first.id)
    with pytest.raises(ValidationError, match=r"Feira Um.*inativo"):
        service.create_buyer(BuyerCreateDTO("Feira Dois", BuyerType.FEIRANTE, document="11.222.333/0001-81"))
    back = service.update_buyer(BuyerUpdateDTO(first.id, "Feira Um", BuyerType.FEIRANTE, document="11222333000181"))
    assert back.is_active


# ------------------------------------------------------------------ R37: travas que só a tela fazia
def test_a_revocation_never_comes_before_the_release(shop):
    shop.deliver(shop.cocoa, "10")
    release = shop.release(shop.cocoa, "10")
    with pytest.raises(ValidationError, match="anterior à liberação"):
        shop.svcs.custody_authorization_service.revoke_authorization(
            release.id, reason="engano", revocation_date=YESTERDAY
        )


def _operation(shop, **change):
    dto = CommercialOperationCreateDTO(
        _id(), CommercialModality.MEDIATED_DIRECT, TODAY, shop.member, "Feira", "Cacau", D(10), "kg", D(100)
    )
    return replace(dto, **change)


def test_an_operation_is_assessed_only_once(shop):
    operation = shop.svcs.commercial_operation_service.record_operation(_operation(shop))
    assess = lambda command: shop.svcs.contribution_service.assess_contribution(  # noqa: E731
        command_id=command, modality=CommercialModality.MEDIATED_DIRECT, operation_type="CommercialOperation",
        operation_id=operation.id, member_id=shop.member, operation_date=TODAY, base_amount=D(100),
    )
    first = assess("a")
    assert assess("a").id == first.id
    with pytest.raises(ValidationError, match="já foi apurada"):
        assess("b")
    assert "R$ 5,00 de contribuição ainda não cobrada" in shop.svcs.member_account_service.open_matters(shop.member).lines


def test_an_inspection_belongs_to_the_delivery_it_names(shop):
    honey, brought = shop.product("Mel"), shop.deliver(shop.cocoa, "10")
    other = shop.svcs.member_service.create_member(MemberCreateDTO(name="Outra Pessoa")).id
    record = shop.svcs.quality_inspection_service.record_inspection
    with pytest.raises(ValidationError, match="outro produto"):
        record(QualityInspectionCreateDTO(honey, TODAY, "REJECTED", receiving_id=brought.id))
    with pytest.raises(ValidationError, match="outro cooperado"):
        record(QualityInspectionCreateDTO(shop.cocoa, TODAY, "REJECTED", receiving_id=brought.id, member_id=other))
    record(QualityInspectionCreateDTO(shop.cocoa, TODAY, "APPROVED", receiving_id=brought.id, member_id=shop.member))


def _payment(shop, amount, kind=TransactionType.SAIDA):
    category = next(c for c in shop.svcs.finance_service.list_categories() if c.category_type == kind)
    return shop.svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=TODAY, transaction_type=kind, amount=D(amount), category_id=category.id, description="x"
        )
    )


def test_costs_never_add_up_to_more_than_the_payment(shop):
    for amount in ("30", "20", "1"):
        shop.cost_on(shop.cocoa, amount, TODAY)
    costs = {c.amount: c.id for c in shop.svcs.cost_service.list_costs()}
    link, paid = shop.svcs.cost_service.link_to_transaction, _payment(shop, "50")
    link(costs[D(30)], paid.id)
    link(costs[D(20)], paid.id)
    link(costs[D(20)], paid.id)
    with pytest.raises(ValidationError, match=r"R\$ 50,00"):
        link(costs[D(1)], paid.id)
    with pytest.raises(ValidationError, match="saída"):
        link(costs[D(1)], _payment(shop, "50", TransactionType.ENTRADA).id)
    _run("UPDATE financial_transactions SET amount = '40.00' WHERE id = :i", i=paid.id)
    old = ProductionCostUpdateDTO(
        id=costs[D(20)], cost_date=TODAY, category=CostCategory.INPUTS, description="Adubo", amount=D(15),
        allocation_method=AllocationMethod.DIRECT, product_id=shop.cocoa,
    )
    assert shop.svcs.cost_service.update_cost(old, reason="valor").amount == D(15), "o excesso antigo pode diminuir"
    with pytest.raises(ValidationError, match="não cabe"):
        shop.svcs.cost_service.update_cost(replace(old, amount=D(16)), reason="valor")


def test_a_matched_statement_line_is_not_ignored(shop):
    bank = shop.svcs.bank_reconciliation_service
    money = _payment(shop, "50", TransactionType.ENTRADA)
    bank.import_statement(
        f"Data;Descricao;Valor\n{TODAY:%d/%m/%Y};PIX;50,00\n", source_format="CSV", source_filename="a.csv"
    )
    [entry] = bank.list_entries()
    bank.reconcile_entry(entry.id, transaction_id=money.id)
    with pytest.raises(ValidationError, match="Desvincule"):
        bank.ignore_entry(entry.id, "não é nosso")
    assert bank.list_entries()[0].reconciliation_status == BankReconciliationStatus.MATCHED


def test_repeating_a_command_with_other_data_is_refused(shop):
    operations = shop.svcs.commercial_operation_service
    first = _operation(shop)
    saved = operations.record_operation(first)
    assert operations.record_operation(first).id == saved.id
    for change in ({"quantity": D(9)}, {"operation_date": YESTERDAY}, {"product_name": "Mel"}, {"buyer_name": "Outro"}, {"unit": "saca"}):
        with pytest.raises(ValidationError, match="outros dados"):
            operations.record_operation(replace(first, **change))

    shop.deliver(shop.cocoa, "10")
    release = shop.release(shop.cocoa, "10")
    fixations = shop.svcs.price_fixation_service
    price = PriceFixationCreateDTO(
        _id(), shop.member, shop.cocoa, TODAY, D(5), D(5), unit="kg", custody_authorization_id=release.id
    )
    kept = fixations.create_fixation(price)
    assert fixations.create_fixation(price).id == kept.id
    for change in ({"fixed_quantity": D(6)}, {"unit_price": D(7)}, {"fixation_date": YESTERDAY}):
        with pytest.raises(ValidationError, match="outros dados"):
            fixations.create_fixation(replace(price, **change))
