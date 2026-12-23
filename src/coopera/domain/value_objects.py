# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Objetos de valor e enums do domínio COOPERA."""

from enum import Enum


class TransactionType(str, Enum):
    """Tipo de transação financeira."""
    ENTRADA = "ENTRADA"
    SAIDA = "SAIDA"


class UserRole(str, Enum):
    """Perfis de acesso ao sistema (RBAC simples)."""
    ADMINISTRADOR = "ADMINISTRADOR"
    GESTOR = "GESTOR"
    FINANCEIRO = "FINANCEIRO"
    TECNICO = "TECNICO"
    CONSULTA = "CONSULTA"


class Permission(str, Enum):
    """Permissões atômicas do sistema COOPERA para aplicação do princípio deny-by-default."""
    MEMBER_READ = "MEMBER_READ"
    MEMBER_WRITE = "MEMBER_WRITE"
    # 23/12/2026: CPF por inteiro. Sem ela (perfil Consulta), só aparece ***.456.789-**.
    CPF_READ = "CPF_READ"
    RECEIVING_READ = "RECEIVING_READ"
    RECEIVING_SUBMIT = "RECEIVING_SUBMIT"
    RECEIVING_DECIDE = "RECEIVING_DECIDE"
    PRODUCTION_READ = "PRODUCTION_READ"
    PRODUCTION_WRITE = "PRODUCTION_WRITE"
    SALES_READ = "SALES_READ"
    SALES_WRITE = "SALES_WRITE"
    # A04 (Inc 118): vendas particulares declaradas pelo cooperado (dado pessoal, LGPD art. 6º).
    PRIVATE_MEMBER_READ = "PRIVATE_MEMBER_READ"
    INVENTORY_READ = "INVENTORY_READ"
    INVENTORY_WRITE = "INVENTORY_WRITE"
    FINANCE_READ = "FINANCE_READ"
    FINANCE_WRITE = "FINANCE_WRITE"
    COSTS_READ = "COSTS_READ"
    COSTS_WRITE = "COSTS_WRITE"
    REPORT_VIEW = "REPORT_VIEW"
    REPORT_EXPORT = "REPORT_EXPORT"
    BACKUP_CREATE = "BACKUP_CREATE"
    BACKUP_RESTORE = "BACKUP_RESTORE"
    AUDIT_READ = "AUDIT_READ"
    AUDIT_EXPORT = "AUDIT_EXPORT"
    USER_MANAGE = "USER_MANAGE"
    SYNC_EXECUTE = "SYNC_EXECUTE"
    SYNC_RESOLVE_CONFLICT = "SYNC_RESOLVE_CONFLICT"
    SYNC_MANAGE_DEVICE = "SYNC_MANAGE_DEVICE"


