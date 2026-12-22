# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 172 — senha atual errada na troca de senha conta como tentativa (N11).

DECISÃO (13/12/2026, responsável pelo produto: "Contar como no login"): cada erro da senha atual vai
para a trilha e soma no mesmo limite de tentativas do login. Ao atingir o limite, a conta fica
bloqueada pelo mesmo tempo e a sessão é encerrada. Uma troca bem-sucedida zera as tentativas.
"""

from __future__ import annotations

import pytest

from coopera.application.dtos import UserCreateDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import AccountLockedError, InvalidCredentialsError
from coopera.domain.value_objects import AuditAction, UserRole

TEMP = "senha-temp-inc172"
NEW = "nova-senha-pessoal-inc172"


def _operator_logged_in(auth_service, user_service):
    auth_service.bootstrap_first_admin(
        full_name="Admin Inc172", username="admin.inc172", password="senha-master-inc172",
    )
    with SessionContext.system_scope():
        user_service.create_user(
            UserCreateDTO(
                username="operador.inc172", full_name="Operador Inc172", password=TEMP,
                role=UserRole.TECNICO, must_change_password=True,
            )
        )
    return auth_service.login(username="operador.inc172", password=TEMP)


def _wrong(auth_service):
    with pytest.raises(InvalidCredentialsError, match="senha atual"):
        auth_service.change_own_password(current_password="errada-inc172", new_password=NEW)


def _failures(audit_repo, user_id):
    return [
        log for log in audit_repo.list_recent(limit=200)
        if log.action == AuditAction.LOGIN_FAILED and log.entity_id == user_id
    ]


def test_wrong_current_password_is_audited(auth_service, user_service, audit_repo):
    operator = _operator_logged_in(auth_service, user_service)
    _wrong(auth_service)

    logs = _failures(audit_repo, operator.id)
    assert len(logs) == 1
    assert "wrong_current_password" in (logs[0].details_json or "")
    assert "errada-inc172" not in (logs[0].details_json or "")
    assert SessionContext.is_authenticated()


def test_fifth_wrong_attempt_locks_the_account_and_ends_the_session(auth_service, user_service):
    _operator_logged_in(auth_service, user_service)
    for _ in range(auth_service.MAX_FAILED_ATTEMPTS - 1):
        _wrong(auth_service)
    assert SessionContext.is_authenticated()

    with pytest.raises(AccountLockedError):
        auth_service.change_own_password(current_password="errada-inc172", new_password=NEW)
    assert not SessionContext.is_authenticated()
    with pytest.raises(AccountLockedError):
        auth_service.login(username="operador.inc172", password=TEMP)


def test_failures_add_to_login_failures(auth_service, user_service):
    _operator_logged_in(auth_service, user_service)
    for _ in range(auth_service.MAX_FAILED_ATTEMPTS - 2):
        _wrong(auth_service)
    SessionContext.clear()
    with pytest.raises(InvalidCredentialsError):
        auth_service.login(username="operador.inc172", password="outra-errada-inc172")
    with pytest.raises(AccountLockedError):
        auth_service.login(username="operador.inc172", password="mais-uma-errada-inc172")


def test_locked_account_refuses_the_change_even_with_the_right_password(
    auth_service, user_service, user_repo
):
    _operator_logged_in(auth_service, user_service)
    for _ in range(auth_service.MAX_FAILED_ATTEMPTS - 1):
        _wrong(auth_service)
    with pytest.raises(AccountLockedError):
        auth_service.change_own_password(current_password="errada-inc172", new_password=NEW)

    SessionContext.set_current_user(
        auth_service._to_dto(user_repo.get_by_username("operador.inc172"))
    )
    with pytest.raises(AccountLockedError):
        auth_service.change_own_password(current_password=TEMP, new_password=NEW)
    assert user_repo.get_by_username("operador.inc172").must_change_password


def test_successful_change_clears_the_attempts(auth_service, user_service):
    _operator_logged_in(auth_service, user_service)
    for _ in range(auth_service.MAX_FAILED_ATTEMPTS - 1):
        _wrong(auth_service)
    assert auth_service.change_own_password(current_password=TEMP, new_password=NEW).must_change_password is False

    SessionContext.clear()
    for _ in range(auth_service.MAX_FAILED_ATTEMPTS - 1):
        with pytest.raises(InvalidCredentialsError):
            auth_service.login(username="operador.inc172", password="errada-depois-inc172")
    assert auth_service.login(username="operador.inc172", password=NEW).username == "operador.inc172"


def test_force_change_dialog_handles_the_lockout():
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[2]
        / "src/coopera/presentation/dialogs/force_change_password_dialog.py"
    ).read_text(encoding="utf-8")
    assert "except AccountLockedError" in source
    lock_block = source.split("except AccountLockedError", 1)[1].split("except", 1)[0]
    assert "self.reject()" in lock_block
