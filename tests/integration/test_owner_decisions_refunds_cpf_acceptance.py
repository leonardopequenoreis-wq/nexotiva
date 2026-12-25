# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Decisões do responsável pelo produto em 23/12/2026: estorno à parte, CPF escondido e aceite que se desfaz."""

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import openpyxl
import pytest
from PySide6.QtWidgets import QApplication

from coopera.application.books_check_service import BooksCheckService
from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    MemberCreateDTO,
    OperationalDocumentCreateDTO,
    TransactionCreateDTO,
)
from coopera.application.finance_service import FinanceService
from coopera.application.member_privacy import visible_text
from coopera.domain.calculations import CashTotals
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import (
    BuyerType,
    ContractStatus,
    RejectionDestination,
    SaleDeliveryType,
    TitleOriginType,
    TitleType,
    TransactionType,
    UserRole,
)
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.presentation.dialogs import sale_deliveries_dialog
from coopera.utils.formatting import mask_cpf, member_labels
from tests.integration.test_contribution_on_accepted_delivery import (
    _assessments,
    _coop_setup,
    _policy,
    _sale_delivery,
)
from tests.integration.test_corrections_r6 import _last_audit
from tests.integration.test_inc204_sale_payments import _receive, _send
from tests.integration.test_real_use_by_every_role import TODAY, D, _become, _contract, _gap, _Shop
from tests.integration.test_ux_jornada_09_sincronizacao import (  # noqa: F401 (two_stations é fixture)
    _activate_and_pair_via_services,
    _as_device,
    two_stations,
)

DELIVERY, RETURN = SaleDeliveryType.DELIVERY, SaleDeliveryType.RETURN
CPF, HIDDEN = "529.982.247-25", "***.982.247-**"


@pytest.fixture
def coop(db_session):
    app = QApplication.instance() or QApplication([])
    yield _Shop()
    app.processEvents()


# ------------------------------------------------------------------ estornos à parte
def _cash(coop):
    """Recebeu 2.000 (e estornou 50 de outro recebimento); pagou 790 e estornou."""
    coop.svcs.finance_service.ensure_default_categories()
    titles = coop.svcs.title_service

    def paid_and_undone(kind, amount, undone=True):
        [title] = titles.create_title(
            FinancialTitleCreateDTO(
                title_type=kind, issue_date=TODAY, first_due_date=TODAY, total_amount=D(amount),
                origin_type=TitleOriginType.MANUAL, description=f"Título de {amount}", member_id=coop.member,
            )
        )
        paid = titles.settle_title(
            FinancialTitleSettlementCreateDTO(
                command_id=str(uuid4()), title_id=title.id, settlement_date=TODAY, amount=D(amount)
            )
        )
        if undone:
            titles.reverse_settlement(paid.id, command_id=str(uuid4()), reason="Conta errada", reversal_date=TODAY)

    paid_and_undone(TitleType.RECEIVABLE, "2000", undone=False)
    paid_and_undone(TitleType.PAYABLE, "790")
    paid_and_undone(TitleType.RECEIVABLE, "50")


def test_an_undone_payment_is_not_income_on_any_screen(coop):
    _cash(coop)
    month = coop.svcs.finance_service.get_monthly_summary(TODAY.year, TODAY.month)
    assert (month.total_income, month.total_expenses) == (D("2050.00"), D("790.00"))
    assert (month.refunds_in, month.refunds_out, month.net_balance) == (D("790.00"), D("50.00"), D("2000.00"))
    assert month.refunds_note == "Conta também estornos: + R$ 790,00 e − R$ 50,00"

    panel = coop.svcs.dashboard_service.get_metrics(TODAY)
    assert (panel.current_month_income, panel.current_month_balance) == (D("2050.00"), D("2000.00"))
    assert panel.current_month_refunds_note == month.refunds_note

    report = coop.svcs.management_service.analyze(TODAY.replace(day=1), TODAY)
    assert (report.income, report.expenses, report.refunds, report.net_cash) == (2050, 790, 740, 2000)
    assert [p.net for p in report.months] == [2000]
    assert sum(c.amount for c in report.expense_categories) == report.expenses

    labels = [t.type_label for t in coop.svcs.finance_service.list_transactions()]
    assert sorted(labels) == ["Entrada", "Entrada", "Estorno (entrada)", "Estorno (saída)", "Saída"]


