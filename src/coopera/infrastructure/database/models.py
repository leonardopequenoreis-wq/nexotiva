# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Modelos ORM SQLAlchemy para o banco de dados SQLite local.

Cada tabela inclui identificador UUID v4 e metadados de sincronização
(created_at, updated_at, deleted_at, version, device_id, sync_status).
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    TypeDecorator,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, synonym

from coopera.infrastructure.database.connection import Base
from coopera.utils.validators import exact_decimal_for_column


def utc_now() -> datetime:
    return datetime.now(UTC)


class ExactNumeric(TypeDecorator):
    """``Numeric(precision, scale)`` que recusa, na gravação, valor que o SQLite não guardaria exato.

    Proteção na própria coluna (decisão do responsável pelo produto em 4/12/2026): qualquer
    serviço que tente gravar casas a mais, dígitos demais, ``float`` ou texto recebe erro em vez de
    gravar valor cru. A leitura continua a do ``Numeric`` (``Decimal`` na escala da coluna).
    """

    impl = Numeric
    cache_ok = True

    def __init__(self, precision: int, scale: int):
        super().__init__(precision, scale, asdecimal=True)

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        return exact_decimal_for_column(value, self.impl.precision, self.impl.scale, "valor numérico")


class UTCDateTime(TypeDecorator):
    """Armazena timestamps em UTC e garante retorno com tzinfo=UTC após leitura no SQLite.

    Garante assimetria estrita:
    - process_bind_param (escrita): aceita aware UTC, converte aware com offset para UTC,
      e rejeita explicitamente datetime naive com ValueError.
    - process_result_value (leitura): interpreta qualquer datetime naive vindo do SQLite
      como UTC (replace(tzinfo=UTC)) e converte aware com astimezone(UTC).
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is not None and isinstance(value, datetime):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(
                    f"UTCDateTime rejeita datetime naive ({value!r}). "
                    "Todos os timestamps persistidos devem possuir timezone explícito (aware)."
                )
            return value.astimezone(UTC)
        return value

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is not None and isinstance(value, datetime):
            if value.tzinfo is None:
                return value.replace(tzinfo=UTC)
            return value.astimezone(UTC)
        return value


class SyncMixin:
    """Colunas padrão para rastreamento, soft delete e sincronização offline-first."""

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, onupdate=utc_now)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    device_id: Mapped[str | None] = mapped_column(String(64), default="desktop-main")
    sync_status: Mapped[str] = mapped_column(String(32), default="LOCAL_ONLY")


class StationMixin(SyncMixin):
    """Como ``SyncMixin``, nas tabelas mais novas, em que o banco exige ``device_id`` (S-27)."""

    device_id: Mapped[str] = mapped_column(String(64), default="desktop-main")


class CooperativeModel(Base, SyncMixin):
    """Tabela de cooperativas."""
    __tablename__ = "cooperatives"

    trade_name: Mapped[str] = mapped_column(String(200), nullable=False)
    legal_name: Mapped[str] = mapped_column(String(200), nullable=False)
    cnpj: Mapped[str | None] = mapped_column(String(20), nullable=True, unique=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Sem UF padrão (incremento 61): "PA" só quando escolhido. O repositório grava '' para "sem UF".
    state: Mapped[str | None] = mapped_column(String(2), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(30), nullable=True)
    email: Mapped[str | None] = mapped_column(String(100), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class MemberModel(Base, SyncMixin):
    """Tabela de cooperados rurais."""
    __tablename__ = "members"

    internal_code: Mapped[str | None] = mapped_column(String(50), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    cpf: Mapped[str | None] = mapped_column(String(14), nullable=True, index=True)
    phone: Mapped[str | None] = mapped_column(String(30), nullable=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    community: Mapped[str | None] = mapped_column(String(150), nullable=True, index=True)
    admission_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    transactions: Mapped[list["FinancialTransactionModel"]] = relationship(
        "FinancialTransactionModel", back_populates="member"
    )
    productions: Mapped[list["ProductionRecordModel"]] = relationship(
        "ProductionRecordModel", back_populates="member"
    )

    __table_args__ = (
        Index("ix_members_active_name", "is_active", "name"),
    )


class ProductModel(Base, SyncMixin):
    """Tabela de produtos e subprodutos agroflorestais e extrativistas."""
    __tablename__ = "products"

    code: Mapped[str | None] = mapped_column(String(50), nullable=True, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(100), default="Agroflorestal")
    default_unit: Mapped[str] = mapped_column(String(30), default="kg")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    productions: Mapped[list["ProductionRecordModel"]] = relationship(
        "ProductionRecordModel", back_populates="product"
    )
    sale_items: Mapped[list["SaleItemModel"]] = relationship(
        "SaleItemModel", back_populates="product"
    )
    movements: Mapped[list["InventoryMovementModel"]] = relationship(
        "InventoryMovementModel", back_populates="product"
    )


class ProductionRecordModel(Base, SyncMixin):
    """Tabela de apontamentos de produção e colheita por cooperado."""
    __tablename__ = "production_records"

    member_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("members.id"), nullable=False, index=True
    )
    product_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("products.id"), nullable=False, index=True
    )
    production_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(30), nullable=False, default="kg")
    lot_or_location: Mapped[str | None] = mapped_column(String(150), nullable=True, index=True)
    unit_price: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 2), nullable=True)
    total_value: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 2), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    member: Mapped["MemberModel"] = relationship("MemberModel", back_populates="productions")
    product: Mapped["ProductModel"] = relationship("ProductModel", back_populates="productions")

    __table_args__ = (
        Index("ix_prod_date_product", "production_date", "product_id"),
        Index("ix_prod_member_date", "member_id", "production_date"),
    )


class FinancialCategoryModel(Base, SyncMixin):
    """Tabela de categorias financeiras (plano de contas simplificado)."""
    __tablename__ = "financial_categories"

    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    category_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)  # ENTRADA ou SAIDA
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    transactions: Mapped[list["FinancialTransactionModel"]] = relationship(
        "FinancialTransactionModel", back_populates="category"
    )


class FinancialTransactionModel(Base, SyncMixin):
    """Tabela de lançamentos financeiros de receitas e despesas."""
    __tablename__ = "financial_transactions"

    transaction_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    # Armazenamento com precisão exata de 2 casas decimais: Numeric(12, 2)
    amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    transaction_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)  # ENTRADA ou SAIDA

    category_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("financial_categories.id"), nullable=True, index=True
    )
    member_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("members.id"), nullable=True, index=True
    )

    payment_method: Mapped[str] = mapped_column(String(50), default="DINHEIRO")
    cost_center: Mapped[str | None] = mapped_column(String(100), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    responsible_user: Mapped[str | None] = mapped_column(String(100), default="administrador")

    # Relacionamentos
    category: Mapped[Optional["FinancialCategoryModel"]] = relationship(
        "FinancialCategoryModel", back_populates="transactions"
    )
    member: Mapped[Optional["MemberModel"]] = relationship(
        "MemberModel", back_populates="transactions"
    )

    __table_args__ = (
        Index("ix_fin_date_type", "transaction_date", "transaction_type"),
    )


class UserModel(Base, SyncMixin):
    """Tabela de usuários locais do sistema."""
    __tablename__ = "users"

    username: Mapped[str] = mapped_column(String(50), nullable=False)
    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    role: Mapped[str] = mapped_column(String(50), default="ADMINISTRADOR")
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    session_generation: Mapped[str] = mapped_column(String(36), server_default="legacy")

    __table_args__ = (
        Index("ix_users_username_nocase", text("username COLLATE NOCASE"), unique=True),
    )


class LoginFailureModel(Base, SyncMixin):
    """Tentativas recentes para o controle local de login."""

    __tablename__ = "auth_login_failures"

    username_key: Mapped[str] = mapped_column(String(64), index=True)

    __table_args__ = (Index("ix_auth_login_failures_created_at", "created_at"),)


class AuditLogModel(Base):
    """Tabela de trilha de auditoria imutável."""
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    timestamp: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, index=True)
    user: Mapped[str] = mapped_column(String(100), default="sistema", index=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    entity_name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    details_json: Mapped[str | None] = mapped_column(Text, nullable=True)


# ---------------------------------------------------------------------------
# Módulo de Comercialização v0.3: Compradores, Vendas e Estoque
# ---------------------------------------------------------------------------

class BuyerModel(Base, SyncMixin):
    """Tabela de compradores (públicos, institucionais ou privados)."""
    __tablename__ = "buyers"

    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    document: Mapped[str | None] = mapped_column(String(20), nullable=True, unique=True)  # CPF ou CNPJ
    buyer_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)  # enum BuyerType
    phone: Mapped[str | None] = mapped_column(String(30), nullable=True)
    email: Mapped[str | None] = mapped_column(String(100), nullable=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    sales: Mapped[list["SaleModel"]] = relationship("SaleModel", back_populates="buyer")


class SaleModel(Base, SyncMixin):
    """Venda realizada a um comprador."""
    __tablename__ = "sales"

    buyer_id: Mapped[str] = mapped_column(String(36), ForeignKey("buyers.id"), nullable=False, index=True)
    sale_date: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)  # enum SaleStatus
    payment_status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)  # enum PaymentStatus
    total_amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Nulos nas revisões anteriores a 021, sem modificar hashes já assinados.
    paid_amount: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 2), nullable=True)
    installment_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_payment_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    buyer: Mapped["BuyerModel"] = relationship("BuyerModel", back_populates="sales")
    items: Mapped[list["SaleItemModel"]] = relationship(
        "SaleItemModel", back_populates="sale", cascade="all, delete-orphan"
    )


class SaleItemModel(Base, SyncMixin):
    """Item individual de uma venda (produto + quantidade + preço unitário)."""
    __tablename__ = "sale_items"
    unit: Mapped[str | None] = mapped_column(String(30), nullable=True)

    sale_id: Mapped[str] = mapped_column(String(36), ForeignKey("sales.id"), nullable=False, index=True)
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"), nullable=False, index=True)
    quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    sale: Mapped["SaleModel"] = relationship("SaleModel", back_populates="items")
    product: Mapped["ProductModel"] = relationship("ProductModel", back_populates="sale_items")


class SalePaymentModel(Base, SyncMixin):
    """Baixa de venda (Inc 208, livro de baixas): um recebimento, registro imutável.

    O recebido de uma venda é a base congelada na própria venda (acumulado da revisão 021 ou a
    regra antiga) mais a soma destas baixas que não foram estornadas. ``kind``: ``PAYMENT``
    (recebimento); saldo atestado entra no Inc 210. ``financial_transaction_id`` liga a baixa ao
    lançamento de caixa criado junto, quando houver.
    """
    __tablename__ = "sale_payments"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_sale_payments_amount_positive"),)

    sale_id: Mapped[str] = mapped_column(String(36), ForeignKey("sales.id"), nullable=False, index=True)
    amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    payment_method: Mapped[str] = mapped_column(String(20), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    financial_transaction_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(100), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class SalePaymentReversalModel(Base, SyncMixin):
    """Estorno de uma baixa de venda (Inc 209, decisão D4): registro imutável, nada é apagado.

    A baixa estornada deixa de contar no recebido. ``amount`` repete o valor da baixa original.
    ``financial_transaction_id`` liga o estorno ao lançamento de saída "Estorno de recebimento"
    criado junto, quando a baixa original entrou no caixa.
    """
    __tablename__ = "sale_payment_reversals"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_sale_payment_reversals_amount_positive"),)

    sale_id: Mapped[str] = mapped_column(String(36), ForeignKey("sales.id"), nullable=False, index=True)
    payment_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sale_payments.id"), nullable=False, index=True
    )
    amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    reversal_date: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    receipt_reference: Mapped[str | None] = mapped_column(String(100), nullable=True)
    financial_transaction_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(100), nullable=False)


class SalePaymentReviewModel(Base, SyncMixin):
    """Conferência de possível duplicidade entre duas baixas (Inc 209, decisão D3).

    ``decision``: ``DISTINCT`` ("Conferido: são pagamentos diferentes"). O par conferido deixa de
    ser marcado como possível duplicidade. A outra saída da conferência é o estorno.
    """
    __tablename__ = "sale_payment_reviews"

    sale_id: Mapped[str] = mapped_column(String(36), ForeignKey("sales.id"), nullable=False, index=True)
    first_payment_id: Mapped[str] = mapped_column(String(36), ForeignKey("sale_payments.id"), nullable=False)
    second_payment_id: Mapped[str] = mapped_column(String(36), ForeignKey("sale_payments.id"), nullable=False)
    decision: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    reviewed_by: Mapped[str] = mapped_column(String(100), nullable=False)


class InventoryMovementModel(Base, SyncMixin):
    """Movimentação de estoque (entrada ou saída) relacionada a vendas, perdas, ajustes etc."""
    __tablename__ = "inventory_movements"
    unit: Mapped[str | None] = mapped_column(String(30), nullable=True)
    movement_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    batch_or_lot: Mapped[str | None] = mapped_column(String(100), nullable=True)
    responsible_user: Mapped[str | None] = mapped_column(String(100), nullable=True)

    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"), nullable=False, index=True)
    movement_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # enum MovementType
    quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit_cost: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 2), nullable=True)
    total_cost: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 2), nullable=True)
    reference_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    reference_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    custody_regime: Mapped[str] = mapped_column(String(16), nullable=False, default="OWN", server_default="OWN")
    receiving_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    product: Mapped["ProductModel"] = relationship("ProductModel", back_populates="movements")

    __table_args__ = (
        Index("ix_inventory_product_type", "product_id", "movement_type"),
        Index(
            "uq_inventory_movements_receiving_type",
            "receiving_id",
            "movement_type",
            unique=True,
            sqlite_where=text("receiving_id IS NOT NULL AND deleted_at IS NULL"),
        ),
    )


# ---------------------------------------------------------------------------
# Módulo de Custos e Indicadores Econômicos v0.4
# ---------------------------------------------------------------------------

class ProductionOriginModel(Base, SyncMixin):
    __tablename__ = "production_origins"

    member_id: Mapped[str] = mapped_column(String(36), ForeignKey("members.id"), index=True)
    description: Mapped[str] = mapped_column(String(150))


class ReceivingModel(Base, SyncMixin):
    __tablename__ = "receivings"

    member_id: Mapped[str] = mapped_column(String(36), ForeignKey("members.id"))
    origin_id: Mapped[str] = mapped_column(String(36), ForeignKey("production_origins.id"))
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"))
    member_name: Mapped[str] = mapped_column(String(200))
    origin_description: Mapped[str] = mapped_column(String(150))
    product_name: Mapped[str] = mapped_column(String(200))
    unit: Mapped[str] = mapped_column(String(30))
    occurred_on: Mapped[date] = mapped_column(Date)
    measurement_mode: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(24), index=True)
    gross_quantity: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 3))
    tare_quantity: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 3))
    net_quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3))
    accepted_quantity: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 3))
    notes: Mapped[str] = mapped_column(String(500))
    proposal_command_id: Mapped[str] = mapped_column(String(36), unique=True)
    proposal_digest: Mapped[str] = mapped_column(String(64))
    collected_by_id: Mapped[str] = mapped_column(String(64))
    decision_command_id: Mapped[str | None] = mapped_column(String(36), unique=True)
    decision_base_version: Mapped[int | None] = mapped_column(Integer)
    decision_by: Mapped[str | None] = mapped_column(String(100))
    decision_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    decision_reason: Mapped[str | None] = mapped_column(String(500))
    reverse_command_id: Mapped[str | None] = mapped_column(String(36), unique=True)
    reversal_base_version: Mapped[int | None] = mapped_column(Integer)
    previous_receipt_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("receivings.id"))
    reversed_by: Mapped[str | None] = mapped_column(String(100))
    reversed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    reversal_reason: Mapped[str | None] = mapped_column(String(500))


class ProductionCostModel(Base, SyncMixin):
    """Lançamento de custo de produção (direto ou indireto) da cooperativa.

    Custos DIRETOS (allocation_method = 'DIRECT') têm product_id preenchido.
    Custos INDIRETOS (allocation_method = 'PROPORTIONAL') têm product_id NULL
    e são rateados dinamicamente na camada de aplicação.
    """
    __tablename__ = "production_costs"

    product_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("products.id"), nullable=True, index=True
    )
    cost_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(30), nullable=False, index=True)   # enum CostCategory
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    allocation_method: Mapped[str] = mapped_column(String(20), nullable=False, default="DIRECT")  # enum AllocationMethod
    financial_transaction_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("financial_transactions.id"), nullable=True, index=True
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    product: Mapped[Optional["ProductModel"]] = relationship("ProductModel")
    financial_transaction: Mapped[Optional["FinancialTransactionModel"]] = relationship(
        "FinancialTransactionModel"
    )

    __table_args__ = (
        Index("ix_costs_product_date", "product_id", "cost_date"),
        Index("ix_costs_category_date", "category", "cost_date"),
    )


class SyncEventModel(Base):
    """Tabela de outbox para captura e sequenciamento de eventos de sincronização."""
    __tablename__ = "sync_events"

    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    protocol_version: Mapped[int] = mapped_column(Integer, nullable=False)
    origin_device_id: Mapped[str] = mapped_column(String(64), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    sync_generation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), nullable=True
    )
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    base_version: Mapped[int] = mapped_column(Integer, nullable=False)
    new_version: Mapped[int] = mapped_column(Integer, nullable=False)
    base_state_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    new_state_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    event_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolution_metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)

    # Alias para compatibilidade retroativa com código e queries v0.8
    source_device_id = synonym("origin_device_id")

    __table_args__ = (
        Index(
            "uq_sync_events_gen_origin_seq",
            "sync_generation_id",
            "origin_device_id",
            "sequence",
            unique=True,
            sqlite_where=text("protocol_version = 1"),
        ),
        Index(
            "uq_sync_events_legacy_dev_seq",
            "origin_device_id",
            "sequence",
            unique=True,
            sqlite_where=text("protocol_version = 0"),
        ),
        Index("ix_sync_events_entity", "entity_type", "entity_id"),
        Index("ix_sync_events_created", "created_at_utc"),
        CheckConstraint("new_version > base_version", name="ck_sync_events_version_mono"),
        CheckConstraint(
            """
            (
                protocol_version = 0
                AND sync_generation_id IS NULL
                AND base_state_hash IS NULL
                AND new_state_hash IS NULL
                AND event_fingerprint IS NULL
                AND resolution_metadata_json IS NULL
            )
            OR
            (
                protocol_version = 1
                AND sync_generation_id IS NOT NULL
                AND new_state_hash IS NOT NULL
                AND event_fingerprint IS NOT NULL
                AND (
                    (operation = 'CREATE')
                    OR (operation IN ('UPDATE', 'DELETE', 'RESOLUTION_UPDATE') AND base_state_hash IS NOT NULL)
                )
                AND (
                    (operation = 'RESOLUTION_UPDATE' AND resolution_metadata_json IS NOT NULL)
                    OR (operation != 'RESOLUTION_UPDATE')
                )
            )
            """,
            name="ck_sync_events_v1_causal_fields",
        ),
    )


class SyncLegacySequenceCounterModel(Base):
    """Tabela de preservação dos contadores pré-v0.9 (Migration 006)."""
    __tablename__ = "sync_legacy_sequence_counters"

    source_device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_sequence: Mapped[int] = mapped_column(Integer, nullable=False)


class SyncSequenceCounterModel(Base):
    """Contador atômico de sequências por geração e dispositivo de origem."""
    __tablename__ = "sync_sequence_counters"

    sync_generation_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    origin_device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)


class SyncDatasetMetadataModel(Base):
    """Metadados singleton do dataset de sincronização."""
    __tablename__ = "sync_dataset_metadata"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dataset_id: Mapped[str] = mapped_column(String(36), nullable=False)
    current_generation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    updated_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)

    __table_args__ = (CheckConstraint("id = 1", name="ck_sync_dataset_metadata_singleton"),)


class SyncGenerationModel(Base):
    """Histórico e linhagem de gerações de sincronização."""
    __tablename__ = "sync_generations"

    generation_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(String(36), nullable=False)
    parent_generation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), nullable=True
    )
    generation_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    baseline_state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    activated_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    closed_at_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    closure_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recovery_metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index(
            "uq_sync_generations_active",
            "dataset_id",
            unique=True,
            sqlite_where=text("status = 'ACTIVE'"),
        ),
        CheckConstraint("generation_number >= 1", name="ck_sync_generations_number_pos"),
        CheckConstraint(
            "status IN ('ACTIVE', 'CLOSED', 'RECOVERY_INCOMPLETE')",
            name="ck_sync_generations_status",
        ),
    )


class SyncOriginStateModel(Base):
    """Estado e marcas d'água de streaming de um dispositivo de origem na geração."""
    __tablename__ = "sync_origin_state"

    sync_generation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), primary_key=True
    )
    origin_device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    baseline_frontier_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    last_applied_contiguous_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    custody_contiguous_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    highest_seen_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    suspended_at_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    suspension_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('ACTIVE', 'SUSPENDED', 'RETIRED')", name="ck_sync_origin_state_status"),
        CheckConstraint(
            "0 <= baseline_frontier_sequence AND baseline_frontier_sequence <= last_applied_contiguous_sequence "
            "AND last_applied_contiguous_sequence <= custody_contiguous_sequence "
            "AND custody_contiguous_sequence <= highest_seen_sequence",
            name="ck_sync_origin_state_watermarks",
        ),
    )


