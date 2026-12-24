# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Operador inativado continua na lista e pode voltar; login repetido não mostra dado técnico (22/12/2026)."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from coopera.application.dtos import UserCreateDTO, UserUpdateDTO
from coopera.domain.exceptions import (
    CannotDeactivateLastAdminError,
    DuplicateEntityError,
    InvalidCredentialsError,
)
from coopera.domain.value_objects import UserRole
from coopera.presentation.views import users_view
from coopera.presentation.views.users_view import UsersView

PASSWORD = "senha-segura-12345"


def _create(service, username="maria.fin", role=UserRole.FINANCEIRO):
    return service.create_user(
        UserCreateDTO(username=username, full_name="Maria do Financeiro", password=PASSWORD, role=role)
    )


@pytest.fixture
def screen(user_service, monkeypatch):
    QApplication.instance() or QApplication([])
    messages: list[str] = []
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda _p, _t, message, *_a: messages.append(message))
    _create(user_service, "chefe", UserRole.ADMINISTRADOR)
    view = UsersView(user_service)
    return SimpleNamespace(view=view, messages=messages, service=user_service)


def _rows(view):
    view.refresh()
    return {view.table.item(r, 0).text(): view.table.item(r, 3).text() for r in range(view.table.rowCount())}


def _toggle(view, username):
    row = next(r for r in range(view.table.rowCount()) if view.table.item(r, 0).text() == username)
    view.table.selectRow(row)
    view._toggle_active()


def test_deactivated_operator_stays_listed_and_can_come_back(screen, auth_service):
    _create(screen.service)
    screen.view.refresh()
    _toggle(screen.view, "maria.fin")
    assert _rows(screen.view) == {"chefe": "Ativo", "maria.fin": "Inativo"}
    with pytest.raises(InvalidCredentialsError):
        auth_service.login("maria.fin", PASSWORD)
    _toggle(screen.view, "maria.fin")
    assert _rows(screen.view)["maria.fin"] == "Ativo"
    assert auth_service.login("maria.fin", PASSWORD).username == "maria.fin"


@pytest.mark.parametrize("still_flagged_active", [0, 1])
def test_operator_removed_by_the_old_version_reappears_as_inactive(
    screen, auth_service, db_session, still_flagged_active
):
    maria = _create(screen.service, role=UserRole.ADMINISTRADOR)
    db_session.execute(
        text("UPDATE users SET is_active = :a, deleted_at = :d WHERE id = :i"),
        {"a": still_flagged_active, "d": datetime.now(UTC).isoformat(sep=" "), "i": maria.id},
    )
    db_session.commit()
    db_session.expire_all()
    assert _rows(screen.view) == {"chefe": "Ativo", "maria.fin": "Inativo"}
    assert [u.username for u in screen.service.list_users(include_inactive=False)] == ["chefe"]
    with pytest.raises(InvalidCredentialsError):
        auth_service.login("maria.fin", PASSWORD)
    # Quem está inativo não conta como administrador: o último ativo segue protegido.
    chief = next(u for u in screen.service.list_users() if u.username == "chefe")
    with pytest.raises(CannotDeactivateLastAdminError):
        screen.service.deactivate_user(chief.id)
    # Editar sem reativar não abre a porta.
    edited = screen.service.update_user(
        UserUpdateDTO(id=maria.id, full_name="Maria Editada", role=UserRole.ADMINISTRADOR, is_active=False)
    )
    assert not edited.is_active
    with pytest.raises(InvalidCredentialsError):
        auth_service.login("maria.fin", PASSWORD)
    _rows(screen.view)
    _toggle(screen.view, "maria.fin")
    assert _rows(screen.view)["maria.fin"] == "Ativo"
    assert auth_service.login("maria.fin", PASSWORD).username == "maria.fin"


def test_repeated_login_of_an_inactive_operator_says_what_to_do(screen, monkeypatch, db_session):
    maria = _create(screen.service)
    db_session.execute(
        text("UPDATE users SET is_active = 0, deleted_at = :d WHERE id = :i"),
        {"d": datetime.now(UTC).isoformat(sep=" "), "i": maria.id},
    )
    db_session.commit()
    results = [QDialog.DialogCode.Accepted, QDialog.DialogCode.Rejected]
    form = SimpleNamespace(
        exec=lambda: results.pop(0),
        findChildren=lambda _type: [],
        deleteLater=lambda: None,
        result_create_dto=UserCreateDTO(
            username="Maria.Fin", full_name="Outra Maria", password=PASSWORD, role=UserRole.CONSULTA
        ),
    )
    fake = lambda **_k: form  # noqa: E731
    fake.DialogCode = QDialog.DialogCode
    monkeypatch.setattr(users_view, "UserFormDialog", fake)
    screen.view._create_user()
    (message,) = screen.messages
    assert "Maria.Fin" in message and "inativo" in message and "Inativar / Ativar" in message
    assert "scrypt" not in message and "INSERT" not in message
    with pytest.raises(DuplicateEntityError):
        _create(screen.service)


def test_database_errors_never_carry_the_values(db_session):
    insert = text(
        "INSERT INTO users (id, created_at, updated_at, version, device_id, sync_status, username, full_name, role, "
        "password_hash, is_active, must_change_password) VALUES (:id, '2026-01-01', '2026-01-01', 1, 'd', 'LOCAL', "
        "'igual', 'X', 'CONSULTA', 'resumo-secreto', 1, 0)"
    )
    db_session.execute(insert, {"id": "a"})
    with pytest.raises(IntegrityError) as caught:
        db_session.execute(
            text(str(insert).replace("'resumo-secreto'", ":h")), {"id": "b", "h": "resumo-secreto"}
        )
    db_session.rollback()
    assert "resumo-secreto" not in str(caught.value)
