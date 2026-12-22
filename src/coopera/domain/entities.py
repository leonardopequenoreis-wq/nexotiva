# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Entidades centrais do domínio COOPERA.

Todas as entidades são preparadas para funcionamento offline-first e futura
sincronização com dispositivos móveis (diário de campo), contendo UUID,
timestamps UTC, soft delete e controle de versão.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from coopera.domain.exceptions import (
    InvalidAmountError,
    InvalidPriceError,
    InvalidQuantityError,
    ValidationError,
)
from coopera.domain.value_objects import (
    AllocationMethod,
    AuditAction,
    BuyerType,
    CostCategory,
    MovementType,
    PaymentMethod,
    PaymentStatus,
    SaleStatus,
    SyncStatus,
    TransactionType,
    UserRole,
)
from coopera.utils.formatting import clean_document
from coopera.utils.validators import parse_decimal, parse_quantity, validate_cpf, validate_document


def generate_uuid() -> str:
    """Gera um UUID v4 em string canônica."""
    return str(uuid.uuid4())


def utc_now() -> datetime:
    """Retorna o timestamp atual em UTC."""
    return datetime.now(UTC)


def ensure_utc(dt: datetime | None) -> datetime | None:
    """Garante que um timestamp datetime possua timezone UTC explícito."""
    if dt is None:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def sale_calendar_date(value: date | datetime | str | None) -> date:
    """Data da venda pelo calendário de quem lançou, sem converter fuso.

    A data da venda é uma data de calendário, não um instante: "2026-12-05T23:00:00-03:00" (noite de
    5/12 em Belém) é a venda de 05/12, mesmo que em UTC já seja 06/12. Aceita data, data e hora (com
    ou sem fuso) e texto ISO-8601 ("2026-12-05", "2026-12-05T00:00:00Z", com deslocamento).

    Decidido pelo responsável pelo produto ("Data como escrita", incremento 67), sem migração: a
    coluna continua data e hora. Adiado de propósito: trocar por coluna só de data entra na próxima
    revisão do esquema que for necessária.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            return date.fromisoformat(text[:10]) if len(text) == 10 else datetime.fromisoformat(
                text[:-1] + "+00:00" if text.endswith("Z") else text).date()
        except ValueError:
            pass
    raise ValidationError(f"Data da venda inválida: {value!r}")


def sale_storage_datetime(value: date | datetime | str | None) -> datetime:
    """Como a data da venda é guardada: meia-noite UTC do dia escrito (coluna data e hora)."""
    return datetime.combine(sale_calendar_date(value), datetime.min.time(), tzinfo=UTC)


@dataclass
class BaseDomainEntity:
    """Estrutura base compartilhada por entidades com suporte a sincronização."""
    id: str = field(default_factory=generate_uuid)
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    deleted_at: datetime | None = None
    version: int = 1
    device_id: str | None = "desktop-main"
    sync_status: SyncStatus = SyncStatus.LOCAL_ONLY

    def mark_updated(self) -> None:
        """Atualiza o timestamp e incrementa o versionamento otimista."""
        self.updated_at = utc_now()
        self.version += 1

    def soft_delete(self) -> None:
        """Marca a entidade como removida logicamente (preservação para sincronização)."""
        self.deleted_at = utc_now()
        self.mark_updated()

    @property
    def is_deleted(self) -> bool:
        """Indica se o registro foi deletado logicamente."""
        return self.deleted_at is not None


@dataclass
class Cooperative(BaseDomainEntity):
    """Cadastro institucional da cooperativa."""
    trade_name: str = ""
    legal_name: str = ""
    cnpj: str | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    phone: str | None = None
    email: str | None = None
    is_active: bool = True
    notes: str | None = None


@dataclass
class Member(BaseDomainEntity):
    """Cadastro de cooperado rural."""
    name: str = ""
    internal_code: str | None = None
    cpf: str | None = None
    phone: str | None = None
    address: str | None = None
    community: str | None = None
    admission_date: date | None = None
    is_active: bool = True
    notes: str | None = None

    def validate(self) -> None:
        """Valida os dados essenciais do cooperado."""
        if not self.name or not self.name.strip():
            raise ValidationError("O nome do cooperado é obrigatório.")
        if len(self.name.strip()) > 200:
            raise ValidationError("O nome do cooperado deve ter no máximo 200 caracteres.")
        import unicodedata

        if any(unicodedata.category(ch).startswith("C") for ch in self.name):
            raise ValidationError("O nome do cooperado não pode conter caracteres de controle.")
        if self.cpf and not validate_cpf(self.cpf):
            raise ValidationError(f"O CPF informado '{self.cpf}' é inválido.")

    def deactivate(self) -> None:
        """Inativa o cooperado mantendo seu histórico."""
        self.is_active = False
        self.mark_updated()

    def activate(self) -> None:
        """Reativa o cooperado."""
        self.is_active = True
        self.mark_updated()


@dataclass
class Product(BaseDomainEntity):
    """Produto ou subproduto agroflorestal/extrativista negociado pela cooperativa."""
    name: str = ""
    code: str | None = None
    category: str = "Agroflorestal"
    default_unit: str = "kg"  # ex: kg, saca, litro, lata, dúzia, muda
    is_active: bool = True
    notes: str | None = None

    def validate(self) -> None:
        if not self.name or not self.name.strip():
            raise ValidationError("O nome do produto é obrigatório.")


@dataclass
class FinancialCategory(BaseDomainEntity):
    """Categoria para agrupamento contábil de receitas e despesas."""
    name: str = ""
    category_type: TransactionType = TransactionType.ENTRADA
    is_active: bool = True

    def validate(self) -> None:
        if not self.name or not self.name.strip():
            raise ValidationError("O nome da categoria é obrigatório.")


@dataclass
class FinancialTransaction(BaseDomainEntity):
    """Lançamento financeiro de entrada (receita) ou saída (despesa)."""
    transaction_date: date = field(default_factory=date.today)
    description: str = ""
    amount: Decimal = field(default_factory=lambda: Decimal("0.00"))
    transaction_type: TransactionType = TransactionType.ENTRADA
    category_id: str | None = None
    member_id: str | None = None
    payment_method: PaymentMethod = PaymentMethod.DINHEIRO
    cost_center: str | None = None
    notes: str | None = None
    responsible_user: str | None = "administrador"

    def validate(self) -> None:
        """Validações do lançamento financeiro."""
        if not self.description or not self.description.strip():
            raise ValidationError("A descrição do lançamento é obrigatória.")
        if self.amount is None:
            raise InvalidAmountError("O valor do lançamento não pode ser nulo.")
        parsed = parse_decimal(self.amount)
        if parsed <= Decimal("0.00"):
            raise InvalidAmountError("O valor do lançamento deve ser estritamente maior que zero.")
        self.amount = parsed


@dataclass
class ProductionRecord(BaseDomainEntity):
    """Registro de colheita ou entrega de produção de cooperado."""
    member_id: str = ""
    product_id: str = ""
    production_date: date = field(default_factory=date.today)
    quantity: Decimal = field(default_factory=lambda: Decimal("0.000"))
    unit: str = "kg"
    lot_or_location: str | None = None
    unit_price: Decimal | None = None
    total_value: Decimal | None = None
    notes: str | None = None

    def validate(self) -> None:
        if not self.member_id:
            raise ValidationError("O cooperado responsável é obrigatório.")
        if not self.product_id:
            raise ValidationError("O produto entregue é obrigatório.")
        if self.quantity is None:
            raise ValidationError("A quantidade de produção é obrigatória.")
        parsed_qty = parse_quantity(self.quantity)
        if parsed_qty <= Decimal("0.000"):
            raise ValidationError("A quantidade de produção deve ser estritamente maior que zero.")
        self.quantity = parsed_qty
        if not self.unit or not self.unit.strip():
            raise ValidationError("A unidade de medida é obrigatória.")

        if self.unit_price is not None:
            self.unit_price = parse_decimal(self.unit_price)
            if self.unit_price < Decimal("0.00"):
                raise ValidationError("O preço unitário não pode ser negativo.")
            if self.total_value is None:
                self.total_value = (self.quantity * self.unit_price).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )

        if self.total_value is not None:
            self.total_value = parse_decimal(self.total_value)
            if self.total_value < Decimal("0.00"):
                raise ValidationError("O valor total não pode ser negativo.")


@dataclass
class Buyer(BaseDomainEntity):
    """Comprador / Cliente institucional ou privado da cooperativa."""
    name: str = ""
    trade_name: str | None = None
    buyer_type: BuyerType = BuyerType.OUTRO_PRIVADO
    document: str | None = None  # CPF ou CNPJ
    contact_person: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    default_commercial_terms: str | None = None
    is_active: bool = True
    notes: str | None = None

    def validate(self) -> None:
        if not self.name or not self.name.strip():
            raise ValidationError("O nome ou razão social do comprador é obrigatório.")
        if self.document:
            if not validate_document(self.document):
                raise ValidationError("CPF ou CNPJ do comprador é inválido.")
            self.document = clean_document(self.document)


@dataclass
class SaleItem(BaseDomainEntity):
    """Item de produto comercializado em uma venda."""
    sale_id: str = ""
    product_id: str = ""
    quantity: Decimal = field(default_factory=lambda: Decimal("0.000"))
    unit: str | None = "kg"
    unit_price: Decimal = field(default_factory=lambda: Decimal("0.00"))
    subtotal: Decimal = field(default_factory=lambda: Decimal("0.00"))
    notes: str | None = None

    def validate(self) -> None:
        if not self.product_id:
            raise ValidationError("O produto do item de venda é obrigatório.")
        parsed_qty = parse_quantity(self.quantity)
        if parsed_qty <= Decimal("0.000"):
            raise InvalidQuantityError("A quantidade do item deve ser estritamente maior que zero.")
        self.quantity = parsed_qty

        parsed_price = parse_decimal(self.unit_price)
        if parsed_price < Decimal("0.00"):
            raise InvalidPriceError("O preço unitário do item não pode ser negativo.")
        self.unit_price = parsed_price

        self.subtotal = (self.quantity * self.unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass
class Sale(BaseDomainEntity):
    """Venda / Comercialização de safra agroflorestal."""
    buyer_id: str = ""
    sale_number: str = ""
    sale_date: date = field(default_factory=date.today)
    status: SaleStatus = SaleStatus.DRAFT
    payment_status: PaymentStatus = PaymentStatus.PENDING
    payment_method: PaymentMethod = PaymentMethod.TRANSFERENCIA
    items: list[SaleItem] = field(default_factory=list)
    total_amount: Decimal = field(default_factory=lambda: Decimal("0.00"))
    notes: str | None = None
    document_references: str | None = None
    paid_amount: Decimal | None = None
    installment_count: int | None = None
    last_payment_id: str | None = None
    # Inc 208: soma e quantidade das baixas do livro (sale_payments). Não são colunas da venda.
    ledger_paid: Decimal = field(default_factory=lambda: Decimal("0.00"))
    ledger_count: int = 0
    # Inc 209: alertas do livro para conferência (decisão D3). Também não são colunas da venda.
    possible_duplicate: bool = False
    duplicate_reversal: bool = False
    # Inc 210: baixas "Saldo atestado" não estornadas (decisão D5). Também não é coluna da venda.
    attested_count: int = 0

    def payment_progress(self) -> tuple[Decimal, Decimal, int] | None:
        """(recebido, saldo, parcelas). None indica parcial antiga sem saldo verificável.

        Fórmula (Inc 208): recebido = base + soma das baixas do livro; saldo = total - recebido.
        A base fica congelada na própria venda: o acumulado da revisão 021 (``paid_amount``) ou, sem
        ele, a regra antiga (paga = total, aguardando = 0, parcial = desconhecida). O saldo fica
        negativo quando duas estações receberam a mais: o dinheiro não é descartado (decisão D3).
        """
        zero = Decimal("0.00")
        if self.paid_amount is None:
            if self.payment_status == PaymentStatus.PARTIALLY_PAID:
                # Inc 210 (D5): parcial antiga só tem saldo depois de um único "Saldo atestado".
                # O atestado completa o total recebido até então (Inc 212: grava só o que faltava no
                # livro), então a base passa a ser zero e o recebido é o próprio livro.
                if self.attested_count != 1:
                    return None
                return self.ledger_paid, self.total_amount - self.ledger_paid, self.ledger_count
            if self.payment_status == PaymentStatus.PAID:
                # Venda antiga marcada como paga: base congelada = total. Decidido em 20/12/2026
                # ("Criar a baixa junto", revisão do PR #13): a venda nova paga grava a baixa no livro
                # (Inc 219) e fica com esta coluna em "aguardando"; só a de valor zero cai aqui.
                base, count = self.total_amount, 1
            else:
                base, count = zero, 0
        else:
            base, count = self.paid_amount, self.installment_count or 0
        received = base + self.ledger_paid
        return received, self.total_amount - received, count + self.ledger_count

    def overpaid_amount(self) -> Decimal:
        """Recebido a mais (recebido - total), ou zero. Nunca descartado sozinho (decisão D3)."""
        progress = self.payment_progress()
        if progress is None or progress[1] >= Decimal("0.00"):
            return Decimal("0.00")
        return -progress[1]

    def payment_review_flags(self) -> tuple[str, ...]:
        """Alertas de conferência da venda (Inc 209): OVERPAID, POSSIBLE_DUPLICATE, DUPLICATE_REVERSAL.

        CANCELLED_WITH_PAYMENT (Inc 219): venda cancelada com baixa ativa no livro. Acontece quando uma
        estação cancela enquanto outra recebia offline, em qualquer ordem de chegada. Decidido em
        20/12/2026 ("Alertar Conferir", revisão do PR #13): o dinheiro não some sozinho; o gestor
        estorna a baixa em "Baixas".
        """
        flags: list[str] = []
        if self.payment_status == PaymentStatus.CANCELLED and self.ledger_paid > Decimal("0.00"):
            flags.append("CANCELLED_WITH_PAYMENT")
        if self.overpaid_amount() > Decimal("0.00"):
            flags.append("OVERPAID")
        if self.possible_duplicate:
            flags.append("POSSIBLE_DUPLICATE")
        if self.duplicate_reversal:
            flags.append("DUPLICATE_REVERSAL")
        if self.payment_progress() is None:
            flags.append("DUPLICATE_ATTESTATION" if self.attested_count > 1 else "LEGACY_UNVERIFIED")
        return tuple(flags)

    def effective_payment_status(self) -> PaymentStatus:
        """Situação de pagamento considerando as baixas do livro (a coluna guarda só a base)."""
        if self.payment_status == PaymentStatus.CANCELLED:
            return PaymentStatus.CANCELLED
        progress = self.payment_progress()
        if progress is None:
            return self.payment_status
        received, remaining, _count = progress
        if received > Decimal("0.00") and remaining <= Decimal("0.00"):
            return PaymentStatus.PAID
        if received > Decimal("0.00"):
            return PaymentStatus.PARTIALLY_PAID
        return self.payment_status

    def calculate_total(self) -> Decimal:
        total = Decimal("0.00")
        for it in self.items:
            it.validate()
            total += it.subtotal
        self.total_amount = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return self.total_amount

    def validate(self) -> None:
        if not self.buyer_id:
            raise ValidationError("O comprador é obrigatório.")
        if self.status != SaleStatus.DRAFT and len(self.items) == 0:
            raise ValidationError("Uma venda confirmada deve conter pelo menos um item.")
        self.calculate_total()


@dataclass
class InventoryMovement(BaseDomainEntity):
    """Lançamento imutável no livro razão de movimentações de estoque (Kardex)."""
    product_id: str = ""
    movement_date: date | None = field(default_factory=date.today)
    movement_type: MovementType = MovementType.ENTRY_PRODUCTION
    quantity: Decimal = field(default_factory=lambda: Decimal("0.000"))
    unit: str | None = "kg"
    unit_cost: Decimal | None = None
    total_cost: Decimal | None = None
    reference_type: str | None = None  # e.g. "SALE", "PRODUCTION_DELIVERY", "INVENTORY_ADJUSTMENT"
    reference_id: str | None = None
    batch_or_lot: str | None = None
    notes: str | None = None
    responsible_user: str | None = None
    custody_regime: str = "OWN"
    receiving_id: str | None = None

    def validate(self) -> None:
        if not self.product_id:
            raise ValidationError("O produto da movimentação de estoque é obrigatório.")
        if self.custody_regime not in ("OWN", "CUSTODY"):
            raise ValidationError("O regime de custódia da movimentação é inválido.")
        parsed_qty = parse_quantity(self.quantity)
        if parsed_qty <= Decimal("0.000"):
            raise InvalidQuantityError("A quantidade movimentada deve ser estritamente maior que zero.")
        self.quantity = parsed_qty
        if not self.unit or not self.unit.strip():
            raise ValidationError("A unidade de medida é obrigatória.")
        if self.unit_cost is not None:
            self.unit_cost = parse_decimal(self.unit_cost)
            if self.unit_cost < Decimal("0.00"):
                raise InvalidPriceError("O custo unitário não pode ser negativo.")
            if self.total_cost is None:
                self.total_cost = (self.quantity * self.unit_cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass
class ProductionCost(BaseDomainEntity):
    """Registro de custo de produção vinculado a um produto e período.

    Regras:
    - Custos DIRETOS têm product_id preenchido e allocation_method = DIRECT.
    - Custos INDIRETOS têm product_id = None e allocation_method = PROPORTIONAL,
      sendo rateados dinamicamente pela proporção da receita de cada produto.
    - O vínculo com financial_transaction_id é opcional e permite rastrear
      despesas do módulo Financeiro como origem do custo.
    - Nunca aplicar hard delete — usar soft_delete() para manter rastreabilidade.
    """
    product_id: str | None = None          # None = custo indireto (rateado)
    cost_date: date = field(default_factory=date.today)
    category: CostCategory = CostCategory.OTHER_DIRECT
    description: str = ""
    amount: Decimal = field(default_factory=lambda: Decimal("0.00"))
    allocation_method: AllocationMethod = AllocationMethod.DIRECT
    financial_transaction_id: str | None = None  # Vínculo com despesa financeira
    notes: str | None = None

    def validate(self) -> None:
        """Valida os dados do lançamento de custo de produção."""
        if not self.description or not self.description.strip():
            raise ValidationError("A descrição do custo é obrigatória.")
        parsed = parse_decimal(self.amount)
        if parsed <= Decimal("0.00"):
            raise InvalidAmountError("O valor do custo deve ser estritamente maior que zero.")
        self.amount = parsed
        # Custo proporcional não pode ter product_id
        if self.allocation_method == AllocationMethod.PROPORTIONAL and self.product_id is not None:
            raise ValidationError(
                "Custos com alocação proporcional (indiretos) não devem ser vinculados a um produto."
            )
        # Custo direto deve ter product_id
        if self.allocation_method == AllocationMethod.DIRECT and not self.product_id:
            raise ValidationError(
                "Custos com alocação direta devem ser vinculados a um produto."
            )


@dataclass
class User(BaseDomainEntity):
    """Usuário do sistema com perfil RBAC simples.

    Mantém regras puras de domínio sem acoplamento a implementações criptográficas.
    """
    username: str = ""
    full_name: str = ""
    role: UserRole = UserRole.ADMINISTRADOR
    password_hash: str | None = None
    is_active: bool = True
    must_change_password: bool = False
    last_login_at: datetime | None = None
    session_generation: str = field(default_factory=generate_uuid, repr=False)

    def validate(self) -> None:
        """Valida os dados cadastrais do operador."""
        if not self.username or not self.username.strip():
            raise ValidationError("O nome de usuário (login) é obrigatório.")
        clean_user = self.username.strip()
        if len(clean_user) < 3:
            raise ValidationError("O nome de usuário deve conter pelo menos 3 caracteres.")
        if " " in clean_user:
            raise ValidationError("O nome de usuário não pode conter espaços em branco.")
        self.username = clean_user

        if not self.full_name or not self.full_name.strip():
            raise ValidationError("O nome completo do operador é obrigatório.")
        self.full_name = self.full_name.strip()

    def validate_new_login(self) -> None:
        """Valida um operador novo, inclusive o formato do login que vai para as outras estações.

        Inc 211: o login vai como responsável nas baixas, e as outras estações só aceitam até 100
        caracteres, sem caracteres de controle. Inc 213 (revisão do PR #16): a regra vale só ao criar
        o login; um operador antigo fora dela continua editável (nome, perfil, situação) e apenas não
        registra baixas.
        """
        self.validate()
        if len(self.username) > 100 or any(ord(c) < 32 for c in self.username):
            raise ValidationError("O nome de usuário pode ter no máximo 100 caracteres, sem caracteres de controle.")


@dataclass
class AuditLog:
    """Registro imutável na trilha de auditoria do sistema."""
    id: str = field(default_factory=generate_uuid)
    timestamp: datetime = field(default_factory=utc_now)
    user: str = "sistema"
    user_id: str | None = None
    action: AuditAction = AuditAction.CREATE
    entity_name: str = ""
    entity_id: str = ""
    details_json: str | None = None