class SyncPeerModel(Base):
    """Dispositivos remotos autorizados no cluster."""
    __tablename__ = "sync_peers"

    peer_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    device_name: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    public_identity_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    paired_at_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    revoked_at_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    revocation_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    updated_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)

    __table_args__ = (
        CheckConstraint("role IN ('HUB', 'SPOKE')", name="ck_sync_peers_role"),
        CheckConstraint("status IN ('REGISTERED', 'PAIRED', 'REVOKED')", name="ck_sync_peers_status"),
    )


class SyncPairingModel(Base):
    """Histórico e evidências criptográficas de emparelhamento entre nós."""
    __tablename__ = "sync_pairings"

    pairing_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    peer_id: Mapped[str] = mapped_column(String(64), ForeignKey("sync_peers.peer_id", ondelete="RESTRICT"), nullable=False)
    sync_generation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), nullable=False
    )
    channel_epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    peer_ephemeral_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    transcript_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    transcript_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    local_transcript_signature: Mapped[str | None] = mapped_column(String(128), nullable=True)
    peer_transcript_signature: Mapped[str | None] = mapped_column(String(128), nullable=True)
    kdf_salt: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kdf_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    oob_verification_method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    oob_verified_at_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    established_at_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    closed_at_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    channel_key_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)

    __table_args__ = (
        Index(
            "uq_sync_pairings_active",
            "peer_id",
            "sync_generation_id",
            unique=True,
            sqlite_where=text("status = 'ACTIVE'"),
        ),
        CheckConstraint(
            "status IN ('PENDING', 'ACTIVE', 'SUPERSEDED', 'REVOKED', 'RECOVERY_REQUIRED')",
            name="ck_sync_pairings_status",
        ),
        CheckConstraint("channel_epoch >= 1", name="ck_sync_pairings_epoch"),
        CheckConstraint(
            "status != 'ACTIVE' OR ("
            "peer_ephemeral_key IS NOT NULL AND "
            "transcript_json IS NOT NULL AND "
            "transcript_hash IS NOT NULL AND "
            "local_transcript_signature IS NOT NULL AND "
            "peer_transcript_signature IS NOT NULL AND "
            "kdf_salt IS NOT NULL AND "
            "oob_verification_method IN ('QR_PLUS_SAS', 'JOIN_CODE') AND "
            "oob_verified_at_utc IS NOT NULL AND "
            "established_at_utc IS NOT NULL AND "
            "channel_key_ref IS NOT NULL)",
            name="ck_sync_pairings_active_evidence",
        ),
        CheckConstraint(
            "oob_verification_method IS NULL OR oob_verification_method IN ('QR_PLUS_SAS', 'JOIN_CODE')",
            name="ck_sync_pairings_oob_method",
        ),
    )


