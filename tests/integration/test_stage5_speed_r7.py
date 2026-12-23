# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Etapa 5 da rodada 7: o que era lento (O1 a O7), sem mudar o que o usuário lê."""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import event

from coopera.application import member_privacy, report_service
from coopera.application.member_service import MemberService
from coopera.application.report_service import MAX_TABLE_ROWS, ReportService
from coopera.application.session_context import AuthenticatedUserDTO, SessionContext
from coopera.domain.entities import (
    Buyer,
    FinancialCategory,
    FinancialTransaction,
    Member,
    Product,
    Sale,
    SaleItem,
)
from coopera.domain.value_objects import BuyerType, PaymentMethod, TransactionType, UserRole
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.cooperative_repo import CooperativeRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository

CPFS = ("52998224725", "11144477735", "39053344705")


class _Paper:
    """Guarda o HTML do relatório em vez de desenhar o PDF."""

    html = ""

    def render_html_to_pdf(self, html_content: str, output_path: str | Path) -> Path:
        self.html = html_content
        return Path(output_path)


def _reports(session, paper: _Paper) -> ReportService:
    return ReportService(coop_repo=CooperativeRepository(session=session), pdf_renderer=paper)


def _cash(session, count: int) -> None:
    repo = FinanceRepository(session=session)
    category = repo.add_category(FinancialCategory(name="Vendas", category_type=TransactionType.ENTRADA))
    for number in range(count):
        repo.add_transaction(FinancialTransaction(
            transaction_date=date(2026, 1 + number % 12, 1), description=f"Lançamento {number:05d}",
            amount=Decimal("10.00"), transaction_type=TransactionType.ENTRADA, category_id=category.id,
            payment_method=PaymentMethod.PIX,
        ), commit=False)
    session.commit()


@contextmanager
def _statements(session):
    """Consultas feitas ao banco dentro do bloco."""
    seen: list[str] = []
    engine = session.get_bind()

    def record(_conn, _cursor, statement, *_rest):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_a_long_cash_report_is_drawn_in_blocks_without_losing_a_line(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(report_service, "MAX_TABLE_ROWS", 20)
    _cash(db_session, 45)
    paper = _Paper()
    _reports(db_session, paper).generate_financial_statement_pdf(date(2026, 1, 1), date(2026, 12, 31), tmp_path / "a.pdf")
    blocks = re.findall(r"<table[^>]*><thead>.*?</table>", paper.html, re.DOTALL)
    assert [block.count("Lançamento ") for block in blocks] == [20, 20, 5]
    assert sorted(re.findall(r"Lançamento (\d{5})", paper.html)) == [f"{number:05d}" for number in range(45)]
    heads = [re.findall(r"<thead>.*?</thead>", block, re.DOTALL)[0] for block in blocks]
    assert heads[0] == heads[1] == heads[2]
    assert sum(int(width) for width in re.findall(r'width="(\d+)%"', heads[0])) == 100


@pytest.mark.parametrize("count", [0, 1, 20])
def test_a_short_cash_report_keeps_one_table(db_session, tmp_path, monkeypatch, count):
    monkeypatch.setattr(report_service, "MAX_TABLE_ROWS", 20)
    _cash(db_session, count)
    paper = _Paper()
    _reports(db_session, paper).generate_financial_statement_pdf(None, None, tmp_path / "a.pdf")
    assert paper.html.count("<thead>") == 1
    assert ("Nenhum lançamento no período" in paper.html) == (count == 0)
    assert MAX_TABLE_ROWS >= 100


def test_the_research_workbook_reads_the_items_at_once(db_session, tmp_path):
    product = ProductRepository(session=db_session).add(Product(name="Cacau", default_unit="kg"))
    buyer = BuyerRepository(session=db_session).add(Buyer(name="Fábrica", buyer_type=next(iter(BuyerType))))
    sales = SaleRepository(session=db_session)

    def sell(count):
        for number in range(count):
            item = SaleItem(
                product_id=product.id, quantity=Decimal("2.000"), unit="kg", unit_price=Decimal(5 + number))
            sales.add_with_items(Sale(
                sale_date=date(2026, 5, 1), buyer_id=buyer.id, total_amount=item.subtotal), [item])

    def export():
        with _statements(db_session) as seen:
            path = _reports(db_session, _Paper()).export_anonymized_research_dataset(tmp_path / "base.xlsx", format_type="xlsx")
        return len(seen), path

    sell(2)
    few, _path = export()
    sell(10)
    many, _path = export()
    assert many == few


def _operator(role: UserRole, checks: list) -> AuthenticatedUserDTO:
    return AuthenticatedUserDTO(
        id="op", username="op", full_name="Operador", role=role, is_active=True,
        validate_session=lambda user: bool(checks.append(user)) or True,
    )


@pytest.mark.parametrize(("role", "full"), [(UserRole.ADMINISTRADOR, True), (UserRole.CONSULTA, False)])
def test_a_list_of_members_checks_the_cpf_permission_once(db_session, role, full):
    repo = MemberRepository(session=db_session)
    service = MemberService(repo, AuditRepository(session=db_session))
    counts = []
    for cpf in CPFS:
        repo.add(Member(name=f"Pessoa {cpf[:3]}", cpf=cpf))
        checks: list = []
        with SessionContext.scope_user(_operator(role, checks)):
            shown = [member.cpf for member in service.list_members()]
        counts.append(len(checks))
        assert all((cpf in CPFS) == full for cpf in shown)
    assert len(set(counts)) == 1


def test_the_cpf_answer_is_not_kept_after_the_list(db_session):
    """Trocar de operador na mesma janela não pode herdar a resposta do anterior."""
    MemberRepository(session=db_session).add(Member(name="Ana", cpf=CPFS[0]))
    service = MemberService(MemberRepository(session=db_session), AuditRepository(session=db_session))
    with SessionContext.scope_user(_operator(UserRole.ADMINISTRADOR, [])):
        assert service.list_members()[0].cpf == CPFS[0]
    with SessionContext.scope_user(_operator(UserRole.CONSULTA, [])):
        assert service.list_members()[0].cpf != CPFS[0]
        assert not member_privacy.can_read_cpf()
