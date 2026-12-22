# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração de I2.2 (Política Livre de Contribuição CND04/D07) e I2.3 (Modalidades Comerciais CND03 + Conta Operacional Individual F07/CND05)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from alembic import command
from sqlalchemy import create_engine, text

from coopera.application.commercial_operation_service import CommercialOperationService
from coopera.application.contribution_service import ContributionService
from coopera.application.dtos import (
    CommercialOperationCreateDTO,
    ContributionPolicyCreateDTO,
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    UserDTO,
)
from coopera.application.finance_service import FinanceService
from coopera.application.member_account_service import MemberAccountService
from coopera.application.member_service import MemberService
from coopera.application.product_service import ProductService
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.receiving_service import ReceivingService
from coopera.application.report_service import ReportService
from coopera.application.session_context import SessionContext
from coopera.application.title_service import TitleService
from coopera.domain.value_objects import (
    CommercialModality,
    ContributionAssessmentStatus,
    ContributionPolicyState,
    PaymentMethod,
    TitleOriginType,
    TitleType,
    UserRole,
)
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    get_current_schema_revision,
    run_database_migrations,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository


def _as_admin() -> UserDTO:
    admin = UserDTO(
        id=str(uuid4()),
        username="admin.i22",
        full_name="Administrador I2.2",
        role=UserRole.ADMINISTRADOR,
        is_active=True,
    )
    SessionContext.set_current_user(admin)
    return admin


class _CapturePdf:
    def __init__(self) -> None:
        self.last_html = ""

    def render_html_to_pdf(self, html_content: str, output_path: str | Path) -> Path:
        self.last_html = html_content
        out = Path(output_path)
        out.write_bytes(b"%PDF-1.4\n%stub\n")
        return out