class SyncPeerStreamCheckpointModel(Base):
    """Pontos de controle de transmissão e custódia por nó e fluxo."""
    __tablename__ = "sync_peer_stream_checkpoints"

    peer_id: Mapped[str] = mapped_column(String(64), ForeignKey("sync_peers.peer_id", ondelete="RESTRICT"), primary_key=True)
    sync_generation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), primary_key=True
    )
    origin_device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_acknowledged_custody_sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_sent_sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)

    __table_args__ = (
        CheckConstraint("last_acknowledged_custody_sequence <= last_sent_sequence", name="ck_sync_checkpoints_mono"),
    )


class SyncInboxEventModel(Base):
    """Caixa de entrada de eventos recebidos com representação imutável completa."""
    __tablename__ = "sync_inbox_events"

    inbox_event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(36), nullable=False)
    protocol_version: Mapped[int] = mapped_column(Integer, nullable=False)
    sync_generation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), nullable=False
    )
    origin_device_id: Mapped[str] = mapped_column(String(64), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    base_version: Mapped[int] = mapped_column(Integer, nullable=False)
    new_version: Mapped[int] = mapped_column(Integer, nullable=False)
    base_state_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    new_state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    event_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    resolution_metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    event_created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    received_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    applied_at_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    conflict_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    resolution_event_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    rejection_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("uq_sync_inbox_causal", "sync_generation_id", "origin_device_id", "sequence", unique=True),
        Index("uq_sync_inbox_event_id", "event_id", unique=True),
        Index("ix_sync_inbox_status_seq", "status", "sync_generation_id", "origin_device_id", "sequence"),
        CheckConstraint(
            "status IN ('RECEIVED', 'PENDING_DEPENDENCY', 'CONFLICT', 'APPLIED', 'SUPERSEDED', 'REJECTED')",
            name="ck_sync_inbox_status",
        ),
        CheckConstraint("new_version > base_version", name="ck_sync_inbox_version_mono"),
        CheckConstraint(
            "operation != 'CREATE' OR (base_version = 0 AND base_state_hash IS NULL)",
            name="ck_sync_inbox_create_base",
        ),
        CheckConstraint(
            "operation NOT IN ('UPDATE', 'DELETE') OR (base_version >= 1 AND base_state_hash IS NOT NULL)",
            name="ck_sync_inbox_update_base",
        ),
        CheckConstraint(
            "operation != 'RESOLUTION_UPDATE' OR (base_version >= 1 AND base_state_hash IS NOT NULL AND resolution_metadata_json IS NOT NULL)",
            name="ck_sync_inbox_res_meta",
        ),
        CheckConstraint(
            "operation = 'RESOLUTION_UPDATE' OR resolution_metadata_json IS NULL",
            name="ck_sync_inbox_res_meta_exclusive",
        ),
        CheckConstraint("status != 'CONFLICT' OR conflict_id IS NOT NULL", name="ck_sync_inbox_conflict_id"),
        CheckConstraint("status != 'SUPERSEDED' OR resolution_event_id IS NOT NULL", name="ck_sync_inbox_superseded_res"),
        CheckConstraint("status != 'APPLIED' OR applied_at_utc IS NOT NULL", name="ck_sync_inbox_applied_time"),
        CheckConstraint("status != 'REJECTED' OR rejection_code IS NOT NULL", name="ck_sync_inbox_rejected_code"),
    )


