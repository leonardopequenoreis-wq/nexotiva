# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para atomicidade transacional e integridade da trilha de auditoria."""

import json

import pytest

from coopera.application.dtos import MemberCreateDTO, UserCreateDTO, UserDTO
from coopera.application.member_service import MemberService
from coopera.application.session_context import SessionContext
from coopera.application.user_service import UserService
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import AuditAction, UserRole
from coopera.infrastructure.repositories.audit_repo import AuditRepository


class TestTransactionalAuditLifecycle:
    """Valida atomicidade entre modelo de negócio e auditoria, e higienização de credenciais."""

    def test_audit_log_captures_authenticated_user_and_id(
        self,
        member_service: MemberService,
        audit_repo: AuditRepository,
    ):
        operador = UserDTO(
            id="user-uuid-1234",
            username="maria.gestora",
            full_name="Maria da Silva",
            role=UserRole.ADMINISTRADOR,
            must_change_password=False,
        )
        SessionContext.set_current_user(operador)

        created = member_service.create_member(MemberCreateDTO(name="Cooperado Auditado"))
        logs = audit_repo.search(entity_name="Member", limit=5)
        matching = [item_log for item_log in logs if item_log.entity_id == created.id]

        assert len(matching) == 1
        log = matching[0]
        assert log.user == "maria.gestora"
        assert log.user_id == "user-uuid-1234"
        assert log.action == AuditAction.CREATE

    def test_audit_details_never_leak_passwords_or_hashes(
        self,
        user_service: UserService,
        audit_repo: AuditRepository,
    ):
        admin = UserDTO(
            id="admin-master-id",
            username="master.admin",
            full_name="Admin Master",
            role=UserRole.ADMINISTRADOR,
            must_change_password=False,
        )
        SessionContext.set_current_user(admin)

        # Cadastra novo operador com senha e segredos
        secret_password = "super-secret-password-12345"
        created_user = user_service.create_user(
            UserCreateDTO(
                username="novo.operador",
                full_name="Novo Operador",
                password=secret_password,
                role=UserRole.TECNICO,
            )
        )

        logs = audit_repo.search(entity_name="User", limit=5)
        matching = [item_log for item_log in logs if item_log.entity_id == created_user.id]
        assert len(matching) == 1

        details_str = matching[0].details_json
        assert details_str is not None
        assert secret_password not in details_str
        assert "password_hash" not in details_str.lower()
        assert "salt" not in details_str.lower()

        # O JSON de detalhes deve ser válido
        parsed = json.loads(details_str)
        assert "username" in parsed
        assert parsed["username"] == "novo.operador"

    def test_failed_business_operation_does_not_create_orphan_audit_log(
        self,
        member_service: MemberService,
        audit_repo: AuditRepository,
    ):
        initial_logs_count = audit_repo.count_filtered(entity_name="Member")

        # Tentativa de criar cooperado inválido (nome vazio)
        with pytest.raises(ValidationError):
            member_service.create_member(MemberCreateDTO(name=""))

        # Nenhum log órfão deve ter sido persistido
        current_logs_count = audit_repo.count_filtered(entity_name="Member")
        assert current_logs_count == initial_logs_count
