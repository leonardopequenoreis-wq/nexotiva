# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Produto de verdade para os ensaios: entrega aceita e, quando preciso, liberada para venda."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

from coopera.application.dtos import CustodyAuthorizationCreateDTO
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO


def delivered(svcs, member_id: str, product_id: str, quantity, day: date) -> str:
    """Entrega aceita por inteiro; devolve o identificador dela."""
    service = svcs.receiving_service
    row = service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()), receipt_id=str(uuid4()), member_id=member_id,
            origin_id=service.create_origin(member_id, f"Lote {uuid4().hex[:6]}").id, product_id=product_id,
            unit="kg", occurred_on=day, measurement_mode="DIRECT", measured_quantity=Decimal(quantity),
            notes="Entrega de ensaio lançada depois",
        )
    )
    service.confirm(ReceivingDecisionDTO(row.id, str(uuid4()), row.version, Decimal(quantity)))
    return row.id


def released(svcs, member_id: str, product_id: str, quantity, day: date):
    """Entrega aceita e liberada por inteiro; devolve a liberação."""
    receiving_id = delivered(svcs, member_id, product_id, quantity, day)
    return svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=str(uuid4()), member_id=member_id, product_id=product_id, receiving_id=receiving_id,
            quantity=Decimal(quantity), unit="kg", authorization_date=day, document_reference="Termo sintético",
        )
    )