class SyncEntityHeadModel(Base):
    """Revisões de cabeça causal autoritativa por entidade e geração."""
    __tablename__ = "sync_entity_heads"

    sync_generation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), primary_key=True
    )
    entity_type: Mapped[str] = mapped_column(String(64), primary_key=True)
    entity_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    revision_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    origin_device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    entity_version: Mapped[int] = mapped_column(Integer, nullable=False)
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)

    __table_args__ = (
        CheckConstraint("revision_kind IN ('BASELINE', 'EVENT')", name="ck_sync_entity_heads_kind"),
        CheckConstraint(
            "revision_kind != 'BASELINE' OR (origin_device_id IS NULL AND event_id IS NULL AND sequence = 0)",
            name="ck_sync_entity_heads_baseline",
        ),
        CheckConstraint(
            "revision_kind != 'EVENT' OR (origin_device_id IS NOT NULL AND event_id IS NOT NULL AND sequence >= 1)",
            name="ck_sync_entity_heads_event",
        ),
    )


class SyncConflictModel(Base):
    """Divergências concorrentes par-a-par registradas para reconciliação."""
    __tablename__ = "sync_conflicts"

    conflict_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    sync_generation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), nullable=False
    )
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False)
    predecessor_l_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    predecessor_l_origin_device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    predecessor_l_event_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    predecessor_l_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    predecessor_l_entity_version: Mapped[int] = mapped_column(Integer, nullable=False)
    predecessor_l_state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    predecessor_l_payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    predecessor_r_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    predecessor_r_origin_device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    predecessor_r_event_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    predecessor_r_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    predecessor_r_entity_version: Mapped[int] = mapped_column(Integer, nullable=False)
    predecessor_r_state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    predecessor_r_payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    detected_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    resolved_by_event_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    resolved_at_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    resolution_strategy: Mapped[str | None] = mapped_column(String(32), nullable=True)

    __table_args__ = (
        Index(
            "ix_sync_conflicts_open_entity",
            "sync_generation_id",
            "entity_type",
            "entity_id",
            sqlite_where=text("status = 'OPEN'"),
        ),
        CheckConstraint("status IN ('OPEN', 'RESOLVED')", name="ck_sync_conflicts_status"),
        CheckConstraint("predecessor_l_kind IN ('BASELINE', 'EVENT')", name="ck_sync_conflicts_pred_l_kind"),
        CheckConstraint("predecessor_r_kind IN ('BASELINE', 'EVENT')", name="ck_sync_conflicts_pred_r_kind"),
        CheckConstraint(
            "predecessor_l_kind != 'BASELINE' OR (predecessor_l_origin_device_id IS NULL AND predecessor_l_event_id IS NULL AND predecessor_l_sequence = 0)",
            name="ck_sync_conflicts_pred_l_base",
        ),
        CheckConstraint(
            "predecessor_l_kind != 'EVENT' OR (predecessor_l_origin_device_id IS NOT NULL AND predecessor_l_event_id IS NOT NULL AND predecessor_l_sequence >= 1)",
            name="ck_sync_conflicts_pred_l_ev",
        ),
        CheckConstraint(
            "predecessor_r_kind != 'BASELINE' OR (predecessor_r_origin_device_id IS NULL AND predecessor_r_event_id IS NULL AND predecessor_r_sequence = 0)",
            name="ck_sync_conflicts_pred_r_base",
        ),
        CheckConstraint(
            "predecessor_r_kind != 'EVENT' OR (predecessor_r_origin_device_id IS NOT NULL AND predecessor_r_event_id IS NOT NULL AND predecessor_r_sequence >= 1)",
            name="ck_sync_conflicts_pred_r_ev",
        ),
        CheckConstraint(
            "status != 'RESOLVED' OR (resolved_by_event_id IS NOT NULL AND resolved_at_utc IS NOT NULL AND resolution_strategy IS NOT NULL)",
            name="ck_sync_conflicts_resolved",
        ),
        CheckConstraint(
            "status != 'OPEN' OR (resolved_by_event_id IS NULL AND resolved_at_utc IS NULL AND resolution_strategy IS NULL)",
            name="ck_sync_conflicts_open",
        ),
    )


