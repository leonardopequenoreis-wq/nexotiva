# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração do Incremento I2.1 (Inc 105): Títulos Financeiros (F01/F03/CND06)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import create_engine, text

from coopera.application.dtos import (
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    MemberCreateDTO,
    TransactionCreateDTO,
    UserDTO,
)
from coopera.application.finance_service import FinanceService
from coopera.application.member_service import MemberService
from coopera.application.session_context import SessionContext
from coopera.application.title_service import TitleService
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    PaymentMethod,
    TitleOriginType,
    TitleStatus,
    TitleType,
    TransactionType,
    UserRole,
)
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    get_current_schema_revision,
    run_database_migrations,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository


def _as_admin() -> UserDTO:
    admin = UserDTO(
        id=str(uuid4()),
        username="admin.i21",
        full_name="Administrador I2.1",
        role=UserRole.ADMINISTRADOR,
        is_active=True,
    )
    SessionContext.set_current_user(admin)
    return admin


def test_create_installment_titles_splits_cent_exact_and_validates_fields(db_session):
    """F01: criação de título único ou parcelado preserva soma exata em centavos (Decimal)."""
    _as_admin()
    mem_svc = MemberService(
        member_repo=MemberRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    )
    member = mem_svc.create_member(MemberCreateDTO(name="Maria Produtora"))
    svc = TitleService()

    # R$ 100,00 em 3 parcelas -> 33,34 + 33,33 + 33,33 = 100,00 exato
    titles = svc.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE,
            issue_date=date(2026, 12, 1),
            first_due_date=date(2026, 12, 15),
            total_amount=Decimal("100.00"),
            installments=3,
            installment_interval_days=30,
            origin_type=TitleOriginType.MEMBER_SETTLEMENT,
            origin_id=str(uuid4()),
            member_id=member.id,
            description="Acerto de safra — Maria",
        )
    )
    assert len(titles) == 3
    assert [t.installment_number for t in titles] == [1, 2, 3]
    assert all(t.total_installments == 3 for t in titles)
    assert [t.original_amount for t in titles] == [Decimal("33.34"), Decimal("33.33"), Decimal("33.33")]
    assert sum((t.original_amount for t in titles), Decimal("0.00")) == Decimal("100.00")
    assert [t.due_date for t in titles] == [date(2026, 12, 15), date(2027, 1, 14), date(2027, 2, 13)]
    assert all(t.status == TitleStatus.OPEN for t in titles)


def test_partial_settlement_idempotency_overpayment_guard_and_reversal(db_session, monkeypatch):
    """F01 / Invariantes #5 e #10: baixa parcial, idempotência por command_id, bloqueio de excedente e estorno atômico."""
    _as_admin()
    mem_svc = MemberService(
        member_repo=MemberRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    )
    fin_svc = FinanceService(
        finance_repo=FinanceRepository(session=db_session),
        member_repo=MemberRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    )
    member = mem_svc.create_member(MemberCreateDTO(name="Carlos Cooperado"))
    svc = TitleService()

    title = svc.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.RECEIVABLE,
            issue_date=date(2026, 12, 1),
            first_due_date=date(2026, 12, 20),
            total_amount=Decimal("500.00"),
            origin_type=TitleOriginType.SALE,
            origin_id=str(uuid4()),
            member_id=member.id,
            description="Venda PNAE #001",
        )
    )[0]

    # 1. Baixa parcial de R$ 200,00 com command_id idempotente
    cmd1 = str(uuid4())
    s1 = svc.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=title.id,
            command_id=cmd1,
            settlement_date=date(2026, 12, 5),
            amount=Decimal("200.00"),
            payment_method=PaymentMethod.PIX,
            record_in_finance=True,
        )
    )
    assert s1.amount == Decimal("200.00")
    assert s1.financial_transaction_id is not None

    # Reenvio idempotente com mesmo command_id não duplica baixa nem lançamento financeiro
    s1_retry = svc.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=title.id,
            command_id=cmd1,
            settlement_date=date(2026, 12, 5),
            amount=Decimal("200.00"),
            payment_method=PaymentMethod.PIX,
            record_in_finance=True,
        )
    )
    assert s1_retry.id == s1.id
    t_after_1 = svc.get_title(title.id)
    assert t_after_1.settled_amount == Decimal("200.00")
    assert t_after_1.remaining_amount == Decimal("300.00")
    assert t_after_1.status == TitleStatus.PARTIALLY_SETTLED
    assert len(fin_svc.list_transactions()) == 1

    # Reuso do mesmo command_id com outro valor é recusado
    with pytest.raises(ValidationError, match="identificador"):
        svc.settle_title(
            FinancialTitleSettlementCreateDTO(
                title_id=title.id,
                command_id=cmd1,
                settlement_date=date(2026, 12, 5),
                amount=Decimal("100.00"),
                payment_method=PaymentMethod.PIX,
            )
        )

    # 2. Proteção contra recebimento excedente (> R$ 300,00 restante)
    with pytest.raises(ValidationError, match="excede"):
        svc.settle_title(
            FinancialTitleSettlementCreateDTO(
                title_id=title.id,
                command_id=str(uuid4()),
                settlement_date=date(2026, 12, 6),
                amount=Decimal("300.01"),
                payment_method=PaymentMethod.TRANSFERENCIA,
            )
        )

    # 3. Quitação restante de R$ 300,00 -> SETTLED
    s2 = svc.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=title.id,
            command_id=str(uuid4()),
            settlement_date=date(2026, 12, 7),
            amount=Decimal("300.00"),
            payment_method=PaymentMethod.TRANSFERENCIA,
            record_in_finance=True,
        )
    )
    t_paid = svc.get_title(title.id)
    assert t_paid.status == TitleStatus.SETTLED
    assert t_paid.remaining_amount == Decimal("0.00")
    assert len(fin_svc.list_transactions()) == 2

    # 4. Estorno da 2ª baixa (R$ 300,00) com idempotência e lançamento compensatório
    rev_cmd = str(uuid4())
    rev = svc.reverse_settlement(
        s2.id,
        command_id=rev_cmd,
        reason="DOC devolvido pelo banco",
        reversal_date=date(2026, 12, 8),
    )
    assert rev.is_reversal is True
    assert rev.reversed_settlement_id == s2.id
    assert rev.financial_transaction_id is not None

    # Reenvio idempotente do estorno não duplica
    rev_again = svc.reverse_settlement(
        s2.id,
        command_id=rev_cmd,
        reason="DOC devolvido pelo banco",
        reversal_date=date(2026, 12, 8),
    )
    assert rev_again.id == rev.id

    # Segundo estorno com outro command_id sobre a mesma baixa é bloqueado
    with pytest.raises(ValidationError, match="estornada"):
        svc.reverse_settlement(
            s2.id,
            command_id=str(uuid4()),
            reason="Tentativa duplicada",
            reversal_date=date(2026, 12, 8),
        )

    t_reopened = svc.get_title(title.id)
    assert t_reopened.status == TitleStatus.PARTIALLY_SETTLED
    assert t_reopened.settled_amount == Decimal("200.00")
    assert t_reopened.remaining_amount == Decimal("300.00")
    # 2 entradas (200 + 300) + 1 saída compensatória (300) -> saldo líquido de caixa = R$ 200,00
    txs = fin_svc.list_transactions()
    assert len(txs) == 3
    net_cash = sum(
        (tx.amount if tx.transaction_type == TransactionType.ENTRADA else -tx.amount for tx in txs),
        Decimal("0.00"),
    )
    assert net_cash == Decimal("200.00")


