# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para consolidação de métricas do Dashboard."""

import calendar
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from coopera.application.backup_service import BackupService
from coopera.application.document_service import only_visible_documents
from coopera.application.dtos import (
    ActionableAlertDTO,
    DashboardMetricsDTO,
    LowStockAlertDTO,
    ReceivableAlertDTO,
)
from coopera.application.finance_service import FinanceService
from coopera.application.inventory_service import InventoryService
from coopera.application.member_service import MemberService
from coopera.application.session_context import SessionContext
from coopera.domain.entities import sale_calendar_date
from coopera.domain.receiving import ReceivingStatus
from coopera.domain.value_objects import (
    BankReconciliationStatus,
    ContractStatus,
    DocumentStatus,
    LogisticsScheduleStatus,
    PaymentStatus,
    Permission,
    TitleStatus,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    BankStatementEntryModel,
    CollectionScheduleModel,
    CommercialContractModel,
    FinancialTitleModel,
    OperationalDocumentModel,
    ReceivingModel,
    StockReservationModel,
)
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository
from coopera.utils.formatting import format_count, format_currency, plural

OVERDUE_DAYS_THRESHOLD = 30


class DashboardService:
    """Consolida indicadores operacionais e econômicos para o painel principal."""

    def __init__(
        self,
        member_repo: MemberRepository | None = None,
        finance_repo: FinanceRepository | None = None,
        production_repo: ProductionRepository | None = None,
        sale_repo: SaleRepository | None = None,
        inventory_repo: InventoryRepository | None = None,
        product_repo: ProductRepository | None = None,
        buyer_repo: BuyerRepository | None = None,
    ):
        self.member_repo = member_repo or MemberRepository()
        self.finance_repo = finance_repo or FinanceRepository(session=self.member_repo.session)
        self.production_repo = production_repo or ProductionRepository(session=self.member_repo.session)
        self.sale_repo = sale_repo or SaleRepository(session=self.member_repo.session)
        self.inventory_repo = inventory_repo or InventoryRepository(session=self.member_repo.session)
        self.product_repo = product_repo or ProductRepository(session=self.member_repo.session)
        self.buyer_repo = buyer_repo or BuyerRepository(session=self.member_repo.session)
        self.member_service = MemberService(member_repo=self.member_repo)
        self.finance_service = FinanceService(finance_repo=self.finance_repo, member_repo=self.member_repo)
        self.inventory_service = InventoryService(
            inventory_repo=self.inventory_repo, product_repo=self.product_repo
        )

    def get_metrics(self, reference_date: date | None = None) -> DashboardMetricsDTO:
        """Obtém métricas consolidadas estritamente baseadas em dados reais do banco SQLite."""
        SessionContext.require_any_permission(
            Permission.MEMBER_READ,
            Permission.FINANCE_READ,
            Permission.PRODUCTION_READ,
            Permission.SALES_READ,
            Permission.REPORT_VIEW,
        )
        ref = reference_date or date.today()

        # Total e ativos de cooperados (respeitando MEMBER_READ)
        if SessionContext.has_permission(Permission.MEMBER_READ):
            active_count = self.member_repo.count_active()
            recent_members = self.member_service.list_recent_members(limit=5)
            every_label = self.member_service.member_labels()  # um rótulo por cooperado cadastrado, ativo ou não
            total_count = len(every_label)
        else:
            active_count = 0
            total_count = 0
            recent_members = []
            every_label = {}

        # Resumo financeiro e transações recentes (respeitando FINANCE_READ)
        if SessionContext.has_permission(Permission.FINANCE_READ):
            monthly_summary = self.finance_service.get_monthly_summary(ref.year, ref.month)
            income = monthly_summary.total_income
            expenses = monthly_summary.total_expenses
            balance = monthly_summary.net_balance
            refunds = monthly_summary.refunds_note
            recent_txs = self.finance_service.list_recent_transactions(limit=5)
        else:
            income = Decimal("0.00")
            expenses = Decimal("0.00")
            balance = Decimal("0.00")
            refunds = ""
            recent_txs = []

        # Contagem de entregas de produção no mês e vendas do mês
        _, last_day = calendar.monthrange(ref.year, ref.month)
        m_start = date(ref.year, ref.month, 1)
        m_end = date(ref.year, ref.month, last_day)
        prod_count = (
            self.production_repo.count_period(m_start, m_end)
            if SessionContext.has_permission(Permission.PRODUCTION_READ)
            else 0
        )
        month_sales = (
            self.sale_repo.get_total_sold_in_period(m_start, m_end)
            if SessionContext.has_permission(Permission.SALES_READ)
            else Decimal("0.00")
        )

        # Alertas de estoque baixo: a mesma posição e a mesma regra da tela Estoque (is_low_stock)
        low_stock_alerts: list[LowStockAlertDTO] = []
        if SessionContext.has_permission(Permission.INVENTORY_READ):
            low_stock_alerts = [
                LowStockAlertDTO(
                    product_id=position.product_id,
                    product_name=position.product_name,
                    balance=position.own_balance - position.reserved_balance,
                    unit=position.product_unit,
                )
                for position in self.inventory_service.get_stock_position()
                if position.is_active and position.is_low_stock
            ]
            low_stock_alerts.sort(key=lambda a: (a.balance, a.product_name.lower()))

        # Alertas de contas a receber / em atraso (somente com SALES_READ, em O(1) SQL)
        receivable_alerts: list[ReceivableAlertDTO] = []
        total_receivable_amount = Decimal("0.00")
        overdue_receivables_count = 0
        unverified_receivables_count = 0
        if SessionContext.has_permission(Permission.SALES_READ):
            all_active_sales = self.sale_repo.list_all(include_cancelled=False)
            open_sales = [
                s
                for s in all_active_sales
                if s.effective_payment_status()
                in (PaymentStatus.PENDING, PaymentStatus.PARTIALLY_PAID, PaymentStatus.OVERDUE)
            ]
            if open_sales:
                conflicts = self.sale_repo.conflicting_sale_ids()
                buyers_by_id = {b.id: b.name for b in self.buyer_repo.list_all(include_inactive=True)}
                for s in open_sales:
                    s_day = sale_calendar_date(s.sale_date)
                    days_open = max(0, (ref - s_day).days)
                    is_overdue = (
                        s.payment_status == PaymentStatus.OVERDUE
                        or days_open > OVERDUE_DAYS_THRESHOLD
                    )
                    progress = s.payment_progress()
                    if progress is None or s.id in conflicts:
                        unverified_receivables_count += 1
                        continue
                    remaining = progress[1]
                    if remaining <= Decimal("0.00"):
                        continue  # venda de R$ 0,00 não tem nada a receber
                    total_receivable_amount += remaining
                    if is_overdue:
                        overdue_receivables_count += 1
                    receivable_alerts.append(
                        ReceivableAlertDTO(
                            sale_id=s.id,
                            buyer_name=buyers_by_id.get(s.buyer_id, "Comprador"),
                            sale_date=s_day,
                            total_amount=remaining,
                            payment_status=s.effective_payment_status(),
                            days_open=days_open,
                            is_overdue=is_overdue,
                        )
                    )
                receivable_alerts.sort(key=lambda a: (not a.is_overdue, -a.days_open, -a.total_amount))

        backup_health = (
            BackupService.inspect_backup_health(reference_date=ref)
            if SessionContext.has_permission(Permission.BACKUP_CREATE)
            else None
        )

        return DashboardMetricsDTO(
            active_members_count=active_count,
            total_members_count=total_count,
            current_month_income=income,
            current_month_expenses=expenses,
            current_month_balance=balance,
            current_month_refunds_note=refunds,
            recent_transactions=recent_txs,
            recent_members=recent_members,
            member_labels={m.id: every_label[m.id] for m in recent_members if m.id in every_label},
            current_month_productions_count=prod_count,
            current_month_sales=month_sales,
            low_stock_alerts=low_stock_alerts,
            receivable_alerts=receivable_alerts,
            total_receivable_amount=total_receivable_amount,
            overdue_receivables_count=overdue_receivables_count,
            unverified_receivables_count=unverified_receivables_count,
            backup_health=backup_health,
        )

    def get_actionable_alerts(self, reference_date: date | None = None) -> list[ActionableAlertDTO]:
        """Retorna alertas operacionais acionáveis com destino de drill-down (F31/F32)."""
        SessionContext.require_any_permission(
            Permission.MEMBER_READ,
            Permission.FINANCE_READ,
            Permission.PRODUCTION_READ,
            Permission.SALES_READ,
            Permission.INVENTORY_READ,
            Permission.REPORT_VIEW,
        )
        ref = reference_date or date.today()
        alerts: list[ActionableAlertDTO] = []

        session = self.member_repo.session
        owns_session = session is None
        if owns_session:
            session = get_session_factory()()
        try:
            # 1. Títulos financeiros vencidos (I2.1)
            if SessionContext.has_permission(Permission.FINANCE_READ):
                overdue_titles = session.execute(
                    select(FinancialTitleModel).where(
                        FinancialTitleModel.deleted_at.is_(None),
                        FinancialTitleModel.status.in_(
                            [TitleStatus.OPEN.value, TitleStatus.PARTIALLY_SETTLED.value]
                        ),
                        FinancialTitleModel.due_date < ref,
                    )
                ).scalars().all()
                # DECISÃO (13/12/2026, responsável pelo produto: "Manter o total"): o alerta conta e
                # soma também títulos de vendas particulares, sem detalhe, como a prestação de
                # contas ("uma linha com o total"); o valor fecha com o caixa.
                if overdue_titles:
                    total_open = sum(
                        (
                            Decimal(str(t.original_amount)) - Decimal(str(t.settled_amount))
                            for t in overdue_titles
                        ),
                        Decimal("0.00"),
                    ).quantize(Decimal("0.01"))
                    n = len(overdue_titles)
                    alerts.append(
                        ActionableAlertDTO(
                            code="OVERDUE_TITLES",
                            severity="danger",
                            message=(
                                f"Títulos vencidos: {format_count(n)} {plural(n, 'título', 'títulos')} em aberto "
                                f"totalizando {format_currency(total_open)}."
                            ),
                            action_label="Abrir Títulos",
                            target_view="finance",
                            target_tab=1,
                            count=n,
                        )
                    )

            # 2. Recebimentos pendentes de conferência (I1 / J11-04: destino é o módulo receiving)
            if SessionContext.has_permission(Permission.RECEIVING_READ):
                pending_recs = session.execute(
                    select(ReceivingModel.id).where(
                        ReceivingModel.deleted_at.is_(None),
                        ReceivingModel.status == ReceivingStatus.PENDING.value,
                    )
                ).scalars().all()
                if pending_recs:
                    n = len(pending_recs)
                    alerts.append(
                        ActionableAlertDTO(
                            code="PENDING_RECEIVINGS",
                            severity="warning",
                            message=(
                                f"Recebimentos: {format_count(n)} {plural(n, 'entrega pendente', 'entregas pendentes')} "
                                "de conferência."
                            ),
                            action_label="Recebimentos",
                            target_view="receiving",
                            target_tab=0,
                            count=n,
                        )
                    )

            # 3. Estoque em custódia aguardando autorização comercial (I1/I3)
            if SessionContext.has_permission(Permission.INVENTORY_READ):
                by_regime = self.inventory_repo.get_entries_and_exits_by_regime(
                    match_catalog_unit=True, session=session
                )
                custody_products = sum(
                    1
                    for reg in by_regime.values()
                    if (reg["CUSTODY"][0] - reg["CUSTODY"][1]) > Decimal("0.000")
                )
                if custody_products > 0:
                    alerts.append(
                        ActionableAlertDTO(
                            code="CUSTODY_STOCK_AVAILABLE",
                            severity="info",
                            message=(
                                f"Custódia: {format_count(custody_products)} "
                                f"{plural(custody_products, 'produto com saldo', 'produtos com saldo')} "
                                "em custódia bloqueado para venda."
                            ),
                            action_label="Ver Custódia",
                            target_view="inventory",
                            target_tab=2,
                            count=custody_products,
                        )
                    )

            # 4. Reservas de estoque próximas do vencimento (7 dias — I3)
            if SessionContext.has_any_permission(Permission.INVENTORY_READ, Permission.SALES_READ):
                exp_limit = ref + timedelta(days=7)
                expiring_res = session.execute(
                    select(StockReservationModel.id).where(
                        StockReservationModel.deleted_at.is_(None),
                        StockReservationModel.status == "ACTIVE",
                        StockReservationModel.expires_on.is_not(None),
                        StockReservationModel.expires_on >= ref,  # vencida já liberou o estoque (D2)
                        StockReservationModel.expires_on <= exp_limit,
                    )
                ).scalars().all()
                if expiring_res:
                    n = len(expiring_res)
                    alerts.append(
                        ActionableAlertDTO(
                            code="EXPIRING_RESERVATIONS",
                            severity="warning",
                            message=(
                                f"Reservas: {format_count(n)} {plural(n, 'reserva vence', 'reservas vencem')} "
                                "em até 7 dias."
                            ),
                            action_label="Ver Reservas",
                            target_view="inventory",
                            target_tab=3,
                            count=n,
                        )
                    )

            # 5. Documentos pendentes, vencidos ou a vencer em 30 dias (Trilha A — CND10 / J11-04: destino é reports)
            if SessionContext.has_permission(Permission.REPORT_VIEW):
                doc_exp_limit = ref + timedelta(days=30)
                # C-04 (Inc 179): conta só os documentos que a lista mostra a este perfil.
                docs = session.execute(
                    only_visible_documents(
                        select(OperationalDocumentModel).where(
                            OperationalDocumentModel.deleted_at.is_(None),
                            OperationalDocumentModel.status != DocumentStatus.WAIVED.value,
                        )
                    )
                ).scalars().all()
                alert_docs = [
                    d
                    for d in docs
                    if d.status in {DocumentStatus.PENDING.value, DocumentStatus.EXPIRED.value}
                    or (d.expires_on is not None and d.expires_on <= doc_exp_limit)
                ]
                if alert_docs:
                    n = len(alert_docs)
                    alerts.append(
                        ActionableAlertDTO(
                            code="DOCUMENT_ALERTS",
                            severity="warning",
                            message=(
                                f"Documentos: {format_count(n)} {plural(n, 'pendência ou vencimento', 'pendências ou vencimentos')} "
                                "nos próximos 30 dias."
                            ),
                            action_label="Documentos",
                            target_view="reports",
                            target_tab=1,
                            count=n,
                        )
                    )

            # 6. Lançamentos bancários pendentes de conciliação (Trilha A — F02)
            if SessionContext.has_permission(Permission.FINANCE_READ):
                unmatched = session.execute(
                    select(BankStatementEntryModel.id).where(
                        BankStatementEntryModel.deleted_at.is_(None),
                        BankStatementEntryModel.reconciliation_status
                        == BankReconciliationStatus.UNMATCHED.value,
                    )
                ).scalars().all()
                if unmatched:
                    n = len(unmatched)
                    alerts.append(
                        ActionableAlertDTO(
                            code="UNRECONCILED_BANK_ENTRIES",
                            severity="info",
                            message=(
                                f"Conciliação bancária: {format_count(n)} "
                                f"{plural(n, 'lançamento pendente', 'lançamentos pendentes')} de conferência."
                            ),
                            action_label="Conciliação",
                            target_view="finance",
                            target_tab=3,
                            count=n,
                        )
                    )

            # 7. Contratos ativos vencendo em até 15 dias (Trilha B — F23)
            if SessionContext.has_permission(Permission.SALES_READ):
                contract_limit = ref + timedelta(days=15)
                expiring_contracts = session.execute(
                    select(CommercialContractModel.id).where(
                        CommercialContractModel.deleted_at.is_(None),
                        CommercialContractModel.status == ContractStatus.ACTIVE.value,
                        CommercialContractModel.end_date.is_not(None),
                        CommercialContractModel.end_date <= contract_limit,
                    )
                ).scalars().all()
                if expiring_contracts:
                    n = len(expiring_contracts)
                    alerts.append(
                        ActionableAlertDTO(
                            code="UPCOMING_CONTRACT_DEADLINES",
                            severity="warning",
                            message=(
                                f"Contratos: {format_count(n)} {plural(n, 'contrato vence', 'contratos vencem')} "
                                "em até 15 dias."
                            ),
                            action_label="Contratos",
                            target_view="sales",
                            target_tab=2,
                            count=n,
                        )
                    )

            # 8. Coletas / expedições agendadas nos próximos 7 dias (Trilha B — F26 / J11-04: destino é receiving)
            if SessionContext.has_permission(Permission.RECEIVING_READ):
                sched_limit = ref + timedelta(days=7)
                upcoming_sched = session.execute(
                    select(CollectionScheduleModel.id).where(
                        CollectionScheduleModel.deleted_at.is_(None),
                        CollectionScheduleModel.status == LogisticsScheduleStatus.SCHEDULED.value,
                        CollectionScheduleModel.scheduled_date <= sched_limit,
                    )
                ).scalars().all()
                if upcoming_sched:
                    n = len(upcoming_sched)
                    alerts.append(
                        ActionableAlertDTO(
                            code="UPCOMING_COLLECTIONS",
                            severity="info",
                            message=(
                                f"Logística: {format_count(n)} {plural(n, 'coleta/expedição agendada', 'coletas/expedições agendadas')} "
                                "para os próximos 7 dias."
                            ),
                            action_label="Coletas",
                            target_view="receiving",
                            target_tab=2,
                            count=n,
                        )
                    )
        finally:
            if owns_session:
                session.close()

        return alerts
