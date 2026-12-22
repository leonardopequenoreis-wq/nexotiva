# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 156 — achados S08, S13 e S15 da auditoria de segurança (11/12/2026).

S08: a ativação inicial do Hub confere a permissão no próprio serviço (defesa em profundidade).
S13: a trilha de auditoria limpa chaves sensíveis também em lista e texto JSON, inclui chaves em
     português e de canal; criar e cancelar pareamento pendente ficam registrados; o nome do operador
     no registro de cooperado vem sempre da sessão autenticada.
S15: nomes de operador entram escapados no texto formatado dos diálogos de senha.
"""

from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from coopera.application.dtos import MemberCreateDTO, UserDTO  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.application.sync.activation_service import SyncActivationService  # noqa: E402
from coopera.application.sync.pairing_service import SyncPairingService  # noqa: E402
from coopera.domain.exceptions import PermissionDeniedError  # noqa: E402
from coopera.domain.value_objects import AuditAction, UserRole  # noqa: E402
from coopera.infrastructure.repositories.audit_repo import AuditRepository  # noqa: E402
from tests.integration import test_sync_pairing_keystore as _pairing_fixtures  # noqa: E402

fake_keystore = _pairing_fixtures.fake_keystore
test_generation_and_peer = _pairing_fixtures.test_generation_and_peer

TECNICO = UserDTO(id="tecnico-s08", username="tecnico.s08", full_name="Técnico", role=UserRole.TECNICO)


# --- S08 ------------------------------------------------------------------------------------------

def test_hub_activation_requires_device_permission_in_the_service(db_session):
    with SessionContext.scope_user(TECNICO), pytest.raises(PermissionDeniedError):
        SyncActivationService(db_session).execute_initial_hub_activation("device-s08")


# --- S13: limpeza da auditoria --------------------------------------------------------------------

def _stored(db_session, entity_id: str) -> str:
    logs = AuditRepository(db_session).list_for_entity("S13", entity_id)
    assert len(logs) == 1
    return logs[0].details_json


@pytest.mark.parametrize(
    "details",
    [
        {"senha": "x1", "passphrase": "x2", "join_code": "x3", "cpf": "x4", "tx_key_hex": "x5",
         "rx_key_hex": "x6", "cnpj": "PUBLICO", "nome": "PUBLICO"},
        [{"senha": "x1", "nome": "PUBLICO"}, {"join_code": "x3"}],
        json.dumps({"passphrase": "x2", "nested": {"cpf": "x4"}, "nome": "PUBLICO"}),
    ],
    ids=["dict", "list", "json_text"],
)
def test_audit_details_drop_sensitive_keys_in_any_shape(db_session, details):
    entity_id = f"e-{type(details).__name__}"
    AuditRepository(db_session).log(
        action=AuditAction.UPDATE, entity_name="S13", entity_id=entity_id, user="t", details=details,
    )
    stored = _stored(db_session, entity_id)
    for secret in ("x1", "x2", "x3", "x4", "x5", "x6"):
        assert secret not in stored, stored
    assert "PUBLICO" in stored  # o que não é sensível continua (CNPJ da cooperativa é público)


def test_plain_text_details_are_kept_as_written(db_session):
    AuditRepository(db_session).log(
        action=AuditAction.UPDATE, entity_name="S13", entity_id="texto", user="t", details="Observação livre",
    )
    assert _stored(db_session, "texto") == "Observação livre"


# --- S13: pareamento pendente ---------------------------------------------------------------------

def test_creating_and_cancelling_a_pending_pairing_is_audited(db_session, fake_keystore, test_generation_and_peer):
    gen, peer = test_generation_and_peer
    svc = SyncPairingService(session=db_session, keystore=fake_keystore)
    pid = svc.create_pending_pairing(peer_id=peer.peer_id, sync_generation_id=gen.generation_id).pairing_id
    svc.cancel_pending_pairing(pid)
    svc.cancel_pending_pairing(pid)  # já cancelado: nada a registrar

    events = [
        json.loads(log.details_json)["event"]
        for log in AuditRepository(db_session).list_for_entity("SyncPairing", pid)
    ]
    assert events == ["pairing_pending_created", "pairing_pending_cancelled"]


# --- S13: operador no registro de cooperado -------------------------------------------------------

def test_member_audit_uses_the_authenticated_operator(member_service, db_session):
    created = member_service.create_member(MemberCreateDTO(name="Cooperado S13"), user="outra.pessoa")
    log = AuditRepository(db_session).list_for_entity("Member", created.id)[0]
    assert log.user == SessionContext.get_current_username()
    assert log.user != "outra.pessoa"


# --- S15 ------------------------------------------------------------------------------------------

def _rich_texts(dialog) -> str:
    return "\n".join(label.text() for label in dialog.findChildren(QLabel))


def test_password_dialogs_escape_operator_names():
    from coopera.presentation.dialogs.force_change_password_dialog import ForceChangePasswordDialog
    from coopera.presentation.dialogs.reset_password_dialog import ResetPasswordDialog

    _ = QApplication.instance() or QApplication([])
    hostile = '<img src="\\\\host\\x">Ana'
    force = ForceChangePasswordDialog(hostile, auth_service=object())
    target = UserDTO(id="u", username="ana", full_name=hostile, role=UserRole.TECNICO)
    reset = ResetPasswordDialog(target)
    try:
        for dialog in (force, reset):
            text = _rich_texts(dialog)
            assert "<img" not in text
            assert "&lt;img" in text
    finally:
        force.close()
        reset.close()