# ---------------------------------------------------------------------------
# Módulo de Títulos Financeiros I2.1 (F01 / F03 / CND06)
# ---------------------------------------------------------------------------


class FinancialTitleModel(Base, SyncMixin):
    """Título financeiro a receber ou a pagar com vencimento, parcelas e saldo."""

    __tablename__ = "financial_titles"

    title_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    issue_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    original_amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    settled_amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False, default=Decimal("0.00"))
    installment_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    total_installments: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    origin_type: Mapped[str] = mapped_column(String(32), nullable=False)
    origin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    member_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    buyer_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_fin_titles_type_status_due", "title_type", "status", "due_date"),
        Index("ix_fin_titles_member_id", "member_id"),
        Index("ix_fin_titles_origin_id", "origin_id"),
    )


class FinancialTitleSettlementModel(Base, SyncMixin):
    """Baixa parcial/integral ou estorno compensatório de um título financeiro."""

    __tablename__ = "financial_title_settlements"

    title_id: Mapped[str] = mapped_column(String(36), nullable=False)
    settlement_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    payment_method: Mapped[str] = mapped_column(String(24), nullable=False)
    financial_transaction_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    command_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    is_reversal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reversed_settlement_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    responsible_user: Mapped[str | None] = mapped_column(String(100), nullable=True)

    __table_args__ = (
        Index("ix_title_settlements_title_id", "title_id"),
        Index(
            "uq_title_settlements_reversed_id",
            "reversed_settlement_id",
            unique=True,
            sqlite_where=text("reversed_settlement_id IS NOT NULL AND deleted_at IS NULL"),
        ),
    )


