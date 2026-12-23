# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Políticas de projeção e allowlists estritas de sincronização (Deny-by-Default)."""

from typing import Any

from coopera.domain.exceptions import ValidationError
from coopera.utils.serialization import CooperaJsonSerializer

# Allowlists formais de entidades e campos autorizados a sincronizar
SYNCABLE_PROJECTIONS: dict[str, set[str]] = {
    "Member": {
        "id", "name", "internal_code", "cpf", "phone", "address",
        "community", "admission_date", "is_active", "notes",
        "version", "deleted_at", "created_at", "updated_at",
    },
    "Product": {
        "id", "code", "name", "category", "default_unit", "is_active",
        "notes", "version", "deleted_at", "created_at", "updated_at",
    },
    "ProductionOrigin": {"id", "member_id", "description", "version", "deleted_at", "created_at", "updated_at"},
    "Receiving": {
        "id", "member_id", "origin_id", "product_id", "member_name", "origin_description",
        "product_name", "unit", "occurred_on", "measurement_mode", "status",
        "gross_quantity", "tare_quantity", "net_quantity", "accepted_quantity", "notes",
        "proposal_command_id", "proposal_digest", "collected_by_id",
        "decision_command_id", "decision_base_version", "decision_by", "decision_at", "decision_reason",
        "reverse_command_id", "reversal_base_version", "reversed_by", "reversed_at", "reversal_reason",
        "previous_receipt_id",
        "version", "deleted_at", "created_at", "updated_at",
    },
    "ProductionRecord": {
        "id", "production_date", "member_id", "product_id", "quantity",
        "unit", "lot_or_location", "unit_price", "total_value", "notes",
        "version", "deleted_at", "created_at", "updated_at",
    },
    "Buyer": {
        "id", "name", "buyer_type", "document", "phone", "email",
        "address", "is_active", "notes",
        "version", "deleted_at", "created_at", "updated_at",
    },
    "Sale": {
        "paid_amount", "installment_count", "last_payment_id",
        "id", "buyer_id", "sale_date", "status", "payment_status",
        "total_amount", "notes",
        "version", "deleted_at", "created_at", "updated_at",
    },
    "SaleItem": {
        "id", "sale_id", "product_id", "quantity", "unit", "unit_price",
        "subtotal", "notes",
        "version", "deleted_at", "created_at", "updated_at",
    },
    # Inc 208: baixa de venda, registro imutável (só criação).
    "SalePayment": {
        "id", "sale_id", "amount", "payment_date", "payment_method", "kind",
        "financial_transaction_id", "recorded_by", "notes",
        "version", "deleted_at", "created_at", "updated_at",
    },
    # Inc 209: estorno de baixa e conferência de duplicidade, ambos só de criação.
    "SalePaymentReversal": {
        "id", "sale_id", "payment_id", "amount", "reversal_date", "reason", "receipt_reference",
        "financial_transaction_id", "recorded_by",
        "version", "deleted_at", "created_at", "updated_at",
    },
    "SalePaymentReview": {
        "id", "sale_id", "first_payment_id", "second_payment_id", "decision", "reason", "reviewed_by",
        "version", "deleted_at", "created_at", "updated_at",
    },
    "ProductionCost": {
        "id", "category", "allocation_method", "description", "amount",
        "cost_date", "product_id", "financial_transaction_id", "notes",
        "version", "deleted_at", "created_at", "updated_at",
    },
    "FinancialCategory": {
        "id", "name", "category_type", "is_active",
        "version", "deleted_at", "created_at", "updated_at",
    },
    "FinancialTransaction": {
        "id", "transaction_date", "description", "amount", "transaction_type",
        "category_id", "member_id", "payment_method", "notes",
        "version", "deleted_at", "created_at", "updated_at",
    },
    "InventoryMovement": {
        "id", "product_id", "movement_type", "quantity", "unit",
        "unit_cost", "total_cost", "reference_type", "reference_id", "notes",
        "movement_date", "batch_or_lot", "responsible_user",
        "custody_regime", "receiving_id",
        "version", "deleted_at", "created_at", "updated_at",
    },
}

# Entidades expressamente proibidas de sincronizar (segurança e conformidade local)
FORBIDDEN_SYNC_ENTITIES: set[str] = {
    "User",
    "AuditLog",
    "DatabaseBackup",
    "Cooperative",
}


# Colunas acrescentadas ao schema sem mudar os hashes dos registros existentes.
INVENTORY_HISTORY_FIELDS = {
    "Sale": {"paid_amount", "installment_count", "last_payment_id"},
    "SaleItem": {"unit"},
    "InventoryMovement": {"unit", "movement_date", "batch_or_lot", "responsible_user", "receiving_id", "deleted_at"},
}


def is_entity_syncable(entity_type: str) -> bool:
    """Verifica se a entidade é autorizada a participar do protocolo de sincronização."""
    return entity_type in SYNCABLE_PROJECTIONS


def project_sync_payload(entity_type: str, raw_data: dict[str, Any]) -> dict[str, Any]:
    """Extrai exclusivamente os campos autorizados na allowlist e normaliza seus tipos.

    Aplica deny-by-default estrito: campos não mapeados são eliminados, e entidades
    não autorizadas levantam ValidationError.
    """
    if entity_type not in SYNCABLE_PROJECTIONS:
        raise ValidationError(
            f"A entidade '{entity_type}' não está autorizada para sincronização (Deny-by-Default)."
        )

    allowed_fields = SYNCABLE_PROJECTIONS[entity_type]

    # Filtra rigorosamente apenas as chaves permitidas
    optional_history = INVENTORY_HISTORY_FIELDS.get(entity_type, set())
    filtered = {
        key: value for key, value in raw_data.items()
        if key in allowed_fields
        and (value is not None or key not in optional_history)
        and not (entity_type == "InventoryMovement" and key == "custody_regime" and value in (None, "OWN"))
    }

    # Passa pelo serializer canônico para garantir que Enums, Decimals e Dates sejam primitivos JSON
    return CooperaJsonSerializer.to_dict(filtered)