ROLE_PERMISSIONS: dict[UserRole, set[Permission]] = {
    UserRole.ADMINISTRADOR: {
        Permission.RECEIVING_READ,
        Permission.RECEIVING_SUBMIT,
        Permission.RECEIVING_DECIDE,
        Permission.MEMBER_READ,
        Permission.CPF_READ,
        Permission.MEMBER_WRITE,
        Permission.PRODUCTION_READ,
        Permission.PRODUCTION_WRITE,
        Permission.SALES_READ,
        Permission.SALES_WRITE,
        Permission.PRIVATE_MEMBER_READ,
        Permission.INVENTORY_READ,
        Permission.INVENTORY_WRITE,
        Permission.FINANCE_READ,
        Permission.FINANCE_WRITE,
        Permission.COSTS_READ,
        Permission.COSTS_WRITE,
        Permission.REPORT_VIEW,
        Permission.REPORT_EXPORT,
        Permission.BACKUP_CREATE,
        Permission.BACKUP_RESTORE,
        Permission.AUDIT_READ,
        Permission.AUDIT_EXPORT,
        Permission.USER_MANAGE,
        Permission.SYNC_EXECUTE,
        Permission.SYNC_RESOLVE_CONFLICT,
        Permission.SYNC_MANAGE_DEVICE,
    },
    UserRole.GESTOR: {
        Permission.RECEIVING_READ,
        Permission.RECEIVING_SUBMIT,
        Permission.RECEIVING_DECIDE,
        Permission.MEMBER_READ,
        Permission.CPF_READ,
        Permission.MEMBER_WRITE,
        Permission.PRODUCTION_READ,
        Permission.PRODUCTION_WRITE,
        Permission.SALES_READ,
        Permission.SALES_WRITE,
        Permission.PRIVATE_MEMBER_READ,
        Permission.INVENTORY_READ,
        Permission.INVENTORY_WRITE,
        Permission.FINANCE_READ,
        Permission.FINANCE_WRITE,
        Permission.COSTS_READ,
        Permission.COSTS_WRITE,
        Permission.REPORT_VIEW,
        Permission.REPORT_EXPORT,
        Permission.AUDIT_READ,
        Permission.AUDIT_EXPORT,
        Permission.SYNC_EXECUTE,
        Permission.SYNC_RESOLVE_CONFLICT,
    },
    # DECISÃO (11/12/2026, responsável pelo produto: "Manter sem acesso"): Financeiro não recebe
    # PRIVATE_MEMBER_READ; vendas particulares são dados privados do cooperado.
    UserRole.FINANCEIRO: {
        Permission.MEMBER_READ,
        Permission.CPF_READ,
        Permission.PRODUCTION_READ,
        Permission.SALES_READ,
        Permission.SALES_WRITE,
        Permission.INVENTORY_READ,
        Permission.INVENTORY_WRITE,
        Permission.FINANCE_READ,
        Permission.FINANCE_WRITE,
        Permission.COSTS_READ,
        Permission.COSTS_WRITE,
        Permission.REPORT_VIEW,
        Permission.REPORT_EXPORT,
    },
    UserRole.TECNICO: {
        Permission.RECEIVING_READ,
        Permission.RECEIVING_SUBMIT,
        Permission.MEMBER_READ,
        Permission.CPF_READ,
        Permission.MEMBER_WRITE,
        Permission.PRODUCTION_READ,
        Permission.PRODUCTION_WRITE,
        Permission.INVENTORY_READ,
    },
    UserRole.CONSULTA: {
        Permission.MEMBER_READ,
        Permission.PRODUCTION_READ,
        Permission.SALES_READ,
        Permission.INVENTORY_READ,
        Permission.FINANCE_READ,
        Permission.COSTS_READ,
        Permission.REPORT_VIEW,
        Permission.REPORT_EXPORT,
        Permission.AUDIT_READ,
    },
}


class SyncStatus(str, Enum):
    """Estado de sincronização com futuros nós/aplicativos móveis."""
    LOCAL_ONLY = "LOCAL_ONLY"
    PENDING = "PENDING"
    SYNCED = "SYNCED"
    CONFLICT = "CONFLICT"


class SyncOperation(str, Enum):
    """Operações atômicas suportadas pelo protocolo de sincronização."""
    CREATE = "CREATE"
    UPDATE = "UPDATE"
    DELETE = "DELETE"  # Propagação de tombstone (soft-delete)
    RESOLUTION_UPDATE = "RESOLUTION_UPDATE"  # Resolução de conflito determinística v0.9


class SyncInboxStatus(str, Enum):
    """Estados canônicos da caixa de entrada de eventos (sync_inbox_events)."""
    RECEIVED = "RECEIVED"
    PENDING_DEPENDENCY = "PENDING_DEPENDENCY"
    CONFLICT = "CONFLICT"
    APPLIED = "APPLIED"
    SUPERSEDED = "SUPERSEDED"
    REJECTED = "REJECTED"


class SyncGenerationStatus(str, Enum):
    """Ciclo de vida de uma geração de sincronização."""
    ACTIVE = "ACTIVE"
    CLOSED = "CLOSED"
    RECOVERY_INCOMPLETE = "RECOVERY_INCOMPLETE"


class SyncOriginStreamStatus(str, Enum):
    """Status operacional do fluxo de um origin device na geração."""
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    RETIRED = "RETIRED"


class SyncPeerRole(str, Enum):
    """Papel do dispositivo na topologia hub-and-spoke."""
    HUB = "HUB"
    SPOKE = "SPOKE"


class SyncPeerStatus(str, Enum):
    """Status de relacionamento do nó remoto."""
    REGISTERED = "REGISTERED"
    PAIRED = "PAIRED"
    REVOKED = "REVOKED"