def test_an_undone_payment_is_not_income_on_paper(coop, tmp_path):
    _cash(coop)
    pages = []
    reports = coop.svcs.report_service
    reports.pdf_renderer = type("Page", (), {"render_html_to_pdf": lambda _s, html, path: pages.append(html) or path})()
    reports.generate_financial_statement_pdf(TODAY, TODAY, tmp_path / "caixa.pdf")
    reports.generate_member_statement_pdf(coop.member, TODAY, TODAY, tmp_path / "extrato.pdf")
    for shown in ("R$ 2.050,00", "R$ 790,00", "R$ 2.000,00", "+ R$ 790,00 e − R$ 50,00", "Estorno (entrada)"):
        assert shown in pages[0]
    assert "2.840,00" not in pages[0]
    assert "Estornado: R$ 790,00" in pages[1] and "Estornado: R$ 50,00" in pages[1] and "2.840,00" not in pages[1]

    sheet = openpyxl.load_workbook(
        reports.export_financial_xlsx(TODAY, TODAY, tmp_path / "caixa.xlsx")
    )["Financeiro"]
    rows = [[c.value for c in r] for r in sheet.iter_rows()]
    assert {r[3]: D(str(r[5])) for r in rows if r[1] == "Resumo"} == {
        "Total de Entradas": 2050, "Total de Saídas": 790, "Estornos que entraram": 790, "Estornos que saíram": 50,
        "Saldo Operacional": 2000,
    }
    assert sum(D(str(r[5])) for r in rows if r[1] == "Entrada") == 2050


def test_the_accountability_report_does_not_call_a_refund_an_expense(coop):
    _cash(coop)
    report = coop.svcs.contribution_service.build_accountability_report(TODAY, TODAY)
    assert report.total_operational_expenses == D("790.00")
    assert "R$ 790,00 em pagamentos foram estornados" in report.refunds_note


def test_a_common_entry_that_says_refund_is_still_income(coop):
    """Quem decide é a ligação com a baixa desfeita, e não a palavra escrita na descrição."""
    coop.svcs.finance_service.record_transaction(
        TransactionCreateDTO(TODAY, "Estorno de baixa: tarifa", D(10), TransactionType.ENTRADA)
    )
    month = coop.svcs.finance_service.get_monthly_summary(TODAY.year, TODAY.month)
    assert (month.total_income, month.refunds_in, month.refunds_note) == (D("10.00"), 0, "")


def test_the_other_station_also_knows_what_is_a_refund(two_stations, tmp_path, monkeypatch):  # noqa: F811
    """A baixa do título não viaja; o lançamento do estorno viaja e se reconhece pelo identificador."""
    stations = two_stations
    _activate_and_pair_via_services(stations, tmp_path, monkeypatch)
    svcs = build_application_services()
    svcs.finance_service.ensure_default_categories()
    for kind, amount in ((TitleType.PAYABLE, "790"), (TitleType.RECEIVABLE, "50")):
        [title] = svcs.title_service.create_title(
            FinancialTitleCreateDTO(
                title_type=kind, issue_date=TODAY, first_due_date=TODAY, total_amount=D(amount),
                origin_type=TitleOriginType.MANUAL, description=f"Título de {amount}",
            )
        )
        paid = svcs.title_service.settle_title(
            FinancialTitleSettlementCreateDTO(
                command_id=str(uuid4()), title_id=title.id, settlement_date=TODAY, amount=D(amount)
            )
        )
        svcs.title_service.reverse_settlement(paid.id, command_id=str(uuid4()), reason="Engano", reversal_date=TODAY)
    packet = tmp_path / "caixa.coopera-data"
    _send(stations, "hub", "spoke", packet)
    with _as_device(monkeypatch, stations["spoke_id"]):
        _receive(stations, "hub", "spoke", packet)
    here, there = (
        FinanceRepository(session=stations[name]).get_period_totals(TODAY, TODAY)
        for name in ("hub_session", "spoke_session")
    )
    assert here == there == CashTotals(D(50), D(790), D(790), D(50)) and here.balance == 0
    # Anular só um lado do par, no posto, faria o saldo andar sozinho.
    remote = FinanceService(finance_repo=FinanceRepository(session=stations["spoke_session"]))
    entries = remote.finance_repo.list_transactions()
    assert len(entries) == 4
    for entry in entries:
        with pytest.raises(ValidationError, match="na estação que a registrou"):
            remote.annul_transaction(entry.id, reason="Não reconheço")


