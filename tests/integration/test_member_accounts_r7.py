# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O que o produtor vê e assina (rodada 7, etapa 2, 23/12/2026).

R6, R8, R9 e R11: extrato e Prestação de Contas. R10: histórico do estoque. R18 e R22: cooperado do
lançamento de caixa. R23: data da entrega intermediada.
"""

import re
from datetime import date, timedelta
from decimal import Decimal
from html import unescape
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.dtos import (
    CommercialOperationCreateDTO,
    CommercialOperationDeliveryCreateDTO,
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    TransactionCreateDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.report_service import ReportService
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    CommercialModality,
    TitleOriginType,
    TitleType,
    TransactionType,
)
from coopera.presentation.views.finance_view import FinanceView, LinkTransactionMemberDialog
from tests.integration.test_numbers_on_paper_r6 import _Renderer
from tests.integration.test_sale_origin_never_exceeds_release import (
    DELIVERY,
    RETURN,
    TODAY,
    _OriginShop,
    _run,
)

D = Decimal


@pytest.fixture
def shop(db_session):
    app = QApplication.instance() or QApplication([])
    yield _OriginShop()
    app.processEvents()


def _paper(tmp_path, build):
    renderer = _Renderer()
    build(ReportService(pdf_renderer=renderer), tmp_path / "papel.pdf")
    return renderer


def _statement(shop, tmp_path):
    return _paper(tmp_path, lambda s, path: s.generate_member_statement_pdf(shop.member, None, None, path))


def _accountability(tmp_path):
    return _paper(tmp_path, lambda s, path: s.generate_contribution_accountability_pdf(None, None, path))


def _rows(html):
    """Linhas de tabela do papel, cada uma como lista de células em texto."""
    return [
        [re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", cell))).strip() for cell in re.findall(r"<td.*?</td>", row, re.DOTALL)]
        for row in re.findall(r"<tr.*?</tr>", html, re.DOTALL)
    ]


def _returned_sale(shop):
    release = shop.released("10")
    sale = shop.later_sale("10")
    shop.inform(sale, "10", release=release)
    shop.event(sale, DELIVERY, "10", accepted="10")
    shop.event(sale, RETURN, "4")


# ------------------------------------------------------------------ R6 e R8: contribuição cancelada
def test_the_statement_says_which_contribution_is_cancelled(shop, tmp_path):
    _returned_sale(shop)
    paper = _statement(shop, tmp_path)
    rows = [row for row in _rows(paper.html) if "Regra 5%" in row]
    assert sorted((row[3], row[4], row[5]) for row in rows) == [
        ("R$ 48,00", "R$ 2,40", "Calculada"), ("R$ 80,00", "R$ 4,00", "Cancelada"),
    ]
    assert "Total das contribuições que valem: R$ 2,40" in paper.text


def test_accountability_does_not_add_the_cancelled_base(shop, tmp_path):
    _returned_sale(shop)
    row = next(row for row in _rows(_accountability(tmp_path).html) if row and row[0] == "Regra 5%")
    assert row[3:7] == ["1", "R$ 48,00", "R$ 0,00", "R$ 2,40"]
    report = shop.svcs.contribution_service.build_accountability_report(TODAY, TODAY)
    assert (report.total_pending, report.total_cancelled) == (D("2.40"), D("4.00"))


# ------------------------------------------------------------------ R11: linha para assinar
def test_accountability_has_lines_to_sign(shop, tmp_path):
    text = _accountability(tmp_path).text
    assert "Assinatura do Representante Legal" in text
    assert "Conselho Fiscal" in text


# ------------------------------------------------------------------ R9: o que o produtor trouxe
def test_the_statement_shows_what_was_brought_and_refused(shop, tmp_path):
    receiving = shop.svcs.receiving_service
    for net, accepted, reason in (("30", "25", "umidade alta"), ("8", "0", "mofo")):
        row = receiving.submit_proposal(
            ReceivingProposalDTO(
                command_id=str(uuid4()), receipt_id=str(uuid4()), member_id=shop.member, origin_id=shop.origin,
                product_id=shop.cacau, unit="kg", measurement_mode="DIRECT", occurred_on=TODAY, measured_quantity=D(net),
            )
        )
        receiving.confirm(ReceivingDecisionDTO(row.id, str(uuid4()), row.version, D(accepted), reason))
    paper = _statement(shop, tmp_path)
    rows = [row[4:] for row in _rows(paper.html) if len(row) == 9]
    assert sorted(rows) == [
        ["30,00 kg", "5,00 kg", "25,00 kg", "0,00 kg", "25,00 kg"], ["8,00 kg", "8,00 kg", "0,00 kg", "0,00 kg", "0,00 kg"],
    ]
    assert "Recusado: umidade alta" in paper.text
    assert "Recusado: mofo" in paper.text


# ------------------------------------------------------------------ R10: nome da revogação no histórico
def test_stock_history_names_the_revocation(shop):
    shop.revoke(shop.released("10"))
    labels = {
        (m.reference_type, m.custody_regime): m.movement_type_label
        for m in shop.svcs.inventory_service.list_movements(product_id=shop.cacau)
    }
    assert labels["CUSTODY_AUTHORIZATION_REVOKE", "OWN"] == "Revogação de Liberação (Saída Próprio)"
    assert labels["CUSTODY_AUTHORIZATION_REVOKE", "CUSTODY"] == "Revogação de Liberação (Volta à Custódia)"
    assert labels["CUSTODY_AUTHORIZATION", "OWN"] == "Liberação de Custódia (Entrada Próprio)"


# ------------------------------------------------------------------ R18 e R22: cooperado do lançamento
def _cash(shop, member=None):
    finance = shop.svcs.finance_service
    finance.ensure_default_categories()
    category = next(c for c in finance.list_categories() if c.category_type == TransactionType.SAIDA)
    return finance.record_transaction(
        TransactionCreateDTO(
            transaction_type=TransactionType.SAIDA, category_id=category.id, amount=D(50),
            transaction_date=TODAY, description="Adiantamento", member_id=member,
        )
    )


def _member_of(shop, tx_id):
    return next(t for t in shop.svcs.finance_service.list_transactions() if t.id == tx_id).member_id


def test_saving_the_link_of_an_inactive_member_keeps_it(shop, monkeypatch):
    said = []
    for kind in ("warning", "information"):
        monkeypatch.setattr(QMessageBox, kind, lambda *args: said.append(args[2]))
    tx = _cash(shop, shop.member)
    shop.svcs.member_service.deactivate_member(shop.member)
    view = FinanceView(shop.svcs.finance_service, shop.svcs.member_service)
    view.refresh()
    view.table.setCurrentCell(0, 0)
    opened = []

    def save(dialog):
        opened.append(dialog.member_combo.currentText())
        dialog._on_save()
        return dialog.result()

    monkeypatch.setattr(LinkTransactionMemberDialog, "exec", save)
    view.open_link_member_dialog()
    assert "Ana" in opened[0]
    assert _member_of(shop, tx.id) == shop.member


def test_the_link_can_still_be_removed_or_changed(shop):
    tx = _cash(shop, shop.member)
    finance = shop.svcs.finance_service
    assert finance.update_transaction_member(tx.id, shop.other[0]).member_id == shop.other[0]
    assert finance.update_transaction_member(tx.id, None).member_id is None


def test_cash_from_a_title_stays_with_the_member_of_the_title(shop):
    titles, finance = shop.svcs.title_service, shop.svcs.finance_service
    title = titles.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE, issue_date=TODAY, first_due_date=TODAY, total_amount=D(50),
            origin_type=TitleOriginType.MANUAL, description="Repasse", member_id=shop.member,
        )
    )[0]
    titles.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=title.id, command_id=str(uuid4()), settlement_date=TODAY, amount=D(50)
        )
    )
    tx = finance.list_transactions()[0]
    assert tx.member_id == shop.member
    for wrong in (shop.other[0], None):
        with pytest.raises(ValidationError, match="o cooperado é o do título"):
            finance.update_transaction_member(tx.id, wrong)
    assert _member_of(shop, tx.id) == shop.member
    # Base antiga, trocada antes da trava: dá para voltar ao cooperado do título.
    _run("UPDATE financial_transactions SET member_id=:m WHERE id=:id", m=shop.other[0], id=tx.id)
    finance.update_transaction_member(tx.id, shop.member)
    assert _member_of(shop, tx.id) == shop.member


def test_cash_from_a_title_of_another_station_is_corrected_there(shop):
    tx = _cash(shop)
    _run("UPDATE financial_transactions SET description='Baixa de título: Repasse' WHERE id=:id", id=tx.id)
    with pytest.raises(ValidationError, match="não está nesta estação"):
        shop.svcs.finance_service.update_transaction_member(tx.id, shop.member)


# ------------------------------------------------------------------ R23: data da entrega intermediada
def test_a_mediated_delivery_cannot_come_before_the_operation(shop):
    operation = shop.svcs.commercial_operation_service.record_operation(
        CommercialOperationCreateDTO(
            command_id=str(uuid4()), modality=CommercialModality.MEDIATED_DIRECT, operation_date=TODAY - timedelta(days=2),
            member_id=shop.member, buyer_name="Comprador", product_name="Cacau", quantity=D(10), unit="kg",
            gross_amount=D(80),
        )
    )

    def deliver(day: date):
        return shop.svcs.automatic_contribution_service.register_operation_delivery(
            CommercialOperationDeliveryCreateDTO(
                command_id=str(uuid4()), operation_id=operation.id, delivery_date=day, delivered_quantity=D(5),
                accepted_quantity=D(5), unit_price=D(8),
            )
        )

    with pytest.raises(ValidationError, match="anterior à operação"):
        deliver(TODAY - timedelta(days=3))
    deliver(TODAY - timedelta(days=2))
    deliver(TODAY)