class SyncPairingStatus(str, Enum):
    """Ciclo de vida do registro de emparelhamento criptográfico."""
    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    SUPERSEDED = "SUPERSEDED"
    REVOKED = "REVOKED"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"


class SyncConflictStatus(str, Enum):
    """Status de conflito par-a-par."""
    OPEN = "OPEN"
    RESOLVED = "RESOLVED"


class SyncResolutionStrategy(str, Enum):
    """Estratégia de resolução de divergência concorrente."""
    KEEP_LOCAL = "KEEP_LOCAL"
    KEEP_REMOTE = "KEEP_REMOTE"
    MANUAL_MERGE = "MANUAL_MERGE"


class RevisionKind(str, Enum):
    """Tipo de revisão causal de entidade."""
    BASELINE = "BASELINE"
    EVENT = "EVENT"


class OOBVerificationMethod(str, Enum):
    """Método out-of-band para validação mútua de emparelhamento."""
    QR_PLUS_SAS = "QR_PLUS_SAS"
    # C3-a (11/12/2026): adesão pelo código de 20 caracteres mostrado na estação principal.
    JOIN_CODE = "JOIN_CODE"


class AuditAction(str, Enum):
    """Tipos de ações registradas na trilha de auditoria."""
    CREATE = "CREATE"
    UPDATE = "UPDATE"
    ACTIVATE = "ACTIVATE"
    DEACTIVATE = "DEACTIVATE"
    DELETE = "DELETE"
    BACKUP_CREATED = "BACKUP_CREATED"
    BACKUP_RESTORED = "BACKUP_RESTORED"
    LOGIN = "LOGIN"
    LOGOUT = "LOGOUT"
    LOGIN_FAILED = "LOGIN_FAILED"
    PASSWORD_CHANGE = "PASSWORD_CHANGE"  # noqa: S105 - nome de ação de auditoria


class PaymentMethod(str, Enum):
    """Formas de pagamento suportadas."""
    DINHEIRO = "DINHEIRO"
    PIX = "PIX"
    TRANSFERENCIA = "TRANSFERENCIA"
    BOLETO = "BOLETO"
    CHEQUE = "CHEQUE"
    OUTRO = "OUTRO"


class BuyerType(str, Enum):
    """Segmentos de compradores da cooperativa."""
    INSTITUCIONAL = "INSTITUCIONAL"  # PAA, PNAE
    PUBLICO = "PUBLICO"              # Prefeituras e órgãos públicos
    AGROINDUSTRIA = "AGROINDUSTRIA"
    DISTRIBUIDOR = "DISTRIBUIDOR"
    MERCADO = "MERCADO"
    ATACADISTA = "ATACADISTA"
    FEIRANTE = "FEIRANTE"
    INDUSTRIA_ALIMENTOS = "INDUSTRIA_ALIMENTOS"
    INDUSTRIA_COSMETICOS = "INDUSTRIA_COSMETICOS"
    OUTRO_PRIVADO = "OUTRO_PRIVADO"


class SaleStatus(str, Enum):
    """Ciclo de vida operacional da venda."""
    DRAFT = "DRAFT"          # Rascunho / em edição (não movimenta estoque)
    CONFIRMED = "CONFIRMED"  # Confirmada (gera movimentação EXIT_SALE)
    CANCELLED = "CANCELLED"  # Cancelada (gera movimentação compensatória ENTRY_SALE_REVERSAL)


class PaymentStatus(str, Enum):
    """Ciclo de liquidação financeira da venda."""
    PENDING = "PENDING"              # Aguardando pagamento
    PARTIALLY_PAID = "PARTIALLY_PAID"  # Pago parcialmente
    PAID = "PAID"                    # Liquidado integralmente
    OVERDUE = "OVERDUE"              # Em atraso
    CANCELLED = "CANCELLED"          # Cancelado