# ------------------------------------------------------------------ CPF escondido na Consulta
@pytest.mark.parametrize(
    ("document", "shown"),
    [(CPF, HIDDEN), ("52998224725", HIDDEN), ("11.222.333/0001-81", "11.222.333/0001-81"), ("123", "***"),
     ("", ""), (None, None)],
)
def test_mask_hides_only_cpf(document, shown):
    assert mask_cpf(document) == shown


def test_who_only_consults_sees_part_of_the_cpf(coop, tmp_path):
    svcs = coop.svcs
    member = svcs.member_service.create_member(MemberCreateDTO(name="Bia Silva", cpf=CPF, community="Vila"))
    svcs.member_service.create_member(MemberCreateDTO(name="Bia Silva", community="Outra"))
    person = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Caio", buyer_type=BuyerType.OUTRO_PRIVADO, document=CPF))
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(TODAY, "Diária", D(10), TransactionType.SAIDA, member_id=member.id)
    )
    pages = []
    svcs.report_service.pdf_renderer = type(
        "Page", (), {"render_html_to_pdf": lambda _s, html, path: pages.append(html) or path}
    )()

    def seen():
        pages.clear()
        svcs.report_service.generate_member_statement_pdf(member.id, TODAY, TODAY, tmp_path / "e.pdf")
        svcs.report_service.generate_financial_statement_pdf(TODAY, TODAY, tmp_path / "f.pdf")
        [spent] = svcs.finance_service.list_transactions()
        return (
            svcs.member_service.get_member(member.id).formatted_cpf,
            next(b.document for b in svcs.buyer_service.list_buyers() if b.id == person.id),
            spent.member_cpf,
            "".join(pages),
        )

    for role in (UserRole.ADMINISTRADOR, UserRole.GESTOR, UserRole.FINANCEIRO):
        _become(role)
        assert seen()[0] == CPF and CPF in seen()[3]
    _become(UserRole.TECNICO)
    assert svcs.member_service.get_member(member.id).formatted_cpf == CPF

    _become(UserRole.CONSULTA)
    shown, document, on_entry, paper = seen()
    assert (shown, document, on_entry) == (HIDDEN, HIDDEN, HIDDEN)
    assert HIDDEN in paper and CPF not in paper and "4725" not in paper
    for search in (svcs.member_service.search_members, svcs.buyer_service.search_buyers):
        assert [search(piece) for piece in ("529", "2247-25", "24725", "529.982")] == [[]] * 4
        assert len(search(CPF)) == len(search("52998224725")) == 1
        _become(UserRole.GESTOR)
        assert len(search("24725")) == 1
        _become(UserRole.CONSULTA)


def test_a_cpf_typed_as_the_number_of_a_document_is_also_hidden(coop):
    documents = coop.svcs.document_service
    documents.create_document(
        OperationalDocumentCreateDTO(
            entity_type="MEMBER", entity_id=coop.member, doc_type="Documento Pessoal (RG/CPF)", title=f"CPF {CPF}",
            reference_code="52998224725", notes="Processo 12345678901234",
        )
    )
    [seen] = documents.list_documents()
    assert (seen.title, seen.reference_code) == (f"CPF {CPF}", "52998224725")
    _become(UserRole.CONSULTA)
    [seen] = documents.list_documents()
    assert (seen.title, seen.reference_code, seen.notes) == (f"CPF {HIDDEN}", HIDDEN, "Processo 12345678901234")
    logged, details = _last_audit(coop, "OperationalDocument")
    assert CPF not in logged.details_json and details["title"] == f"CPF {HIDDEN}"