def test_contribution_policy_three_states_and_historical_immutability(db_session):
    """D07 / CND04: 3 estados distintos (UNCONFIGURED != EXEMPT_ZERO != CONFIGURED_RATE), sem 15% padrão e sem retroatividade."""
    _as_admin()
    contrib = ContributionService()
    mem = MemberService(
        member_repo=MemberRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    ).create_member(MemberCreateDTO(name="Produtora Luzia"))

    # 1. Nenhuma política configurada -> UNCONFIGURED (NÃO equivale a 0% deliberado nem 15%)
    state0, pol0 = contrib.resolve_policy(CommercialModality.COOP_LED, date(2026, 12, 1))
    assert state0 == ContributionPolicyState.UNCONFIGURED
    assert pol0 is None

    a_unconf = contrib.assess_contribution(
        command_id=str(uuid4()),
        modality=CommercialModality.COOP_LED,
        operation_type="SALE",
        operation_id=str(uuid4()),
        member_id=mem.id,
        operation_date=date(2026, 12, 1),
        base_amount=Decimal("1000.00"),
    )
    assert a_unconf.policy_state == ContributionPolicyState.UNCONFIGURED
    assert a_unconf.applied_rate_percent is None
    assert a_unconf.computed_amount == Decimal("0.00")
    assert a_unconf.title_id is None

    # 2. Cooperativa configura explicitamente 0,00% -> EXEMPT_ZERO
    p_zero = contrib.create_policy(
        ContributionPolicyCreateDTO(
            name="Isenção assembleia 2026",
            applicable_modality=CommercialModality.COOP_LED.value,
            rate_percent=Decimal("0.00"),
            effective_from=date(2026, 1, 1),
            effective_to=date(2026, 6, 30),
            reference_document="Ata AGE 01/2026",
        )
    )
    state_z, pol_z = contrib.resolve_policy(CommercialModality.COOP_LED, date(2026, 3, 15))
    assert state_z == ContributionPolicyState.EXEMPT_ZERO
    assert pol_z is not None and pol_z.id == p_zero.id

    # 3. Cooperativa configura 7,50% a partir de 01/07/2026 -> CONFIGURED_RATE
    p_75 = contrib.create_policy(
        ContributionPolicyCreateDTO(
            name="Custeio operacional 7,5%",
            applicable_modality=CommercialModality.COOP_LED.value,
            rate_percent=Decimal("7.50"),
            effective_from=date(2026, 7, 1),
            reference_document="Ata AGE 02/2026",
        )
    )
    cmd_hist = str(uuid4())
    op_hist = str(uuid4())
    a_hist = contrib.assess_contribution(
        command_id=cmd_hist,
        modality=CommercialModality.COOP_LED,
        operation_type="SALE",
        operation_id=op_hist,
        member_id=mem.id,
        operation_date=date(2026, 8, 10),
        base_amount=Decimal("1000.00"),
    )
    assert a_hist.policy_state == ContributionPolicyState.CONFIGURED_RATE
    assert a_hist.applied_rate_percent == Decimal("7.50")
    assert a_hist.computed_amount == Decimal("75.00")

    # Idempotência por command_id não duplica
    a_hist_retry = contrib.assess_contribution(
        command_id=cmd_hist,
        modality=CommercialModality.COOP_LED,
        operation_type="SALE",
        operation_id=op_hist,
        member_id=mem.id,
        operation_date=date(2026, 8, 10),
        base_amount=Decimal("1000.00"),
    )
    assert a_hist_retry.id == a_hist.id

    # 4. Encerrar política de 7,5% em 31/10 deixa novembro sem política vigente (UNCONFIGURED),
    # e criar nova de 12% em 01/11/2026 NÃO altera o cálculo histórico de agosto!
    contrib.close_policy(p_75.id, effective_to=date(2026, 10, 31))
    state_gap, pol_gap = contrib.resolve_policy(CommercialModality.COOP_LED, date(2026, 11, 15))
    assert state_gap == ContributionPolicyState.UNCONFIGURED
    assert pol_gap is None
    contrib.create_policy(
        ContributionPolicyCreateDTO(
            name="Custeio revisado 12%",
            applicable_modality=CommercialModality.COOP_LED.value,
            rate_percent=Decimal("12.00"),
            effective_from=date(2026, 11, 1),
            reference_document="Ata AGE 03/2026",
        )
    )
    a_new = contrib.assess_contribution(
        command_id=str(uuid4()),
        modality=CommercialModality.COOP_LED,
        operation_type="SALE",
        operation_id=str(uuid4()),
        member_id=mem.id,
        operation_date=date(2026, 11, 15),
        base_amount=Decimal("1000.00"),
    )
    assert a_new.applied_rate_percent == Decimal("12.00")
    assert a_new.computed_amount == Decimal("120.00")

    # Registro histórico permanece exatamente 7,50% / R$ 75,00
    reloaded = contrib.get_assessment(a_hist.id)
    assert reloaded.applied_rate_percent == Decimal("7.50")
    assert reloaded.computed_amount == Decimal("75.00")