class MovementType(str, Enum):
    """Tipos de movimentação do livro razão Kardex de estoque físico."""
    # Entradas
    ENTRY_PRODUCTION = "ENTRY_PRODUCTION"                    # Entrada por colheita/entrega de cooperado
    ENTRY_RECEIVING_CUSTODY = "ENTRY_RECEIVING_CUSTODY"      # Entrada física conferida em custódia
    ENTRY_CUSTODY_RELEASE = "ENTRY_CUSTODY_RELEASE"          # Liberação autorizada de custódia para próprio
    ENTRY_INVENTORY_ADJUSTMENT = "ENTRY_INVENTORY_ADJUSTMENT"  # Ajuste de inventário positivo (sobra)
    ENTRY_SALE_REVERSAL = "ENTRY_SALE_REVERSAL"              # Reversão por cancelamento de venda
    ENTRY_SALE_RETURN = "ENTRY_SALE_RETURN"                  # Devolução parcial ou integral de entrega de venda

    # Saídas
    EXIT_SALE = "EXIT_SALE"                                  # Saída definitiva por venda confirmada / entrega
    EXIT_CUSTODY_RELEASE = "EXIT_CUSTODY_RELEASE"            # Transferência autorizada saindo de custódia
    EXIT_RECEIVING_REVERSAL = "EXIT_RECEIVING_REVERSAL"      # Estorno integral de recebimento em custódia
    EXIT_LOSS = "EXIT_LOSS"                                  # Perda, quebra, deterioração pós-colheita
    EXIT_INVENTORY_ADJUSTMENT = "EXIT_INVENTORY_ADJUSTMENT"  # Ajuste de inventário negativo (falta)

    @property
    def is_exit(self) -> bool:
        """Sentido do movimento. Toda conta de saldo lê daqui; listas repetidas já divergiram antes."""
        return self.value.startswith("EXIT_")

    @property
    def is_entry(self) -> bool:
        return not self.is_exit


class CostCategory(str, Enum):
    """Categorias de custo de produção da cooperativa.

    Custos diretos (INPUTS, PACKAGING, TRANSPORT, LABOR, OTHER_DIRECT) são
    vinculados a um produto específico. Custos indiretos (INDIRECT) são rateados
    proporcionalmente à receita de vendas de cada produto no período.
    """
    INPUTS = "INPUTS"                 # Insumos: fertilizantes, mudas, defensivos
    PACKAGING = "PACKAGING"           # Embalagens: potes, sacos, caixas
    TRANSPORT = "TRANSPORT"           # Transporte fluvial, terrestre, frete
    LABOR = "LABOR"                   # Mão de obra de beneficiamento ou colheita
    OTHER_DIRECT = "OTHER_DIRECT"     # Outros custos diretos por produto
    INDIRECT = "INDIRECT"             # Custos indiretos da cooperativa (rateio)


class AllocationMethod(str, Enum):
    """Método de alocação de custo ao produto.

    DIRECT: custo já está associado a product_id específico.
    PROPORTIONAL: custo indireto rateado pela proporção da receita de cada
        produto no período (product_id deve ser NULL).
    """
    DIRECT = "DIRECT"
    PROPORTIONAL = "PROPORTIONAL"


class TitleType(str, Enum):
    """Natureza do título financeiro (conta a receber ou conta a pagar)."""
    RECEIVABLE = "RECEIVABLE"
    PAYABLE = "PAYABLE"


class TitleStatus(str, Enum):
    """Ciclo de vida de liquidação de um título financeiro."""
    OPEN = "OPEN"
    PARTIALLY_SETTLED = "PARTIALLY_SETTLED"
    SETTLED = "SETTLED"
    CANCELLED = "CANCELLED"


class TitleOriginType(str, Enum):
    """Evento operacional que originou o título financeiro."""
    SALE = "SALE"
    MEMBER_SETTLEMENT = "MEMBER_SETTLEMENT"
    CONTRIBUTION = "CONTRIBUTION"
    SUPPLIER_PURCHASE = "SUPPLIER_PURCHASE"
    MANUAL = "MANUAL"


class CommercialModality(str, Enum):
    """Modalidade comercial da operação (NEX-CONS-001 §5.1 / CND03)."""
    COOP_LED = "COOP_LED"
    MEDIATED_DIRECT = "MEDIATED_DIRECT"
    PRIVATE_MEMBER = "PRIVATE_MEMBER"


