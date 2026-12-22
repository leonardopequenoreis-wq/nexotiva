# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A04b (Inc 119): a trilha de auditoria não revela vendas particulares a quem não tem a permissão.

O registro continua existindo (a trilha não perde eventos), mas modalidade particular,
cooperado e valores só aparecem para quem tem PRIVATE_MEMBER_READ: na tela e nas exportações.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

from coopera.application.audit_service import PRIVATE_DETAILS_MASK, AuditService
from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    AuditLogFilterDTO,
    CommercialOperationCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import (
    ROLE_PERMISSIONS,
    AuditAction,
    CommercialModality,
    Permission,
    UserRole,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository


def _user(role: UserRole) -> UserDTO:
    return UserDTO(
        id=str(uuid4()),
        username=f"a04b_{role.value.lower()}",
        full_name=f"Perfil {role.value}",
        role=role,
        is_active=True,
    )


def _seed():
    svcs = build_application_services()
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR))
    member = svcs.member_service.create_member(MemberCreateDTO(name="Cooperado A04b"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Mel A04b", default_unit="kg", category="Apicultura")
    )

    def _op(modality, amount):
        return svcs.commercial_operation_service.record_operation(
            CommercialOperationCreateDTO(
                command_id=str(uuid4()),
                modality=modality,
                operation_date=date(2026, 12, 6),
                member_id=member.id,
                buyer_name="Comprador A04b",
                product_id=product.id,
                product_name=product.name,
                quantity=Decimal("3.000"),
                unit="kg",
                gross_amount=Decimal(amount),
            )
        )

    mediated = _op(CommercialModality.MEDIATED_DIRECT, "151.00")
    private = _op(CommercialModality.PRIVATE_MEMBER, "87.00")
    repo = AuditRepository()
    assessment_id = str(uuid4())
    repo.log(
        action=AuditAction.CREATE,
        entity_name="ContributionAssessment",
        entity_id=assessment_id,
        details={"modality": "PRIVATE_MEMBER", "computed_amount": "4.35", "policy_state": "CONFIGURED"},
    )
    broken_id = str(uuid4())
    repo.log(
        action=AuditAction.UPDATE,
        entity_name="CommercialOperation",
        entity_id=broken_id,
        details="{texto que não é JSON com valor 99.99",
    )
    return member, mediated, private, assessment_id, broken_id


def _by_entity_id(role: UserRole):
    SessionContext.set_current_user(_user(role))
    logs = AuditService().query_logs(AuditLogFilterDTO(limit=1000))
    return {log.entity_id: log for log in logs}


def test_consulta_sees_that_a_private_record_exists_but_not_its_contents(db_session):
    member, mediated, private, assessment_id, broken_id = _seed()
    logs = _by_entity_id(UserRole.CONSULTA)

    assert "151.00" in logs[mediated.id].details_json
    for hidden in (private.id, assessment_id, broken_id):
        assert logs[hidden].details_json == PRIVATE_DETAILS_MASK, hidden
    masked_text = PRIVATE_DETAILS_MASK
    for secret in ("87.00", "4.35", "99.99", member.id, "PRIVATE_MEMBER"):
        assert secret not in masked_text
    assert json.loads(PRIVATE_DETAILS_MASK)["detalhes"].startswith("Ocultos")


def test_gestor_sees_private_details(db_session):
    member, _mediated, private, assessment_id, _broken = _seed()
    logs = _by_entity_id(UserRole.GESTOR)
    assert "87.00" in logs[private.id].details_json
    assert member.id in logs[private.id].details_json
    assert "4.35" in logs[assessment_id].details_json


def test_export_follows_the_same_mask(db_session, tmp_path, monkeypatch):
    _member, _mediated, private, _assessment, _broken = _seed()
    without_private = set(ROLE_PERMISSIONS[UserRole.GESTOR]) - {Permission.PRIVATE_MEMBER_READ}
    monkeypatch.setitem(ROLE_PERMISSIONS, UserRole.GESTOR, without_private)
    SessionContext.set_current_user(_user(UserRole.GESTOR))
    service = AuditService()
    csv_text = service.export_audit_csv(file_path=tmp_path / "auditoria.csv").read_text(encoding="utf-8-sig")
    assert private.id in csv_text
    assert "87.00" not in csv_text
    assert "151.00" in csv_text

    from openpyxl import load_workbook

    xlsx = service.export_audit_xlsx(file_path=tmp_path / "auditoria.xlsx")
    values = [str(c.value) for row in load_workbook(xlsx).active.iter_rows() for c in row if c.value]
    assert not any("87.00" in v for v in values)
    assert any("151.00" in v for v in values)
