# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A09 (Inc 124): perfil Consulta não grava em nenhum módulo das ondas (013-018).

Teste negativo por perfil, um caso por operação de escrita, para que uma permissão afrouxada
apareça sozinha (sem depender dos megatestes das trilhas). A recusa vem antes de qualquer leitura
dos argumentos, por isso eles são ``None``.
"""

from __future__ import annotations

import inspect
from uuid import uuid4

import pytest

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError
from coopera.domain.value_objects import UserRole

WRITE_OPERATIONS = [
    ("title_service", "create_title"),
    ("title_service", "settle_title"),
    ("title_service", "cancel_title"),
    ("contribution_service", "create_policy"),
    ("contribution_service", "close_policy"),
    ("contribution_service", "recognize_assessment"),
    ("commercial_operation_service", "record_operation"),
    ("custody_authorization_service", "authorize_release"),
    ("custody_authorization_service", "revoke_authorization"),
    ("stock_reservation_service", "create_reservation"),
    ("stock_reservation_service", "release_reservation"),
    ("sale_delivery_service", "record_event"),
    ("document_service", "create_document"),
    ("document_service", "update_status"),
    ("document_service", "delete_document"),
    ("bank_reconciliation_service", "import_statement"),
    ("bank_reconciliation_service", "reconcile_entry"),
    ("bank_reconciliation_service", "ignore_entry"),
    ("bank_reconciliation_service", "unmatch_entry"),
    ("contract_supply_service", "create_contract"),
    ("contract_supply_service", "record_item_delivery"),
    ("contract_supply_service", "create_member_commitment"),
    ("logistics_service", "create_collection_point"),
    ("logistics_service", "create_schedule"),
    ("logistics_service", "complete_schedule"),
    ("logistics_service", "cancel_schedule"),
    ("price_fixation_service", "create_fixation"),
    ("price_fixation_service", "cancel_fixation"),
    ("quality_inspection_service", "record_inspection"),
    ("quality_inspection_service", "update_verdict"),
    ("cooperative_profile_service", "save_profile"),
    ("cooperative_profile_service", "apply_catalog_template"),
]


def _none_args(method) -> dict:
    kwargs = {}
    for name, param in inspect.signature(method).parameters.items():
        if param.default is inspect.Parameter.empty and param.kind not in (
            inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD,
        ):
            kwargs[name] = None
    return kwargs


@pytest.mark.parametrize(("service_attr", "method_name"), WRITE_OPERATIONS)
def test_consulta_is_refused_on_every_ondas_write(db_session, service_attr, method_name):
    svcs = build_application_services()
    SessionContext.set_current_user(UserDTO(
        id=str(uuid4()), username="consulta.a09", full_name="Consulta A09", role=UserRole.CONSULTA,
    ))
    method = getattr(getattr(svcs, service_attr), method_name)
    with pytest.raises(PermissionDeniedError):
        method(**_none_args(method))
