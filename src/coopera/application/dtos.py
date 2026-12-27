# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Data Transfer Objects (DTOs) da camada de aplicação do COOPERA.

Desacoplam totalmente os modelos ORM e as regras de domínio da camada de apresentação (PySide6).
"""

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

from coopera.application import code_labels
from coopera.domain.calculations import _cents_to_decimal, validate_exact_cent_amount
from coopera.domain.stock_notes import without_owner_id
from coopera.domain.value_objects import (
    AllocationMethod,
    AuditAction,
    BuyerType,
    CommercialModality,
    ContributionAssessmentStatus,
    ContributionPolicyState,
    CostCategory,
    CustodyAuthorizationStatus,
    MovementType,
    PaymentMethod,
    PaymentStatus,
    RejectionDestination,
    SaleDeliveryType,
    SaleStatus,
    StockReservationStatus,
    TitleOriginType,
    TitleStatus,
    TitleType,
    TransactionType,
    UserRole,
)
from coopera.utils.formatting import (
    format_cpf,
    format_currency,
    format_date,
    format_local_datetime,
    format_phone,
    format_quantity,
    format_utc_datetime,
    member_labels,
    plural,
)
from coopera.utils.text import TypedText


@dataclass
class MemberDTO:
    """Dados de visualização de um cooperado."""
    id: str
    name: str
    internal_code: str | None = None
    cpf: str | None = None
    phone: str | None = None
    address: str | None = None
    community: str | None = None
    admission_date: date | None = None
    is_active: bool = True
    notes: str | None = None
    version: int | None = None  # a edição só vale sobre a versão que a tela mostrou
    # Texto das listas de escolha; a listagem do serviço põe aqui o que separa os homônimos.
    label: str = field(default="", compare=False, repr=False)

    def __post_init__(self) -> None:
        self.label = self.label or member_labels([self], with_community=True)[self.id]

    @property
    def formatted_cpf(self) -> str:
        return format_cpf(self.cpf)

    @property
    def formatted_phone(self) -> str:
        return format_phone(self.phone)

    @property
    def formatted_admission_date(self) -> str:
        return format_date(self.admission_date)

    @property
    def status_label(self) -> str:
        return "Ativo" if self.is_active else "Inativo"


@dataclass
class MemberCreateDTO(TypedText):
    """Dados de entrada para cadastrar novo cooperado."""
    name: str
    internal_code: str | None = None
    cpf: str | None = None
    phone: str | None = None
    address: str | None = None
    community: str | None = None
    admission_date: date | None = None
    notes: str | None = None


@dataclass
class MemberUpdateDTO(TypedText):
    """Dados para atualização de cooperado existente."""
    id: str
    name: str
    internal_code: str | None = None
    cpf: str | None = None
    phone: str | None = None
    address: str | None = None
    community: str | None = None
    admission_date: date | None = None
    notes: str | None = None
    is_active: bool = True


@dataclass
class CategoryDTO:
    """Dados de visualização de categoria financeira."""
    id: str
    name: str
    category_type: TransactionType
    is_active: bool = True

    @property
    def type_label(self) -> str:
        return code_labels.label(code_labels.CATEGORY_TYPE_LABELS, self.category_type)


def cash_type_label(kind: TransactionType | str, is_refund: bool) -> str:
    """"Entrada" ou "Saída"; estorno aparece como tal, porque fica fora desses dois totais."""
    labels = code_labels.REFUND_TYPE_LABELS if is_refund else code_labels.TRANSACTION_TYPE_LABELS
    return code_labels.label(labels, kind)


def refunds_note(refunds_in: Decimal, refunds_out: Decimal) -> str:
    """Explica por que o saldo não é só Entradas menos Saídas; vazio quando não houve estorno."""
    parts = []
    if refunds_in:
        parts.append(f"+ {format_currency(refunds_in)}")
    if refunds_out:
        parts.append(f"− {format_currency(refunds_out)}")
    return f"Conta também estornos: {' e '.join(parts)}" if parts else ""


@dataclass
class TransactionDTO:
    """Dados de visualização de um lançamento financeiro."""
    id: str
    transaction_date: date
    description: str
    amount: Decimal
    transaction_type: TransactionType
    category_id: str | None = None
    category_name: str | None = None
    member_id: str | None = None
    member_name: str | None = None
    member_internal_code: str | None = None
    member_cpf: str | None = None
    member_community: str | None = None
    payment_method: PaymentMethod = PaymentMethod.DINHEIRO
    notes: str | None = None
    responsible_user: str | None = None
    is_refund: bool = False
    version: int | None = None  # a correção só vale sobre a versão que a tela mostrou

    @property
    def formatted_amount(self) -> str:
        return format_currency(self.amount)

    @property
    def formatted_date(self) -> str:
        return format_date(self.transaction_date)

    @property
    def type_label(self) -> str:
        return cash_type_label(self.transaction_type, self.is_refund)


@dataclass
class TransactionCreateDTO(TypedText):
    """Dados de entrada para novo lançamento financeiro."""
    transaction_date: date
    description: str
    amount: Decimal | str | float
    transaction_type: TransactionType
    category_id: str | None = None
    member_id: str | None = None
    payment_method: PaymentMethod = PaymentMethod.DINHEIRO
    cost_center: str | None = None
    notes: str | None = None
    responsible_user: str | None = "administrador"


@dataclass(frozen=True)
class NegativeCashDTO:
    """Saída que deixa o caixa negativo: em que dia, quanto havia e quanto fica."""
    paid_on: date
    day: date
    before: Decimal
    amount: Decimal

    @property
    def after(self) -> Decimal:
        return self.before - self.amount


@dataclass
class PeriodSummaryDTO:
    """Resumo consolidado do período financeiro."""
    start_date: date
    end_date: date
    total_income: Decimal
    total_expenses: Decimal
    net_balance: Decimal
    refunds_in: Decimal = Decimal("0.00")
    refunds_out: Decimal = Decimal("0.00")

    @property
    def refunds_note(self) -> str:
        return refunds_note(self.refunds_in, self.refunds_out)

    @property
    def formatted_income(self) -> str:
        return format_currency(self.total_income)

    @property
    def formatted_expenses(self) -> str:
        return format_currency(self.total_expenses)

    @property
    def formatted_balance(self) -> str:
        return format_currency(self.net_balance)

    @property
    def is_positive(self) -> bool:
        return self.net_balance >= Decimal("0.00")


@dataclass
class LowStockAlertDTO:
    """Alerta operacional de produto ativo com saldo de estoque baixo ou crítico."""
    product_id: str
    product_name: str
    balance: Decimal
    unit: str

    @property
    def formatted_balance(self) -> str:
        return format_quantity(self.balance, self.unit)


@dataclass
class ReceivableAlertDTO:
    """Alerta operacional de venda em aberto ou em atraso a receber."""
    sale_id: str
    buyer_name: str
    sale_date: date
    total_amount: Decimal
    payment_status: PaymentStatus
    days_open: int
    is_overdue: bool

    @property
    def formatted_amount(self) -> str:
        return format_currency(self.total_amount)

    @property
    def formatted_date(self) -> str:
        return format_date(self.sale_date)


@dataclass
class BackupHealthDTO:
    """Estado de atualização das cópias de segurança locais."""
    has_backup: bool
    last_backup_date: date | None
    days_since_last_backup: int | None
    is_stale: bool
    stale_threshold_days: int = 7
    backups_count: int = 0
    invalid_backups_count: int = 0
    # Cópias não reconhecidas como destes dados: de outro computador, ou de antes de uma restauração ou adesão.
    other_copies_count: int = 0


@dataclass
class DashboardMetricsDTO:
    """Métricas executivas reais para a tela inicial."""
    active_members_count: int
    total_members_count: int
    current_month_income: Decimal
    current_month_expenses: Decimal
    current_month_balance: Decimal
    recent_transactions: list[TransactionDTO]
    recent_members: list[MemberDTO]
    current_month_productions_count: int = 0
    current_month_sales: Decimal = Decimal("0.00")
    low_stock_alerts: list[LowStockAlertDTO] = field(default_factory=list)
    receivable_alerts: list[ReceivableAlertDTO] = field(default_factory=list)
    total_receivable_amount: Decimal = Decimal("0.00")
    overdue_receivables_count: int = 0
    backup_health: BackupHealthDTO | None = None
    member_labels: dict[str, str] = field(default_factory=dict)  # dos cooperados recentes
    unverified_receivables_count: int = 0
    current_month_refunds_note: str = ""

    @property
    def formatted_month_income(self) -> str:
        return format_currency(self.current_month_income)

    @property
    def formatted_month_expenses(self) -> str:
        return format_currency(self.current_month_expenses)

    @property
    def formatted_month_balance(self) -> str:
        return format_currency(self.current_month_balance)


@dataclass
class ProductDTO:
    """Dados de visualização de produto do catálogo."""
    id: str
    name: str
    code: str | None = None
    category: str = "Agroflorestal"
    default_unit: str = "kg"
    is_active: bool = True
    notes: str | None = None
    version: int | None = None  # a edição só vale sobre a versão que a tela mostrou

    @property
    def status_label(self) -> str:
        return "Ativo" if self.is_active else "Inativo"


@dataclass
class ProductCreateDTO(TypedText):
    """Dados para cadastro de novo produto no catálogo."""
    name: str
    code: str | None = None
    category: str = "Agroflorestal"
    default_unit: str = "kg"
    notes: str | None = None


@dataclass
class ProductUpdateDTO(TypedText):
    """Dados para atualização de produto no catálogo."""
    id: str
    name: str
    code: str | None = None
    category: str = "Agroflorestal"
    default_unit: str = "kg"
    is_active: bool = True
    notes: str | None = None


@dataclass
class ProductionRecordDTO:
    """Dados de visualização de apontamento de produção."""
    id: str
    production_date: date
    member_id: str
    member_name: str
    product_id: str
    product_name: str
    quantity: Decimal
    unit: str
    lot_or_location: str | None = None
    unit_price: Decimal | None = None
    total_value: Decimal | None = None
    notes: str | None = None
    member_internal_code: str | None = None
    member_cpf: str | None = None
    member_community: str | None = None
    version: int | None = None  # a correção só vale sobre a versão que a tela mostrou

    @property
    def formatted_date(self) -> str:
        return format_date(self.production_date)

    @property
    def formatted_quantity(self) -> str:
        return format_quantity(self.quantity, self.unit)

    @property
    def formatted_unit_price(self) -> str:
        return format_currency(self.unit_price) if self.unit_price is not None else "-"

    @property
    def formatted_total_value(self) -> str:
        return format_currency(self.total_value) if self.total_value is not None else "-"


@dataclass
class ProductionRecordCreateDTO(TypedText):
    """Dados para registrar uma nova colheita ou entrega de cooperado."""
    production_date: date
    member_id: str
    product_id: str
    quantity: Decimal | str | float
    unit: str
    lot_or_location: str | None = None
    unit_price: Decimal | str | float | None = None
    total_value: Decimal | str | float | None = None
    notes: str | None = None


@dataclass
class ProductionSummaryDTO:
    """Resumo consolidado da produção no período."""
    start_date: date
    end_date: date
    total_records: int
    volume_by_unit: dict[str, Decimal]
    total_economic_value: Decimal | None  # None quando não há permissão financeira
    unvalued_records: int = 0  # colheitas sem preço: o total é parcial

    @property
    def formatted_total_value(self) -> str:
        if self.total_economic_value is None:
            return "-"
        if self.unvalued_records and self.unvalued_records == self.total_records:
            return "Não informado"
        return format_currency(self.total_economic_value)

    @property
    def total_value_note(self) -> str:
        if not self.unvalued_records:
            return "Estimativa calculada"
        noun = plural(self.unvalued_records, "colheita sem preço", "colheitas sem preço")
        return f"Parcial: {self.unvalued_records} {noun}"

    @property
    def volume_summary_str(self) -> str:
        if not self.volume_by_unit:
            return "Nenhuma produção registrada"
        return " • ".join(format_quantity(v, u) for u, v in self.volume_by_unit.items())


# ===========================================================================
# DTOs do Módulo de Comercialização v0.3
# ===========================================================================

@dataclass
class BuyerDTO:
    """Dados de visualização de comprador/cliente."""
    id: str
    name: str
    buyer_type: BuyerType
    document: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    is_active: bool = True
    notes: str | None = None
    version: int | None = None  # a edição só vale sobre a versão que a tela mostrou

    @property
    def type_label(self) -> str:
        return code_labels.label(code_labels.BUYER_TYPE_LABELS, self.buyer_type)

    @property
    def status_label(self) -> str:
        return "Ativo" if self.is_active else "Inativo"


@dataclass
class BuyerCreateDTO(TypedText):
    """Dados para cadastrar novo comprador."""
    name: str
    buyer_type: BuyerType
    document: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    notes: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.buyer_type, BuyerType):
            self.buyer_type = BuyerType(self.buyer_type)


@dataclass
class BuyerUpdateDTO(TypedText):
    """Dados para atualizar comprador existente."""
    id: str
    name: str
    buyer_type: BuyerType
    document: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    is_active: bool = True
    notes: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.buyer_type, BuyerType):
            self.buyer_type = BuyerType(self.buyer_type)


@dataclass
class SaleItemDTO:
    """Item de venda para visualização."""
    id: str
    sale_id: str
    product_id: str
    product_name: str
    quantity: Decimal
    unit: str | None
    unit_price: Decimal
    subtotal: Decimal
    notes: str | None = None

    @property
    def formatted_quantity(self) -> str:
        return format_quantity(self.quantity, self.unit or 'unidade não informada')

    @property
    def formatted_unit_price(self) -> str:
        return format_currency(self.unit_price)


@dataclass
class SaleItemCreateDTO(TypedText):
    """Dados para criar um item de venda."""
    product_id: str
    quantity: Decimal | str | float
    unit: str
    unit_price: Decimal | str | float
    notes: str | None = None


@dataclass
class SaleDTO:
    """Dados de visualização de venda."""
    id: str
    buyer_id: str
    buyer_name: str
    sale_date: date
    status: SaleStatus
    payment_status: PaymentStatus
    total_amount: Decimal
    items: list[SaleItemDTO]
    notes: str | None = None
    # Inc 209: alertas de conferência do livro de baixas (recebido a mais, possível duplicidade).
    review_flags: tuple[str, ...] = ()
    overpaid_amount: Decimal = field(default_factory=lambda: Decimal("0.00"))

    @property
    def is_receivable(self) -> bool:
        """Venda válida que ainda tem dinheiro a receber."""
        return (
            self.status != SaleStatus.CANCELLED
            and self.total_amount > Decimal("0.00")
            and self.payment_status in (PaymentStatus.PENDING, PaymentStatus.PARTIALLY_PAID, PaymentStatus.OVERDUE)
        )

    @property
    def payment_alert(self) -> str | None:
        """Texto curto dos alertas de conferência, ou None quando não há o que conferir."""
        return code_labels.sale_payment_alert(self.review_flags, self.overpaid_amount)

    @property
    def formatted_total(self) -> str:
        return format_currency(self.total_amount)

    @property
    def formatted_date(self) -> str:
        return format_date(self.sale_date)

    @property
    def status_label(self) -> str:
        return code_labels.label(code_labels.SALE_STATUS_LABELS, self.status)

    @property
    def payment_status_label(self) -> str:
        return code_labels.label(code_labels.PAYMENT_STATUS_LABELS, self.payment_status)


@dataclass
class SalePaymentEntryDTO:
    """Uma baixa do livro na tela de conferência (Inc 209)."""
    id: str
    payment_date: date
    amount: Decimal
    payment_method: str
    recorded_by: str
    station: str | None
    reversed: bool
    reversal_reason: str | None = None
    reversed_by: str | None = None
    reversal_receipt: str | None = None
    duplicate_of: tuple[str, ...] = ()
    recorded_in_finance: bool = False
    kind: str = "PAYMENT"
    notes: str | None = None
    # Decisão D3 (21/12/2026): estornos duplicados com saída de caixa ainda sem compensação.
    pending_duplicate_reversals: int = 0

    @property
    def formatted_amount(self) -> str:
        return format_currency(self.amount)

    @property
    def formatted_date(self) -> str:
        return format_date(self.payment_date)

    @property
    def method_label(self) -> str:
        if self.kind != "PAYMENT":
            return code_labels.SALE_PAYMENT_KIND_LABELS.get(self.kind, self.kind)
        return code_labels.PAYMENT_METHOD_LABELS.get(self.payment_method, self.payment_method)

    @property
    def situation_label(self) -> str:
        if self.reversed:
            return "Estornada"
        if self.duplicate_of:
            return "Possível duplicidade"
        return "Válida"


@dataclass
class LegacyCashEvidenceDTO:
    """Entrada de caixa que cita a venda (evidência para atestar o saldo antigo, Inc 210)."""
    transaction_date: date
    description: str
    amount: Decimal

    @property
    def formatted(self) -> str:
        return f"{format_date(self.transaction_date)} — {self.description} — {format_currency(self.amount)}"


@dataclass
class LegacyAttestationEvidenceDTO:
    """O que o sistema mostra antes de atestar o total recebido de uma venda parcial antiga (D5)."""
    sale_id: str
    buyer_name: str
    total_amount: Decimal
    cash_entries: list[LegacyCashEvidenceDTO]
    audit_lines: list[str]
    # Inc 212: baixas do livro ainda ativas (ex.: após estornar um atestado). Já fazem parte do total.
    ledger_paid: Decimal = field(default_factory=lambda: Decimal("0.00"))

    @property
    def cash_total(self) -> Decimal:
        return sum((e.amount for e in self.cash_entries), Decimal("0.00"))


@dataclass
class SalePaymentLedgerDTO:
    """Livro de baixas de uma venda com totais e alertas (Inc 209)."""
    sale_id: str
    buyer_name: str
    total_amount: Decimal
    received_amount: Decimal
    remaining_amount: Decimal
    overpaid_amount: Decimal
    review_flags: tuple[str, ...]
    entries: list[SalePaymentEntryDTO]
    legacy_base: Decimal = field(default_factory=lambda: Decimal("0.00"))
    # Inc 216: parcela antiga sem saldo confirmado; recebido e saldo não são valores definitivos.
    received_unknown: bool = False

    @property
    def payment_alert(self) -> str | None:
        return code_labels.sale_payment_alert(self.review_flags, self.overpaid_amount)


@dataclass
class SaleCreateDTO(TypedText):
    """Dados para registrar nova venda."""
    buyer_id: str
    sale_date: date
    items: list[SaleItemCreateDTO]
    payment_status: PaymentStatus = PaymentStatus.PENDING
    notes: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.payment_status, PaymentStatus):
            self.payment_status = PaymentStatus(self.payment_status)


# "venda 1dcd154c-aca2-…" ou "entrega 1dcd154c": exige letra, para não apagar número digitado pela pessoa.
_INTERNAL_CODE_IN_NOTES = re.compile(
    r"\b(venda|entrega) (?=[0-9-]*[a-f])[0-9a-f]{8}(?:-[0-9a-f]{4}){0,3}(?:-[0-9a-f]{12})?\b"
)
LOW_STOCK_THRESHOLD = Decimal("10.000")


@dataclass
class InventoryMovementDTO:
    """Movimentação de estoque para visualização."""
    id: str
    product_id: str
    product_name: str
    movement_type: MovementType
    quantity: Decimal
    unit: str | None
    unit_cost: Decimal | None = None
    total_cost: Decimal | None = None
    reference_type: str | None = None
    reference_id: str | None = None
    notes: str | None = None
    created_at: datetime | None = None
    movement_date: date | None = None
    batch_or_lot: str | None = None
    responsible_user: str | None = None
    custody_regime: str = "OWN"
    receiving_id: str | None = None

    @property
    def is_exit(self) -> bool:
        """Sentido pelo tipo do movimento, nunca pelo texto do rótulo ("Estorno de Recebimento" é saída)."""
        return self.movement_type.is_exit

    @property
    def formatted_date(self) -> str:
        if self.movement_date is not None:
            return self.movement_date.strftime("%d/%m/%Y")
        if self.created_at is None:
            return "—"
        dt = self.created_at
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone().strftime("%d/%m/%Y %H:%M (registro)")

    @property
    def movement_type_label(self) -> str:
        if self.reference_type == "CUSTODY_AUTHORIZATION_REVOKE":  # R10: mesmo tipo da liberação, sentido contrário
            return f"Revogação de Liberação ({'Saída Próprio' if self.is_exit else 'Volta à Custódia'})"
        return code_labels.label(code_labels.MOVEMENT_TYPE_LABELS, self.movement_type)

    @property
    def formatted_quantity(self) -> str:
        return format_quantity(self.quantity, self.unit or 'unidade não informada')

    @property
    def signed_quantity_text(self) -> str:
        """Quantidade com "+" na entrada e "-" na saída: o sentido não pode depender só da cor (C16)."""
        return f"{'-' if self.is_exit else '+'}{self.formatted_quantity}"

    @property
    def notes_text(self) -> str:
        """Observação sem os códigos que o sistema grava: o da venda, o da entrega e o do cooperado."""
        return _INTERNAL_CODE_IN_NOTES.sub(r"\1", without_owner_id(self.notes or ""))


@dataclass
class InventoryMovementCreateDTO(TypedText):
    """Dados para lançar movimentação avulsa de estoque."""
    product_id: str
    movement_type: MovementType
    quantity: Decimal | str | float
    unit: str
    unit_cost: Decimal | str | float | None = None
    notes: str | None = None
    movement_date: date | None = None
    batch_or_lot: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.movement_type, MovementType):
            self.movement_type = MovementType(self.movement_type)


@dataclass
class StockBalanceDTO:
    """Posição atual de estoque de um produto."""
    product_id: str
    product_name: str
    product_unit: str
    balance: Decimal
    total_entries: Decimal
    total_exits: Decimal
    pending_unit_review: bool = False
    own_balance: Decimal = Decimal("0.000")
    custody_balance: Decimal = Decimal("0.000")
    reserved_balance: Decimal = Decimal("0.000")
    is_active: bool = True

    @property
    def available_balance(self) -> Decimal:
        avail = (self.own_balance - self.reserved_balance).quantize(Decimal("0.001"))
        return max(Decimal("0.000"), avail)

    @property
    def formatted_reserved_balance(self) -> str:
        return format_quantity(self.reserved_balance, self.product_unit)

    @property
    def formatted_available_balance(self) -> str:
        return format_quantity(self.available_balance, self.product_unit)

    @property
    def formatted_balance(self) -> str:
        return format_quantity(self.balance, self.product_unit)

    @property
    def formatted_own_balance(self) -> str:
        return format_quantity(self.own_balance, self.product_unit)

    @property
    def formatted_custody_balance(self) -> str:
        return format_quantity(self.custody_balance, self.product_unit)

    @property
    def formatted_total_entries(self) -> str:
        return format_quantity(self.total_entries, self.product_unit)

    @property
    def formatted_total_exits(self) -> str:
        return format_quantity(self.total_exits, self.product_unit)

    @property
    def is_low_stock(self) -> bool:
        """Regra única de estoque baixo, usada pelo Painel e pela tela Estoque (E14, 22/12/2026).

        Conta o que pode ser vendido agora (próprio menos reservado). Produto que nunca teve
        entrada nem saída não é aviso: ainda não começou a ser usado.

        DECISÃO PENDENTE: o limite de 10 vale para qualquer unidade (kg, lata, saca); um limite por
        produto depende da cooperativa.
        """
        moved = bool(self.total_entries or self.total_exits or self.balance)
        return moved and self.available_balance <= LOW_STOCK_THRESHOLD


@dataclass(frozen=True)
class LegacyUnitPendingDTO:
    """Produto com movimentos anteriores à revisão 010 ainda sem unidade confirmada."""
    product_id: str
    product_name: str
    product_unit: str
    movement_count: int
    first_recorded_at: datetime
    last_recorded_at: datetime
    accepted_units: tuple[str, ...]


# ===========================================================================
# DTOs do Módulo de Custos e Indicadores Econômicos v0.4
# ===========================================================================


@dataclass
class ProductionCostDTO:
    """Dados de visualização de um lançamento de custo de produção."""
    id: str
    category: CostCategory
    allocation_method: AllocationMethod
    description: str
    amount: Decimal
    cost_date: date
    product_id: str | None = None
    product_name: str | None = None
    financial_transaction_id: str | None = None
    notes: str | None = None
    version: int | None = None  # a correção só vale sobre a versão que a tela mostrou

    @property
    def formatted_amount(self) -> str:
        return format_currency(self.amount)

    @property
    def formatted_date(self) -> str:
        return format_date(self.cost_date)

    @property
    def category_label(self) -> str:
        return code_labels.label(code_labels.COST_CATEGORY_LABELS, self.category)

    @property
    def allocation_label(self) -> str:
        return code_labels.label(code_labels.ALLOCATION_METHOD_LABELS, self.allocation_method)

    @property
    def product_label(self) -> str:
        return self.product_name or "— Geral (Indireto)"


@dataclass
class ProductionCostCreateDTO(TypedText):
    """Dados para criar novo lançamento de custo de produção."""
    category: CostCategory
    allocation_method: AllocationMethod
    description: str
    amount: Decimal | str | float
    cost_date: date
    product_id: str | None = None
    financial_transaction_id: str | None = None
    notes: str | None = None


@dataclass
class ProductionCostUpdateDTO(TypedText):
    """Dados para atualizar lançamento de custo existente."""
    id: str
    category: CostCategory
    allocation_method: AllocationMethod
    description: str
    amount: Decimal | str | float
    cost_date: date
    product_id: str | None = None
    financial_transaction_id: str | None = None
    notes: str | None = None


def _format_ptbr_decimal(value: Decimal, decimals: int) -> str:
    """Formata apenas a parte numérica no padrão brasileiro (milhar '.' e decimal ',')."""
    formatted = f"{value:,.{decimals}f}"
    integer_part, decimal_part = formatted.split(".")
    return f"{integer_part.replace(',', '.')},{decimal_part}"


def classify_economic_status(
    revenue: Decimal,
    total_cost: Decimal,
    gross_margin: Decimal,
) -> tuple[str, str]:
    """Classifica a situação econômica pela margem em reais antes do arredondamento (Inc 194/195).

    Retorna ``(codigo, rotulo_ptbr)`` compartilhado entre interface, PDF e XLSX:
    - ``("SEM_MOVIMENTO", "Sem movimento")`` quando receita e custo são zero;
    - ``("SEM_VENDA", "Sem venda")`` quando há custo, nada foi vendido e nada foi descontado;
    - ``("EQUILIBRIO", "Equilíbrio")`` quando há movimento e margem em reais é zero;
    - ``("LUCRATIVO", "Lucrativo")`` quando a margem em reais é positiva;
    - ``("PREJUIZO", "Prejuízo")`` quando a margem em reais é negativa.
    """
    zero = Decimal("0.00")
    if revenue == zero and total_cost == zero:
        return ("SEM_MOVIMENTO", "Sem movimento")
    if revenue == zero and gross_margin == zero:
        return ("SEM_VENDA", "Sem venda")
    if gross_margin == zero:
        return ("EQUILIBRIO", "Equilíbrio")
    if gross_margin > zero:
        return ("LUCRATIVO", "Lucrativo")
    return ("PREJUIZO", "Prejuízo")


@dataclass
class EconomicIndicatorsDTO:
    """Indicadores econômicos calculados para um produto no período.

    Todos os valores são calculados dinamicamente pela EconomicIndicatorsService
    e nunca armazenados — garantindo reversibilidade e atualização automática.
    """
    product_id: str
    product_name: str
    product_unit: str

    # Receita e custos
    revenue: Decimal                           # Receita de vendas do produto no período
    direct_cost: Decimal                       # Custos diretos alocados ao produto
    allocated_indirect_cost: Decimal           # Parcela do custo indireto rateada
    total_cost: Decimal                        # Custo total = direto + rateado

    # Produção física
    produced_quantity: Decimal | None          # Volume físico produzido no período

    # Indicadores calculados
    unit_production_cost: Decimal | None       # CUP = Custo total / Quantidade produzida
    gross_margin: Decimal                      # MB = Receita - Custo do que foi vendido
    gross_margin_pct: Decimal                  # MB% = (MB / Receita) * 100
    break_even: Decimal | None                 # PE em unidades físicas (None = inviável)
    is_active: bool = True                     # Indica se o produto está ativo ou inativo no catálogo
    break_even_unit_pending: bool = False
    # Por que não há CUP ou PE quando falta um dado (vazio = o valor existe ou é inviável)
    unit_cost_note: str = ""
    break_even_note: str = ""
    unsold_cost: Decimal = Decimal("0.00")     # Custo direto acumulado do que ainda não foi vendido

    @property
    def cost_of_sold(self) -> Decimal:
        """Custo do que foi vendido: o que a margem descontou da receita (direto dos vendidos + indireto)."""
        return self.revenue - self.gross_margin

    @property
    def formatted_cost_of_sold(self) -> str:
        return format_currency(self.cost_of_sold)

    @property
    def display_name(self) -> str:
        return self.product_name if self.is_active else f"{self.product_name} (Inativo)"

    @property
    def status_code(self) -> str:
        return classify_economic_status(self.revenue, self.total_cost, self.gross_margin)[0]

    @property
    def status_label(self) -> str:
        return classify_economic_status(self.revenue, self.total_cost, self.gross_margin)[1]

    @property
    def formatted_revenue(self) -> str:
        return format_currency(self.revenue)

    @property
    def formatted_total_cost(self) -> str:
        return format_currency(self.total_cost)

    @property
    def formatted_gross_margin(self) -> str:
        return format_currency(self.gross_margin)

    @property
    def formatted_gross_margin_pct(self) -> str:
        if self.revenue == 0:
            return "—"  # sem receita não existe percentual; "0,00%" pareceria equilíbrio
        return f"{_format_ptbr_decimal(self.gross_margin_pct, 2)}%"

    @property
    def formatted_cup(self) -> str:
        if self.unit_production_cost is None:
            return self.unit_cost_note or "Revisar unidade"
        return f"R$ {_format_ptbr_decimal(self.unit_production_cost, 4)}/{self.product_unit}"

    @property
    def formatted_break_even(self) -> str:
        if self.break_even_unit_pending:
            return "Revisar unidade"
        if self.break_even is None:
            return self.break_even_note or "Inviável"
        return format_quantity(self.break_even, self.product_unit)


@dataclass(frozen=True)
class EconomicReportSummaryDTO:
    """Consolidação reconciliada dos indicadores econômicos da safra/período."""

    indicators: list[EconomicIndicatorsDTO]              # Produtos representados na grade (ativos + inativos históricos)
    total_revenue: Decimal                              # Receita global de todas as vendas consideradas
    represented_revenue: Decimal                        # Receita dos produtos na grade
    soft_deleted_revenue: Decimal                       # Receita de produtos excluídos (soft-deleted)
    orphan_revenue: Decimal                             # Receita com referências órfãs
    total_direct_costs: Decimal                         # Custos diretos totais
    represented_direct_costs: Decimal                   # Custos diretos na grade
    soft_deleted_direct_costs: Decimal                  # Custos diretos de produtos excluídos
    orphan_direct_costs: Decimal                        # Custos diretos de referências órfãs
    total_allocated_indirect: Decimal                   # Indiretos alocados totais (representados + soft-deleted)
    represented_allocated_indirect: Decimal             # Indiretos alocados aos produtos na grade
    soft_deleted_allocated_indirect: Decimal            # Indiretos alocados aos produtos excluídos
    unallocated_indirect: Decimal                       # Indiretos não alocados (quando receita elegível for zero)
    total_economic_costs: Decimal                       # SOMA GLOBAL CONCILIADA (total_direct_costs + total_indirect)
    global_margin: Decimal                              # total_revenue - custo do que foi vendido - indiretos
    global_margin_pct: Decimal                          # (global_margin / total_revenue) * 100 se receita > 0 senão 0.00
    average_revenue_per_member: Decimal                 # Receita média por cooperado ativo
    reconciliation_notes: list[str]                     # Notas e avisos metodológicos
    unsold_cost: Decimal = Decimal("0.00")              # Custo direto do que ainda não foi vendido (fim do período)

    @property
    def cost_of_sold(self) -> Decimal:
        return self.total_revenue - self.global_margin

    @property
    def total_indirect(self) -> Decimal:
        rep_c = validate_exact_cent_amount(
            self.represented_allocated_indirect, "represented_allocated_indirect"
        )
        soft_c = validate_exact_cent_amount(
            self.soft_deleted_allocated_indirect, "soft_deleted_allocated_indirect"
        )
        unalloc_c = validate_exact_cent_amount(
            self.unallocated_indirect, "unallocated_indirect"
        )
        return _cents_to_decimal(rep_c + soft_c + unalloc_c)

    @property
    def formatted_total_revenue(self) -> str:
        return format_currency(self.total_revenue)

    @property
    def formatted_total_economic_costs(self) -> str:
        return format_currency(self.total_economic_costs)

    @property
    def formatted_global_margin_pct(self) -> str:
        if self.total_revenue == 0:
            return "—"  # sem receita não existe percentual
        return f"{self.global_margin_pct:.2f}%".replace(".", ",")


# ===========================================================================
# DTOs do Módulo de Cópias de Segurança e Restauração (v0.6)
# ===========================================================================

def format_backup_datetime(raw: str | None) -> str:
    """Formata data/hora de cópia de segurança para ``dd/MM/yyyy HH:mm:ss`` (J8-01)."""
    if not isinstance(raw, str) or not raw.strip():
        return "Desconhecida"
    text = raw.strip()
    for fmt in ("%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).strftime("%d/%m/%Y %H:%M:%S")  # noqa: DTZ007 - só reformata o texto
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return parsed.strftime("%d/%m/%Y %H:%M:%S")
    except ValueError:
        return text


@dataclass
class BackupMetadataDTO:
    """Metadados estruturados de um arquivo de cópia de segurança (.coopera-backup)."""
    file_path: str
    file_name: str
    file_size_bytes: int
    created_at_utc: str
    created_at_local: str
    app_version: str
    schema_version: str
    backup_format_version: int
    cooperative_name: str
    sha256_hash: str
    members_count: int
    productions_count: int
    sales_count: int
    transactions_count: int
    costs_count: int
    # Cópia cifrada: código da folha de recuperação que a abre (``None``: cópia sem proteção).
    recovery_sheet_code: str | None = None
    # ``True`` quando este computador não tem a chave: data e contagens não podem ser lidas.
    is_locked: bool = False

    @property
    def formatted_size(self) -> str:
        """Formata tamanho do arquivo em KB ou MB com vírgula decimal brasileira."""
        if self.file_size_bytes >= 1024 * 1024:
            return f"{self.file_size_bytes / (1024 * 1024):.2f} MB".replace(".", ",")
        return f"{self.file_size_bytes / 1024:.1f} KB".replace(".", ",")


@dataclass(frozen=True)
class BackupEncryptionStatusDTO:
    """Situação da proteção das cópias de segurança por frase-senha."""
    is_enabled: bool
    sheet_code: str | None


@dataclass
class RestoreAccountsDTO:
    """Operadores ativos na cópia e na base atual, mostrados antes de confirmar (S03, Inc 155).

    ``None`` quando a contagem não foi possível (por exemplo, cópia de um esquema sem a tabela).
    """
    backup_active_users: int | None
    backup_active_admins: int | None
    current_active_users: int | None
    current_active_admins: int | None


@dataclass
class RestoreResultDTO:
    """Resultado detalhado de uma operação de restauração."""
    success: bool
    message: str
    restored_at_local: str
    backup_date: str
    safety_snapshot_path: str | None = None
    # Cópias guardadas da quarentena de recuperação no backup e quantas foram recolocadas.
    quarantine_copies_in_backup: int = 0
    quarantine_copies_restored: int = 0
    # Folha cuja chave passou a proteger as cópias novas deste computador (cópia aberta com a frase).
    adopted_recovery_sheet: str | None = None


# ===========================================================================
# DTOs de Controle de Acesso, Usuários e Auditoria Visual (v0.7)
# ===========================================================================

@dataclass
class UserDTO:
    """Dados de visualização de operador do sistema."""
    id: str
    username: str
    full_name: str
    role: UserRole
    is_active: bool = True
    must_change_password: bool = False
    last_login_at: datetime | None = None
    created_at: datetime | None = None

    @property
    def role_label(self) -> str:
        labels = {
            "ADMINISTRADOR": "Administrador",
            "GESTOR": "Gestor / Diretoria",
            "FINANCEIRO": "Financeiro",
            "TECNICO": "Técnico de Campo",
            "CONSULTA": "Consulta / Fiscal",
        }
        val = self.role.value if hasattr(self.role, "value") else str(self.role)
        return labels.get(val, val)

    @property
    def status_label(self) -> str:
        return "Ativo" if self.is_active else "Inativo"

    @property
    def formatted_last_login(self) -> str:
        if not self.last_login_at:
            return "Nunca acessou"
        # Gravado em UTC; mostrado no horário local do operador.
        return format_local_datetime(self.last_login_at, "%d/%m/%Y %H:%M")


@dataclass
class UserCreateDTO(TypedText):
    """Dados para cadastro de novo operador."""
    username: str
    full_name: str
    role: UserRole
    password: str = ""
    initial_password: str = ""
    must_change_password: bool = True

    def __post_init__(self):
        super().__post_init__()
        if not self.initial_password and self.password:
            self.initial_password = self.password
        elif not self.password and self.initial_password:
            self.password = self.initial_password


@dataclass
class UserUpdateDTO(TypedText):
    """Dados para edição de cadastro de operador."""
    id: str
    full_name: str
    role: UserRole
    is_active: bool = True


@dataclass
class UserChangePasswordDTO:
    """Dados para troca autenticada da própria senha."""
    current_password: str
    new_password: str


@dataclass
class UserResetPasswordDTO:
    """Dados para redefinição administrativa de senha."""
    user_id: str
    temporary_password: str


AUDIT_ACTION_LABELS: dict[AuditAction, str] = {
    AuditAction.CREATE: "Criação",
    AuditAction.UPDATE: "Alteração",
    AuditAction.ACTIVATE: "Ativação",
    AuditAction.DEACTIVATE: "Inativação",
    AuditAction.DELETE: "Exclusão",
    AuditAction.BACKUP_CREATED: "Backup Gerado",
    AuditAction.BACKUP_RESTORED: "Backup Restaurado",
    AuditAction.LOGIN: "Acesso ao Sistema",
    AuditAction.LOGOUT: "Saída do Sistema",
    AuditAction.LOGIN_FAILED: "Falha de Acesso",
    AuditAction.PASSWORD_CHANGE: "Troca de Senha",
}


def audit_action_label(action: AuditAction | str) -> str:
    """Nome em português de uma ação da trilha de auditoria (unificado em filtro, grade e detalhes)."""
    if isinstance(action, AuditAction):
        return AUDIT_ACTION_LABELS.get(action, action.value)
    try:
        enum_val = AuditAction(str(action))
    except ValueError:
        return str(action)
    return AUDIT_ACTION_LABELS.get(enum_val, enum_val.value)


@dataclass
class AuditLogDTO:
    """Dados de visualização de um evento na trilha de auditoria."""
    id: str
    timestamp: datetime
    user: str
    action: AuditAction
    entity_name: str
    entity_id: str
    user_id: str | None = None
    details_json: str | None = None

    @property
    def formatted_timestamp(self) -> str:
        """Horário local do operador; a base grava em UTC."""
        return format_local_datetime(self.timestamp)

    @property
    def formatted_timestamp_utc(self) -> str:
        """Horário gravado, em UTC, com o sufixo ``UTC``."""
        return format_utc_datetime(self.timestamp)

    @property
    def action_label(self) -> str:
        return audit_action_label(self.action)

    @property
    def entity_label(self) -> str:
        return audit_entity_label(self.entity_name)


AUDIT_ENTITY_LABELS: dict[str, str] = {
    # Cadastros e operação
    "Member": "Cooperado",
    "ProductionRecord": "Registro de Produção",
    "Product": "Produto",
    "FinancialTransaction": "Lançamento Financeiro",
    "FinancialCategory": "Categoria Financeira",
    "ProductionCost": "Custo de Produção",
    "Sale": "Venda Comercial",
    "SaleItem": "Item de Venda",
    "SalePayment": "Baixa de Venda",
    "SalePaymentReversal": "Estorno de Baixa",
    "SalePaymentReview": "Conferência de Baixas",
    "Buyer": "Comprador",
    "InventoryMovement": "Estoque",
    "ProductionOrigin": "Origem da Produção",
    "Receiving": "Recebimento",
    "Cooperative": "Dados da Cooperativa",
    # Acesso e segurança
    "User": "Operador",
    "Auth": "Autenticação",
    "DatabaseBackup": "Cópia de Segurança",
    "DeviceIdentity": "Identidade do Dispositivo",
    # Sincronização (nomes iguais aos botões da tela de Sincronização)
    "SyncGenerationActivation": "Ativação da Sincronização",
    "SyncGenerationRotation": "Nova Geração de Sincronização",
    "SyncPairing": "Pareamento de Dispositivo",
    "SyncSpokeJoin": "Adesão de Estação",
    "SyncPeerRevocation": "Revogação de Dispositivo",
    "SyncPeerStreamCheckpoint": "Envio e Confirmação de Sincronização",
    "SyncDatasetMetadata": "Preparação da Estação para Sincronizar",
    "SyncInboxEvent": "Evento Recebido por Sincronização",
    "SyncConflict": "Conflito de Sincronização",
    "SyncOriginState": "Situação da Estação de Origem",
    "SyncRecoveryChallenge": "Pedido de Evidência de Recuperação",
    "SyncRecoveryChallengeResponse": "Resposta a Pedido de Evidência",
    "SyncRecoveryComparison": "Comparação de Evidências",
    "SyncRecoveryEventsResponse": "Devolução de Eventos Pedidos",
    "SyncRecoveryQuarantine": "Eventos Devolvidos Guardados",
    "SyncRecoveryQuarantineApply": "Aplicação de Eventos Guardados",
    "SyncRecoveryRelease": "Liberação da Sincronização",
    "FinancialTitle": "Título Financeiro",
    "FinancialTitleSettlement": "Baixa / Estorno de Título",
    "ContributionPolicy": "Política de Contribuição",
    "ContributionAssessment": "Apuração de Contribuição",
    "CommercialOperation": "Operação Comercial",
    "CustodyAuthorization": "Autorização Comercial de Custódia",
    "StockReservation": "Reserva de Estoque",
    "SaleDelivery": "Entrega / Devolução de Venda",
    "OperationalDocument": "Documento / Pendência Operacional",
    "BankStatementEntry": "Lançamento de Extrato Bancário",
    "BankStatementImport": "Importação de Extrato Bancário",
    "CommercialContract": "Contrato Comercial",
    "CommercialContractItem": "Item de Contrato Comercial",
    "MemberSupplyCommitment": "Oferta Prevista do Cooperado",
    "CollectionPoint": "Ponto de Coleta",
    "CollectionSchedule": "Agenda de Coleta / Expedição",
    "PriceFixation": "Fixação de Preço",
    "QualityInspection": "Inspeção de Qualidade",
    "CooperativeFeatureProfile": "Perfil de Módulos da Cooperativa",
    "ContractItemSaleLink": "Compromisso de Venda com Contrato",
    "SaleItemMemberOrigin": "Origem do Item de Venda (Cooperado)",
    "CommercialOperationDelivery": "Entrega Aceita de Operação Mediada",
    "DeliveryRejectionDestination": "Destinação de Quantidade Recusada",
}


def audit_entity_label(entity_name: str) -> str:
    """Nome em português de uma entidade da trilha de auditoria.

    Nomes desconhecidos voltam como estão, para que nenhum registro fique sem
    identificação na tela.
    """
    return AUDIT_ENTITY_LABELS.get(entity_name, entity_name)


@dataclass
class AuditLogFilterDTO:
    """Filtros para consulta na trilha de auditoria."""
    start_date: date | None = None
    end_date: date | None = None
    action: AuditAction | None = None
    entity_name: str | None = None
    user: str | None = None
    limit: int = 100
    offset: int = 0


# ---------------------------------------------------------------------------
# DTOs de Títulos Financeiros (I2.1 — F01 / F03 / CND06)
# ---------------------------------------------------------------------------


@dataclass
class FinancialTitleCreateDTO(TypedText):
    """Dados para emissão de título financeiro único ou parcelado."""
    title_type: TitleType
    issue_date: date
    first_due_date: date
    total_amount: Decimal | str
    origin_type: TitleOriginType
    description: str
    installments: int = 1
    installment_interval_days: int = 30
    monthly_installments: bool = False  # vence todo mês no mesmo dia; o intervalo em dias não é usado
    origin_id: str | None = None
    member_id: str | None = None
    buyer_id: str | None = None
    notes: str | None = None


@dataclass
class FinancialTitleDTO:
    """Representação de leitura de um título financeiro."""
    id: str
    title_type: TitleType
    status: TitleStatus
    issue_date: date
    due_date: date
    original_amount: Decimal
    settled_amount: Decimal
    installment_number: int
    total_installments: int
    origin_type: TitleOriginType
    description: str
    origin_id: str | None = None
    member_id: str | None = None
    buyer_id: str | None = None
    notes: str | None = None

    @property
    def remaining_amount(self) -> Decimal:
        rem = self.original_amount - self.settled_amount
        return max(Decimal("0.00"), rem)


@dataclass
class SaleReceivableDTO:
    """Venda da cooperativa ainda a receber (A05, R3): leitura da própria venda, não é título.

    O recebível de uma venda conduzida pela cooperativa é a própria venda (situação de pagamento e
    recebimentos registrados); esta leitura só o mostra junto dos títulos, sem duplicar o valor.
    """
    sale_id: str
    buyer_id: str
    buyer_name: str
    sale_date: date
    total_amount: Decimal
    received_amount: Decimal | None
    remaining_amount: Decimal | None
    payment_status: PaymentStatus


@dataclass
class FinancialTitleSettlementCreateDTO(TypedText):
    """Dados para baixa parcial ou integral de um título financeiro."""
    title_id: str
    command_id: str
    settlement_date: date
    amount: Decimal | str
    payment_method: PaymentMethod = PaymentMethod.TRANSFERENCIA
    record_in_finance: bool = True
    category_id: str | None = None
    reason: str | None = None


@dataclass
class FinancialTitleSettlementDTO:
    """Representação de leitura de uma baixa ou estorno de título."""
    id: str
    title_id: str
    settlement_date: date
    amount: Decimal
    payment_method: PaymentMethod
    command_id: str
    financial_transaction_id: str | None = None
    is_reversal: bool = False
    reversed_settlement_id: str | None = None
    reason: str | None = None
    responsible_user: str | None = None


@dataclass
class ProjectedCashFlowDTO:
    """Caixa realizado separado do caixa projetado por títulos em aberto (F03)."""
    as_of: date
    horizon_days: int
    realized_balance: Decimal
    overdue_receivables: Decimal
    upcoming_receivables: Decimal
    overdue_payables: Decimal
    upcoming_payables: Decimal
    projected_balance: Decimal


# ---------------------------------------------------------------------------
# DTOs de Contribuição Livre, Modalidades Comerciais e Conta Individual (I2.2 / I2.3)
# ---------------------------------------------------------------------------


@dataclass
class ContributionPolicyCreateDTO(TypedText):
    """Configuração de política livre de contribuição operacional (D07)."""
    name: str
    applicable_modality: str
    rate_percent: Decimal | str
    effective_from: date
    effective_to: date | None = None
    reference_document: str | None = None
    notes: str | None = None


@dataclass
class ContributionPolicyDTO:
    """Leitura de uma política de contribuição configurada."""
    id: str
    name: str
    applicable_modality: str
    rate_percent: Decimal
    effective_from: date
    effective_to: date | None = None
    reference_document: str | None = None
    is_active: bool = True
    notes: str | None = None


@dataclass
class ContributionAssessmentDTO:
    """Snapshot imutável de contribuição apurada para uma operação."""
    id: str
    command_id: str
    policy_state: ContributionPolicyState
    modality: CommercialModality
    operation_type: str
    operation_id: str
    operation_date: date
    base_amount: Decimal
    computed_amount: Decimal
    status: ContributionAssessmentStatus
    policy_id: str | None = None
    policy_name: str | None = None
    applied_rate_percent: Decimal | None = None
    member_id: str | None = None
    title_id: str | None = None
    reference_document: str | None = None
    notes: str | None = None


@dataclass
class CommercialOperationCreateDTO(TypedText):
    """Registro de operação mediada (entrega direta) ou venda particular declarada."""
    command_id: str
    modality: CommercialModality
    operation_date: date
    member_id: str
    buyer_name: str
    product_name: str
    quantity: Decimal | str
    unit: str
    gross_amount: Decimal | str
    buyer_id: str | None = None
    product_id: str | None = None
    document_reference: str | None = None
    notes: str | None = None


@dataclass
class CommercialOperationDeliveryCreateDTO(TypedText):
    """Entrega aceita de uma operação mediada (A05, Q2). Sem preço, a apuração fica pendente."""
    command_id: str
    operation_id: str
    delivery_date: date
    delivered_quantity: Decimal | str
    accepted_quantity: Decimal | str
    unit_price: Decimal | str | None = None
    document_reference: str | None = None
    notes: str | None = None


@dataclass
class CommercialOperationDeliveryDTO:
    """Leitura de entrega aceita de operação mediada."""
    id: str
    command_id: str
    operation_id: str
    delivery_date: date
    delivered_quantity: Decimal
    accepted_quantity: Decimal
    rejected_quantity: Decimal
    unit: str
    unit_price: Decimal | None


@dataclass
class ContributionPreviewDTO:
    """Previsão de contribuição (não gravada): só vira apuração na entrega aceita."""
    policy_state: ContributionPolicyState
    applied_rate_percent: Decimal | None
    estimated_amount: Decimal | None
    policy_name: str | None = None


@dataclass
class SaleItemOriginDTO:
    """Origem identificada (cooperado) de parte de um item de venda da cooperativa (A05, Q1)."""
    id: str
    command_id: str
    sale_item_id: str
    member_id: str
    quantity: Decimal
    unit: str
    custody_authorization_id: str | None
    price_fixation_id: str | None


@dataclass
class OriginProofDTO:
    """Liberação ou preço fixado que ainda pode provar a origem de um produto vendido."""
    kind: str  # "custody" ou "fixation"
    id: str
    proof_date: date
    available_quantity: Decimal
    total_quantity: Decimal
    unit: str


@dataclass
class SaleItemOriginStatusDTO:
    """Quanto do aceito de um item de venda tem origem identificada (e foi apurado)."""
    sale_item_id: str
    accepted_quantity: Decimal
    identified_quantity: Decimal
    unidentified_quantity: Decimal


@dataclass(frozen=True)
class MissingOriginDTO:
    """Parte de um item sem cooperado de origem, na primeira entrega de uma venda que paga contribuição."""
    quantity: Decimal
    ordered_quantity: Decimal
    unit: str
    rate_percent: Decimal


@dataclass(frozen=True)
class SaleAtOnceDTO:
    """Produtos com liberação de cooperado que sairiam do estoque na hora, sem gerar a contribuição em vigor."""
    products: tuple[str, ...]
    rate_percent: Decimal


@dataclass
class CommercialOperationDTO:
    """Leitura de uma operação comercial mediada ou particular."""
    id: str
    command_id: str
    modality: CommercialModality
    operation_date: date
    member_id: str
    buyer_name: str
    product_name: str
    quantity: Decimal
    unit: str
    gross_amount: Decimal
    buyer_id: str | None = None
    product_id: str | None = None
    document_reference: str | None = None
    notes: str | None = None
    recorded_by: str | None = None


@dataclass
class MemberCustodyDeliveryItemDTO:
    """Resumo de entrega física em custódia para a conta operacional do cooperado."""
    receipt_id: str
    occurred_on: date
    product_name: str
    origin_description: str
    accepted_quantity: Decimal
    unit: str


@dataclass(frozen=True)
class MemberOpenMattersDTO:
    """O que ainda está guardado ou em aberto no nome do cooperado, em frases prontas (R25)."""
    lines: tuple[str, ...] = ()


@dataclass
class MemberAccountStatementDTO:
    """Conta operacional individual consolidada e explicável do cooperado (F07 / CND05)."""
    member_id: str
    member_name: str
    start_date: date | None
    end_date: date | None
    custody_deliveries: list[MemberCustodyDeliveryItemDTO]
    payable_titles: list[FinancialTitleDTO]
    receivable_titles: list[FinancialTitleDTO]
    contributions: list[ContributionAssessmentDTO]
    commercial_operations: list[CommercialOperationDTO]
    total_payable_original: Decimal
    total_payable_settled: Decimal
    total_payable_open: Decimal
    total_receivable_original: Decimal
    total_receivable_settled: Decimal
    total_receivable_open: Decimal
    total_contributions_assessed: Decimal
    net_payable_balance: Decimal
    # A05 etapa 1 (Inc 125): fixações de preço do período; total soma só as CONFIRMED.
    price_fixations: list["PriceFixationDTO"] = field(default_factory=list)
    total_fixed_amount: Decimal = Decimal("0.00")
    # L-04 (24/12/2026): títulos do período cancelados depois dele. Não entram na soma; o papel avisa.
    later_cancellations: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# DTOs do Bloco I3: Autorização de Custódia (§5.3), Reserva (F14) e Entregas (F24)
# ---------------------------------------------------------------------------


@dataclass
class CustodyAuthorizationCreateDTO(TypedText):
    """Solicitação de liberação explícita de estoque em custódia para comercialização (§5.3)."""
    command_id: str
    member_id: str
    product_id: str
    quantity: Decimal | str
    authorization_date: date
    document_reference: str
    receiving_id: str | None = None
    unit: str | None = None
    notes: str | None = None


@dataclass
class CustodyAuthorizationDTO:
    """Leitura de uma autorização comercial de custódia."""
    id: str
    command_id: str
    member_id: str
    product_id: str
    quantity: Decimal
    unit: str
    authorization_date: date
    status: CustodyAuthorizationStatus
    document_reference: str
    receiving_id: str | None = None
    notes: str | None = None
    authorized_by: str | None = None
    revoked_reason: str | None = None
    exit_movement_id: str | None = None
    entry_movement_id: str | None = None


@dataclass(frozen=True)
class ReleaseElsewhereDTO:
    """Liberação de custódia registrada em outra estação. ``member_ids`` tem um só quando não há dúvida de quem é."""
    id: str
    product_id: str
    quantity: Decimal
    unit: str
    authorization_date: date
    document_reference: str
    owner_name: str
    member_ids: tuple[str, ...]


@dataclass
class StockReservationCreateDTO(TypedText):
    """Solicitação de reserva de estoque próprio disponível (F14)."""
    command_id: str
    product_id: str
    quantity: Decimal | str
    reference_type: str = "SALE_ORDER"
    reference_id: str | None = None
    buyer_id: str | None = None
    unit: str | None = None
    expires_on: date | None = None
    notes: str | None = None


@dataclass
class StockReservationDTO:
    """Leitura de uma reserva de estoque físico."""
    id: str
    command_id: str
    product_id: str
    quantity: Decimal
    unit: str
    status: StockReservationStatus
    reference_type: str
    reference_id: str | None = None
    buyer_id: str | None = None
    expires_on: date | None = None
    notes: str | None = None
    responsible_user: str | None = None


@dataclass
class SaleDeliveryCreateDTO(TypedText):
    """Registro de entrega parcial ou devolução de um item de venda (F24)."""
    command_id: str
    sale_id: str
    sale_item_id: str
    delivery_type: SaleDeliveryType
    quantity: Decimal | str
    delivery_date: date
    document_reference: str | None = None
    notes: str | None = None
    reservation_id: str | None = None
    # A05 (R1): quantidade aceita pelo comprador. None = aceite ainda não registrado.
    accepted_quantity: Decimal | str | None = None
    # 25/12/2026: por que entregar aqui o que outra estação já entregou (Gestor ou Administrador).
    replacement_reason: str | None = None


@dataclass
class SaleDeliveryDTO:
    """Leitura de uma entrega parcial ou devolução registrada."""
    id: str
    command_id: str
    sale_id: str
    sale_item_id: str
    product_id: str
    delivery_type: SaleDeliveryType
    quantity: Decimal
    unit: str
    delivery_date: date
    document_reference: str | None = None
    notes: str | None = None
    inventory_movement_id: str | None = None
    recorded_by: str | None = None
    accepted_quantity: Decimal | None = None
    rejected_quantity: Decimal | None = None
    rejection_destination: RejectionDestination | None = None


@dataclass
class SaleItemDeliverySummaryDTO:
    """Resumo conciliado de entregas e devoluções de um item de venda (F24)."""
    sale_id: str
    sale_item_id: str
    product_id: str
    unit: str
    ordered_quantity: Decimal
    delivered_quantity: Decimal
    returned_quantity: Decimal
    net_delivered_quantity: Decimal
    pending_quantity: Decimal
    # A05 (R1): recusado pelo comprador; não conta como entregue e não volta sozinho ao estoque.
    rejected_quantity: Decimal = Decimal("0.000")
    # 25/12/2026: o que ficou com o comprador deste produto, nesta venda, por outras estações (negativo se só
    # voltou). Já está descontado do pendente e do que ainda pode ser devolvido aqui.
    elsewhere_quantity: Decimal = Decimal("0.000")
    returnable_quantity: Decimal = Decimal("0.000")
    pending_ignoring_others: Decimal = Decimal("0.000")
    product_pending_quantity: Decimal = Decimal("0.000")  # soma das linhas do mesmo produto


# ---------------------------------------------------------------------------
# DTOs Finais Alternativa B: Inventário Físico Guiado (F16) e Alertas (F31/F32)
# ---------------------------------------------------------------------------


@dataclass
class PhysicalCountItemDTO:
    """Item informado em uma contagem física guiada (F16)."""
    product_id: str
    counted_quantity: Decimal | str


@dataclass
class PhysicalCountAdjustmentDTO(TypedText):
    """Resultado individual de conciliação de um produto na contagem física."""
    product_id: str
    product_name: str
    unit: str
    expected_quantity: Decimal
    counted_quantity: Decimal
    variance: Decimal
    movement_id: str | None = None


@dataclass
class PhysicalCountResultDTO:
    """Resumo consolidado de uma contagem física guiada aplicada."""
    command_id: str
    count_date: date
    reason: str
    adjustments: list[PhysicalCountAdjustmentDTO]
    movements_created: int


@dataclass
class ActionableAlertDTO:
    """Alerta operacional acionável com destino de drill-down no Dashboard (F31/F32)."""
    code: str
    severity: str  # "danger" | "warning" | "info"
    message: str
    action_label: str
    target_view: str
    target_tab: int = 0
    count: int = 0


# ---------------------------------------------------------------------------
# DTOs Trilha A: Documentos (CND10), Conciliação (F02) e Prestação de Contas (CND12)
# ---------------------------------------------------------------------------


@dataclass
class OperationalDocumentCreateDTO(TypedText):
    """Entrada para cadastro de documento ou pendência operacional (CND10)."""
    entity_type: str  # MEMBER | SALE | COMMERCIAL_OPERATION | COOPERATIVE
    doc_type: str
    title: str
    entity_id: str | None = None
    reference_code: str = ""
    status: str = "PENDING"
    issue_date: date | None = None
    expires_on: date | None = None
    file_reference: str = ""
    notes: str = ""


@dataclass
class OperationalDocumentDTO:
    """Visão de leitura de um documento ou pendência operacional."""
    id: str
    entity_type: str
    entity_id: str | None
    entity_label: str
    doc_type: str
    title: str
    reference_code: str | None
    status: str
    issue_date: date | None
    expires_on: date | None
    file_reference: str | None
    notes: str | None
    recorded_by: str | None
    is_expired: bool = False
    is_expiring_soon: bool = False


@dataclass
class BankStatementEntryDTO:
    """Lançamento importado de extrato bancário OFX/CSV (F02)."""
    id: str
    import_batch_id: str
    source_format: str
    source_filename: str | None
    occurred_on: date
    amount: Decimal
    direction: str  # CREDIT | DEBIT
    description: str
    external_fitid: str | None
    reconciliation_status: str  # UNMATCHED | MATCHED | IGNORED
    matched_transaction_id: str | None
    matched_title_settlement_id: str | None
    reconciled_at: datetime | None
    reconciled_by: str | None
    notes: str | None


@dataclass
class BankStatementImportResultDTO:
    """Resumo de uma importação idempotente de extrato bancário."""
    batch_id: str
    source_format: str
    total_parsed: int
    imported_count: int
    skipped_duplicates: int
    skipped_balances: int = 0  # linhas de saldo ou total do CSV
    skipped_unknown_account: int = 0  # repetidos de uma importação que não guardou a conta (L-07)


@dataclass
class BankReconciliationSuggestionDTO:
    """Sugestão de pareamento entre extrato bancário e lançamento/baixa local."""
    target_kind: str  # "TRANSACTION" | "SETTLEMENT"
    target_id: str
    occurred_on: date
    amount: Decimal
    description: str
    days_diff: int


@dataclass
class ContributionPolicyBreakdownDTO:
    """Resumo de contribuições apuradas agrupado por política/modalidade (CND12)."""
    policy_name: str
    modality: str
    applied_rate_percent: Decimal | None
    reference_document: str | None
    assessments_count: int
    total_base_amount: Decimal
    total_computed_amount: Decimal
    total_collected_amount: Decimal  # RETAINED + PAID
    total_pending_amount: Decimal  # CALCULATED + RECOGNIZED


@dataclass
class ContributionExpenseCategoryDTO:
    """Despesa operacional do período agrupada por categoria (transparência CND12)."""
    category_name: str
    transactions_count: int
    total_amount: Decimal


@dataclass
class ContributionAccountabilityReportDTO:
    """Demonstrativo de prestação de contas de contribuições e aplicação de recursos (CND12)."""
    start_date: date
    end_date: date
    active_policies_count: int
    policy_configuration_note: str
    total_calculated: Decimal
    total_recognized: Decimal
    total_retained: Decimal
    total_paid: Decimal
    total_cancelled: Decimal
    total_collected: Decimal  # retained + paid
    total_pending: Decimal  # calculated + recognized
    by_policy: list[ContributionPolicyBreakdownDTO]
    expenses_by_category: list[ContributionExpenseCategoryDTO]
    total_operational_expenses: Decimal
    transparency_note: str
    refunds_note: str = ""


# ---------------------------------------------------------------------------
# DTOs Trilha B: Contratos/Oferta (CND08 / F23 / F29) e Logística (CND09 / F26)
# ---------------------------------------------------------------------------


@dataclass
class ContractItemCreateDTO(TypedText):
    """Item de meta de volume/preço dentro de um contrato comercial."""
    product_id: str
    committed_quantity: Decimal
    unit: str = ""
    agreed_unit_price: Decimal | None = None
    notes: str = ""


@dataclass
class CommercialContractCreateDTO(TypedText):
    """Entrada para criação de proposta ou contrato comercial (F23)."""
    buyer_id: str
    title: str
    start_date: date
    items: list[ContractItemCreateDTO]
    contract_code: str = ""
    modality: str = "COOP_LED"
    status: str = "ACTIVE"
    end_date: date | None = None
    notes: str = ""


@dataclass
class ContractItemDTO:
    """Leitura de item de contrato com saldo pendente de entrega."""
    id: str
    contract_id: str
    product_id: str
    product_name: str
    committed_quantity: Decimal
    delivered_quantity: Decimal
    remaining_quantity: Decimal
    unit: str
    agreed_unit_price: Decimal | None
    fulfillment_pct: Decimal
    notes: str | None
    # DECISÃO D4 (23/12/2026): parte do cumprido que não veio de venda vinculada.
    manual_quantity: Decimal = Decimal("0.000")


@dataclass
class ContractItemSaleLinkDTO:
    """Compromisso de um item de venda com um item de contrato (A05, R1)."""
    id: str
    command_id: str
    contract_item_id: str
    sale_id: str
    sale_item_id: str
    committed_quantity: Decimal
    unit: str
    status: str


@dataclass
class ContractItemBalanceDTO:
    """Saldos comerciais de um item de contrato (A05, R1), distintos do estoque físico.

    C = contratado; F = cumprido (aceito nas entregas vinculadas + cumprimentos manuais);
    V = comprometido pelas vendas vinculadas; P = Σ max(0, compromisso da venda − aceito da venda);
    N = C − F (saldo não cumprido); D = C − F − P (disponível para novos compromissos).
    """
    contract_item_id: str
    unit: str
    contracted_quantity: Decimal
    fulfilled_quantity: Decimal
    fulfilled_by_sales_quantity: Decimal
    committed_by_sales_quantity: Decimal
    pending_commitment_quantity: Decimal
    unfulfilled_quantity: Decimal
    available_quantity: Decimal
    rejected_awaiting_destination_quantity: Decimal


@dataclass
class CommercialContractDTO:
    """Leitura consolidada de contrato comercial com metas e progresso."""
    id: str
    buyer_id: str
    buyer_name: str
    contract_code: str | None
    title: str
    modality: str
    status: str
    start_date: date
    end_date: date | None
    notes: str | None
    items: list[ContractItemDTO]
    overall_fulfillment_pct: Decimal


@dataclass
class MemberSupplyCommitmentCreateDTO(TypedText):
    """Entrada para registro de oferta prevista por cooperado (F29)."""
    member_id: str
    product_id: str
    expected_date: date
    expected_quantity: Decimal
    unit: str = ""
    contract_id: str | None = None
    status: str = "PLANNED"
    notes: str = ""


@dataclass
class MemberSupplyCommitmentDTO:
    """Leitura de compromisso de oferta de um cooperado."""
    id: str
    contract_id: str | None
    contract_title: str | None
    member_id: str
    member_name: str
    product_id: str
    product_name: str
    expected_date: date
    expected_quantity: Decimal
    unit: str
    status: str
    notes: str | None


@dataclass
class ProductSupplyBalanceDTO:
    """Balanço por produto (F29): falta entregar × no armazém × a chegar dos cooperados × saldo.

    ``in_stock`` e ``supply_gap`` são ``None`` quando há saída antiga sem unidade no estoque.
    """
    product_id: str
    product_name: str
    unit: str
    contracted_remaining: Decimal
    member_planned_supply: Decimal
    in_stock: Decimal | None
    supply_gap: Decimal | None  # in_stock + member_planned_supply - contracted_remaining


@dataclass
class CollectionPointCreateDTO(TypedText):
    """Entrada para cadastro de ponto de coleta comunitário (CND09)."""
    name: str
    community: str
    responsible_member_id: str | None = None
    responsible_name: str = ""
    contact_info: str = ""
    notes: str = ""


@dataclass
class CollectionPointDTO:
    """Leitura de ponto de coleta comunitário e responsável local."""
    id: str
    name: str
    community: str
    responsible_member_id: str | None
    responsible_display: str
    contact_info: str | None
    is_active: bool
    notes: str | None


@dataclass
class CollectionScheduleCreateDTO(TypedText):
    """Entrada para agendamento de coleta ou expedição (F26)."""
    collection_point_id: str
    scheduled_date: date
    planned_quantity: Decimal
    unit: str
    direction: str = "COLLECTION"
    product_id: str | None = None
    contract_id: str | None = None
    vehicle_or_transport: str = ""
    destination: str = ""
    notes: str = ""


@dataclass
class CollectionScheduleDTO:
    """Leitura de programação de coleta ou expedição."""
    id: str
    collection_point_id: str
    collection_point_name: str
    community: str
    product_id: str | None
    product_name: str | None
    contract_id: str | None
    scheduled_date: date
    direction: str
    planned_quantity: Decimal
    actual_quantity: Decimal | None
    unit: str
    status: str
    vehicle_or_transport: str | None
    destination: str | None
    notes: str | None
    # A05 (Inc 128): recebimento gerado a partir desta coleta, se houver.
    receiving_id: str | None = None
    # Dia em que o produto foi coletado, que vai no recebimento; só na coleta concluída.
    collected_on: date | None = None


# ---------------------------------------------------------------------------
# DTOs Trilha C: Fixação de Preço (F08), Qualidade (F13) e Perfil/Modelos (CND13)
# ---------------------------------------------------------------------------


@dataclass
class PriceFixationCreateDTO(TypedText):
    """Entrada para fixação posterior de preço total/parcial (F08)."""
    command_id: str
    member_id: str
    product_id: str
    fixation_date: date
    fixed_quantity: Decimal
    unit_price: Decimal
    unit: str = ""
    custody_authorization_id: str | None = None
    receiving_id: str | None = None
    reference_document: str = ""
    notes: str = ""
    create_payable_title: bool = True
    title_due_date: date | None = None


@dataclass
class PriceFixationDTO:
    """Leitura de uma fixação posterior de preço com memória de cálculo."""
    id: str
    command_id: str
    member_id: str
    member_name: str
    product_id: str
    product_name: str
    custody_authorization_id: str | None
    receiving_id: str | None
    fixation_date: date
    fixed_quantity: Decimal
    unit: str
    unit_price: Decimal
    gross_amount: Decimal
    status: str
    payable_title_id: str | None
    reference_document: str | None
    notes: str | None
    recorded_by: str | None


@dataclass
class QualityInspectionCreateDTO(TypedText):
    """Entrada para registro opcional de laudo de qualidade (F13)."""
    product_id: str
    inspection_date: date
    verdict: str = "PENDING"
    receiving_id: str | None = None
    member_id: str | None = None
    lot_code: str = ""
    grade_or_class: str = ""
    moisture_pct: Decimal | None = None
    impurity_pct: Decimal | None = None
    sample_quantity: Decimal | None = None
    sample_unit: str = ""
    inspector_name: str = ""
    notes: str = ""
    own_stock: bool = False  # quem reprova disse que o produto é da cooperativa, e não de uma entrega


@dataclass(frozen=True)
class QualityDeliveryDTO:
    """Entrega que ainda vale e pode ter um laudo."""
    id: str
    occurred_on: date
    member_label: str
    quantity: Decimal
    unit: str
    is_pending: bool


@dataclass
class QualityInspectionDTO:
    """Leitura de laudo de qualidade de lote/recebimento."""
    id: str
    receiving_id: str | None
    product_id: str
    product_name: str
    member_id: str | None
    member_name: str | None
    inspection_date: date
    lot_code: str | None
    grade_or_class: str | None
    moisture_pct: Decimal | None
    impurity_pct: Decimal | None
    sample_quantity: Decimal | None
    sample_unit: str | None
    verdict: str
    inspector_name: str
    notes: str | None
    delivered_on: date | None = None  # da entrega do laudo; vazia para quem não pode ver a entrega

    @property
    def is_linked(self) -> bool:
        """Diz de quem é o produto. Sem isso, o laudo reprovado não bloqueia nada."""
        return bool(self.receiving_id or self.member_id)


@dataclass
class CooperativeFeatureProfileDTO:
    """Perfil de módulos opcionais habilitados pela cooperativa (CND13)."""
    cooperative_segment: str = "GERAL"
    enable_custody_fixation: bool = True
    enable_quality_inspection: bool = True
    enable_contracts_supply: bool = True
    enable_logistics: bool = True
    enable_bank_reconciliation: bool = True
    enable_documents: bool = True
    notes: str = ""
    version: int | None = None  # 0: ainda não há perfil gravado


@dataclass
class CatalogTemplateApplyResultDTO:
    """Resultado da aplicação opcional (opt-in) de um modelo de catálogo por cadeia (D04)."""
    template_key: str
    template_label: str
    created_count: int
    skipped_existing: int
    created_names: list[str]


@dataclass
class StorageExposureDTO:
    """Pasta de dados com risco de leitura por outras pessoas (S09, Inc 163)."""

    path: str
    problems: list[str]