@pytest.mark.parametrize(
    "typed", ["529-982-247-25", "529.982.247/25", "529.982.247 - 25", "529,982,247-25", "529.982.247\u201325", "529 982 247 25"]
)
def test_any_way_of_typing_a_cpf_is_hidden(coop, typed):
    kept = "11.222.333/0001-81 (91) 98888-7777 12345678-1234-4234-8234-a12345678901 23/12/2026 R$ 1.234.567,89"
    assert visible_text(f"{typed} {kept}") == f"{typed} {kept}"
    _become(UserRole.CONSULTA)
    assert visible_text(f"{typed} {kept}") == f"{HIDDEN} {kept}"


def test_two_members_with_the_same_name_do_not_reveal_the_cpf():
    def shown(cpf):
        pair = [
            SimpleNamespace(id=f"m{number}", name="Bia", internal_code=None, community=None, cpf=document)
            for number, document in enumerate((None, cpf))
        ]
        return member_labels(pair)["m1"]

    assert shown(HIDDEN) == "Bia · m1"  # 25/12/2026: sem permissão, uma referência no lugar dos pedaços do CPF
    assert shown(CPF) == "Bia [CPF •••4725]"


# ------------------------------------------------------------------ desfazer um aceite
def _undo(coop, event, reason="Comprador recusou depois"):
    return coop.svcs.sale_delivery_service.undo_acceptance(event.id, reason=reason)


def _with_origin(svcs, quantity=200):
    _policy(svcs, "COOP_LED", "7.50", date(2026, 1, 1))
    member, product, authorization, sale = _coop_setup(svcs)
    svcs.automatic_contribution_service.register_sale_item_origin(
        command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=member.id, quantity=D(quantity),
        custody_authorization_id=authorization.id,
    )
    return member, product, sale


def _status(svcs, member):
    return sorted((a.status.value, a.computed_amount) for a in _assessments(svcs, member.id))


def test_undoing_an_acceptance_reopens_the_contract_and_lets_the_sale_be_cancelled(coop):
    product = coop.stocked()
    item, sale = _contract(coop, product, "40"), coop.sale(product, "40", in_parts=True)
    coop.svcs.contract_fulfillment_service.link_sale_item(
        command_id=str(uuid4()), contract_item_id=item, sale_item_id=sale.items[0].id
    )
    event = coop.event(sale, DELIVERY, "40", accepted="40")

    def contract():
        [row] = coop.svcs.contract_supply_service.list_contracts()
        return row.status, row.items[0].delivered_quantity

    assert contract() == (ContractStatus.FULFILLED, 40)
    undone = _undo(coop, event)
    assert (undone.accepted_quantity, undone.rejected_quantity) == (None, None)
    assert contract() == (ContractStatus.ACTIVE, 0) and coop.own(product) == 60  # o produto não se mexeu
    assert _gap(coop)[0] == 0  # entregue e à espera do aceite: não falta produto
    assert BooksCheckService().run().problems == 0
    _log, details = _last_audit(coop, "SaleDelivery")
    assert (details["event"], details["reason"]) == ("acceptance_undone", "Comprador recusou depois")

    coop.svcs.sale_delivery_service.register_acceptance(event.id, D(40))
    assert contract() == (ContractStatus.FULFILLED, 40)
    _undo(coop, event)
    coop.svcs.sale_service.cancel_sale(sale.id)
    assert _gap(coop) == (40, 100, 60) and coop.own(product) == 100 and BooksCheckService().run().problems == 0


def test_undoing_cancels_the_contribution_and_a_new_acceptance_creates_another(coop):
    svcs = coop.svcs
    member, _product, sale = _with_origin(svcs)
    event = _sale_delivery(svcs, sale, "200.000", "200.000")
    assert _status(svcs, member) == [("CALCULATED", D("150.00"))]
    _undo(coop, event)
    assert _status(svcs, member) == [("CANCELLED", D("150.00"))]
    svcs.sale_delivery_service.register_acceptance(event.id, D(180))
    svcs.sale_delivery_service.register_acceptance(event.id, D(180))  # repetir não cria outra
    assert _status(svcs, member) == [("CALCULATED", D("135.00")), ("CANCELLED", D("150.00"))]
    _undo(coop, event)
    svcs.sale_delivery_service.register_acceptance(event.id, D(200))
    assert _status(svcs, member) == [
        ("CALCULATED", D("150.00")), ("CANCELLED", D("135.00")), ("CANCELLED", D("150.00")),
    ]
    _undo(coop, event)
    svcs.sale_service.cancel_sale(sale.id)
    assert BooksCheckService().run().problems == 0


