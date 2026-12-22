# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para o fluxo vertical do módulo de Cooperados."""

from datetime import date

import pytest

from coopera.application.dtos import MemberCreateDTO, MemberUpdateDTO
from coopera.application.member_service import MemberService
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import DuplicateEntityError, ValidationError
from coopera.domain.value_objects import AuditAction
from coopera.infrastructure.repositories.audit_repo import AuditRepository


def test_create_and_retrieve_member(member_service: MemberService):
    """Testa criação e persistência no banco SQLite de um cooperado."""
    dto = MemberCreateDTO(
        name="Sebastião Ferreira",
        internal_code="CP-001",
        cpf="11144477735",
        phone="(91) 98888-1111",
        community="Ilha das Onças",
        address="Furo do Nazário, Lote 5",
        admission_date=date(2023, 5, 10),
        notes="Produtor de açaí e cacau várzea.",
    )

    created = member_service.create_member(dto, user="admin_teste")

    assert created.id is not None
    assert created.name == "Sebastião Ferreira"
    assert created.is_active is True
    assert created.community == "Ilha das Onças"
    assert created.status_label == "Ativo"

    # Consulta no repositório
    fetched = member_service.get_member(created.id)
    assert fetched is not None
    assert fetched.name == "Sebastião Ferreira"
    assert fetched.cpf == "11144477735"


def test_create_member_name_required(member_service: MemberService):
    """Testa validação de nome obrigatório."""
    dto = MemberCreateDTO(name="   ")
    with pytest.raises(ValidationError):
        member_service.create_member(dto)


def test_duplicate_cpf_rejected(member_service: MemberService):
    """Testa unicidade de CPF."""
    dto1 = MemberCreateDTO(name="Manoel 1", cpf="11144477735")
    member_service.create_member(dto1)

    dto2 = MemberCreateDTO(name="Manoel 2", cpf="11144477735")
    with pytest.raises(DuplicateEntityError):
        member_service.create_member(dto2)


def test_update_member(member_service: MemberService):
    """Testa edição de dados do cooperado."""
    created = member_service.create_member(
        MemberCreateDTO(name="Maria Silva", community="Comunidade A")
    )

    update_dto = MemberUpdateDTO(
        id=created.id,
        name="Maria Silva dos Santos",
        community="Comunidade B",
        is_active=True,
    )
    updated = member_service.update_member(update_dto, user="editor")

    assert updated.name == "Maria Silva dos Santos"
    assert updated.community == "Comunidade B"


def test_deactivate_and_activate_member(member_service: MemberService):
    """Testa inativação (soft) e reativação de cooperado."""
    created = member_service.create_member(MemberCreateDTO(name="Raimundo Inativo"))
    assert created.is_active is True

    # Inativa
    deactivated = member_service.deactivate_member(created.id)
    assert deactivated.is_active is False
    assert deactivated.status_label == "Inativo"

    # Reativa
    reactivated = member_service.activate_member(created.id)
    assert reactivated.is_active is True
    assert reactivated.status_label == "Ativo"


def test_search_members(member_service: MemberService):
    """Testa mecanismo de pesquisa por nome e comunidade."""
    member_service.create_member(MemberCreateDTO(name="Alice Souza", community="Moju"))
    member_service.create_member(MemberCreateDTO(name="Bernardo Lima", community="Abaetetuba"))
    member_service.create_member(MemberCreateDTO(name="Carlos Souza", community="Belém"))

    # Busca por sobrenome
    results_souza = member_service.search_members("Souza")
    assert len(results_souza) == 2
    assert {m.name for m in results_souza} == {"Alice Souza", "Carlos Souza"}

    # Busca por comunidade
    results_moju = member_service.search_members("Moju")
    assert len(results_moju) == 1
    assert results_moju[0].name == "Alice Souza"


def test_audit_log_recorded_on_member_creation(
    member_service: MemberService, audit_repo: AuditRepository
):
    """Valida se ações de cooperado geram entradas na trilha de auditoria."""
    created = member_service.create_member(
        MemberCreateDTO(name="Auditado da Silva"), user="gestor_florestal"
    )

    logs = audit_repo.list_recent(limit=10)
    matching = [log for log in logs if log.entity_id == created.id]
    assert len(matching) >= 1
    assert matching[0].action == AuditAction.CREATE
    # S13 (Inc 156): com sessão autenticada, vale o operador da sessão, não o nome passado.
    assert matching[0].user == SessionContext.get_current_username()
    assert matching[0].user != "gestor_florestal"