# ---------------------------------------------------------------------------
# Módulo de Contribuição Livre e Modalidades Comerciais I2.2 / I2.3
# ---------------------------------------------------------------------------


class ContributionPolicyModel(Base, SyncMixin):
    """Política configurável de contribuição operacional (D07 — sem percentual fixo obrigatório)."""

    __tablename__ = "contribution_policies"

    name: Mapped[str] = mapped_column(String(150), nullable=False)
    applicable_modality: Mapped[str] = mapped_column(String(24), nullable=False)
    rate_percent: Mapped[Decimal] = mapped_column(ExactNumeric(5, 2), nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    reference_document: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_contrib_policies_modality_dates", "applicable_modality", "effective_from", "effective_to"),
    )


class ContributionAssessmentModel(Base, SyncMixin):
    """Snapshot imutável da apuração de contribuição por operação."""

    __tablename__ = "contribution_assessments"

    command_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    policy_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    policy_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    policy_state: Mapped[str] = mapped_column(String(24), nullable=False)
    applied_rate_percent: Mapped[Decimal | None] = mapped_column(ExactNumeric(5, 2), nullable=True)
    modality: Mapped[str] = mapped_column(String(24), nullable=False)
    operation_type: Mapped[str] = mapped_column(String(32), nullable=False)
    operation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    member_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    operation_date: Mapped[date] = mapped_column(Date, nullable=False)
    base_amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    computed_amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    title_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reference_document: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_contrib_assessments_member_id", "member_id"),
        Index("ix_contrib_assessments_operation_id", "operation_id"),
    )


