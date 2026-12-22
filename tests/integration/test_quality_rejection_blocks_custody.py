# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A06 (Inc 122): lote com laudo de qualidade reprovado não é liberado da custódia para venda.

Regra aprovada pelo responsável pelo produto ("Fazer A06 (laudo)", 9/12/2026): o veredito
REJECTED bloqueia a autorização comercial de custódia do recebimento até uma decisão explícita
(revisão do veredito no laudo, que fica na auditoria). Vale o laudo mais recente de cada lote.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    AuditLogFilterDTO,
    CustodyAuthorizationCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    QualityInspectionCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import CustodyAuthorizationStatus, QualityVerdict, UserRole


def _admin():
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username="admin.a06", full_name="Administrador A06", role=UserRole.ADMINISTRADOR)
    )


def _receive(svcs, member, product, qty="50.000", day=1):
    origin = svcs.receiving_service.create_origin(member.id, f"Origem {uuid4().hex[:6]}")
    rid = str(uuid4())
    prop = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid,
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            occurred_on=date(2026, 12, day),
            measurement_mode="DIRECT",
            measured_quantity=Decimal(qty),
        )
    )
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid,
            command_id=str(uuid4()),
            expected_version=prop.version,
            accepted_quantity=Decimal(qty),
            reason="",
        )
    )
    return rid


def _setup():
    _admin()
    svcs = build_application_services()
    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtora A06"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Cacau A06", default_unit="kg", category="Agrofloresta")
    )
    return svcs, member, product


def _inspect(svcs, product, verdict, *, receiving_id=None, member_id=None, day=2):
    return svcs.quality_inspection_service.record_inspection(
        QualityInspectionCreateDTO(
            product_id=product.id,
            inspection_date=date(2026, 12, day),
            verdict=verdict.value,
            receiving_id=receiving_id,
            member_id=member_id,
            inspector_name="Técnica A06",
        )
    )


def _authorize(svcs, member, product, qty="10.000", receiving_id=None):
    return svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=f"a06-{uuid4()}",
            member_id=member.id,
            product_id=product.id,
            receiving_id=receiving_id,
            quantity=Decimal(qty),
            authorization_date=date(2026, 12, 3),
            document_reference="Termo A06",
        )
    )


def test_rejected_lot_cannot_be_released_with_or_without_receiving(db_session):
    svcs, member, product = _setup()
    rid = _receive(svcs, member, product)
    _inspect(svcs, product, QualityVerdict.REJECTED, receiving_id=rid)

    with pytest.raises(ValidationError, match="reprovado"):
        _authorize(svcs, member, product, receiving_id=rid)
    with pytest.raises(ValidationError, match="reprovado"):
        _authorize(svcs, member, product)
    assert svcs.custody_authorization_service.list_authorizations(member_id=member.id) == []


def test_member_level_rejection_blocks_release_without_receiving(db_session):
    svcs, member, product = _setup()
    _receive(svcs, member, product)
    _inspect(svcs, product, QualityVerdict.REJECTED, member_id=member.id)
    with pytest.raises(ValidationError, match="reprovado"):
        _authorize(svcs, member, product)


def test_explicit_verdict_review_releases_the_lot_and_is_audited(db_session):
    svcs, member, product = _setup()
    rid = _receive(svcs, member, product)
    inspection = _inspect(svcs, product, QualityVerdict.REJECTED, receiving_id=rid)
    with pytest.raises(ValidationError):
        _authorize(svcs, member, product, receiving_id=rid)

    svcs.quality_inspection_service.update_verdict(
        inspection.id, QualityVerdict.CONDITIONAL, notes="Reclassificado após nova amostra"
    )
    auth = _authorize(svcs, member, product, receiving_id=rid)
    assert auth.status == CustodyAuthorizationStatus.ACTIVE
    logs = svcs.audit_service.query_logs(AuditLogFilterDTO(entity_name="QualityInspection", limit=50))
    assert any(log.entity_id == inspection.id and "CONDITIONAL" in (log.details_json or "") for log in logs)


def test_latest_inspection_of_the_lot_decides(db_session):
    svcs, member, product = _setup()
    rid = _receive(svcs, member, product)
    _inspect(svcs, product, QualityVerdict.REJECTED, receiving_id=rid, day=2)
    _inspect(svcs, product, QualityVerdict.APPROVED, receiving_id=rid, day=3)
    assert _authorize(svcs, member, product, receiving_id=rid).status == CustodyAuthorizationStatus.ACTIVE
    assert _authorize(svcs, member, product).status == CustodyAuthorizationStatus.ACTIVE


def test_rejection_of_one_lot_does_not_block_a_clean_lot(db_session):
    svcs, member, product = _setup()
    bad = _receive(svcs, member, product, day=1)
    good = _receive(svcs, member, product, day=2)
    _inspect(svcs, product, QualityVerdict.REJECTED, receiving_id=bad)
    _inspect(svcs, product, QualityVerdict.APPROVED, receiving_id=good)

    assert _authorize(svcs, member, product, receiving_id=good).status == CustodyAuthorizationStatus.ACTIVE
    with pytest.raises(ValidationError, match="reprovado"):
        _authorize(svcs, member, product)


def test_rejection_for_another_member_or_product_does_not_block(db_session):
    svcs, member, product = _setup()
    _receive(svcs, member, product)
    other_member = svcs.member_service.create_member(MemberCreateDTO(name="Outro Cooperado A06"))
    other_product = svcs.product_service.create_product(
        ProductCreateDTO(name="Açaí A06", default_unit="kg", category="Fruticultura")
    )
    other_rid = _receive(svcs, other_member, product)
    _inspect(svcs, product, QualityVerdict.REJECTED, receiving_id=other_rid)
    _inspect(svcs, other_product, QualityVerdict.REJECTED, member_id=member.id)
    assert _authorize(svcs, member, product).status == CustodyAuthorizationStatus.ACTIVE
