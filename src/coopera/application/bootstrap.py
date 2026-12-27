# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Composição de serviços da camada de aplicação e fachada de inicialização do esquema.

Centraliza a injeção de dependências fora da camada de apresentação (PySide6),
preservando a separação rigorosa de camadas exigida pelo projeto COOPERA.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from coopera.application.audit_service import AuditService
from coopera.application.auth_service import AuthService
from coopera.application.automatic_contribution_service import AutomaticContributionService
from coopera.application.backup_service import BackupService
from coopera.application.bank_reconciliation_service import BankReconciliationService
from coopera.application.buyer_service import BuyerService
from coopera.application.commercial_operation_service import CommercialOperationService
from coopera.application.contract_fulfillment_service import ContractFulfillmentService
from coopera.application.contract_supply_service import ContractSupplyService
from coopera.application.contribution_service import ContributionService
from coopera.application.cooperative_profile_service import CooperativeProfileService
from coopera.application.cooperative_service import CooperativeService
from coopera.application.cost_service import CostService
from coopera.application.custody_authorization_service import CustodyAuthorizationService
from coopera.application.dashboard_service import DashboardService
from coopera.application.document_service import DocumentService
from coopera.application.economic_indicators_service import EconomicIndicatorsService
from coopera.application.finance_service import FinanceService
from coopera.application.inventory_service import InventoryService
from coopera.application.logistics_service import LogisticsService
from coopera.application.management_service import ManagementService
from coopera.application.member_account_service import MemberAccountService
from coopera.application.member_service import MemberService
from coopera.application.planning_service import PlanningService
from coopera.application.ports.pdf_renderer import PdfRendererProtocol
from coopera.application.price_fixation_service import PriceFixationService
from coopera.application.product_service import ProductService
from coopera.application.production_service import ProductionService
from coopera.application.quality_inspection_service import QualityInspectionService
from coopera.application.receiving_service import ReceivingService
from coopera.application.report_service import ReportService
from coopera.application.restore_coordinator import RestoreCoordinator
from coopera.application.sale_delivery_service import SaleDeliveryService
from coopera.application.sale_service import SaleService
from coopera.application.stock_reservation_service import StockReservationService
from coopera.application.storage_security_service import StorageSecurityService
from coopera.application.sync.management_service import SyncManagementService
from coopera.application.title_service import TitleService
from coopera.application.user_service import UserService
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.migration_service import (
    check_database_schema_compatibility,
    data_file_is_damaged,
    database_file_exists,
    run_database_migrations,
)


@dataclass
class AppServices:
    """Contêiner imutável de serviços da camada de aplicação injetados na UI."""

    auth_service: AuthService
    user_service: UserService
    audit_service: AuditService
    member_service: MemberService
    product_service: ProductService
    buyer_service: BuyerService
    finance_service: FinanceService
    production_service: ProductionService
    inventory_service: InventoryService
    sale_service: SaleService
    cost_service: CostService
    economic_service: EconomicIndicatorsService
    report_service: ReportService
    backup_service: BackupService
    restore_coordinator: RestoreCoordinator
    dashboard_service: DashboardService
    sync_service: SyncManagementService
    cooperative_service: CooperativeService
    receiving_service: ReceivingService
    management_service: ManagementService
    planning_service: PlanningService
    title_service: TitleService = field(default_factory=TitleService)
    contribution_service: ContributionService = field(default_factory=ContributionService)
    automatic_contribution_service: AutomaticContributionService = field(
        default_factory=AutomaticContributionService
    )
    commercial_operation_service: CommercialOperationService = field(
        default_factory=CommercialOperationService
    )
    member_account_service: MemberAccountService = field(default_factory=MemberAccountService)
    custody_authorization_service: CustodyAuthorizationService = field(
        default_factory=CustodyAuthorizationService
    )
    stock_reservation_service: StockReservationService = field(
        default_factory=StockReservationService
    )
    sale_delivery_service: SaleDeliveryService = field(default_factory=SaleDeliveryService)
    document_service: DocumentService = field(default_factory=DocumentService)
    bank_reconciliation_service: BankReconciliationService = field(
        default_factory=BankReconciliationService
    )
    contract_supply_service: ContractSupplyService = field(default_factory=ContractSupplyService)
    contract_fulfillment_service: ContractFulfillmentService = field(
        default_factory=ContractFulfillmentService
    )
    logistics_service: LogisticsService = field(default_factory=LogisticsService)
    price_fixation_service: PriceFixationService = field(default_factory=PriceFixationService)
    quality_inspection_service: QualityInspectionService = field(
        default_factory=QualityInspectionService
    )
    cooperative_profile_service: CooperativeProfileService = field(
        default_factory=CooperativeProfileService
    )
    storage_security_service: StorageSecurityService = field(default_factory=StorageSecurityService)


def shutdown_database() -> bool:
    """Grava o WAL no arquivo principal e fecha as conexões ao sair do aplicativo (U0, Inc 222)."""
    return DatabaseManager.close_for_shutdown()