class CommercialOperationModel(Base, SyncMixin):
    """Operação comercial mediada (entrega direta) ou venda particular declarada (sem estoque/caixa fictício)."""

    __tablename__ = "commercial_operations"

    command_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    modality: Mapped[str] = mapped_column(String(24), nullable=False)
    operation_date: Mapped[date] = mapped_column(Date, nullable=False)
    member_id: Mapped[str] = mapped_column(String(36), nullable=False)
    buyer_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    buyer_name: Mapped[str] = mapped_column(String(200), nullable=False)
    product_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    product_name: Mapped[str] = mapped_column(String(200), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    document_reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(String(100), nullable=True)

    __table_args__ = (
        Index("ix_commercial_ops_member_modality", "member_id", "modality"),
        Index("ix_commercial_ops_date", "operation_date"),
    )


# ---------------------------------------------------------------------------
# Módulo I3: Autorização de Custódia (§5.3), Reserva (F14) e Entregas (F24)
# ---------------------------------------------------------------------------


class CustodyAuthorizationModel(Base, StationMixin):
    """Autorização comercial explícita para liberar estoque em custódia para venda (§5.3)."""

    __tablename__ = "custody_authorizations"

    command_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    member_id: Mapped[str] = mapped_column(String(36), nullable=False)
    product_id: Mapped[str] = mapped_column(String(36), nullable=False)
    receiving_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    authorization_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ACTIVE")
    document_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    authorized_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    exit_movement_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    entry_movement_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    __table_args__ = (
        Index("ix_custody_auth_product_status", "product_id", "status"),
        Index("ix_custody_auth_member_id", "member_id"),
    )


class StockReservationModel(Base, StationMixin):
    """Reserva de estoque físico próprio para contratos ou vendas futuras (F14)."""

    __tablename__ = "stock_reservations"

    command_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    product_id: Mapped[str] = mapped_column(String(36), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ACTIVE")
    reference_type: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    buyer_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    responsible_user: Mapped[str | None] = mapped_column(String(100), nullable=True)

    __table_args__ = (
        Index("ix_stock_reservations_product_status", "product_id", "status"),
        Index("ix_stock_reservations_ref", "reference_type", "reference_id"),
    )


class SaleDeliveryModel(Base, StationMixin):
    """Entrega parcial ou devolução vinculada a um item de venda (F24)."""

    __tablename__ = "sale_deliveries"

    command_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    sale_id: Mapped[str] = mapped_column(String(36), nullable=False)
    sale_item_id: Mapped[str] = mapped_column(String(36), nullable=False)
    product_id: Mapped[str] = mapped_column(String(36), nullable=False)
    delivery_type: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    delivery_date: Mapped[date] = mapped_column(Date, nullable=False)
    document_reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    inventory_movement_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # A05 (019): aceite do comprador. NULO = aceite não registrado (entregas anteriores à 019).
    accepted_quantity: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 3), nullable=True)
    rejected_quantity: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 3), nullable=True)
    rejection_destination: Mapped[str | None] = mapped_column(String(24), nullable=True)

    __table_args__ = (
        Index("ix_sale_deliveries_sale_id", "sale_id"),
        Index("ix_sale_deliveries_item_id", "sale_item_id"),
    )


# ---------------------------------------------------------------------------
# Trilha A: Documentos & Pendências (CND10) e Conciliação Bancária (F02)
# ---------------------------------------------------------------------------


class OperationalDocumentModel(Base, StationMixin):
    """Documento ou pendência vinculada a cooperado, venda, operação ou cooperativa (CND10)."""

    __tablename__ = "operational_documents"

    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    doc_type: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    reference_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    issue_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    file_reference: Mapped[str | None] = mapped_column(String(500), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(String(100), nullable=True)

    __table_args__ = (
        Index("ix_operational_docs_entity", "entity_type", "entity_id"),
        Index("ix_operational_docs_status_exp", "status", "expires_on"),
    )


class BankStatementEntryModel(Base, StationMixin):
    """Lançamento importado de extrato bancário OFX/CSV para conciliação idempotente (F02)."""

    __tablename__ = "bank_statement_entries"

    import_batch_id: Mapped[str] = mapped_column(String(36), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    source_format: Mapped[str] = mapped_column(String(16), nullable=False)
    source_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    occurred_on: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    external_fitid: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reconciliation_status: Mapped[str] = mapped_column(String(24), nullable=False, default="UNMATCHED")
    matched_transaction_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    matched_title_settlement_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reconciled_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_bank_stmt_status_date", "reconciliation_status", "occurred_on"),
        Index("ix_bank_stmt_batch_id", "import_batch_id"),
    )


# ---------------------------------------------------------------------------
# Trilha B: Contratos & Oferta (CND08 / F23 / F29) e Coleta/Expedição (CND09 / F26)
# ---------------------------------------------------------------------------


class CommercialContractModel(Base, StationMixin):
    """Contrato ou compromisso comercial com comprador institucional ou privado (F23)."""

    __tablename__ = "commercial_contracts"

    buyer_id: Mapped[str] = mapped_column(String(36), nullable=False)
    contract_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    modality: Mapped[str] = mapped_column(String(24), nullable=False, default="COOP_LED")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ACTIVE")
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(String(100), nullable=True)

    __table_args__ = (
        Index("ix_contracts_buyer_status", "buyer_id", "status"),
        Index("ix_contracts_dates", "start_date", "end_date"),
    )


class CommercialContractItemModel(Base, StationMixin):
    """Meta de volume e preço acordado por produto em um contrato comercial (F23)."""

    __tablename__ = "commercial_contract_items"

    contract_id: Mapped[str] = mapped_column(String(36), nullable=False)
    product_id: Mapped[str] = mapped_column(String(36), nullable=False)
    committed_quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    delivered_quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False, default=Decimal("0.000"))
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    agreed_unit_price: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 2), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_contract_items_contract_id", "contract_id"),
        Index("ix_contract_items_product_id", "product_id"),
    )


class MemberSupplyCommitmentModel(Base, StationMixin):
    """Oferta ou compromisso de entrega previsto por cooperado/período (F29)."""

    __tablename__ = "member_supply_commitments"

    contract_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    member_id: Mapped[str] = mapped_column(String(36), nullable=False)
    product_id: Mapped[str] = mapped_column(String(36), nullable=False)
    expected_date: Mapped[date] = mapped_column(Date, nullable=False)
    expected_quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PLANNED")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(String(100), nullable=True)

    __table_args__ = (
        Index("ix_supply_commitments_member", "member_id", "expected_date"),
        Index("ix_supply_commitments_product", "product_id", "status"),
    )


class CollectionPointModel(Base, StationMixin):
    """Ponto de coleta comunitário e responsável local (CND09)."""

    __tablename__ = "collection_points"

    name: Mapped[str] = mapped_column(String(140), nullable=False)
    community: Mapped[str] = mapped_column(String(120), nullable=False)
    responsible_member_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    responsible_name: Mapped[str | None] = mapped_column(String(140), nullable=True)
    contact_info: Mapped[str | None] = mapped_column(String(120), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("ix_collection_points_community", "community"),)