def test_a_charged_contribution_keeps_the_acceptance(coop):
    svcs = coop.svcs
    member, _product, sale = _with_origin(svcs)
    event = _sale_delivery(svcs, sale, "200.000", "200.000")
    [due] = _assessments(svcs, member.id)
    charged = svcs.contribution_service.recognize_assessment(due.id, create_receivable_title=True, due_date=TODAY)
    with pytest.raises(ValidationError, match="já foi cobrada"):
        _undo(coop, event)
    assert _status(svcs, member) == [("RECOGNIZED", D("150.00"))]
    [kept] = svcs.sale_delivery_service.list_deliveries(sale.id)
    assert kept.accepted_quantity == 200
    svcs.title_service.cancel_title(charged.title_id, reason="Cobrança errada")
    _undo(coop, event)
    assert _status(svcs, member) == [("CANCELLED", D("150.00"))]


def test_only_the_last_acceptance_is_undone_so_no_origin_pays_twice(coop):
    svcs = coop.svcs
    member, _product, sale = _with_origin(svcs)  # origem de 200 kg numa venda de 300
    first = _sale_delivery(svcs, sale, "200.000", "200.000")
    second = _sale_delivery(svcs, sale, "100.000", "100.000")  # sem origem: não gera contribuição
    with pytest.raises(ValidationError, match=r"Desfaça primeiro .* 100,0 kg em 04/12/2026"):
        _undo(coop, first)
    _undo(coop, second)
    _undo(coop, first)
    for event, quantity in ((first, 200), (second, 100)):
        svcs.sale_delivery_service.register_acceptance(event.id, D(quantity))
    assert _status(svcs, member) == [("CALCULATED", D("150.00")), ("CANCELLED", D("150.00"))]


def test_settling_a_refusal_later_does_not_change_the_order_of_the_acceptances(coop):
    svcs = coop.svcs
    _with_origin(svcs, quantity=100)
    [sale] = svcs.sale_service.list_sales()
    _sale_delivery(svcs, sale, "100.000", "100.000")
    second = _sale_delivery(svcs, sale, "100.000", "90.000")
    third = _sale_delivery(svcs, sale, "100.000", "100.000")
    svcs.sale_delivery_service.register_rejection_destination(
        command_id=str(uuid4()), delivery_id=second.id, destination=RejectionDestination.LOSS_OR_DISCARD,
        quantity=D(10), destination_date=TODAY,
    )
    with pytest.raises(ValidationError, match="Desfaça primeiro"):
        _undo(coop, second)
    _undo(coop, third)
    _undo(coop, second)


