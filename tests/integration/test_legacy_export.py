# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de fronteira e bloqueio de exportação legada v0.8 após ativação (LEGACYEXP-01 a LEGACYEXP-04)."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import sessionmaker

from coopera.application.sync.contracts import SyncBatch
from coopera.application.sync.outbox_service import SyncOutboxService
from coopera.application.sync.versioning import ArtifactClassification, classify_sync_artifact
from coopera.domain.exceptions import LegacySyncExportDisabledError
from coopera.domain.value_objects import SyncOperation
from coopera.infrastructure.database.models import (
    SyncDatasetMetadataModel,
    SyncEventModel,
    SyncGenerationModel,
)
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository


def test_legacyexp_01_export_works_before_g1(test_engine):
    """LEGACYEXP-01: Antes da ativação de G1, a exportação v0.8 permanece funcional."""
    session_factory = sessionmaker(bind=test_engine)
    dev_id = "device-legacy-01"

    with session_factory() as session:
        sync_repo = SyncEventRepository(session=session)
        sync_repo.record_event(
            entity_type="Member",
            entity_id=str(uuid.uuid4()),
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            raw_payload={"name": "Cooperado Legado"},
            source_device_id=dev_id,
            session=session,
        )
        session.commit()

    with session_factory() as session:
        sync_repo = SyncEventRepository(session=session)
        outbox = SyncOutboxService(sync_repo=sync_repo)
        batch = outbox.generate_export_batch(source_device_id=dev_id)
        assert isinstance(batch, SyncBatch)
        assert batch.events_count == 1
        assert batch.events[0].entity_type == "Member"


def test_legacyexp_02_export_disabled_after_g1(test_engine):
    """LEGACYEXP-02: Após ativação de G1, o SyncOutboxService levanta LegacySyncExportDisabledError."""
    session_factory = sessionmaker(bind=test_engine)
    gen_id = str(uuid.uuid4())
    dev_id = "device-active-01"

    with session_factory() as session:
        # Ativa G1 via metadata
        now = datetime.now(UTC)
        session.add(
            SyncGenerationModel(
                generation_id=gen_id,
                dataset_id="ds-1",
                generation_number=1,
                status="ACTIVE",
                baseline_state_hash="h0",
                activated_at_utc=now,
            )
        )
        session.flush()
        session.add(
            SyncDatasetMetadataModel(
                id=1,
                dataset_id="ds-1",
                current_generation_id=gen_id,
                created_at_utc=now,
                updated_at_utc=now,
            )
        )
        session.commit()

    with session_factory() as session:
        sync_repo = SyncEventRepository(session=session)
        outbox = SyncOutboxService(sync_repo=sync_repo)
        with pytest.raises(LegacySyncExportDisabledError, match="desabilitada após ativação"):
            outbox.generate_export_batch(source_device_id=dev_id)


def test_legacyexp_03_v1_event_never_appears_in_legacy_batch(test_engine):
    """LEGACYEXP-03: Um evento protocol_version=1 nunca aparece dentro de um lote legado."""
    session_factory = sessionmaker(bind=test_engine)
    dev_id = "device-legacy-filter"
    gen_id = str(uuid.uuid4())
    now = datetime.now(UTC)

    with session_factory() as session:
        session.add(
            SyncGenerationModel(
                generation_id=gen_id,
                dataset_id="ds-legacy",
                generation_number=1,
                status="ACTIVE",
                baseline_state_hash="h0",
                activated_at_utc=now,
            )
        )
        session.flush()
        # Inserir manualmente um evento protocol_version = 1
        session.add(
            SyncEventModel(
                event_id=str(uuid.uuid4()),
                origin_device_id=dev_id,
                sequence=1,
                protocol_version=1,
                sync_generation_id=gen_id,
                entity_type="Member",
                entity_id="m-1",
                operation="CREATE",
                base_version=0,
                new_version=1,
                new_state_hash="h1",
                payload_json="{}",
                event_fingerprint="fp1",
                created_at_utc=now,
            )
        )
        session.commit()

    with session_factory() as session:
        sync_repo = SyncEventRepository(session=session)
        # Consulta de eventos para lote legado
        events = sync_repo.get_events_since(source_device_id=dev_id)
        assert len(events) == 0


def test_legacyexp_04_legacy_batch_classified_unsupported():
    """LEGACYEXP-04: Lote legado com protocol_version=1 e schema 006 é classificado como LEGACY_EXPORT_ARTIFACT_UNSUPPORTED."""
    legacy_payload = {
        "protocol_version": 1,
        "schema_version": "006_sync_tracking",
        "app_version": "0.8.0",
        "batch_id": str(uuid.uuid4()),
        "source_device_id": "remote-dev",
        "events": [],
    }
    classification = classify_sync_artifact(legacy_payload)
    assert classification == ArtifactClassification.LEGACY_EXPORT_ARTIFACT_UNSUPPORTED