def test_mediated_direct_and_private_member_operations_create_no_fictitious_stock_or_cash(db_session):
    """CND03 / §5.1: operação mediada e venda particular não geram estoque nem caixa fictícios."""
    _as_admin()
    mem = MemberService(
        member_repo=MemberRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    ).create_member(MemberCreateDTO(name="José Extrativista"))
    prod = ProductService(
        product_repo=ProductRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    ).create_product(ProductCreateDTO(name="Tucumã", default_unit="kg"))
    inv_repo = InventoryRepository(session=db_session)
    fin_svc = FinanceService(
        finance_repo=FinanceRepository(session=db_session),
        member_repo=MemberRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    )
    comm_svc = CommercialOperationService()

    # 1. Entrega direta em negociação mediada (R$ 2.000,00)
    cmd_med = str(uuid4())
    op_med = comm_svc.record_operation(
        CommercialOperationCreateDTO(
            command_id=cmd_med,
            modality=CommercialModality.MEDIATED_DIRECT,
            operation_date=date(2026, 12, 3),
            member_id=mem.id,
            buyer_name="Indústria Cosmética Parceira",
            product_id=prod.id,
            product_name=prod.name,
            quantity=Decimal("200.000"),
            unit="kg",
            gross_amount=Decimal("2000.00"),
            document_reference="Romaneio direto #44",
        )
    )
    # Reenvio idempotente não duplica
    assert comm_svc.record_operation(
        CommercialOperationCreateDTO(
            command_id=cmd_med,
            modality=CommercialModality.MEDIATED_DIRECT,
            operation_date=date(2026, 12, 3),
            member_id=mem.id,
            buyer_name="Indústria Cosmética Parceira",
            product_id=prod.id,
            product_name=prod.name,
            quantity=Decimal("200.000"),
            unit="kg",
            gross_amount=Decimal("2000.00"),
            document_reference="Romaneio direto #44",
        )
    ).id == op_med.id

    # 2. Venda particular declarada de R$ 1.000,00
    op_priv = comm_svc.record_operation(
        CommercialOperationCreateDTO(
            command_id=str(uuid4()),
            modality=CommercialModality.PRIVATE_MEMBER,
            operation_date=date(2026, 12, 4),
            member_id=mem.id,
            buyer_name="Feira local",
            product_id=prod.id,
            product_name=prod.name,
            quantity=Decimal("100.000"),
            unit="kg",
            gross_amount=Decimal("1000.00"),
        )
    )
    assert op_priv.modality == CommercialModality.PRIVATE_MEMBER

    # ZERO estoque fictício e ZERO entrada bruta fictícia no caixa!
    assert inv_repo.list_movements(product_id=prod.id) == []
    assert fin_svc.list_transactions() == []

    # Listagem padrão oculta vendas particulares (privacidade), e include_private=True as expõe
    public_ops = comm_svc.list_operations(member_id=mem.id)
    assert [o.id for o in public_ops] == [op_med.id]
    all_ops = comm_svc.list_operations(member_id=mem.id, include_private=True)
    assert {o.id for o in all_ops} == {op_med.id, op_priv.id}


