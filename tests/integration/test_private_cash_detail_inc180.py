# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 180 — caixa da baixa de título de venda particular (rodada 4, C-03).

Ao baixar um título, o sistema lança no caixa ``"Baixa de título: <descrição do título>"`` com o
cooperado e as observações; o estorno lança ``"Estorno de baixa: ..."`` com o motivo. Para o título de
venda particular, isso mostrava a quem não tem PRIVATE_MEMBER_READ o que o Inc 167 escondeu.

Decisão do responsável pelo produto (13/12/2026, "Esconder detalhe"): sem a permissão, o lançamento
mantém valor, tipo e categoria, para o caixa fechar, mas perde a descrição, o cooperado e as
observações em todas as leituras (lista do caixa, painel, PDF, XLSX, análise gerencial, conciliação).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from openpyxl import load_workbook

from coopera.application.dtos import FinancialTitleSettlementCreateDTO
from coopera.application.private_cash import (
    PRIVATE_CASH_REVERSAL_LABEL,
    PRIVATE_CASH_SETTLEMENT_LABEL,
)
from coopera.application.report_service import ReportService
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.value_objects import UserRole
from tests.integration.test_private_titles_and_documents_inc167 import WITH, WITHOUT, _as, _seed

PRIVATE_AMOUNT = Decimal("2.00")
MEDIATED_AMOUNT = Decimal("3.00")
REASON = "Pix devolvido ao comprador"


class _CaptureHtml:
    def __init__(self) -> None:
        self.html = ""

    def render_html_to_pdf(self, html_content, output_path):
        self.html = html_content
        output_path.write_bytes(b"%PDF-1.4\n%fake\n")
        return output_path


def _settled(reverse: bool = False):
    """Administrador baixa parte do título particular e do mediado (e estorna a particular)."""
    d = _seed()
    _as(UserRole.ADMINISTRADOR)
    titles = d["svcs"].title_service

    def settle(title_id: str, amount: Decimal):
        return titles.settle_title(
            FinancialTitleSettlementCreateDTO(
                title_id=title_id,
                command_id=str(uuid4()),
                settlement_date=date(2026, 12, 10),
                amount=amount,
                reason="Recebido em mãos",
            )
        )

    d["private_settlement"] = settle(d["private_title"], PRIVATE_AMOUNT)
    d["mediated_settlement"] = settle(d["mediated_title"], MEDIATED_AMOUNT)
    if reverse:
        titles.reverse_settlement(
            d["private_settlement"].id,
            command_id=str(uuid4()),
            reason=REASON,
            reversal_date=date(2026, 12, 11),
        )
    d["private_description"] = titles.get_title(d["private_title"]).description
    d["mediated_description"] = titles.get_title(d["mediated_title"]).description
    d["full"] = d["svcs"].finance_service.list_transactions()
    return d


def _full_text(d) -> str:
    """Descrição completa da baixa particular (os dois títulos do _seed têm a mesma descrição)."""
    assert d["private_description"] == d["mediated_description"]
    return f"Baixa de título: {d['private_description']}"


def _mediated_text(d) -> str:
    """X-05 (27/12/2026): o caixa da mediada diz o tipo da venda, para não se confundir com a particular."""
    return _full_text(d).replace("operacional (", "operacional sobre venda mediada (")


def _by_amount(txs, amount: Decimal):
    return [t for t in txs if t.amount == amount]


# --- Lista do caixa e painel -----------------------------------------------------------------------


@pytest.mark.parametrize("role", WITHOUT)
def test_cash_list_hides_detail_of_private_settlement(db_session, role):
    d = _settled()
    _as(role)
    finance = d["svcs"].finance_service
    for txs in (finance.list_transactions(), finance.list_recent_transactions(limit=10)):
        (private,) = _by_amount(txs, PRIVATE_AMOUNT)
        (full_private,) = _by_amount(d["full"], PRIVATE_AMOUNT)
        assert private.id == full_private.id
        assert private.description == PRIVATE_CASH_SETTLEMENT_LABEL
        assert private.member_id is None and private.member_name is None
        assert private.member_cpf is None and private.member_community is None
        assert private.notes is None
        assert private.transaction_type == full_private.transaction_type
        assert private.category_id == full_private.category_id
        (mediated,) = _by_amount(txs, MEDIATED_AMOUNT)
        assert mediated.description == _mediated_text(d)
        assert mediated.member_id == d["member"].id
    assert sum(t.amount for t in finance.list_transactions()) == sum(t.amount for t in d["full"])
    summary = finance.get_period_summary(date(2026, 12, 1), date(2026, 12, 31))
    assert summary.total_income >= PRIVATE_AMOUNT + MEDIATED_AMOUNT


@pytest.mark.parametrize("role", WITH)
def test_roles_with_permission_see_the_full_cash_entry(db_session, role):
    d = _settled()
    _as(role)
    (private,) = _by_amount(d["svcs"].finance_service.list_transactions(), PRIVATE_AMOUNT)
    assert d["private_description"] in private.description
    assert private.member_id == d["member"].id
    assert private.notes


def test_reversal_entry_hides_reason_and_member(db_session):
    d = _settled(reverse=True)
    _as(UserRole.FINANCEIRO)
    txs = _by_amount(d["svcs"].finance_service.list_transactions(), PRIVATE_AMOUNT)
    assert sorted(t.description for t in txs) == sorted(
        [PRIVATE_CASH_SETTLEMENT_LABEL, PRIVATE_CASH_REVERSAL_LABEL]
    )
    assert all(t.member_id is None and t.notes is None for t in txs)
    assert all(REASON not in (t.description or "") for t in txs)