def test_projected_cash_flow_separates_realized_from_projected_and_overdue(db_session):
    """F03: caixa projetado separa saldo realizado de recebíveis/pagáveis previstos e vencidos."""
    _as_admin()
    fin_svc = FinanceService(
        finance_repo=FinanceRepository(session=db_session),
        member_repo=MemberRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    )
    fin_svc.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = fin_svc.list_categories()
    in_cat = next(c for c in cats if c.category_type == TransactionType.ENTRADA)
    fin_svc.record_transaction(
        TransactionCreateDTO(
            transaction_date=date(2026, 12, 1),
            description="Saldo inicial caixa",
            amount=Decimal("1000.00"),
            transaction_type=TransactionType.ENTRADA,
            category_id=in_cat.id,
        )
    )

    svc = TitleService()
    # Recebível vencido (05/12) de R$ 400,00
    svc.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.RECEIVABLE,
            issue_date=date(2026, 11, 20),
            first_due_date=date(2026, 12, 5),
            total_amount=Decimal("400.00"),
            origin_type=TitleOriginType.SALE,
            description="PNAE vencido",
        )
    )
    # Recebível a vencer dentro de 30 dias (20/12) de R$ 600,00
    svc.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.RECEIVABLE,
            issue_date=date(2026, 12, 1),
            first_due_date=date(2026, 12, 20),
            total_amount=Decimal("600.00"),
            origin_type=TitleOriginType.SALE,
            description="PAA a vencer",
        )
    )
    # Pagável a vencer dentro de 30 dias (18/12) de R$ 350,00
    svc.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE,
            issue_date=date(2026, 12, 1),
            first_due_date=date(2026, 12, 18),
            total_amount=Decimal("350.00"),
            origin_type=TitleOriginType.MEMBER_SETTLEMENT,
            description="Repasse cooperado",
        )
    )

    proj = svc.get_projected_cash_flow(as_of=date(2026, 12, 8), horizon_days=30)
    assert proj.realized_balance == Decimal("1000.00")
    assert proj.overdue_receivables == Decimal("400.00")
    assert proj.upcoming_receivables == Decimal("600.00")
    assert proj.overdue_payables == Decimal("0.00")
    assert proj.upcoming_payables == Decimal("350.00")
    assert proj.projected_balance == Decimal("1650.00")


def test_cancel_title_blocks_when_partially_settled_and_migration_012_to_013(tmp_path, db_session):
    """Cancelamento só é permitido sem baixa; migração 012 -> 013 cria tabelas sem perder dados."""
    _as_admin()
    svc = TitleService()
    t = svc.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE,
            issue_date=date(2026, 12, 1),
            first_due_date=date(2026, 12, 30),
            total_amount=Decimal("150.00"),
            origin_type=TitleOriginType.MANUAL,
            description="Frete programado",
        )
    )[0]
    svc.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=t.id,
            command_id=str(uuid4()),
            settlement_date=date(2026, 12, 2),
            amount=Decimal("50.00"),
            payment_method=PaymentMethod.DINHEIRO,
            record_in_finance=False,
        )
    )
    with pytest.raises(ValidationError, match="baixa"):
        svc.cancel_title(t.id, reason="Cancelamento indevido")

    # Migração 012 -> 013 em banco isolado
    db_file = tmp_path / "leg_012.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = get_alembic_config(db_url)
    command.upgrade(cfg, "012_receiving_inventory_bridge")
    assert get_current_schema_revision(db_url=db_url) == "012_receiving_inventory_bridge"
    old_rev, new_rev = run_database_migrations(target_revision="013_financial_titles", db_url=db_url)
    assert old_rev == "012_receiving_inventory_bridge"
    assert new_rev == "013_financial_titles"

    eng = create_engine(db_url)
    try:
        with eng.connect() as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table'")
                ).fetchall()
            }
            assert "financial_titles" in tables
            assert "financial_title_settlements" in tables
    finally:
        eng.dispose()