class CollectionScheduleModel(Base, StationMixin):
    """Programação de coleta comunitária ou expedição por data e volume (F26)."""

    __tablename__ = "collection_schedules"

    collection_point_id: Mapped[str] = mapped_column(String(36), nullable=False)
    product_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    contract_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    scheduled_date: Mapped[date] = mapped_column(Date, nullable=False)
    direction: Mapped[str] = mapped_column(String(16), nullable=False, default="COLLECTION")
    planned_quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    actual_quantity: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 3), nullable=True)
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="SCHEDULED")
    vehicle_or_transport: Mapped[str | None] = mapped_column(String(140), nullable=True)
    destination: Mapped[str | None] = mapped_column(String(160), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # A05 (019): recebimento gerado a partir desta coleta (uma coleta, no máximo um recebimento).
    receiving_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    __table_args__ = (
        Index("ix_collection_schedules_date_status", "scheduled_date", "status"),
        Index("ix_collection_schedules_point", "collection_point_id"),
    )


# ---------------------------------------------------------------------------
# Trilha C: Fixação de Preço (F08), Qualidade (F13) e Perfil/Módulos (CND13)
# ---------------------------------------------------------------------------


class PriceFixationModel(Base, StationMixin):
    """Fixação posterior de preço total/parcial vinculada a custódia ou recebimento (F08)."""

    __tablename__ = "price_fixations"

    command_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    member_id: Mapped[str] = mapped_column(String(36), nullable=False)
    product_id: Mapped[str] = mapped_column(String(36), nullable=False)
    custody_authorization_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    receiving_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    fixation_date: Mapped[date] = mapped_column(Date, nullable=False)
    fixed_quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(ExactNumeric(12, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="CONFIRMED")
    payable_title_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reference_document: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(String(100), nullable=True)

    __table_args__ = (
        Index("ix_price_fixations_member", "member_id", "fixation_date"),
        Index("ix_price_fixations_auth", "custody_authorization_id"),
    )


class QualityInspectionModel(Base, StationMixin):
    """Inspeção de qualidade / classificação opcional de lote recebido (F13)."""

    __tablename__ = "quality_inspections"

    receiving_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    product_id: Mapped[str] = mapped_column(String(36), nullable=False)
    member_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    inspection_date: Mapped[date] = mapped_column(Date, nullable=False)
    lot_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    grade_or_class: Mapped[str | None] = mapped_column(String(80), nullable=True)
    moisture_pct: Mapped[Decimal | None] = mapped_column(ExactNumeric(5, 2), nullable=True)
    impurity_pct: Mapped[Decimal | None] = mapped_column(ExactNumeric(5, 2), nullable=True)
    sample_quantity: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 3), nullable=True)
    sample_unit: Mapped[str | None] = mapped_column(String(30), nullable=True)
    verdict: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    inspector_name: Mapped[str] = mapped_column(String(120), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_quality_inspections_prod_verdict", "product_id", "verdict"),
        Index("ix_quality_inspections_receiving", "receiving_id"),
    )


class CooperativeFeatureProfileModel(Base, StationMixin):
    """Configuração de módulos opcionais habilitados pela cooperativa (CND13)."""

    __tablename__ = "cooperative_feature_profiles"

    profile_key: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, default="default")
    cooperative_segment: Mapped[str] = mapped_column(String(60), nullable=False, default="GERAL")
    enable_custody_fixation: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_quality_inspection: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_contracts_supply: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_logistics: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_bank_reconciliation: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_documents: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


# ---------------------------------------------------------------------------
# A05 (019): ligações locais de contrato, aceite, origem e destinação de recusas
# ---------------------------------------------------------------------------


class ContractItemSaleLinkModel(Base, StationMixin):
    """Compromisso de um item de venda com um item de contrato (a venda reserva, a entrega aceita cumpre)."""

    __tablename__ = "contract_item_sale_links"

    command_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    contract_item_id: Mapped[str] = mapped_column(String(36), nullable=False)
    sale_id: Mapped[str] = mapped_column(String(36), nullable=False)
    sale_item_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    committed_quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ACTIVE")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(String(100), nullable=True)

    __table_args__ = (Index("ix_contract_item_sale_links_item", "contract_item_id"),)


class SaleItemMemberOriginModel(Base, StationMixin):
    """Origem identificada (cooperado) de parte de um item de venda da cooperativa (Q1)."""

    __tablename__ = "sale_item_member_origins"

    command_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    sale_item_id: Mapped[str] = mapped_column(String(36), nullable=False)
    member_id: Mapped[str] = mapped_column(String(36), nullable=False)
    custody_authorization_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    price_fixation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(String(100), nullable=True)

    __table_args__ = (
        Index("ix_sale_item_member_origins_item", "sale_item_id"),
        Index("ix_sale_item_member_origins_member", "member_id"),
    )


class CommercialOperationDeliveryModel(Base, StationMixin):
    """Entrega aceita de uma operação mediada (Q2): entregue, aceito, recusado e preço confirmado."""

    __tablename__ = "commercial_operation_deliveries"

    command_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    operation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    delivery_date: Mapped[date] = mapped_column(Date, nullable=False)
    delivered_quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    accepted_quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    rejected_quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    unit_price: Mapped[Decimal | None] = mapped_column(ExactNumeric(12, 2), nullable=True)
    rejection_destination: Mapped[str | None] = mapped_column(String(24), nullable=True)
    document_reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(String(100), nullable=True)

    __table_args__ = (Index("ix_commercial_operation_deliveries_op", "operation_id"),)


class DeliveryRejectionDestinationModel(Base, StationMixin):
    """Destinação registrada de quantidade recusada pelo comprador (sem presumir retorno ao estoque)."""

    __tablename__ = "delivery_rejection_destinations"

    command_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_id: Mapped[str] = mapped_column(String(36), nullable=False)
    destination: Mapped[str] = mapped_column(String(24), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(ExactNumeric(12, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    destination_date: Mapped[date] = mapped_column(Date, nullable=False)
    inventory_movement_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(String(100), nullable=True)

    __table_args__ = (Index("ix_delivery_rejection_destinations_source", "source_type", "source_id"),)