class ContributionPolicyState(str, Enum):
    """Estado explícito da política de contribuição na data da operação (D07)."""
    UNCONFIGURED = "UNCONFIGURED"
    EXEMPT_ZERO = "EXEMPT_ZERO"
    CONFIGURED_RATE = "CONFIGURED_RATE"


class ContributionAssessmentStatus(str, Enum):
    """Ciclo de vida de uma contribuição apurada (NEX-CONS-001 §5.2)."""
    # A05 (R2): entrega aceita sem preço confirmado; a apuração fica pendente até o preço chegar.
    PENDING_PRICE = "PENDING_PRICE"
    CALCULATED = "CALCULATED"
    RECOGNIZED = "RECOGNIZED"
    RETAINED = "RETAINED"
    PAID = "PAID"
    CANCELLED = "CANCELLED"


class CustodyAuthorizationStatus(str, Enum):
    """Ciclo de vida da autorização comercial de custódia (§5.3)."""
    ACTIVE = "ACTIVE"
    REVOKED = "REVOKED"


class StockReservationStatus(str, Enum):
    """Ciclo de vida de uma reserva de estoque físico (F14)."""
    ACTIVE = "ACTIVE"
    CONSUMED = "CONSUMED"
    RELEASED = "RELEASED"
    EXPIRED = "EXPIRED"


class SaleDeliveryType(str, Enum):
    """Natureza do evento logístico sobre um item de venda (F24)."""
    DELIVERY = "DELIVERY"
    RETURN = "RETURN"


class RejectionDestination(str, Enum):
    """Destino da quantidade recusada pelo comprador numa entrega (A05, R1).

    A recusa nunca presume retorno ao estoque nem cancelamento do compromisso: fica
    ``PENDING`` até que cada parte recusada tenha destinação registrada (``DESTINED``).
    """
    PENDING = "PENDING"
    RETURNED_TO_STOCK = "RETURNED_TO_STOCK"
    LOSS_OR_DISCARD = "LOSS_OR_DISCARD"
    DESTINED = "DESTINED"


class DocumentEntityType(str, Enum):
    """Entidade vinculada a um documento/pendência operacional (CND10)."""
    MEMBER = "MEMBER"
    SALE = "SALE"
    COMMERCIAL_OPERATION = "COMMERCIAL_OPERATION"
    COOPERATIVE = "COOPERATIVE"


class DocumentStatus(str, Enum):
    """Situação de conformidade de um documento operacional (CND10)."""
    PENDING = "PENDING"
    PRESENTED = "PRESENTED"
    VALIDATED = "VALIDATED"
    EXPIRED = "EXPIRED"
    WAIVED = "WAIVED"


class BankEntryDirection(str, Enum):
    """Direção de um lançamento em extrato bancário importado (F02)."""
    CREDIT = "CREDIT"
    DEBIT = "DEBIT"


class BankReconciliationStatus(str, Enum):
    """Situação de conciliação de um lançamento de extrato bancário (F02)."""
    UNMATCHED = "UNMATCHED"
    MATCHED = "MATCHED"
    IGNORED = "IGNORED"


class ContractStatus(str, Enum):
    """Ciclo de vida de uma proposta ou contrato de comercialização (F23)."""
    PROPOSAL = "PROPOSAL"
    ACTIVE = "ACTIVE"
    FULFILLED = "FULFILLED"
    CANCELLED = "CANCELLED"


class SupplyCommitmentStatus(str, Enum):
    """Ciclo de vida de um compromisso de oferta/entrega de cooperado (F29)."""
    PLANNED = "PLANNED"
    CONFIRMED = "CONFIRMED"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class LogisticsDirection(str, Enum):
    """Natureza da programação logística (F26)."""
    COLLECTION = "COLLECTION"
    DISPATCH = "DISPATCH"


class LogisticsScheduleStatus(str, Enum):
    """Ciclo de vida de uma programação de coleta ou expedição (F26)."""
    SCHEDULED = "SCHEDULED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class PriceFixationStatus(str, Enum):
    """Situação de uma fixação posterior de preço (F08)."""
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"


class QualityVerdict(str, Enum):
    """Resultado de inspeção de qualidade no recebimento/lote (F13)."""
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    CONDITIONAL = "CONDITIONAL"
    REJECTED = "REJECTED"