def check_schema_compatibility() -> None:
    """Executa o portão read-only de compatibilidade do esquema SQLite."""
    check_database_schema_compatibility()


def damaged_data_warning() -> str | None:
    """Aviso para antes do login quando o arquivo abre, mas tem uma parte danificada (A2, 26/12/2026).

    Não impede a entrada: é de dentro do programa que o administrador restaura a cópia.
    """
    if not data_file_is_damaged():
        return None
    return (
        "O arquivo de dados deste computador está danificado. Alguns registros podem não abrir ou estar errados, e "
        "nenhuma cópia de segurança nova pode ser feita.\n\n"
        "Não lance nada novo. Faça assim:\n"
        "1. Entre com o administrador e abra “Cópias de Segurança”.\n"
        "2. Restaure a última cópia boa.\n"
        "3. Lance de novo só o que foi registrado depois dela.\n\n"
        "Se não houver cópia boa, não apague nada e peça ajuda técnica."
    )


def is_first_installation() -> bool:
    """Retorna True exclusivamente quando o arquivo físico SQLite ainda não existe."""
    return not database_file_exists()


def initialize_database_schema() -> tuple[str | None, str]:
    """Executa o provisionamento/migração explícita do banco via Alembic."""
    return run_database_migrations()


def build_application_services(pdf_renderer: PdfRendererProtocol | None = None) -> AppServices:
    """Constrói e conecta todos os serviços da aplicação sem expor repositórios à UI."""
    auth_service = AuthService()
    user_service = UserService()
    audit_service = AuditService()

    member_service = MemberService()
    product_service = ProductService()
    buyer_service = BuyerService()
    finance_service = FinanceService(member_repo=member_service.member_repo)
    production_service = ProductionService(
        member_repo=member_service.member_repo,
        product_repo=product_service.product_repo,
    )
    inventory_service = InventoryService(
        inventory_repo=None,
        product_repo=product_service.product_repo,
    )
    sale_service = SaleService(
        buyer_repo=buyer_service.buyer_repo,
        product_repo=product_service.product_repo,
        inventory_repo=inventory_service.inventory_repo,
    )
    cost_service = CostService(
        product_repo=product_service.product_repo,
    )
    economic_service = EconomicIndicatorsService(
        cost_repo=cost_service.cost_repo,
        product_repo=product_service.product_repo,
        production_repo=production_service.production_repo,
        sale_repo=sale_service.sale_repo,
        member_repo=member_service.member_repo,
    )
    report_service = ReportService(
        member_repo=member_service.member_repo,
        finance_repo=finance_service.finance_repo,
        production_repo=production_service.production_repo,
        sale_repo=sale_service.sale_repo,
        inventory_repo=inventory_service.inventory_repo,
        cost_repo=cost_service.cost_repo,
        product_repo=product_service.product_repo,
        buyer_repo=buyer_service.buyer_repo,
        pdf_renderer=pdf_renderer,
    )
    backup_service = BackupService(
        audit_repo=member_service.audit_repo,
        coop_repo=None,
    )
    restore_coordinator = RestoreCoordinator(
        audit_repo=member_service.audit_repo,
    )
    dashboard_service = DashboardService(
        member_repo=member_service.member_repo,
        finance_repo=finance_service.finance_repo,
        production_repo=production_service.production_repo,
        sale_repo=sale_service.sale_repo,
    )
    sync_service = SyncManagementService()
    cooperative_service = CooperativeService(
        audit_repo=member_service.audit_repo,
    )

    return AppServices(
        auth_service=auth_service,
        user_service=user_service,
        audit_service=audit_service,
        member_service=member_service,
        product_service=product_service,
        buyer_service=buyer_service,
        finance_service=finance_service,
        production_service=production_service,
        inventory_service=inventory_service,
        sale_service=sale_service,
        cost_service=cost_service,
        economic_service=economic_service,
        report_service=report_service,
        backup_service=backup_service,
        restore_coordinator=restore_coordinator,
        dashboard_service=dashboard_service,
        sync_service=sync_service,
        cooperative_service=cooperative_service,
        receiving_service=ReceivingService(pdf_renderer=report_service.pdf_renderer),
        management_service=ManagementService(),
        planning_service=PlanningService(),
        title_service=TitleService(),
        contribution_service=ContributionService(),
        automatic_contribution_service=AutomaticContributionService(),
        commercial_operation_service=CommercialOperationService(),
        member_account_service=MemberAccountService(),
        custody_authorization_service=CustodyAuthorizationService(),
        stock_reservation_service=StockReservationService(),
        sale_delivery_service=SaleDeliveryService(),
        document_service=DocumentService(),
        bank_reconciliation_service=BankReconciliationService(),
        contract_supply_service=ContractSupplyService(),
        contract_fulfillment_service=ContractFulfillmentService(),
        logistics_service=LogisticsService(),
        price_fixation_service=PriceFixationService(),
        quality_inspection_service=QualityInspectionService(),
        cooperative_profile_service=CooperativeProfileService(product_service=product_service),
    )
