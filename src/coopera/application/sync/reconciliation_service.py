# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Motor de reconciliação causal e fila de conflitos (Protocolo COOPERA v0.9)."""

import hashlib
import json
import logging
import sqlite3
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, DecimalException
from typing import Any

from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, select
from sqlalchemy.exc import IntegrityError, OperationalError, StatementError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from coopera.application.code_labels import ATTESTATION_ORIGIN_LABELS
from coopera.application.receiving_contracts import receiving_text, receiving_uuid
from coopera.application.receiving_stock import (
    RECEIVING_MOVEMENTS,
    align_receiving_stock,
    movement_of_receiving,
)
from coopera.application.session_context import SessionContext
from coopera.application.sync.activation_service import SYNCABLE_ENTITY_MODELS, extract_entity_dict
from coopera.application.sync.audit_trail import log_sync_write
from coopera.application.sync.contracts import (
    ResolutionMetadataV1,
    RevisionRefV1,
    SyncHubViewV1,
    _parse_utc_iso,
    jcs_canonical_bytes,
)
from coopera.application.sync.entity_history import EntityHistory, Relation, state_content
from coopera.application.sync.hub_view import WAITING_STATUSES
from coopera.application.sync.inbox_service import DECIDED_AT_HUB_CODES
from coopera.application.sync.local_mutation_coordinator import (
    LocalSyncMutationCoordinator,
    include_resolutions_in_frontier,
)
from coopera.application.sync.projections import (
    FORBIDDEN_SYNC_ENTITIES,
    INVENTORY_HISTORY_FIELDS,
    project_sync_payload,
)
from coopera.config import config
from coopera.domain.backup_exceptions import DatabaseUnderMaintenanceError
from coopera.domain.calculations import calculate_line_amount
from coopera.domain.entities import sale_storage_datetime
from coopera.domain.exceptions import (
    EntityNotFoundError,
    SyncCausalError,
    SyncNonCanonicalPayloadError,
    ValidationError,
)
from coopera.domain.receiving import (
    ReceivingStatus,
    decision_status,
    net_quantity,
    receiving_quantity,
)
from coopera.domain.value_objects import (
    AuditAction,
    PaymentMethod,
    PaymentStatus,
    Permission,
    RevisionKind,
    SyncConflictStatus,
    SyncGenerationStatus,
    SyncInboxStatus,
    SyncOperation,
    SyncOriginStreamStatus,
    SyncPeerRole,
    SyncPeerStatus,
    SyncResolutionStrategy,
)
from coopera.infrastructure.database.models import (
    ProductionOriginModel,
    SalePaymentModel,
    SyncConflictModel,
    SyncDatasetMetadataModel,
    SyncEntityHeadModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncInboxEventModel,
    SyncOriginStateModel,
    SyncPeerModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository
from coopera.infrastructure.sync.generation_guard import require_operational_generation
from coopera.utils.formatting import plural
from coopera.utils.validators import exact_decimal_for_column

logger = logging.getLogger(__name__)

ENTITY_MODEL_MAP: dict[str, Any] = dict(SYNCABLE_ENTITY_MODELS)


def is_unknown_entity_type(entity_type: str) -> bool:
    """Tipo de registro que esta estação ainda não conhece, vindo de uma versão mais nova (Inc 213).

    Fica aguardando a atualização e não pode ser descartado como dependência comum. Tipos proibidos
    na sincronização (usuários, auditoria, cópias de segurança, cooperativa) não entram: nenhuma
    atualização os torna aplicáveis, então continuam recusados com auditoria (revisão do PR #16).
    """
    return entity_type not in ENTITY_MODEL_MAP and entity_type not in FORBIDDEN_SYNC_ENTITIES


# Inc 214 (revisão do PR #18): marca gravada na própria pendência quando ela espera a atualização.
# O aviso não pode depender só do mapa de tipos: logo depois de atualizar, o tipo passa a ser
# conhecido, mas a baixa ainda não foi reaplicada; descartá-la nesse intervalo liberaria o caixa
# seguinte sem ela. A marca só sai quando a reconciliação volta a processar o registro.
AWAITING_STATION_UPDATE = "AWAITING_STATION_UPDATE"
FORBIDDEN_ENTITY_TYPE = "FORBIDDEN_ENTITY_TYPE"


def awaits_station_update(entity_type: str, rejection_code: str | None) -> bool:
    """Pendência que espera a atualização desta estação e não pode ser descartada (Inc 214).

    DECISÃO PENDENTE: pendências gravadas pela versão do Inc 211 (antes da marca) não têm o
    código; se a estação atualizar direto para uma versão que já conhece o tipo, elas parecem
    "registro ainda não chegou" e o descarte é aceito. Nada as diferencia de uma pendência comum,
    e proteger todas impediria descartes legítimos. Não há base em uso com elas (revisão do PR #18).
    """
    return is_unknown_entity_type(entity_type) or rejection_code == AWAITING_STATION_UPDATE


SUSPENDED_ORIGIN_DEFERRED = (
    "Há alterações de uma estação suspensa ou retirada. Reative a estação para aplicá-las."
)

SQLITE_RESUME_DEFERRED = "Banco SQLite ocupado. A retomada será tentada novamente."


def is_sqlite_contention(error: OperationalError) -> bool:
    """Reconhece BUSY e LOCKED e seus códigos SQLite estendidos."""
    if not isinstance(error.orig, sqlite3.OperationalError):
        return False
    code = getattr(error.orig, "sqlite_errorcode", None)
    return code is not None and (code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


@dataclass(frozen=True)
class ReconciliationSummary:
    """Resumo determinístico de uma rodada de reconciliação de fluxo."""

    origin_device_id: str
    applied_count: int
    conflict_count: int
    last_applied_contiguous_sequence: int
    rejected_count: int = 0
    resumed: bool = True
    resume_deferred_reason: str | None = None


MAX_DOMAIN_DECIMAL_ABS = Decimal("9999999999.999")


def _parse_finite_decimal(raw: Any, field_name: str) -> Decimal:
    try:
        dec = Decimal(str(raw))
    except Exception as exc:
        raise ValidationError(f"Valor decimal inválido para '{field_name}': {raw!r}") from exc
    if not dec.is_finite():
        raise ValidationError(f"Valor não finito rejeitado para '{field_name}': {raw!r}")
    if abs(dec) > MAX_DOMAIN_DECIMAL_ABS:
        raise ValidationError(
            f"Valor decimal fora da faixa suportada pelo domínio para '{field_name}': {raw!r}"
        )
    return dec


def validate_sale_payment(payload: dict[str, Any], previous: Any = None) -> None:
    """Confere o retrato e a progressão causal. Ausência dos três campos indica formato antigo."""
    fields = ("paid_amount", "installment_count", "last_payment_id")
    has_previous = previous is not None and previous.paid_amount is not None
    if all(payload.get(key) is None for key in fields):
        if has_previous:
            raise ValidationError("A atualização não pode apagar as parcelas da venda.")
        return

    total = _parse_finite_decimal(payload.get("total_amount"), "total_amount")
    paid = _parse_finite_decimal(payload.get("paid_amount"), "paid_amount")
    count = payload.get("installment_count")
    payment_id = payload.get("last_payment_id")
    try:
        valid_id = isinstance(payment_id, str) and str(uuid.UUID(payment_id, version=4)) == payment_id
    except ValueError:
        valid_id = False
    if not valid_id:
        raise ValidationError("Identificador de pagamento inválido.")
    if (
        type(count) is not int
        or paid > total
        or not 1 <= count <= paid * 100
        or paid != paid.quantize(Decimal("0.01"))
    ):
        raise ValidationError("Valor ou quantidade de parcelas incompatível com a venda.")
    status = payload.get("payment_status")
    expected = PaymentStatus.PAID if paid == total else PaymentStatus.PARTIALLY_PAID
    cancelled = status == PaymentStatus.CANCELLED.value and payload.get("status") == "CANCELLED"
    if status != expected.value and not cancelled:
        raise ValidationError("Situação do pagamento incompatível com o valor recebido.")
    if previous is None:
        return
    if total != previous.total_amount:
        raise ValidationError("O total da venda mudou durante a baixa.")
    if has_previous and (paid, count, payment_id) == (
        previous.paid_amount, previous.installment_count, previous.last_payment_id
    ):
        return
    if (
        cancelled
        or previous.payment_status in (PaymentStatus.CANCELLED.value, PaymentStatus.PAID.value)
        or (not has_previous and previous.payment_status == PaymentStatus.PARTIALLY_PAID.value)
        or count != (previous.installment_count or 0) + 1
        or paid <= (previous.paid_amount or Decimal("0.00"))
        or payment_id == previous.last_payment_id
    ):
        raise ValidationError("Sequência de parcelas incompatível com a venda.")


SALE_PAYMENT_KINDS = frozenset({"PAYMENT", "ATTESTED"})


def validate_sale_payment_record(projected: dict[str, Any]) -> None:
    """Baixa de venda recebida (Inc 208): registro imutável, valor positivo em centavos exatos.

    Só a criação é aceita (versão 1, sem exclusão). O valor nunca é recusado por passar do saldo da
    venda: dinheiro recebido em outra estação não é descartado (decisão D3, 16/12/2026).
    """
    if projected.get("deleted_at") is not None or projected.get("version") != 1:
        raise ValidationError("Uma baixa de venda registrada não pode ser alterada nem excluída.")
    receiving_uuid(projected.get("id"))
    receiving_uuid(projected.get("sale_id"))
    amount = _parse_finite_decimal(projected.get("amount"), "SalePayment.amount")
    if amount <= Decimal("0.00") or amount != amount.quantize(Decimal("0.01")):
        raise ValidationError("Valor da baixa de venda inválido.")
    if projected.get("kind") not in SALE_PAYMENT_KINDS:
        raise ValidationError("Tipo de baixa de venda desconhecido.")
    try:
        PaymentMethod(projected.get("payment_method"))
    except ValueError as exc:
        raise ValidationError("Forma de pagamento da baixa inválida.") from exc
    if projected.get("financial_transaction_id") is not None:
        receiving_uuid(projected.get("financial_transaction_id"))
    receiving_text(projected.get("recorded_by"), "Responsável pela baixa", 100, required=True)
    if projected.get("kind") == "ATTESTED":
        # Inc 210 (D5): saldo atestado traz origem e motivo nas observações e não entra no caixa.
        notes = receiving_text(projected.get("notes"), "Origem e motivo do saldo atestado", 500, required=True)
        # Inc 216 (revisão do PR #15): uma origem conhecida e um motivo não vazio, como no atestado local.
        if not any(
            notes.startswith(prefix) and notes[len(prefix):].strip()
            for prefix in (f"Origem: {label}. Motivo: " for label in ATTESTATION_ORIGIN_LABELS.values())
        ):
            raise ValidationError("O saldo atestado precisa de uma origem conhecida e de um motivo.")
        if projected.get("financial_transaction_id") is not None:
            raise ValidationError("Saldo atestado não pode estar ligado ao caixa.")


SALE_PAYMENT_REVIEW_DECISIONS = frozenset({"DISTINCT"})
IMMUTABLE_SALE_LEDGER_ENTITIES = frozenset({"SalePayment", "SalePaymentReversal", "SalePaymentReview"})


def _immutable_created(projected: dict[str, Any], what: str) -> None:
    if projected.get("deleted_at") is not None or projected.get("version") != 1:
        raise ValidationError(f"{what} registrado não pode ser alterado nem excluído.")


def validate_sale_payment_reversal_record(projected: dict[str, Any]) -> None:
    """Estorno de baixa recebido (Inc 209, D4): imutável, ligado a uma baixa, motivo obrigatório.

    O valor é positivo e em centavos exatos. A existência da baixa e da venda é garantida pelas
    chaves estrangeiras: sem elas o registro aguarda a dependência.
    """
    _immutable_created(projected, "Um estorno de baixa")
    for key in ("id", "sale_id", "payment_id"):
        receiving_uuid(projected.get(key))
    amount = _parse_finite_decimal(projected.get("amount"), "SalePaymentReversal.amount")
    if amount <= Decimal("0.00") or amount != amount.quantize(Decimal("0.01")):
        raise ValidationError("Valor do estorno de baixa inválido.")
    if projected.get("financial_transaction_id") is not None:
        receiving_uuid(projected.get("financial_transaction_id"))
    receiving_text(projected.get("reason"), "Motivo do estorno", 500, required=True)
    if projected.get("receipt_reference") is not None:
        receiving_text(projected.get("receipt_reference"), "Comprovante do estorno", 100)
    receiving_text(projected.get("recorded_by"), "Responsável pelo estorno", 100, required=True)


def validate_sale_payment_review_record(projected: dict[str, Any]) -> None:
    """Conferência de duplicidade recebida (Inc 209, D3): imutável, par distinto, motivo obrigatório."""
    _immutable_created(projected, "Uma conferência de baixas")
    for key in ("id", "sale_id", "first_payment_id", "second_payment_id"):
        receiving_uuid(projected.get(key))
    if projected.get("first_payment_id") == projected.get("second_payment_id"):
        raise ValidationError("A conferência precisa de duas baixas diferentes.")
    if projected.get("decision") not in SALE_PAYMENT_REVIEW_DECISIONS:
        raise ValidationError("Decisão de conferência de baixas desconhecida.")
    receiving_text(projected.get("reason"), "Motivo da conferência", 500, required=True)
    receiving_text(projected.get("reviewed_by"), "Responsável pela conferência", 100, required=True)


SALE_LEDGER_RECORD_VALIDATORS = {
    "SalePayment": validate_sale_payment_record,
    "SalePaymentReversal": validate_sale_payment_reversal_record,
    "SalePaymentReview": validate_sale_payment_review_record,
}


def validate_sale_ledger_snapshot_record(entity_type: str, payload: dict[str, Any]) -> None:
    """Baixa, estorno ou conferência vindos num retrato de adesão ou de bootstrap (Inc 211).

    Aplica as mesmas regras dos lotes normais: sem isso, um retrato autenticado poderia gravar uma
    baixa alterada, excluída ou de tipo desconhecido, que um lote comum recusaria.

    DECISÃO PENDENTE: baixas gravadas antes do Inc 211 com responsável acima de 100 caracteres
    fariam a adesão e o bootstrap falharem aqui (revisão do PR #16). Hoje não há base em uso com
    essas baixas (só dados sintéticos); se houver, decidir a reparação antes de liberar a adesão.
    """
    validator = SALE_LEDGER_RECORD_VALIDATORS.get(entity_type)
    if validator is not None:
        validator(project_sync_payload(entity_type, payload))


def _validate_projected_domain_invariants(entity_type: str, projected: dict[str, Any]) -> None:
    """Valida invariantes críticos de domínio antes de materializar evento remoto no SQLite."""
    is_deleted = projected.get("deleted_at") is not None

    if entity_type == "FinancialTransaction":
        amount = _parse_finite_decimal(projected.get("amount"), "FinancialTransaction.amount")
        if amount <= Decimal("0.00"):
            raise ValidationError("Invariante violado: FinancialTransaction.amount deve ser > 0.")
        desc = projected.get("description")
        if not is_deleted and (not isinstance(desc, str) or not desc.strip()):
            raise ValidationError("Invariante violado: FinancialTransaction.description é obrigatório.")
    elif entity_type == "ProductionCost":
        amount = _parse_finite_decimal(projected.get("amount"), "ProductionCost.amount")
        if amount <= Decimal("0.00"):
            raise ValidationError("Invariante violado: ProductionCost.amount deve ser > 0.")
    elif entity_type == "ProductionOrigin":
        if is_deleted:
            raise ValidationError("A origem produtiva deve ser preservada para rastreabilidade.")
        receiving_uuid(projected.get("member_id"))
        receiving_text(projected.get("description"), "Origem", 150, required=True)
    elif entity_type == "Receiving":
        if is_deleted:
            raise ValidationError("Um recebimento registrado deve ser compensado por estorno.")
        for key in ("member_id", "origin_id", "product_id", "proposal_command_id"):
            receiving_uuid(projected.get(key))
        if projected.get("previous_receipt_id") is not None:
            if receiving_uuid(projected["previous_receipt_id"]) == projected.get("id"):
                raise ValidationError("Uma correção deve referenciar outro recebimento.")
        for key, size in (("member_name", 200), ("origin_description", 150), ("product_name", 200), ("unit", 30)):
            receiving_text(projected.get(key), key, size, required=True)
        net = receiving_quantity(_parse_finite_decimal(projected.get("net_quantity"), "net_quantity"))
        gross = projected.get("gross_quantity")
        tare = projected.get("tare_quantity")
        gross = _parse_finite_decimal(gross, "gross_quantity") if gross is not None else None
        tare = _parse_finite_decimal(tare, "tare_quantity") if tare is not None else None
        mode = projected.get("measurement_mode")
        measured = net if mode == "DIRECT" else None
        if net_quantity(mode, gross, tare, measured) != net:
            raise ValidationError("A quantidade líquida diverge da medição de origem.")
        status = ReceivingStatus(projected.get("status"))
        decision_fields = ("accepted_quantity", "decision_command_id", "decision_by", "decision_at", "decision_reason", "decision_base_version")
        reversal_fields = ("reverse_command_id", "reversed_by", "reversed_at", "reversal_reason", "reversal_base_version")
        if status == ReceivingStatus.PENDING:
            if any(projected.get(key) is not None for key in decision_fields + reversal_fields):
                raise ValidationError("Uma entrega pendente não pode conter decisão ou estorno.")
        else:
            accepted = _parse_finite_decimal(projected.get("accepted_quantity"), "accepted_quantity")
            receiving_uuid(projected.get("decision_command_id"))
            if type(projected.get("decision_base_version")) is not int or projected["decision_base_version"] < 1:
                raise ValidationError("Versão-base da conferência inválida.")
            receiving_text(projected.get("decision_by"), "Conferente", 100, required=True)
            _parse_utc_iso(projected.get("decision_at"))
            reason = receiving_text(projected.get("decision_reason"), "Motivo", 500)
            accepted_status = decision_status(net, accepted, reason)
            if status == ReceivingStatus.REVERSED:
                if not accepted:
                    raise ValidationError("O estorno exige uma entrada em custódia.")
                receiving_uuid(projected.get("reverse_command_id"))
                if type(projected.get("reversal_base_version")) is not int or projected["reversal_base_version"] < 1:
                    raise ValidationError("Versão-base do estorno inválida.")
                receiving_text(projected.get("reversed_by"), "Responsável pelo estorno", 100, required=True)
                receiving_text(projected.get("reversal_reason"), "Motivo do estorno", 500, required=True)
                _parse_utc_iso(projected.get("reversed_at"))
            elif status != accepted_status or any(projected.get(key) is not None for key in reversal_fields):
                raise ValidationError("A decisão diverge da quantidade aceita ou do estorno informado.")
    elif entity_type == "ProductionRecord":
        qty = _parse_finite_decimal(projected.get("quantity"), "ProductionRecord.quantity")
        if qty <= Decimal("0.000"):
            raise ValidationError("Invariante violado: ProductionRecord.quantity deve ser > 0.")
        if projected.get("unit_price") is not None:
            if _parse_finite_decimal(projected.get("unit_price"), "ProductionRecord.unit_price") < Decimal("0.00"):
                raise ValidationError("Invariante violado: ProductionRecord.unit_price não pode ser negativo.")
        if projected.get("total_value") is not None:
            if _parse_finite_decimal(projected.get("total_value"), "ProductionRecord.total_value") < Decimal("0.00"):
                raise ValidationError("Invariante violado: ProductionRecord.total_value não pode ser negativo.")
    elif entity_type == "SalePayment":
        validate_sale_payment_record(projected)
    elif entity_type == "SalePaymentReversal":
        validate_sale_payment_reversal_record(projected)
    elif entity_type == "SalePaymentReview":
        validate_sale_payment_review_record(projected)
    elif entity_type == "SaleItem":
        qty = _parse_finite_decimal(projected.get("quantity"), "SaleItem.quantity")
        if qty <= Decimal("0.000"):
            raise ValidationError("Invariante violado: SaleItem.quantity deve ser > 0.")
        unit_price = _parse_finite_decimal(projected.get("unit_price"), "SaleItem.unit_price")
        if unit_price < Decimal("0.00"):
            raise ValidationError("Invariante violado: SaleItem.unit_price não pode ser negativo.")
        if projected.get("subtotal") is not None:
            subtotal = _parse_finite_decimal(projected.get("subtotal"), "SaleItem.subtotal")
            try:
                expected_subtotal = calculate_line_amount(qty, unit_price)
                subtotal_q = subtotal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            except DecimalException as exc:
                raise ValidationError(
                    f"Erro aritmético ao validar SaleItem.subtotal ({subtotal}) para quantity={qty}, unit_price={unit_price}."
                ) from exc
            if subtotal < Decimal("0.00") or subtotal_q != expected_subtotal:
                raise ValidationError(
                    f"Invariante violado: SaleItem.subtotal ({subtotal}) diverge de quantity*unit_price ({expected_subtotal})."
                )
    elif entity_type == "InventoryMovement":
        qty = _parse_finite_decimal(projected.get("quantity"), "InventoryMovement.quantity")
        if qty <= Decimal("0.000"):
            raise ValidationError("Invariante violado: InventoryMovement.quantity deve ser > 0.")
        if is_deleted and projected.get("receiving_id") is None:
            raise ValidationError("Só a movimentação de uma entrega pode chegar excluída de outra estação.")
        if projected.get("receiving_id") is not None:
            receiving_uuid(projected["receiving_id"])
            if projected.get("movement_type") not in RECEIVING_MOVEMENTS:
                raise ValidationError("Tipo de movimentação incompatível com uma entrega.")
        if projected.get("unit_cost") is not None:
            if _parse_finite_decimal(projected.get("unit_cost"), "InventoryMovement.unit_cost") < Decimal("0.00"):
                raise ValidationError("Invariante violado: InventoryMovement.unit_cost não pode ser negativo.")
    elif entity_type == "Sale":
        if projected.get("total_amount") is not None:
            if _parse_finite_decimal(projected.get("total_amount"), "Sale.total_amount") < Decimal("0.00"):
                raise ValidationError("Invariante violado: Sale.total_amount não pode ser negativo.")
    elif entity_type in ("Member", "Product", "Buyer", "FinancialCategory"):
        name = projected.get("name")
        if not is_deleted and (not isinstance(name, str) or not name.strip()):
            raise ValidationError(f"Invariante violado: {entity_type}.name é obrigatório.")


_RECEIVING_DECISION_FIELDS = {
    "accepted_quantity", "decision_command_id", "decision_by", "decision_at", "decision_reason", "decision_base_version", "status",
}
_RECEIVING_REVERSAL_FIELDS = {"reverse_command_id", "reversed_by", "reversed_at", "reversal_reason", "reversal_base_version"}


def _validate_receiving_transition(
    before: dict[str, Any], after: dict[str, Any], *, resolution: bool,
) -> None:
    transition_fields = _RECEIVING_DECISION_FIELDS | _RECEIVING_REVERSAL_FIELDS | {"updated_at", "version"}
    original = {key: value for key, value in before.items() if key not in transition_fields}
    if any(jcs_canonical_bytes(after.get(name)) != jcs_canonical_bytes(value) for name, value in original.items()):
        raise ValidationError("A proposta original do recebimento deve ser preservada.")
    if before["status"] == ReceivingStatus.REVERSED and after["status"] != ReceivingStatus.REVERSED:
        raise ValidationError("Uma entrega estornada não pode voltar ao saldo em custódia.")
    if resolution:
        return
    if before["status"] == ReceivingStatus.PENDING:
        if after["status"] == ReceivingStatus.REVERSED:
            raise ValidationError("A entrega precisa ser conferida antes do estorno.")
        return
    decision_fields = _RECEIVING_DECISION_FIELDS - {"status"}
    if before["status"] == ReceivingStatus.REVERSED:
        decision_fields |= _RECEIVING_REVERSAL_FIELDS | {"status"}
    if before["status"] == ReceivingStatus.REJECTED or after["status"] != ReceivingStatus.REVERSED:
        decision_fields |= {"status"}
    if any(before.get(name) != after.get(name) for name in decision_fields):
        raise ValidationError("A conferência registrada deve ser preservada.")


def _fit_numeric_column(dec: Decimal, col_type: Numeric, field_name: str) -> Decimal:
    """Recusa valor recebido que a coluna não guardaria exatamente (precisão monetária, 4/12/2026).

    Mesma regra do tipo de coluna ``ExactNumeric`` (``exact_decimal_for_column``), aplicada já na
    entrada para a recusa sair como erro de validação, sem arredondar em silêncio.
    """
    precision, scale = col_type.precision, col_type.scale
    if precision is None or scale is None:
        return dec
    try:
        return exact_decimal_for_column(dec, precision, scale, field_name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def describe_field_differences(stored: dict[str, Any], payload: dict[str, Any]) -> str:
    """Campos em que o enviado e o que ficaria guardado diferem: os 5 primeiros, por nome, e quantos faltam.

    Campo ausente de um dos lados aparece como "ausente"; o resto concorda com o número ("e mais 1 campo").
    """
    def shown(values: dict[str, Any], name: str) -> str:
        return repr(values[name]) if name in values else "ausente"

    fields = sorted(name for name in set(stored) | set(payload) if shown(stored, name) != shown(payload, name))
    details = "; ".join(f"{name}: enviado {shown(payload, name)}, ficaria {shown(stored, name)}" for name in fields[:5])
    rest = len(fields) - 5
    if rest > 0:
        details += f"; e mais {rest} {plural(rest, 'campo', 'campos')}"
    return details


# O que não entra na base por mais que se tente: cadastro repetido, valor fora da regra, forma fora do padrão.
REFUSABLE_ERRORS = (ValidationError, DecimalException, ValueError, TypeError, IntegrityError, StatementError)


def waits_for_another_record(error: Exception) -> bool:
    """A recusa é só porque o registro citado ainda não chegou."""
    return isinstance(error, IntegrityError) and "foreign key constraint failed" in str(error).lower()


def rejection_code_for(error: Exception) -> str:
    """Código gravado na recusa de um lançamento recebido, na troca comum e na recuperação."""
    if isinstance(error, SyncNonCanonicalPayloadError):
        return "NON_CANONICAL_PAYLOAD"
    if isinstance(error, (IntegrityError, StatementError)):
        return "DOMAIN_INTEGRITY_VIOLATION"
    return "DOMAIN_INVARIANT_VIOLATION"


def require_canonical_storage(entity_type: str, instance: Any, payload: dict[str, Any], expected_state_hash: str) -> None:
    """Recusa o lançamento recebido se, guardado, ele ficar diferente do que foi enviado.

    Decisão do responsável pelo produto ("Recusar fora do padrão", 6/12/2026): o registro guardado tem de
    produzir a mesma impressão do estado (JCS SHA-256) enviada pela estação de origem. Senão o cabeçote
    causal guarda uma impressão que o registro não reproduz, e a base passa a recusar a preparação de
    adesão. Exemplo: data da venda "2026-12-05T23:00:00-03:00" seria guardada como "2026-12-05T00:00:00Z".

    O que depende do lançamento recusado (por exemplo, os itens da venda) fica em PENDING_DEPENDENCY, e o
    recebimento daquela origem para nesse ponto (ordem causal). Nada se perde; o administrador destrava
    descartando com motivo, num só pedido, todas as pendências que esperam o registro recusado
    (``SyncManagementService.reject_pending_waiting_on``, cada descarte auditado). Decidido pelo responsável
    em 6/12/2026 ("Descartar todas de uma vez"): continua manual, sem liberação automática.
    """
    stored = project_sync_payload(entity_type, extract_entity_dict(instance))
    if hashlib.sha256(jcs_canonical_bytes(stored)).hexdigest() == expected_state_hash:
        return
    details = describe_field_differences(stored, payload)
    raise SyncNonCanonicalPayloadError(
        f"Lançamento de '{entity_type}' fora da forma padrão do Nexotiva ({details or 'impressão do estado diferente'}). "
        "Nada foi gravado; corrija na estação de origem."
    )


# Colunas data e hora que guardam uma data de calendário (meia-noite UTC do dia escrito), não um instante.
# Recebidas de outra estação, valem pelo dia escrito: "2026-12-05T23:00:00-03:00" é 05/12, não 06/12.
CALENDAR_DATETIME_COLUMNS = frozenset({("sales", "sale_date")})


def _coerce_column_value(col: Any, value: Any) -> Any:
    """Converte valor JSON canônico para o tipo Python/SQLAlchemy exato da coluna ORM."""
    if value is None:
        return None
    col_type = getattr(col.type, "impl", col.type)
    if isinstance(col_type, Numeric):
        return _fit_numeric_column(_parse_finite_decimal(value, col.name), col_type, col.name)
    if isinstance(col_type, DateTime):
        if (getattr(col, "table", None) is not None and col.table.name, col.name) in CALENDAR_DATETIME_COLUMNS:
            return sale_storage_datetime(value)  # data de calendário: o dia escrito, sem converter fuso
        try:
            return _parse_utc_iso(value)
        except Exception as exc:
            raise ValidationError(f"Timestamp inválido para '{col.name}': {value!r}") from exc
    if isinstance(col_type, Date):
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(str(value)[:10])
        except (ValueError, TypeError) as exc:
            raise ValidationError(f"Data inválida para '{col.name}': {value!r}") from exc
    if isinstance(col_type, Boolean):
        if isinstance(value, bool):
            return value
        return str(value).lower() in ("1", "true", "yes")
    if isinstance(col_type, Integer):
        try:
            return int(value)
        except (ValueError, TypeError) as exc:
            raise ValidationError(f"Inteiro inválido para '{col.name}': {value!r}") from exc
    return value


# Conflito fechado sem pergunta: chegou uma versão que já inclui os dois lados.
CLOSED_BY_LATER_VERSION = "LATER_VERSION"


class SyncReconciliationService:
    """Aplica eventos custodiados em ordem causal, registra divergências e resolve conflitos."""

    def __init__(self, session: Session):
        self.session = session

    def _require_active_generation_id(self) -> str:
        require_operational_generation(self.session)
        meta = self.session.execute(
            select(SyncDatasetMetadataModel).where(SyncDatasetMetadataModel.id == 1)
        ).scalar_one_or_none()
        if meta is None or not meta.current_generation_id:
            raise SyncCausalError("Nenhuma geração v0.9 ativa encontrada.")
        gen = self.session.execute(
            select(SyncGenerationModel).where(SyncGenerationModel.generation_id == meta.current_generation_id)
        ).scalar_one_or_none()
        if gen is None or gen.status != SyncGenerationStatus.ACTIVE.value:
            raise SyncCausalError(f"Geração {meta.current_generation_id} não está ACTIVE.")
        return meta.current_generation_id

    def _apply_payload_to_orm(
        self,
        *,
        entity_type: str,
        entity_id: str,
        payload: dict[str, Any],
        device_id: str,
        now: datetime,
        resolution: bool = False,
        strict_steps: bool = True,
    ) -> Any:
        """Materializa (insert ou update) a projeção canônica diretamente na tabela ORM da entidade."""
        model_cls = ENTITY_MODEL_MAP.get(entity_type)
        if model_cls is None:
            raise ValidationError(f"Entidade '{entity_type}' não mapeada para materialização v0.9.")

        projected = project_sync_payload(entity_type, payload)
        if "id" in projected and projected["id"] is not None and str(projected["id"]) != entity_id:
            raise ValidationError(
                f"Invariante violado: payload.id ({projected['id']!r}) diverge de entity_id ({entity_id!r})."
            )
        _validate_projected_domain_invariants(entity_type, projected)
        if entity_type == "Receiving":
            origin = self.session.get(ProductionOriginModel, projected.get("origin_id"))
            if origin is not None and origin.member_id != projected["member_id"]:
                raise ValidationError("A origem não pertence ao cooperado da entrega.")
        instance = self.session.get(model_cls, entity_id)
        is_new = instance is None
        if entity_type == "InventoryMovement" and not is_new and (
            instance.receiving_id != projected.get("receiving_id") or (
                instance.receiving_id is not None and instance.movement_type != projected.get("movement_type"))
        ):
            raise ValidationError("A movimentação não pode passar de uma entrega para outra, nem mudar de tipo.")
        if entity_type in IMMUTABLE_SALE_LEDGER_ENTITIES and not is_new:
            raise ValidationError("Baixas, estornos e conferências registrados não podem ser alterados.")
        if is_new:
            self._check_ledger_links(entity_type, projected)
        if entity_type == "Sale":
            # A versão que já inclui a daqui pode trazer mais de uma parcela; o retrato é conferido igual.
            validate_sale_payment(projected, instance if strict_steps else None)
            if instance is not None and not strict_steps and projected.get("paid_amount") is not None and (
                _parse_finite_decimal(projected.get("total_amount"), "total_amount") != instance.total_amount
            ):
                raise ValidationError("O total da venda mudou durante a baixa.")
        if entity_type == "Receiving" and instance is not None:
            previous = project_sync_payload(entity_type, extract_entity_dict(instance))
            _validate_receiving_transition(previous, projected, resolution=resolution or not strict_steps)
        if instance is None:
            instance = model_cls()
            instance.id = entity_id

        table = model_cls.__table__
        historical_fields = INVENTORY_HISTORY_FIELDS.get(entity_type, set())
        for col in table.columns:
            if col.name != "id" and (col.name in projected or col.name in historical_fields):
                setattr(instance, col.name, _coerce_column_value(col, projected.get(col.name)))

        # Campos técnicos locais de SyncMixin
        if hasattr(instance, "device_id") and (is_new or not getattr(instance, "device_id", None)):
            instance.device_id = device_id
        # R34: "SYNCED" quer dizer "veio de outra estação". A mudança recebida não troca o dono do registro;
        # senão, a venda feita aqui não podia mais ser cancelada em estação nenhuma.
        if is_new and hasattr(instance, "sync_status"):
            instance.sync_status = "SYNCED"
        if is_new and hasattr(instance, "created_at") and getattr(instance, "created_at", None) is None:
            instance.created_at = now
        if hasattr(instance, "updated_at") and getattr(instance, "updated_at", None) is None:
            instance.updated_at = now

        if is_new:
            self.session.add(instance)
        elif "updated_at" in projected:
            # A decisão que mantém o valor daqui traz a mesma hora; sem isto, o banco gravaria a de agora.
            flag_modified(instance, "updated_at")
        self.session.flush()
        return instance

    def _check_ledger_links(self, entity_type: str, projected: dict[str, Any]) -> None:
        """Estorno e conferência recebidos têm de bater com as baixas citadas (Inc 216, revisão do PR #14).

        O estorno local sempre cobre a baixa inteira da mesma venda; a conferência compara duas baixas
        da venda informada. Baixa que ainda não chegou não é conferida aqui: a chave estrangeira
        mantém o registro aguardando a dependência.
        """
        if entity_type == "SalePaymentReversal":
            payment = self.session.get(SalePaymentModel, projected.get("payment_id"))
            amount = _parse_finite_decimal(projected.get("amount"), "SalePaymentReversal.amount")
            if payment is not None and (payment.sale_id != projected.get("sale_id") or payment.amount != amount):
                raise ValidationError("O estorno não confere com a baixa original: venda ou valor diferente.")
        elif entity_type == "SalePaymentReview":
            for key in ("first_payment_id", "second_payment_id"):
                payment = self.session.get(SalePaymentModel, projected.get(key))
                if payment is not None and payment.sale_id != projected.get("sale_id"):
                    raise ValidationError("A conferência cita uma baixa de outra venda.")

    def _current_entity_canonical_payload_json(self, entity_type: str, entity_id: str) -> str:
        model_cls = ENTITY_MODEL_MAP.get(entity_type)
        if model_cls is None:
            return "{}"
        inst = self.session.get(model_cls, entity_id)
        if inst is None:
            return "{}"
        projected = project_sync_payload(entity_type, extract_entity_dict(inst))
        return jcs_canonical_bytes(projected).decode("utf-8")

    def _hub_device_id(self) -> str:
        """Identidade da estação principal: a do par ``HUB``, ou esta, quando nenhum par é a Sede."""
        hub = self.session.scalar(select(SyncPeerModel.peer_id).where(
            SyncPeerModel.role == SyncPeerRole.HUB.value, SyncPeerModel.status != SyncPeerStatus.REVOKED.value,
        ).limit(1))
        return hub or config.sync.device_id

    def _entity_history(self, head: SyncEntityHeadModel, hub_id: str, extra: Iterable[Any] = ()) -> EntityHistory:
        events: list[Any] = []
        for model in (SyncEventModel, SyncInboxEventModel):
            events += self.session.scalars(select(model).where(
                model.sync_generation_id == head.sync_generation_id,
                model.entity_type == head.entity_type,
                model.entity_id == head.entity_id,
            ))
        return EntityHistory(
            [*events, *extra], hub_id=hub_id, current=(head.entity_version, head.state_hash),
            current_payload=json.loads(self._current_entity_canonical_payload_json(head.entity_type, head.entity_id)),
        )

    def _later_version_covering(self, row: SyncInboxEventModel, history: EntityHistory) -> str | None:
        """Lançamento já recebido, ainda por aplicar, que torna ``row`` desnecessário.

        É a decisão que já juntou os dois lados, ou a última de uma série de mudanças: a pessoa decide
        uma vez sobre a versão final, e não uma vez por mudança.
        """
        waiting = self.session.scalars(
            select(SyncInboxEventModel)
            .join(SyncOriginStateModel, (SyncOriginStateModel.sync_generation_id == SyncInboxEventModel.sync_generation_id)
                  & (SyncOriginStateModel.origin_device_id == SyncInboxEventModel.origin_device_id))
            .where(
                SyncInboxEventModel.sync_generation_id == row.sync_generation_id,
                SyncInboxEventModel.entity_type == row.entity_type,
                SyncInboxEventModel.entity_id == row.entity_id,
                SyncInboxEventModel.event_id != row.event_id,
                SyncInboxEventModel.sequence <= SyncOriginStateModel.custody_contiguous_sequence,
                SyncOriginStateModel.status == SyncOriginStreamStatus.ACTIVE.value,
                SyncInboxEventModel.status.in_((
                    SyncInboxStatus.RECEIVED.value, SyncInboxStatus.PENDING_DEPENDENCY.value,
                    SyncInboxStatus.CONFLICT.value,
                )),
            )
            .order_by(SyncInboxEventModel.new_version.desc(), SyncInboxEventModel.event_id)
        ).all()
        mine = history.revision(row)
        for later in waiting:
            if history.replaces(history.revision(later), mine) and self._can_enter(later):
                return later.event_id
        return None

    def _can_enter(self, row: SyncInboxEventModel) -> bool:
        """Se a versão recebida seria aceita aqui. Experimenta e desfaz.

        Sem isto, uma mudança boa sumia junto com a seguinte, recusada por um código repetido.
        """
        trial = self.session.begin_nested()
        try:
            self._apply_payload_to_orm(
                entity_type=row.entity_type, entity_id=row.entity_id, payload=json.loads(row.payload_json),
                device_id=row.origin_device_id, now=datetime.now(UTC), resolution=True, strict_steps=False,
            )
            return True
        except IntegrityError as exc:
            return "foreign key constraint failed" in str(exc).lower()  # só falta chegar o registro citado
        except (ValidationError, DecimalException, ValueError, TypeError, StatementError):
            return False
        finally:
            trial.rollback()

    def _close_conflict(self, row: SyncInboxEventModel, event_id: str, now: datetime) -> None:
        """Fecha o conflito aberto por ``row`` que uma versão posterior já resolveu, com auditoria."""
        conflict = self.session.get(SyncConflictModel, row.conflict_id) if row.conflict_id else None
        if conflict is None or conflict.status != SyncConflictStatus.OPEN.value:
            return
        conflict.status = SyncConflictStatus.RESOLVED.value
        conflict.resolved_by_event_id = event_id
        conflict.resolved_at_utc = now
        conflict.resolution_strategy = CLOSED_BY_LATER_VERSION
        signed_in = SessionContext.is_authenticated()
        AuditRepository(self.session).log(
            action=AuditAction.UPDATE,
            entity_name="SyncConflict",
            entity_id=conflict.conflict_id,
            user=SessionContext.get_current_username() if signed_in else "SYSTEM",
            user_id=SessionContext.get_current_user_id() if signed_in else None,
            details={
                "source": "sync_conflict_closed_by_later_version",
                "entity_type": conflict.entity_type,
                "entity_id": conflict.entity_id,
                "resolved_by_event_id": event_id,
            },
            session=self.session,
        )

    def _refresh_local_side(self, conflict: SyncConflictModel, head: SyncEntityHeadModel) -> None:
        """Lado local do conflito igual ao registro de agora: ele pode ter sido alterado depois da abertura."""
        if (conflict.predecessor_l_entity_version, conflict.predecessor_l_state_hash) == (
            head.entity_version, head.state_hash
        ):
            return
        conflict.predecessor_l_kind = head.revision_kind
        conflict.predecessor_l_origin_device_id = head.origin_device_id
        conflict.predecessor_l_event_id = head.event_id
        conflict.predecessor_l_sequence = head.sequence
        conflict.predecessor_l_entity_version = head.entity_version
        conflict.predecessor_l_state_hash = head.state_hash
        conflict.predecessor_l_payload_json = self._current_entity_canonical_payload_json(
            head.entity_type, head.entity_id
        )

    def _skips_refused(self, row: Any, history: EntityHistory) -> bool:
        """Se, entre a versão atual e ``row``, há mudança que esta estação recusou por conta própria."""
        skipped = history.skips(history.revision(row))
        refused = self.session.scalars(select(SyncInboxEventModel).where(
            SyncInboxEventModel.sync_generation_id == row.sync_generation_id,
            SyncInboxEventModel.entity_type == row.entity_type,
            SyncInboxEventModel.entity_id == row.entity_id,
            SyncInboxEventModel.status == SyncInboxStatus.REJECTED.value,
            SyncInboxEventModel.rejection_code.not_in(DECIDED_AT_HUB_CODES),
        ))
        return any(history.revision(item) in skipped for item in refused)

    def _advance_applied_watermark(self, origin_state: SyncOriginStateModel) -> int:
        current = origin_state.last_applied_contiguous_sequence
        stmt = (
            select(SyncInboxEventModel)
            .where(
                SyncInboxEventModel.sync_generation_id == origin_state.sync_generation_id,
                SyncInboxEventModel.origin_device_id == origin_state.origin_device_id,
                SyncInboxEventModel.sequence > current,
                SyncInboxEventModel.sequence <= origin_state.custody_contiguous_sequence,
            )
            .order_by(SyncInboxEventModel.sequence.asc())
        )
        rows = self.session.execute(stmt).scalars().all()
        for row in rows:
            if row.sequence != current + 1:
                break
            if row.status in (
                SyncInboxStatus.APPLIED.value,
                SyncInboxStatus.SUPERSEDED.value,
                SyncInboxStatus.REJECTED.value,
            ):
                current = row.sequence
            else:
                break
        origin_state.last_applied_contiguous_sequence = current
        return current

    def reconcile_origin_stream(self, origin_device_id: str) -> ReconciliationSummary:
        """Processa eventos custodiados contíguos de uma origem, aplicando fast-forward ou abrindo conflito."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        coordinator = LocalSyncMutationCoordinator(self.session)
        coordinator.acquire_begin_immediate()
        try:
            gen_id = self._require_active_generation_id()
            origin_state = self.session.execute(
                select(SyncOriginStateModel).where(
                    SyncOriginStateModel.sync_generation_id == gen_id,
                    SyncOriginStateModel.origin_device_id == origin_device_id,
                )
            ).scalar_one_or_none()
            if origin_state is None:
                raise SyncCausalError(f"Estado de origem ausente para '{origin_device_id}' na geração {gen_id}.")
            if origin_state.status != SyncOriginStreamStatus.ACTIVE.value:
                raise SyncCausalError(
                    f"Reconciliação bloqueada: origem '{origin_device_id}' está em status {origin_state.status}."
                )

            now = datetime.now(UTC)
            applied_count = 0
            conflict_count = 0
            rejected_count = 0

            hub_id = self._hub_device_id()

            stmt = (
                select(SyncInboxEventModel)
                .where(
                    SyncInboxEventModel.sync_generation_id == gen_id,
                    SyncInboxEventModel.origin_device_id == origin_device_id,
                    SyncInboxEventModel.sequence > origin_state.last_applied_contiguous_sequence,
                    SyncInboxEventModel.sequence <= origin_state.custody_contiguous_sequence,
                )
                .order_by(SyncInboxEventModel.sequence.asc())
            )
            candidates = self.session.execute(stmt).scalars().all()
            expected_seq = origin_state.last_applied_contiguous_sequence + 1

            for row in candidates:
                if row.sequence != expected_seq:
                    break

                if row.status in (
                    SyncInboxStatus.APPLIED.value,
                    SyncInboxStatus.SUPERSEDED.value,
                    SyncInboxStatus.REJECTED.value,
                ):
                    origin_state.last_applied_contiguous_sequence = row.sequence
                    expected_seq += 1
                    continue

                if row.status not in (
                    SyncInboxStatus.CONFLICT.value,  # reavaliado: o que faltava pode ter chegado
                    SyncInboxStatus.RECEIVED.value,
                    SyncInboxStatus.PENDING_DEPENDENCY.value,
                ):
                    break

                # Inc 211: tipo de registro que esta estação ainda não conhece (enviado por uma estação
                # numa revisão mais nova). Fica aguardando e é reaplicado depois da atualização, em vez
                # de recusado para sempre; os eventos seguintes da mesma origem esperam junto, para o
                # caixa não entrar sem a baixa correspondente.
                # Inc 214: tipo proibido na sincronização é recusado antes da lógica causal, em
                # qualquer operação. Sem isso, a alteração ou exclusão de um registro que nunca
                # chega aqui caía em "dependência ausente" e travava a estação de origem.
                if row.entity_type in FORBIDDEN_SYNC_ENTITIES:
                    self._reject_forbidden_in_stream(row, origin_state)
                    rejected_count += 1
                    expected_seq += 1
                    continue

                if is_unknown_entity_type(row.entity_type):
                    row.status = SyncInboxStatus.PENDING_DEPENDENCY.value
                    row.rejection_code = AWAITING_STATION_UPDATE
                    row.rejection_reason = None
                    self.session.flush()
                    break
                if row.rejection_code == AWAITING_STATION_UPDATE:
                    # Já atualizada: o registro volta ao fluxo normal e perde a marca de espera.
                    row.rejection_code = None
                    row.rejection_reason = None

                head = self.session.execute(
                    select(SyncEntityHeadModel).where(
                        SyncEntityHeadModel.sync_generation_id == gen_id,
                        SyncEntityHeadModel.entity_type == row.entity_type,
                        SyncEntityHeadModel.entity_id == row.entity_id,
                    )
                ).scalar_one_or_none()

                payload = json.loads(row.payload_json)
                is_create = row.operation == SyncOperation.CREATE.value

                # A movimentação de uma entrega é consequência dela: segue a Sede sem perguntar, e no fim
                # a quantidade é acertada pela entrega. A pergunta, quando há, é sobre a entrega.
                follows_delivery = row.entity_type == "InventoryMovement" and isinstance(payload.get("receiving_id"), str)
                if follows_delivery and head is None:
                    held = movement_of_receiving(self.session, payload["receiving_id"], str(payload.get("movement_type")))
                    if held is not None:
                        # Conferida nas duas estações antes de 23/12/2026, com um identificador em cada uma.
                        row.status = SyncInboxStatus.SUPERSEDED.value
                        row.resolution_event_id = row.event_id
                        origin_state.last_applied_contiguous_sequence = row.sequence
                        self.session.flush()
                        applied_count += 1
                        expected_seq += 1
                        continue

                # O mesmo estado já está aqui
                if head is not None and (head.entity_version, head.state_hash) == (row.new_version, row.new_state_hash):
                    self._close_conflict(row, row.event_id, now)
                    row.status = SyncInboxStatus.APPLIED.value
                    row.applied_at_utc = now
                    origin_state.last_applied_contiguous_sequence = row.sequence
                    self.session.flush()
                    applied_count += 1
                    expected_seq += 1
                    continue

                # Caso 1: Fast-forward causal válido
                can_fast_forward = (is_create and head is None) or (
                    not is_create
                    and head is not None
                    and head.entity_version == row.base_version
                    and head.state_hash == row.base_state_hash
                )

                # A versão recebida não vem logo depois da atual: o histórico diz se uma já inclui a outra.
                strict_steps = True
                if not can_fast_forward and head is not None:
                    history = self._entity_history(head, hub_id)
                    relation = history.compare(history.revision(row))
                    if follows_delivery and relation is Relation.CONCURRENT:
                        relation = Relation.COVERED if hub_id == config.sync.device_id else Relation.ADVANCES
                    if (
                        relation is Relation.CONCURRENT and hub_id != config.sync.device_id
                        and history.follows_the_snapshot(history.revision(row)) and self._can_enter(row)
                    ):
                        relation = Relation.ADVANCES
                    covered_by = None
                    if relation is Relation.COVERED:
                        covered_by = head.event_id or row.event_id
                    if relation is Relation.CONCURRENT or history.same_content(history.revision(row), history.current):
                        # Antes de juntar versões iguais, vê se este lado já seguiu adiante.
                        covered_by = self._later_version_covering(row, history) or covered_by
                    if covered_by is not None:
                        self._close_conflict(row, covered_by, now)
                        row.status = SyncInboxStatus.SUPERSEDED.value
                        # A junção que a outra estação já informou no pacote não se perde.
                        row.resolution_event_id = row.resolution_event_id or covered_by
                        origin_state.last_applied_contiguous_sequence = row.sequence
                        self.session.flush()
                        applied_count += 1
                        expected_seq += 1
                        continue
                    if relation is Relation.ADVANCES:
                        can_fast_forward = True
                        if history.same_content(history.revision(row), history.current):
                            row.resolution_event_id = row.resolution_event_id or head.event_id
                        # Com versões no meio, cada passo já foi conferido na estação que o fez; aqui se confere
                        # o resultado. Senão, o estorno que chega antes da conferência, no mesmo pacote,
                        # seria recusado para sempre. Se um desses passos foi recusado aqui, a exigência
                        # continua: outra versão montada em cima dele não o faz entrar.
                        strict_steps = (
                            not history.skips(history.revision(row)) or self._skips_refused(row, history)
                        )

                if can_fast_forward:
                    operator = (
                        SessionContext.get_current_username()
                        if SessionContext.is_authenticated()
                        else "SYSTEM"
                    )
                    operator_id = (
                        SessionContext.get_current_user_id()
                        if SessionContext.is_authenticated()
                        else None
                    )
                    try:
                        with self.session.begin_nested():
                            applied = self._apply_payload_to_orm(
                                entity_type=row.entity_type,
                                entity_id=row.entity_id,
                                payload=payload,
                                device_id=row.origin_device_id,
                                now=now,
                                resolution=row.operation == SyncOperation.RESOLUTION_UPDATE.value,
                                strict_steps=strict_steps,
                            )
                            # Guardado, tem de reproduzir a impressão enviada; senão desfaz e recusa.
                            require_canonical_storage(row.entity_type, applied, payload, row.new_state_hash)
                    except REFUSABLE_ERRORS as val_exc:
                        # FK pendente (entidade referenciada de outra origem ainda não chegou): mantém reaplicável
                        if waits_for_another_record(val_exc):
                            row.status = SyncInboxStatus.PENDING_DEPENDENCY.value
                            self.session.flush()
                            break

                        # Violação permanente de domínio/esquema: quarentena durável sem travar eventos seguintes
                        self._close_conflict(row, row.event_id, now)
                        row.status = SyncInboxStatus.REJECTED.value
                        row.rejection_code = rejection_code_for(val_exc)
                        row.rejection_reason = str(val_exc)[:1000]
                        origin_state.last_applied_contiguous_sequence = row.sequence
                        AuditRepository(self.session).log(
                            action=AuditAction.UPDATE,
                            entity_name="SyncInboxEvent",
                            entity_id=row.event_id,
                            user=operator,
                            user_id=operator_id,
                            details={
                                "source": "sync_remote_rejected_domain",
                                "event_id": row.event_id,
                                "origin_device_id": row.origin_device_id,
                                "sequence": row.sequence,
                                "entity_type": row.entity_type,
                                "entity_id": row.entity_id,
                                "rejection_code": row.rejection_code,
                                "rejection_reason": row.rejection_reason,
                            },
                            session=self.session,
                        )
                        self.session.flush()
                        rejected_count += 1
                        expected_seq += 1
                        continue

                    if head is None:
                        head = SyncEntityHeadModel(
                            sync_generation_id=gen_id,
                            entity_type=row.entity_type,
                            entity_id=row.entity_id,
                            revision_kind=RevisionKind.EVENT.value,
                            origin_device_id=row.origin_device_id,
                            event_id=row.event_id,
                            sequence=row.sequence,
                            entity_version=row.new_version,
                            state_hash=row.new_state_hash,
                            updated_at_utc=now,
                        )
                        self.session.add(head)
                    else:
                        head.revision_kind = RevisionKind.EVENT.value
                        head.origin_device_id = row.origin_device_id
                        head.event_id = row.event_id
                        head.sequence = row.sequence
                        head.entity_version = row.new_version
                        head.state_hash = row.new_state_hash
                        head.updated_at_utc = now

                    self._close_conflict(row, row.event_id, now)
                    row.status = SyncInboxStatus.APPLIED.value
                    row.applied_at_utc = now
                    origin_state.last_applied_contiguous_sequence = row.sequence
                    audit_action = (
                        AuditAction.CREATE
                        if is_create
                        else (
                            AuditAction.DELETE
                            if row.operation == SyncOperation.DELETE.value
                            else AuditAction.UPDATE
                        )
                    )
                    AuditRepository(self.session).log(
                        action=audit_action,
                        entity_name=row.entity_type,
                        entity_id=row.entity_id,
                        user=operator,
                        user_id=operator_id,
                        details={
                            "source": "sync_remote_apply",
                            "event_id": row.event_id,
                            "origin_device_id": row.origin_device_id,
                            "sequence": row.sequence,
                            "operation": row.operation,
                        },
                        session=self.session,
                    )
                    self.session.flush()
                    applied_count += 1
                    expected_seq += 1
                    continue

                # Caso 2: Dependência ausente para UPDATE/DELETE (entidade ainda não chegou)
                if head is None:
                    row.status = SyncInboxStatus.PENDING_DEPENDENCY.value
                    break

                if (
                    row.status != SyncInboxStatus.CONFLICT.value
                    and hub_id != config.sync.device_id
                    and row.base_version > head.entity_version
                    and not history.knows((row.base_version, row.base_state_hash))
                ):
                    # A mudança em que esta se baseou ainda vem em outro pacote da Sede: não é conflito.
                    row.status = SyncInboxStatus.PENDING_DEPENDENCY.value
                    break

                if row.status == SyncInboxStatus.CONFLICT.value:
                    conflict = self.session.get(SyncConflictModel, row.conflict_id)
                    if conflict is not None and conflict.status == SyncConflictStatus.OPEN.value:
                        self._refresh_local_side(conflict, head)
                    break

                # Caso 3: Divergência concorrente -> registra conflito par-a-par (sem sobrescrever local)
                conflict_id = str(uuid.uuid4())
                local_payload_json = self._current_entity_canonical_payload_json(row.entity_type, row.entity_id)
                conflict = SyncConflictModel(
                    conflict_id=conflict_id,
                    sync_generation_id=gen_id,
                    entity_type=row.entity_type,
                    entity_id=row.entity_id,
                    predecessor_l_kind=head.revision_kind,
                    predecessor_l_origin_device_id=head.origin_device_id,
                    predecessor_l_event_id=head.event_id,
                    predecessor_l_sequence=head.sequence,
                    predecessor_l_entity_version=head.entity_version,
                    predecessor_l_state_hash=head.state_hash,
                    predecessor_l_payload_json=local_payload_json,
                    predecessor_r_kind=RevisionKind.EVENT.value,
                    predecessor_r_origin_device_id=row.origin_device_id,
                    predecessor_r_event_id=row.event_id,
                    predecessor_r_sequence=row.sequence,
                    predecessor_r_entity_version=row.new_version,
                    predecessor_r_state_hash=row.new_state_hash,
                    predecessor_r_payload_json=row.payload_json,
                    status=SyncConflictStatus.OPEN.value,
                    detected_at_utc=now,
                    resolved_by_event_id=None,
                    resolved_at_utc=None,
                    resolution_strategy=None,
                )
                self.session.add(conflict)
                row.status = SyncInboxStatus.CONFLICT.value
                row.conflict_id = conflict_id
                conflict_count += 1
                break

            origin_state.updated_at_utc = now
            self.session.flush()
            align_receiving_stock(self.session)
            self.session.commit()
            return ReconciliationSummary(
                origin_device_id=origin_device_id,
                applied_count=applied_count,
                conflict_count=conflict_count,
                last_applied_contiguous_sequence=origin_state.last_applied_contiguous_sequence,
                rejected_count=rejected_count,
            )
        except Exception:
            self.session.rollback()
            raise

    def follow_hub(self, view: SyncHubViewV1 | None, *, peer_id: str) -> int:
        """Segue a versão que ficou valendo na Sede; devolve quantos registros mudaram de conteúdo aqui.

        Só quando a Sede já tinha decidido sobre cada lançamento do registro que há aqui, inclusive os
        próprios, e nenhum espera nesta estação. Fora disso, vale o próximo pacote dela, que repete a lista.
        """
        if view is None or peer_id == config.sync.device_id or peer_id != self._hub_device_id():
            return 0
        LocalSyncMutationCoordinator(self.session).acquire_begin_immediate()
        try:
            gen_id = self._require_active_generation_id()
            now, changed = datetime.now(UTC), 0
            different = [
                (entity_type, entity_id, decided)
                for entity_type, entity_id, event_id in self.session.execute(select(
                    SyncEntityHeadModel.entity_type, SyncEntityHeadModel.entity_id, SyncEntityHeadModel.event_id,
                ).where(SyncEntityHeadModel.sync_generation_id == gen_id))
                if (decided := view.records.get(view.key(entity_type, entity_id))) and decided[0] != event_id
            ]
            for entity_type, entity_id, decided in different:
                head = self.session.get(SyncEntityHeadModel, (gen_id, entity_type, entity_id))
                known = [row for model in (SyncEventModel, SyncInboxEventModel) for row in self.session.scalars(
                    select(model).where(model.sync_generation_id == gen_id, model.entity_type == entity_type,
                                        model.entity_id == entity_id))]
                if not {row.event_id for row in known} <= set(decided) or any(
                    row.status in WAITING_STATUSES for row in known if isinstance(row, SyncInboxEventModel)
                ):
                    continue
                target = next((row for row in known if row.event_id == decided[0]), None)
                if target is not None:
                    changed += self._follow_hub_version(target, head, now)
            align_receiving_stock(self.session)
            self.session.commit()
            return changed
        except Exception:
            self.session.rollback()
            raise

    def _follow_hub_version(self, target: SyncEventModel | SyncInboxEventModel, head: SyncEntityHeadModel,
                            now: datetime) -> bool:
        """Troca a versão daqui pela da Sede, com auditoria. Diz se o conteúdo mudou."""
        payload = json.loads(target.payload_json)
        received = isinstance(target, SyncInboxEventModel)
        if (head.entity_version, head.state_hash) == (target.new_version, target.new_state_hash) or (
            target.entity_type == "InventoryMovement" and payload.get("receiving_id")
        ):
            return False  # a mesma versão; ou acertada pela entrega (``align_receiving_stock``)
        if received and target.status == SyncInboxStatus.REJECTED.value:
            logger.warning("A versão da Sede de %s %s foi recusada aqui (%s): o registro continua diferente.",
                           target.entity_type, target.entity_id, target.rejection_code)
            return False
        before = json.loads(self._current_entity_canonical_payload_json(head.entity_type, head.entity_id))
        try:
            with self.session.begin_nested():
                applied = self._apply_payload_to_orm(
                    entity_type=target.entity_type, entity_id=target.entity_id, payload=payload,
                    device_id=target.origin_device_id, now=now, resolution=True, strict_steps=False,
                )
                require_canonical_storage(target.entity_type, applied, payload, target.new_state_hash)
        except (ValidationError, DecimalException, ValueError, TypeError, IntegrityError, StatementError) as exc:
            logger.warning("A versão da Sede de %s %s não entrou aqui: %s", target.entity_type, target.entity_id,
                           type(exc).__name__)
            return False
        previous = (head.event_id, head.entity_version)
        head.revision_kind = RevisionKind.EVENT.value
        head.origin_device_id, head.event_id, head.sequence = target.origin_device_id, target.event_id, target.sequence
        head.entity_version, head.state_hash, head.updated_at_utc = target.new_version, target.new_state_hash, now
        if received:
            target.status, target.applied_at_utc = SyncInboxStatus.APPLIED.value, now
        signed_in = SessionContext.is_authenticated()
        AuditRepository(self.session).log(
            action=AuditAction.UPDATE, entity_name=target.entity_type, entity_id=target.entity_id,
            user=SessionContext.get_current_username() if signed_in else "SYSTEM",
            user_id=SessionContext.get_current_user_id() if signed_in else None,
            details={
                "source": "sync_hub_version_followed", "event_id": target.event_id,
                "previous_event_id": previous[0], "previous_version": previous[1], "version": target.new_version,
            },
            session=self.session,
        )
        self.session.flush()
        return state_content(before) != state_content(payload)

    def reconcile_pending_origins(
        self,
        *,
        exclude_origin_device_id: str | None = None,
        max_passes: int = 10,
    ) -> list[ReconciliationSummary]:
        """Reavalia origens com eventos em PENDING_DEPENDENCY enquanto houver progresso entre lotes."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        gen_id = self._require_active_generation_id()
        summaries: list[ReconciliationSummary] = []

        for pass_idx in range(max(1, max_passes)):
            stmt = (
                select(SyncInboxEventModel.origin_device_id)
                .join(
                    SyncOriginStateModel,
                    (SyncOriginStateModel.sync_generation_id == SyncInboxEventModel.sync_generation_id)
                    & (SyncOriginStateModel.origin_device_id == SyncInboxEventModel.origin_device_id),
                )
                .where(
                    SyncInboxEventModel.sync_generation_id == gen_id,
                    SyncInboxEventModel.status.in_(
                        (SyncInboxStatus.PENDING_DEPENDENCY.value, SyncInboxStatus.CONFLICT.value)
                    ),
                    SyncOriginStateModel.status == SyncOriginStreamStatus.ACTIVE.value,
                )
                .distinct()
                .order_by(SyncInboxEventModel.origin_device_id.asc())
            )
            try:
                pending_origins = list(self.session.execute(stmt).scalars().all())
            except OperationalError as exc:
                if not is_sqlite_contention(exc):
                    raise
                self.session.rollback()
                summaries.append(ReconciliationSummary(
                    origin_device_id="",
                    applied_count=0,
                    conflict_count=0,
                    last_applied_contiguous_sequence=0,
                    resumed=False,
                    resume_deferred_reason=SQLITE_RESUME_DEFERRED,
                ))
                break
            if not pending_origins:
                break

            made_progress = False
            maintenance_interrupted = False
            for origin_id in pending_origins:
                if pass_idx == 0 and exclude_origin_device_id and origin_id == exclude_origin_device_id:
                    continue
                try:
                    summary = self.reconcile_origin_stream(origin_id)
                except SyncCausalError:
                    # Isola suspensão concorrente ou falha causal de origem alheia sem interromper o lote atual
                    continue
                except (DatabaseUnderMaintenanceError, OperationalError) as exc:
                    if isinstance(exc, OperationalError):
                        if not is_sqlite_contention(exc):
                            raise
                        self.session.rollback()
                    reason = SQLITE_RESUME_DEFERRED if isinstance(exc, OperationalError) else str(exc)
                    # Isola manutenção concorrente na retomada best-effort sem mascarar commit/ACK já concluídos
                    summaries.append(
                        ReconciliationSummary(
                            origin_device_id=origin_id,
                            applied_count=0,
                            conflict_count=0,
                            last_applied_contiguous_sequence=0,
                            rejected_count=0,
                            resumed=False,
                            resume_deferred_reason=reason,
                        )
                    )
                    maintenance_interrupted = True
                    break
                summaries.append(summary)
                if summary.applied_count > 0 or summary.rejected_count > 0:
                    made_progress = True

            if maintenance_interrupted or not made_progress:
                break

        return summaries

    def inactive_pending_origins(self) -> list[str]:
        """Origens com pendências que a reaplicação não alcança, por não estarem ativas (Inc 215)."""
        gen_id = self._require_active_generation_id()
        return list(self.session.execute(
            select(SyncInboxEventModel.origin_device_id)
            .join(
                SyncOriginStateModel,
                (SyncOriginStateModel.sync_generation_id == SyncInboxEventModel.sync_generation_id)
                & (SyncOriginStateModel.origin_device_id == SyncInboxEventModel.origin_device_id),
            )
            .where(
                SyncInboxEventModel.sync_generation_id == gen_id,
                SyncInboxEventModel.status == SyncInboxStatus.PENDING_DEPENDENCY.value,
                SyncOriginStateModel.status != SyncOriginStreamStatus.ACTIVE.value,
            )
            .distinct()
            .order_by(SyncInboxEventModel.origin_device_id.asc())
        ).scalars().all())

    def _reject_forbidden_in_stream(self, row: SyncInboxEventModel, origin_state: SyncOriginStateModel) -> None:
        """Recusa com auditoria um registro de tipo que nunca é sincronizado e avança a origem (Inc 214)."""
        authenticated = SessionContext.is_authenticated()
        row.status = SyncInboxStatus.REJECTED.value
        row.rejection_code = FORBIDDEN_ENTITY_TYPE
        row.rejection_reason = f"Tipo de registro que não é sincronizado entre estações: {row.entity_type}."
        origin_state.last_applied_contiguous_sequence = row.sequence
        AuditRepository(self.session).log(
            action=AuditAction.UPDATE,
            entity_name="SyncInboxEvent",
            entity_id=row.event_id,
            user=SessionContext.get_current_username() if authenticated else "SYSTEM",
            user_id=SessionContext.get_current_user_id() if authenticated else None,
            details={
                "source": "sync_remote_rejected_forbidden",
                "event_id": row.event_id,
                "origin_device_id": row.origin_device_id,
                "sequence": row.sequence,
                "entity_type": row.entity_type,
                "entity_id": row.entity_id,
                "operation": row.operation,
                "rejection_code": row.rejection_code,
            },
            session=self.session,
        )
        self.session.flush()

    def reject_pending_dependency_event(
        self,
        event_id: str,
        *,
        reason: str,
    ) -> ReconciliationSummary:
        """Descarta explicitamente e com auditoria um evento em PENDING_DEPENDENCY irrecuperável."""
        SessionContext.require_permission(Permission.SYNC_RESOLVE_CONFLICT)
        if not reason or not reason.strip():
            raise ValidationError("Motivo explícito obrigatório para descartar evento pendente.")

        coordinator = LocalSyncMutationCoordinator(self.session)
        coordinator.acquire_begin_immediate()
        try:
            gen_id = self._require_active_generation_id()
            row = self.session.execute(
                select(SyncInboxEventModel).where(
                    SyncInboxEventModel.sync_generation_id == gen_id,
                    SyncInboxEventModel.event_id == event_id,
                )
            ).scalar_one_or_none()
            if row is None:
                raise EntityNotFoundError(f"Evento de inbox '{event_id}' não encontrado na geração ativa.")
            if row.status != SyncInboxStatus.PENDING_DEPENDENCY.value:
                raise SyncCausalError(
                    f"Evento '{event_id}' não está em PENDING_DEPENDENCY (status atual: {row.status})."
                )
            if awaits_station_update(row.entity_type, row.rejection_code):
                # Inc 213/214: descartar perderia o registro para sempre e liberaria os seguintes sem
                # ele, inclusive logo depois de atualizar, antes de "Tentar aplicar de novo".
                raise ValidationError(
                    "Este registro veio de uma versão mais nova do Nexotiva e não pode ser descartado. "
                    "Atualize esta estação e use \"Tentar aplicar de novo\"."
                )

            origin_state = self.session.execute(
                select(SyncOriginStateModel).where(
                    SyncOriginStateModel.sync_generation_id == gen_id,
                    SyncOriginStateModel.origin_device_id == row.origin_device_id,
                )
            ).scalar_one_or_none()
            if origin_state is None:
                raise SyncCausalError(f"Estado de origem ausente para '{row.origin_device_id}'.")

            now = datetime.now(UTC)
            row.status = SyncInboxStatus.REJECTED.value
            row.rejection_code = "DEPENDENCY_UNRESOLVABLE"
            row.rejection_reason = reason.strip()[:1000]
            self._advance_applied_watermark(origin_state)
            origin_state.updated_at_utc = now

            operator = (
                SessionContext.get_current_username()
                if SessionContext.is_authenticated()
                else "SYSTEM"
            )
            operator_id = (
                SessionContext.get_current_user_id()
                if SessionContext.is_authenticated()
                else None
            )
            AuditRepository(self.session).log(
                action=AuditAction.UPDATE,
                entity_name="SyncInboxEvent",
                entity_id=row.event_id,
                user=operator,
                user_id=operator_id,
                details={
                    "source": "sync_pending_dependency_explicit_reject",
                    "event_id": row.event_id,
                    "origin_device_id": row.origin_device_id,
                    "sequence": row.sequence,
                    "rejection_code": row.rejection_code,
                    "rejection_reason": row.rejection_reason,
                },
                session=self.session,
            )
            origin_id = row.origin_device_id
            origin_status = origin_state.status
            watermark = origin_state.last_applied_contiguous_sequence
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

        # Se a origem não estiver ACTIVE, o descarte já foi gravado e auditado;
        # a retomada causal aguarda a reativação da origem.
        if origin_status != SyncOriginStreamStatus.ACTIVE.value:
            return ReconciliationSummary(
                origin_device_id=origin_id,
                applied_count=0,
                conflict_count=0,
                last_applied_contiguous_sequence=watermark,
                rejected_count=1,
                resumed=False,
                resume_deferred_reason=(
                    f"Origem '{origin_id}' está em estado {origin_status}; "
                    "o descarte foi gravado e a retomada aguarda reativação."
                ),
            )

        # Retoma automaticamente eventos válidos seguintes da mesma origem (best-effort pós-commit)
        try:
            return self.reconcile_origin_stream(origin_id)
        except (SyncCausalError, DatabaseUnderMaintenanceError, OperationalError) as exc:
            if isinstance(exc, OperationalError):
                if not is_sqlite_contention(exc):
                    raise
                self.session.rollback()
            reason = SQLITE_RESUME_DEFERRED if isinstance(exc, OperationalError) else str(exc)
            return ReconciliationSummary(
                origin_device_id=origin_id,
                applied_count=0,
                conflict_count=0,
                last_applied_contiguous_sequence=watermark,
                rejected_count=1,
                resumed=False,
                resume_deferred_reason=reason,
            )

    def list_open_conflicts(self) -> list[SyncConflictModel]:
        """Lista conflitos em aberto (status = OPEN) na geração ativa."""
        # A-N09 (Inc 186): guarda própria, a mesma da tela de sincronização.
        SessionContext.require_any_permission(
            Permission.SYNC_EXECUTE, Permission.SYNC_RESOLVE_CONFLICT, Permission.SYNC_MANAGE_DEVICE
        )
        meta = self.session.get(SyncDatasetMetadataModel, 1)
        if meta is None or not meta.current_generation_id:
            return []
        gen_id = meta.current_generation_id
        stmt = (
            select(SyncConflictModel)
            .where(
                SyncConflictModel.sync_generation_id == gen_id,
                SyncConflictModel.status == SyncConflictStatus.OPEN.value,
            )
            .order_by(SyncConflictModel.detected_at_utc.asc())
        )
        return list(self.session.execute(stmt).scalars().all())

    def resolve_conflict(
        self,
        conflict_id: str,
        strategy: SyncResolutionStrategy,
        *,
        merged_payload: dict[str, Any] | None = None,
        local_device_id: str | None = None,
    ) -> SyncConflictModel:
        """Resolve conflito OPEN emitindo RESOLUTION_UPDATE determinístico e atualizando head + auditoria."""
        SessionContext.require_permission(Permission.SYNC_RESOLVE_CONFLICT)
        coordinator = LocalSyncMutationCoordinator(self.session)
        coordinator.acquire_begin_immediate()
        try:
            gen_id = self._require_active_generation_id()
            conflict = self.session.execute(
                select(SyncConflictModel).where(
                    SyncConflictModel.conflict_id == conflict_id,
                    SyncConflictModel.sync_generation_id == gen_id,
                )
            ).scalar_one_or_none()
            if conflict is None:
                raise EntityNotFoundError(f"Conflito '{conflict_id}' não encontrado na geração ativa.")
            if conflict.status != SyncConflictStatus.OPEN.value:
                raise SyncCausalError(f"Conflito '{conflict_id}' já foi resolvido (status: {conflict.status}).")

            head = self.session.execute(
                select(SyncEntityHeadModel).where(
                    SyncEntityHeadModel.sync_generation_id == gen_id,
                    SyncEntityHeadModel.entity_type == conflict.entity_type,
                    SyncEntityHeadModel.entity_id == conflict.entity_id,
                )
            ).scalar_one_or_none()
            if head is None:
                raise SyncCausalError(
                    f"Cabeçote causal ausente para {conflict.entity_type}/{conflict.entity_id} na resolução."
                )

            self._refresh_local_side(conflict, head)
            if conflict.entity_type == "Sale":
                local = json.loads(conflict.predecessor_l_payload_json)
                remote = json.loads(conflict.predecessor_r_payload_json)
                if local.get("last_payment_id") != remote.get("last_payment_id"):
                    # Descartar a venda não descarta a entrada de caixa que vem depois no lote.
                    raise ValidationError(
                        "Há baixas diferentes para esta venda. Confira os comprovantes nas duas "
                        "estações antes de reconciliar o caixa. A escolha automática foi bloqueada."
                    )

            if conflict.entity_type == "Receiving":
                if strategy == SyncResolutionStrategy.MANUAL_MERGE:
                    raise ValidationError("Escolha uma das decisões completas para resolver o recebimento.")
                local = json.loads(conflict.predecessor_l_payload_json)
                remote = json.loads(conflict.predecessor_r_payload_json)
                discarded = remote if strategy == SyncResolutionStrategy.KEEP_LOCAL else local
                chosen = local if strategy == SyncResolutionStrategy.KEEP_LOCAL else remote
                if discarded.get("status") == ReceivingStatus.REVERSED and chosen.get("status") != ReceivingStatus.REVERSED:
                    raise ValidationError("Preserve o estorno da entrega ao resolver o conflito.")

            if strategy == SyncResolutionStrategy.KEEP_LOCAL:
                chosen_raw = json.loads(conflict.predecessor_l_payload_json)
            elif strategy == SyncResolutionStrategy.KEEP_REMOTE:
                chosen_raw = json.loads(conflict.predecessor_r_payload_json)
            elif strategy == SyncResolutionStrategy.MANUAL_MERGE:
                if not isinstance(merged_payload, dict) or not merged_payload:
                    raise ValidationError("Estratégia MANUAL_MERGE requer merged_payload não vazio.")
                chosen_raw = dict(merged_payload)
            else:
                raise ValidationError(f"Estratégia de resolução desconhecida: {strategy}")

            now = datetime.now(UTC)
            dev_id = local_device_id or config.sync.device_id
            resulting_version = (
                max(
                    head.entity_version,
                    conflict.predecessor_l_entity_version,
                    conflict.predecessor_r_entity_version,
                )
                + 1
            )
            chosen_raw["id"] = conflict.entity_id
            chosen_raw["version"] = resulting_version

            # Materializa estado vencedor na tabela de negócio e recalcula projeção/hash canônicos
            try:
                inst = self._apply_payload_to_orm(
                    entity_type=conflict.entity_type,
                    entity_id=conflict.entity_id,
                    payload=chosen_raw,
                    device_id=dev_id,
                    now=now,
                    resolution=True,
                )
            except IntegrityError as exc:
                raise ValidationError(
                    "Esta versão não pode entrar aqui: outro registro já usa o mesmo código, ou falta um "
                    "registro que ela cita. Nada foi alterado. Mantenha o estado local ou corrija o outro "
                    "registro antes de decidir."
                ) from exc
            canonical_payload = project_sync_payload(conflict.entity_type, extract_entity_dict(inst))
            resulting_state_hash = hashlib.sha256(jcs_canonical_bytes(canonical_payload)).hexdigest()

            pred_l = RevisionRefV1(
                revision_kind=RevisionKind(conflict.predecessor_l_kind),
                sync_generation_id=gen_id,
                origin_device_id=conflict.predecessor_l_origin_device_id,
                event_id=conflict.predecessor_l_event_id,
                sequence=conflict.predecessor_l_sequence,
                entity_version=conflict.predecessor_l_entity_version,
                state_hash=conflict.predecessor_l_state_hash,
            )
            pred_r = RevisionRefV1(
                revision_kind=RevisionKind(conflict.predecessor_r_kind),
                sync_generation_id=gen_id,
                origin_device_id=conflict.predecessor_r_origin_device_id,
                event_id=conflict.predecessor_r_event_id,
                sequence=conflict.predecessor_r_sequence,
                entity_version=conflict.predecessor_r_entity_version,
                state_hash=conflict.predecessor_r_state_hash,
            )
            res_meta = ResolutionMetadataV1.create(
                conflict_id=conflict.conflict_id,
                resolution_strategy=strategy,
                predecessors=[pred_l, pred_r],
                resulting_entity_version=resulting_version,
                resulting_state_hash=resulting_state_hash,
            )

            sync_repo = SyncEventRepository(self.session)
            res_event = sync_repo.record_event(
                entity_type=conflict.entity_type,
                entity_id=conflict.entity_id,
                operation=SyncOperation.RESOLUTION_UPDATE,
                base_version=head.entity_version,
                new_version=resulting_version,
                raw_payload=canonical_payload,
                source_device_id=dev_id,
                created_at_utc=now,
                session=self.session,
                sync_generation_id=gen_id,
                base_state_hash=head.state_hash,
                new_state_hash=resulting_state_hash,
                resolution_metadata_json=res_meta.canonical_json(),
            )

            # Atualiza cabeçote causal
            head.revision_kind = RevisionKind.EVENT.value
            head.origin_device_id = dev_id
            head.event_id = res_event.event_id
            head.sequence = res_event.sequence
            head.entity_version = resulting_version
            head.state_hash = resulting_state_hash
            head.updated_at_utc = now

            # Fecha conflito
            conflict.status = SyncConflictStatus.RESOLVED.value
            conflict.resolved_by_event_id = res_event.event_id
            conflict.resolved_at_utc = now
            conflict.resolution_strategy = strategy.value

            # Marca eventos da inbox vinculados como SUPERSEDED e tenta avançar marca d'água da origem
            inbox_rows = self.session.execute(
                select(SyncInboxEventModel).where(SyncInboxEventModel.conflict_id == conflict.conflict_id)
            ).scalars().all()
            affected_origins: set[str] = set()
            for row in inbox_rows:
                row.status = SyncInboxStatus.SUPERSEDED.value
                row.resolution_event_id = res_event.event_id
                affected_origins.add(row.origin_device_id)

            self.session.flush()
            own_state = self.session.execute(
                select(SyncOriginStateModel).where(
                    SyncOriginStateModel.sync_generation_id == gen_id,
                    SyncOriginStateModel.origin_device_id == dev_id,
                )
            ).scalar_one_or_none()
            if own_state is not None:
                include_resolutions_in_frontier(self.session, own_state, res_event.sequence)
                own_state.updated_at_utc = now
            for orig in affected_origins:
                origin_state = self.session.execute(
                    select(SyncOriginStateModel).where(
                        SyncOriginStateModel.sync_generation_id == gen_id,
                        SyncOriginStateModel.origin_device_id == orig,
                    )
                ).scalar_one_or_none()
                if origin_state is not None:
                    self._advance_applied_watermark(origin_state)
                    origin_state.updated_at_utc = now

            if conflict.entity_type == "Receiving":
                self.session.flush()
                align_receiving_stock(self.session, [conflict.entity_id])

            # Trilha de auditoria transacional
            log_sync_write(
                self.session,
                entity_name="SyncConflict",
                entity_id=conflict.conflict_id,
                action=AuditAction.UPDATE,
                details={
                    "strategy": strategy.value,
                    "target_entity_type": conflict.entity_type,
                    "target_entity_id": conflict.entity_id,
                    "resolution_event_id": res_event.event_id,
                    "resulting_version": resulting_version,
                },
            )

            self.session.commit()
            return conflict
        except Exception:
            self.session.rollback()
            raise
