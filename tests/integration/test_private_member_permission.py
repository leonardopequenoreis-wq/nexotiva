# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A04 (Inc 118): vendas particulares do cooperado só para quem tem PRIVATE_MEMBER_READ.

Venda particular declarada (``PRIVATE_MEMBER``) é dado pessoal do cooperado fora da
operação da cooperativa (LGPD, art. 6º, I e III). Ler sales ou finance não basta.
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    CommercialOperationCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError
from coopera.domain.value_objects import (
    ROLE_PERMISSIONS,
    CommercialModality,
    Permission,
    UserRole,
)


def _user(role: UserRole) -> UserDTO:
    return UserDTO(
        id=str(uuid4()),
        username=f"a04_{role.value.lower()}",
        full_name=f"Perfil {role.value}",
        role=role,
        is_active=True,
    )


def _seed(svcs):
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR))
    member = svcs.member_service.create_member(MemberCreateDTO(name="Cooperada A04"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Farinha de Mandioca A04", default_unit="kg", category="Mandioca")
    )

    def _op(modality, buyer, amount):
        return svcs.commercial_operation_service.record_operation(
            CommercialOperationCreateDTO(
                command_id=str(uuid4()),
                modality=modality,
                operation_date=date(2026, 12, 5),
                member_id=member.id,
                buyer_name=buyer,
                product_id=product.id,
                product_name=product.name,
                quantity=Decimal("10.000"),
                unit="kg",
                gross_amount=Decimal(amount),
            )
        )

    mediated = _op(CommercialModality.MEDIATED_DIRECT, "Mercado Parceiro", "150.00")
    private = _op(CommercialModality.PRIVATE_MEMBER, "Vizinha da Feira", "80.00")
    return member, mediated, private


def test_private_member_read_goes_only_to_admin_and_gestor():
    assert Permission.PRIVATE_MEMBER_READ in ROLE_PERMISSIONS[UserRole.ADMINISTRADOR]
    assert Permission.PRIVATE_MEMBER_READ in ROLE_PERMISSIONS[UserRole.GESTOR]
    for role in (UserRole.FINANCEIRO, UserRole.TECNICO, UserRole.CONSULTA):
        assert Permission.PRIVATE_MEMBER_READ not in ROLE_PERMISSIONS[role], role


@pytest.mark.parametrize("role", [UserRole.CONSULTA, UserRole.FINANCEIRO])
def test_role_without_permission_cannot_read_private_sales(db_session, role):
    svcs = build_application_services()
    member, mediated, _private = _seed(svcs)
    SessionContext.set_current_user(_user(role))
    ops = svcs.commercial_operation_service

    assert [o.id for o in ops.list_operations(member_id=member.id)] == [mediated.id]
    with pytest.raises(PermissionDeniedError):
        ops.list_operations(member_id=member.id, include_private=True)
    with pytest.raises(PermissionDeniedError):
        ops.list_operations(modality=CommercialModality.PRIVATE_MEMBER)
    assert [o.id for o in ops.list_operations(modality=CommercialModality.MEDIATED_DIRECT)] == [mediated.id]

    account = svcs.member_account_service
    statement = account.get_member_account_statement(member.id)
    assert statement is not None
    with pytest.raises(PermissionDeniedError):
        account.get_member_account_statement(member.id, include_private=True)


@pytest.mark.parametrize("role", [UserRole.ADMINISTRADOR, UserRole.GESTOR])
def test_role_with_permission_reads_private_sales(db_session, role):
    svcs = build_application_services()
    member, mediated, private = _seed(svcs)
    SessionContext.set_current_user(_user(role))
    ops = svcs.commercial_operation_service

    assert [o.id for o in ops.list_operations(member_id=member.id)] == [mediated.id]
    assert {o.id for o in ops.list_operations(member_id=member.id, include_private=True)} == {
        mediated.id,
        private.id,
    }
    assert [o.id for o in ops.list_operations(modality=CommercialModality.PRIVATE_MEMBER)] == [private.id]
    svcs.member_account_service.get_member_account_statement(member.id, include_private=True)


@pytest.mark.parametrize(
    ("role", "visible"),
    [(UserRole.CONSULTA, False), (UserRole.FINANCEIRO, False), (UserRole.GESTOR, True)],
)
def test_include_private_checkbox_follows_permission(db_session, role, visible):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from coopera.presentation.dialogs.member_account_dialog import MemberAccountDialog
    from coopera.presentation.views.commercial_operations_panel import CommercialOperationsPanel

    app = QApplication.instance() or QApplication([])
    svcs = build_application_services()
    member, _mediated, _private = _seed(svcs)
    member_dto = svcs.member_service.get_member(member.id)
    SessionContext.set_current_user(_user(role))

    panel = CommercialOperationsPanel(
        svcs.commercial_operation_service,
        svcs.member_service,
        svcs.product_service,
        svcs.buyer_service,
        svcs.contribution_service,
    )
    panel.show()
    panel.refresh()
    app.processEvents()
    assert panel.include_private_check.isVisible() is visible
    assert panel.include_private_check.isChecked() is False
    assert panel.table.rowCount() == 1

    dialog = MemberAccountDialog(svcs.member_account_service, member_dto)
    dialog.show()
    app.processEvents()
    assert dialog.include_private_check.isVisible() is visible
    assert dialog.ops_table.rowCount() == 1
    dialog.close()
    panel.close()
