# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para as projeções e allowlists de sincronização (Deny-by-Default)."""

import uuid
from datetime import UTC, date, datetime

import pytest

from coopera.application.sync.contracts import detect_concurrency_conflict
from coopera.application.sync.projections import (
    FORBIDDEN_SYNC_ENTITIES,
    is_entity_syncable,
    project_sync_payload,
)
from coopera.domain.exceptions import ValidationError


def test_is_entity_syncable():
    assert is_entity_syncable("Member") is True
    assert is_entity_syncable("Product") is True
    assert is_entity_syncable("ProductionRecord") is True
    assert is_entity_syncable("Buyer") is True
    assert is_entity_syncable("Sale") is True
    assert is_entity_syncable("SaleItem") is True
    assert is_entity_syncable("ProductionCost") is True
    assert is_entity_syncable("FinancialCategory") is True
    assert is_entity_syncable("FinancialTransaction") is True
    assert is_entity_syncable("InventoryMovement") is True

    # Entidades estritamente proibidas ou desconhecidas
    assert is_entity_syncable("User") is False
    assert is_entity_syncable("AuditLog") is False
    assert is_entity_syncable("DatabaseBackup") is False
    assert is_entity_syncable("NonExistentEntity") is False


def test_project_sync_payload_strips_unauthorized_fields():
    raw_member_data = {
        "id": str(uuid.uuid4()),
        "name": "Maria Silva",
        "internal_code": "COOP-001",
        "cpf": "123.456.789-00",
        "phone": "91999999999",
        "address": "Comunidade Ribeirinha",
        "community": "Furo do Maguari",
        "admission_date": date(2025, 1, 15),
        "is_active": True,
        "notes": "Coletora experiente",
        "version": 1,
        "deleted_at": None,
        "created_at": datetime(2025, 1, 15, 10, 0, 0, tzinfo=UTC),
        "updated_at": datetime(2025, 1, 15, 10, 0, 0, tzinfo=UTC),
        # Campos invasivos / não autorizados que devem ser descartados
        "secret_pin": "1234",
        "internal_debug_token": "xyz-secret",
        "admin_observation": "confidencial",
    }

    projected = project_sync_payload("Member", raw_member_data)

    # Campos autorizados devem estar presentes e formatados
    assert projected["name"] == "Maria Silva"
    assert projected["admission_date"] == "2025-01-15"
    assert projected["version"] == 1

    # Campos invasivos devem ter sido purgados
    assert "secret_pin" not in projected
    assert "internal_debug_token" not in projected
    assert "admin_observation" not in projected


def test_project_sync_payload_rejects_forbidden_entities():
    for forbidden in FORBIDDEN_SYNC_ENTITIES:
        with pytest.raises(ValidationError) as exc_info:
            project_sync_payload(forbidden, {"id": "123", "password_hash": "secret"})
        assert "não está autorizada para sincronização" in str(exc_info.value)


def test_detect_concurrency_conflict():
    # Caso 1: Versão local coincide com a base informada pelo emissor -> sem conflito
    assert detect_concurrency_conflict(current_local_version=3, event_base_version=3) is False

    # Caso 2: Versão local evoluiu para além da base do emissor -> CONFLITO CONCORRENTE
    assert detect_concurrency_conflict(current_local_version=4, event_base_version=3) is True

    # Caso 3: Versão local está atrasada em relação à base do emissor -> conflito/desalinhamento
    assert detect_concurrency_conflict(current_local_version=2, event_base_version=3) is True
