# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Contrato de proposta de recebimento e devolutiva de conferência."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from coopera.domain.exceptions import ValidationError
from coopera.domain.receiving import ReceivingStatus, net_quantity

_SCHEMA_VERSION = 1
_QUANTITY = re.compile(r"[0-9]{1,9}\.[0-9]{3}")


def receiving_uuid(value: object) -> str:
    try:
        if isinstance(value, str) and UUID(value).version == 4 and str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise ValidationError("Informe um identificador UUID v4 canônico.")


def receiving_text(value: object, label: str, limit: int, *, required: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValidationError(
            f"{label} deve ter até {limit} caracteres, sem caracteres de controle."
        )
    result = value.strip()
    if required and not result:
        raise ValidationError(f"Informe {label.lower()}.")
    return result


@dataclass(frozen=True)
class OriginDTO:
    id: str
    member_id: str
    description: str


@dataclass(frozen=True)
class ReceivingProposalDTO:
    command_id: str
    receipt_id: str
    member_id: str
    origin_id: str
    product_id: str
    unit: str
    measurement_mode: str
    occurred_on: date
    gross_quantity: Decimal | None = None
    tare_quantity: Decimal | None = None
    measured_quantity: Decimal | None = None
    notes: str = ""
    previous_receipt_id: str | None = None


@dataclass(frozen=True)
class ReceivingDecisionDTO:
    receipt_id: str
    command_id: str
    expected_version: int
    accepted_quantity: Decimal
    reason: str = ""


@dataclass(frozen=True)
class ReceivingDTO:
    id: str
    status: ReceivingStatus
    version: int
    occurred_on: date
    member_id: str
    member_name: str
    origin_description: str
    product_name: str
    unit: str
    net_quantity: Decimal
    accepted_quantity: Decimal | None
    decision_by: str | None
    decision_at: datetime | None
    decision_reason: str | None
    reversed_by: str | None
    reversed_at: datetime | None
    reversal_reason: str | None
    gross_quantity: Decimal | None = None
    tare_quantity: Decimal | None = None
    notes: str = ""
    has_conflict: bool = False
    previous_receipt_id: str | None = None
    recorded_at: datetime | None = None
    collected_by_id: str = ""
    has_correction_conflict: bool = False
    released_quantity: Decimal = Decimal("0.000")
    product_id: str = ""

    @property
    def requires_review(self) -> bool:
        return self.has_conflict or self.has_correction_conflict

    @property
    def rejected_quantity(self) -> Decimal | None:
        return (
            None if self.accepted_quantity is None else self.net_quantity - self.accepted_quantity
        )

    @property
    def custody_balance(self) -> Decimal:
        """Aceito menos o que já foi liberado para venda desta entrega (``domain/custody.py``)."""
        if not self.requires_review and self.status in (
            ReceivingStatus.ACCEPTED,
            ReceivingStatus.PARTIALLY_ACCEPTED,
        ):
            return (self.accepted_quantity or Decimal("0.000")) - self.released_quantity
        return Decimal("0.000")

    @property
    def lot_id(self) -> str | None:
        return self.id if self.accepted_quantity else None


@dataclass(frozen=True)
class CustodyPositionDTO:
    """Saldo em custódia de um cooperado, por produto, unidade e origem.

    Fórmula: quantity = accepted - released. accepted soma o aceito das entregas sem conflito aberto
    (recusadas e estornadas não entram) e released, o que delas já foi liberado para venda.
    Unidades diferentes nunca são somadas na mesma linha.
    """

    product_id: str
    product_name: str
    unit: str
    member_id: str
    member_name: str
    origin_id: str
    origin_description: str
    deliveries: int
    quantity: Decimal
    first_on: date
    last_on: date
    conflicts: int = 0
    accepted: Decimal = Decimal("0.000")
    released: Decimal = Decimal("0.000")


@dataclass(frozen=True)
class CustodyProductTotalDTO:
    product_id: str
    product_name: str
    unit: str
    deliveries: int
    quantity: Decimal
    accepted: Decimal = Decimal("0.000")
    released: Decimal = Decimal("0.000")


@dataclass(frozen=True)
class CustodyDifferenceDTO:
    """Produto em que a soma dos cooperados não bate com a custódia do estoque."""

    product_name: str
    unit: str
    members_quantity: Decimal
    stock_quantity: Decimal


def _read_quantity(payload: dict[str, object], key: str) -> Decimal | None:
    if key not in payload:
        return None
    value = payload[key]
    if not isinstance(value, str) or not _QUANTITY.fullmatch(value):
        raise ValidationError(f"{key} deve ser uma quantidade em texto com três casas decimais.")
    return Decimal(value)


def parse_receiving_proposal(payload: dict[str, object]) -> ReceivingProposalDTO:
    if (
        type(payload.get("schema_version")) is not int
        or payload["schema_version"] != _SCHEMA_VERSION
    ):
        raise ValidationError("A versão da proposta de recebimento não é compatível.")
    required = {
        "command_id",
        "receipt_id",
        "member_id",
        "origin_id",
        "product_id",
        "unit",
        "measurement_mode",
        "occurred_on",
        "schema_version",
    }
    optional = {
        "gross_quantity",
        "tare_quantity",
        "measured_quantity",
        "notes",
        "previous_receipt_id",
    }
    if not required <= payload.keys() or payload.keys() - (required | optional):
        raise ValidationError("Os campos da proposta de recebimento são inválidos.")
    day = payload["occurred_on"]
    try:
        if not isinstance(day, str) or (occurred_on := date.fromisoformat(day)).isoformat() != day:
            raise ValueError
    except ValueError as exc:
        raise ValidationError("Informe a data da entrega no formato AAAA-MM-DD.") from exc

    proposal = ReceivingProposalDTO(
        command_id=receiving_uuid(payload["command_id"]),
        receipt_id=receiving_uuid(payload["receipt_id"]),
        member_id=receiving_uuid(payload["member_id"]),
        origin_id=receiving_uuid(payload["origin_id"]),
        product_id=receiving_uuid(payload["product_id"]),
        unit=receiving_text(payload["unit"], "Unidade", 30, required=True),
        measurement_mode=receiving_text(payload["measurement_mode"], "Medição", 8, required=True),
        occurred_on=occurred_on,
        gross_quantity=_read_quantity(payload, "gross_quantity"),
        tare_quantity=_read_quantity(payload, "tare_quantity"),
        measured_quantity=_read_quantity(payload, "measured_quantity"),
        notes=receiving_text(payload.get("notes", ""), "Observação", 500),
        previous_receipt_id=receiving_uuid(payload["previous_receipt_id"])
        if "previous_receipt_id" in payload
        else None,
    )
    net_quantity(
        proposal.measurement_mode,
        proposal.gross_quantity,
        proposal.tare_quantity,
        proposal.measured_quantity,
    )
    return proposal


def serialize_receiving_decision(dto: ReceivingDTO) -> dict[str, object]:
    return {
        "schema_version": _SCHEMA_VERSION,
        "receipt_id": dto.id,
        "previous_receipt_id": dto.previous_receipt_id,
        "version": dto.version,
        "status": dto.status.value,
        "requires_review": dto.requires_review,
        "unit": dto.unit,
        "net_quantity": f"{dto.net_quantity:.3f}",
        "accepted_quantity": None
        if dto.accepted_quantity is None
        else f"{dto.accepted_quantity:.3f}",
        "rejected_quantity": None
        if dto.rejected_quantity is None
        else f"{dto.rejected_quantity:.3f}",
        "reason": dto.reversal_reason
        if dto.status == ReceivingStatus.REVERSED
        else dto.decision_reason,
        "lot_id": dto.lot_id,
    }