def test_financeiro_cannot_relink_member_of_private_cash_entry(db_session):
    d = _settled()
    (full_private,) = _by_amount(d["full"], PRIVATE_AMOUNT)
    _as(UserRole.FINANCEIRO)
    with pytest.raises(ValidationError, match="reservado"):
        d["svcs"].finance_service.update_transaction_member(full_private.id, None)
    _as(UserRole.ADMINISTRADOR)
    (still,) = _by_amount(d["svcs"].finance_service.list_transactions(), PRIVATE_AMOUNT)
    assert still.member_id == d["member"].id


# --- Relatórios ------------------------------------------------------------------------------------


def _cards(html: str) -> str:
    start = html.index("TOTAL DE ENTRADAS")
    return html[start : html.index("SALDO OPERACIONAL") + 300]


@pytest.mark.parametrize("role", WITHOUT)
def test_financial_statement_pdf_hides_detail_but_keeps_totals(db_session, role, tmp_path):
    d = _settled(reverse=True)
    full = _CaptureHtml()
    ReportService(pdf_renderer=full).generate_financial_statement_pdf(
        None, None, tmp_path / "a.pdf"
    )
    _as(role)
    masked = _CaptureHtml()
    ReportService(pdf_renderer=masked).generate_financial_statement_pdf(
        None, None, tmp_path / "b.pdf"
    )
    assert full.html.count(_full_text(d)) == full.html.count(_mediated_text(d)) == 1 and "Estorno de baixa: " in full.html
    assert masked.html.count(_mediated_text(d)) == 1 and _full_text(d) not in masked.html and "Estorno de baixa: " not in masked.html
    assert PRIVATE_CASH_SETTLEMENT_LABEL in masked.html
    assert PRIVATE_CASH_REVERSAL_LABEL in masked.html
    assert _cards(masked.html) == _cards(full.html)


@pytest.mark.parametrize("role", WITHOUT)
def test_financial_xlsx_hides_detail_and_member(db_session, role, tmp_path):
    d = _settled()
    _as(role)
    path = ReportService().export_financial_xlsx(None, None, tmp_path / "fin.xlsx")
    cells = [
        list(row) for row in load_workbook(path, read_only=True).active.iter_rows(values_only=True)
    ]
    assert sum(1 for r in cells if _mediated_text(d) in r) == 1
    assert not any(_full_text(d) in r for r in cells)
    (private_row,) = [r for r in cells if PRIVATE_CASH_SETTLEMENT_LABEL in r]
    assert not private_row[4]  # coluna Cooperado vazia


@pytest.mark.parametrize("role", [UserRole.ADMINISTRADOR, UserRole.FINANCEIRO])
def test_member_statement_pdf_leaves_out_private_cash_for_everyone(db_session, role, tmp_path):
    d = _settled()
    _as(role)
    capture = _CaptureHtml()
    ReportService(pdf_renderer=capture).generate_member_statement_pdf(
        d["member"].id, None, None, tmp_path / "m.pdf"
    )
    assert _full_text(d) not in capture.html
    assert capture.html.count(_mediated_text(d)) == 1  # só a baixa do título mediado
    assert PRIVATE_CASH_SETTLEMENT_LABEL not in capture.html
    assert "R$ 2,00" not in capture.html and "R$ 3,00" in capture.html


@pytest.mark.parametrize("role", WITHOUT)
def test_management_ledger_hides_detail(db_session, role):
    d = _settled()
    _as(role)
    report = d["svcs"].management_service.analyze(date(2026, 12, 1), date(2026, 12, 31))
    descriptions = [r.description for r in report.entries]
    assert PRIVATE_CASH_SETTLEMENT_LABEL in descriptions
    assert descriptions.count(_mediated_text(d)) == 1 and _full_text(d) not in descriptions
    assert report.income >= PRIVATE_AMOUNT + MEDIATED_AMOUNT


# --- Conciliação bancária --------------------------------------------------------------------------


def _bank_entry(d, amount: str) -> str:
    _as(UserRole.ADMINISTRADOR)
    bank = d["svcs"].bank_reconciliation_service
    bank.import_statement(
        f"Data;Descrição;Valor\n10/12/2026;Pix recebido;{amount}\n", source_format="CSV"
    )
    return next(e.id for e in bank.list_entries() if e.amount == Decimal(amount.replace(",", ".")))


def test_reconciliation_suggests_masked_cash_entry_and_not_the_private_settlement(db_session):
    d = _settled()
    entry_id = _bank_entry(d, "2,00")
    bank = d["svcs"].bank_reconciliation_service
    admin_kinds = {(s.target_kind, s.target_id) for s in bank.suggest_matches(entry_id)}
    assert ("SETTLEMENT", d["private_settlement"].id) in admin_kinds

    _as(UserRole.FINANCEIRO)
    suggestions = bank.suggest_matches(entry_id)
    assert all(s.target_id != d["private_settlement"].id for s in suggestions)
    (tx_suggestion,) = [s for s in suggestions if s.target_kind == "TRANSACTION"]
    assert tx_suggestion.description == f"Lançamento: {PRIVATE_CASH_SETTLEMENT_LABEL}"
    with pytest.raises(EntityNotFoundError):
        bank.reconcile_entry(entry_id, settlement_id=d["private_settlement"].id)
    bank.reconcile_entry(entry_id, transaction_id=tx_suggestion.target_id)