def test_full_i2_operational_cycle_and_member_account_statement_pdf(db_session, tmp_path):
    """Ciclo completo ponta a ponta (I1 + I2.1 + I2.2 + I2.3): custódia -> obrigação -> adiantamento -> contribuição -> conta individual + PDF."""
    _as_admin()
    mem = MemberService(
        member_repo=MemberRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    ).create_member(MemberCreateDTO(name="Raimunda Silva", community="Boa Esperança"))
    prod = ProductService(
        product_repo=ProductRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    ).create_product(ProductCreateDTO(name="Farinha d'Água", default_unit="kg"))
    rec_svc = ReceivingService()
    title_svc = TitleService()
    contrib_svc = ContributionService()
    acct_svc = MemberAccountService()

    # 1. Recebimento físico em custódia (100 kg aceitos)
    origin = rec_svc.create_origin(mem.id, "Casa de Farinha")
    rid = str(uuid4())
    prop = rec_svc.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid,
            member_id=mem.id,
            origin_id=origin.id,
            product_id=prod.id,
            unit="kg",
            occurred_on=date(2026, 12, 2),
            measurement_mode="DIRECT",
            measured_quantity=Decimal("100.000"),
        )
    )
    rec_svc.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid,
            command_id=str(uuid4()),
            expected_version=prop.version,
            accepted_quantity=Decimal("100.000"),
            reason="",
        )
    )

    # 2. Cooperativa reconhece obrigação a pagar ao cooperado de R$ 1.000,00 (título PAYABLE)
    payable = title_svc.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE,
            issue_date=date(2026, 12, 3),
            first_due_date=date(2026, 12, 20),
            total_amount=Decimal("1000.00"),
            origin_type=TitleOriginType.MEMBER_SETTLEMENT,
            origin_id=rid,
            member_id=mem.id,
            description="Acerto 100 kg Farinha d'Água",
        )
    )[0]

    # 3. Adiantamento / baixa parcial de R$ 300,00 no caixa
    title_svc.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=payable.id,
            command_id=str(uuid4()),
            settlement_date=date(2026, 12, 4),
            amount=Decimal("300.00"),
            payment_method=PaymentMethod.PIX,
            record_in_finance=True,
            reason="Adiantamento de safra",
        )
    )

    # 4. Política livre de contribuição de 8,00% avaliada e reconhecida como título RECEIVABLE de R$ 80,00
    contrib_svc.create_policy(
        ContributionPolicyCreateDTO(
            name="Taxa de custeio livre 8%",
            applicable_modality=CommercialModality.COOP_LED.value,
            rate_percent=Decimal("8.00"),
            effective_from=date(2026, 1, 1),
            reference_document="Ata 2026",
        )
    )
    assessment = contrib_svc.assess_contribution(
        command_id=str(uuid4()),
        modality=CommercialModality.COOP_LED,
        operation_type="MEMBER_SETTLEMENT",
        operation_id=payable.id,
        member_id=mem.id,
        operation_date=date(2026, 12, 3),
        base_amount=Decimal("1000.00"),
    )
    recognized = contrib_svc.recognize_assessment(
        assessment.id,
        create_receivable_title=True,
        due_date=date(2026, 12, 20),
    )
    assert recognized.status == ContributionAssessmentStatus.RECOGNIZED
    assert recognized.title_id is not None

    # 5. Conta Operacional Individual reconciliada centavo por centavo:
    # A pagar aberto: 1000 - 300 = 700,00 | A receber (contribuição): 80,00 | Saldo líquido a repassar: 620,00
    stmt = acct_svc.get_member_account_statement(mem.id, date(2026, 12, 1), date(2026, 12, 31))
    assert len(stmt.custody_deliveries) == 1
    assert stmt.total_payable_original == Decimal("1000.00")
    assert stmt.total_payable_settled == Decimal("300.00")
    assert stmt.total_payable_open == Decimal("700.00")
    assert stmt.total_receivable_open == Decimal("80.00")
    assert stmt.total_contributions_assessed == Decimal("80.00")
    assert stmt.net_payable_balance == Decimal("620.00")

    # 6. Extrato Individual em PDF inclui resumo de obrigações e contribuições
    renderer = _CapturePdf()
    pdf_path = tmp_path / "extrato_ciclo_i2.pdf"
    ReportService(pdf_renderer=renderer).generate_member_statement_pdf(
        mem.id, date(2026, 12, 1), date(2026, 12, 31), pdf_path
    )
    assert pdf_path.is_file()
    assert "Conta Operacional" in renderer.last_html
    assert "620,00" in renderer.last_html
    assert "8,00%" in renderer.last_html


def test_migration_013_to_014_upgrade_and_downgrade(tmp_path):
    """Migração 013_financial_titles -> 014_contributions_and_commercial_modalities e downgrade limpo."""
    db_file = tmp_path / "leg_013.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = get_alembic_config(db_url)
    command.upgrade(cfg, "013_financial_titles")
    assert get_current_schema_revision(db_url=db_url) == "013_financial_titles"

    old_rev, new_rev = run_database_migrations(db_url=db_url)
    assert old_rev == "013_financial_titles"
    assert new_rev == "024_sale_ledger_sync_metadata"

    eng = create_engine(db_url)
    try:
        with eng.connect() as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table'")
                ).fetchall()
            }
            assert {
                "contribution_policies",
                "contribution_assessments",
                "commercial_operations",
            }.issubset(tables)
    finally:
        eng.dispose()

    command.downgrade(cfg, "013_financial_titles")
    assert get_current_schema_revision(db_url=db_url) == "013_financial_titles"