@pytest.mark.parametrize("destination", [RejectionDestination.RETURNED_TO_STOCK, RejectionDestination.LOSS_OR_DISCARD])
def test_what_was_refused_and_already_settled_is_not_counted_again(coop, destination):
    """40 kg enviados, 30 aceitos, 10 recusados com destino: desfazer o aceite não devolve os 10 ao comprador."""
    product = coop.stocked()
    sale = coop.sale(product, "40", in_parts=True)
    service = coop.svcs.sale_delivery_service
    event = coop.event(sale, DELIVERY, "40", accepted="30")
    service.register_rejection_destination(
        command_id=str(uuid4()), delivery_id=event.id, destination=destination, quantity=D(10), destination_date=TODAY
    )
    stock = 70 if destination == RejectionDestination.RETURNED_TO_STOCK else 60

    def pending():
        [row] = service.get_delivery_summary(sale.id)
        return row.net_delivered_quantity, row.pending_quantity, row.rejected_quantity

    before = pending(), _gap_or_none(coop)
    assert before[0] == (30, 10, 10) and coop.own(product) == stock
    _undo(coop, event)
    assert (pending(), _gap_or_none(coop)) == before and coop.own(product) == stock
    with pytest.raises(ValidationError, match="até 30,0 kg"):
        service.register_acceptance(event.id, D(40))
    again = service.register_acceptance(event.id, D(30))
    assert again.rejection_destination == RejectionDestination.DESTINED
    _undo(coop, event)
    less = service.register_acceptance(event.id, D(25))
    assert less.rejection_destination == RejectionDestination.PENDING and less.rejected_quantity == 15
    with pytest.raises(ValidationError, match="excede"):
        service.register_rejection_destination(
            command_id=str(uuid4()), delivery_id=event.id, destination=destination, quantity=D(6),
            destination_date=TODAY,
        )
    _undo(coop, event)
    coop.svcs.sale_service.cancel_sale(sale.id)  # volta o que ficou com o comprador, e só
    assert coop.own(product) == stock + 30


def _gap_or_none(coop):
    return [
        (r.contracted_remaining, r.in_stock, r.supply_gap)
        for r in coop.svcs.contract_supply_service.get_supply_overview(TODAY, TODAY)
    ]


def test_an_acceptance_is_undone_even_after_a_return(coop):
    product = coop.stocked()
    sale = coop.sale(product, "40", in_parts=True)
    service = coop.svcs.sale_delivery_service
    event = coop.event(sale, DELIVERY, "40", accepted="30")
    coop.event(sale, RETURN, "5")
    with pytest.raises(ValidationError, match="ainda não tem destino"):
        _undo(coop, event)
    service.register_rejection_destination(
        command_id=str(uuid4()), delivery_id=event.id, destination=RejectionDestination.RETURNED_TO_STOCK,
        quantity=D(10), destination_date=TODAY,
    )
    _undo(coop, event)
    assert coop.own(product) == 75
    service.register_acceptance(event.id, D(30))
    _undo(coop, event)
    coop.svcs.sale_service.cancel_sale(sale.id)
    assert coop.own(product) == 100 and BooksCheckService().run().problems == 0


@pytest.mark.parametrize("role", [UserRole.FINANCEIRO, UserRole.TECNICO, UserRole.CONSULTA])
def test_only_manager_or_administrator_undoes_an_acceptance(coop, role):
    sale = coop.sale(coop.stocked(), "40", in_parts=True)
    event = coop.event(sale, DELIVERY, "40", accepted="40")
    _become(role)
    with pytest.raises(PermissionDeniedError):
        _undo(coop, event)
    _become(UserRole.GESTOR)
    with pytest.raises(ValidationError, match="motivo"):
        _undo(coop, event, reason="  ")
    _undo(coop, event)
    with pytest.raises(ValidationError, match="não tem aceite"):
        _undo(coop, event)


def test_the_deliveries_screen_undoes_an_acceptance(coop, monkeypatch):
    sale = coop.sale(coop.stocked(), "40", in_parts=True)
    coop.event(sale, DELIVERY, "40", accepted="40")
    asked = []
    answers = iter([None, "Erro de digitação"])
    monkeypatch.setattr(
        sale_deliveries_dialog, "ask_reason", lambda _p, _t, text, action: asked.append(text) or next(answers)
    )

    def opened():
        dialog = sale_deliveries_dialog.SaleDeliveriesDialog(coop.svcs.sale_delivery_service, sale)
        dialog.events_table.selectRow(0)
        return dialog

    _become(UserRole.FINANCEIRO)
    assert not opened().btn_undo_acceptance.isEnabled()
    _become(UserRole.GESTOR)
    dialog = opened()
    dialog.btn_undo_acceptance.click()  # desistiu
    assert dialog.events[0].accepted_quantity == 40 and "com 40,0 kg aceitos" in asked[0]
    dialog.btn_undo_acceptance.click()
    assert dialog.events[0].accepted_quantity is None
    dialog.events_table.selectRow(0)
    assert not dialog.btn_undo_acceptance.isEnabled() and dialog.btn_acceptance.isEnabled()
