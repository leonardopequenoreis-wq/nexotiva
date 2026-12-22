# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para linhagem de gerações e Spoke bootstrap (GEN-ANCESTRY-01 a GEN-ANCESTRY-10)."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from coopera.application.sync.bootstrap_service import (
    AuthenticatedBootstrapPackage,
    BootstrapValidationError,
    EntityHeadDTO,
    GenerationDescriptorDTO,
    NonemptyDatabaseBootstrapError,
    SyncBootstrapService,
)
from coopera.application.sync.contracts import RevisionRefV1
from coopera.domain.value_objects import RevisionKind, SyncGenerationStatus
from coopera.infrastructure.database.models import (
    MemberModel,
    SyncDatasetMetadataModel,
    SyncEntityHeadModel,
    SyncGenerationModel,
    SyncSequenceCounterModel,
)


@pytest.fixture
def empty_snapshot():
    # Dataset vazio tem hash de resumo vazio calculado de forma determinística
    return {}


def test_gen_ancestry_01_spoke_bootstrap_g1_success(db_session):
    """GEN-ANCESTRY-01: Spoke bootstrap em G1 com banco vazio tem sucesso total."""
    from coopera.application.sync.activation_service import compute_canonical_dataset_state_hash

    empty_hash, _ = compute_canonical_dataset_state_hash(db_session)
    now = datetime.now(UTC)

    g1_desc = GenerationDescriptorDTO(
        generation_id="gen-g1",
        dataset_id="ds-test-01",
        parent_generation_id=None,
        generation_number=1,
        status=SyncGenerationStatus.ACTIVE.value,
        baseline_state_hash=empty_hash,
        activated_at_utc=now,
    )

    pkg = AuthenticatedBootstrapPackage(
        dataset_id="ds-test-01",
        current_generation_id="gen-g1",
        generation_ancestry=[g1_desc],
        snapshot_entities={},
        entity_heads=[],
    )

    svc = SyncBootstrapService(session=db_session)
    svc.execute_joining_spoke_bootstrap("spoke-01", pkg)

    meta = db_session.execute(select(SyncDatasetMetadataModel).where(SyncDatasetMetadataModel.id == 1)).scalar_one()
    assert meta.current_generation_id == "gen-g1"

    gen = db_session.execute(select(SyncGenerationModel).where(SyncGenerationModel.generation_id == "gen-g1")).scalar_one()
    assert gen.status == "ACTIVE"


def test_gen_ancestry_02_spoke_bootstrap_g2_ancestry_success(db_session):
    """GEN-ANCESTRY-02: Spoke bootstrap em G2 com cadeia G1 (CLOSED) -> G2 (ACTIVE) tem sucesso."""
    from coopera.application.sync.activation_service import compute_canonical_dataset_state_hash

    empty_hash, _ = compute_canonical_dataset_state_hash(db_session)
    now = datetime.now(UTC)

    g1_desc = GenerationDescriptorDTO(
        generation_id="gen-g1",
        dataset_id="ds-test-02",
        parent_generation_id=None,
        generation_number=1,
        status=SyncGenerationStatus.CLOSED.value,
        baseline_state_hash=empty_hash,
        activated_at_utc=now,
        closed_at_utc=now,
        closure_reason="UPGRADE",
    )
    g2_desc = GenerationDescriptorDTO(
        generation_id="gen-g2",
        dataset_id="ds-test-02",
        parent_generation_id="gen-g1",
        generation_number=2,
        status=SyncGenerationStatus.ACTIVE.value,
        baseline_state_hash=empty_hash,
        activated_at_utc=now,
    )

    pkg = AuthenticatedBootstrapPackage(
        dataset_id="ds-test-02",
        current_generation_id="gen-g2",
        generation_ancestry=[g1_desc, g2_desc],
        snapshot_entities={},
        entity_heads=[],
    )

    svc = SyncBootstrapService(session=db_session)
    svc.execute_joining_spoke_bootstrap("spoke-02", pkg)

    gens = db_session.execute(select(SyncGenerationModel).order_by(SyncGenerationModel.generation_number)).scalars().all()
    assert len(gens) == 2
    assert gens[0].generation_id == "gen-g1"
    assert gens[0].status == "CLOSED"
    assert gens[1].generation_id == "gen-g2"
    assert gens[1].status == "ACTIVE"


def test_gen_ancestry_03_spoke_bootstrap_g3_ancestry_success(db_session):
    """GEN-ANCESTRY-03: Spoke bootstrap em G3 com cadeia completa G1 -> G2 -> G3 é validado e persistido."""
    from coopera.application.sync.activation_service import compute_canonical_dataset_state_hash

    empty_hash, _ = compute_canonical_dataset_state_hash(db_session)
    now = datetime.now(UTC)

    g1 = GenerationDescriptorDTO("g1", "ds-03", None, 1, SyncGenerationStatus.CLOSED.value, empty_hash, now, now, "ROTATION")
    g2 = GenerationDescriptorDTO("g2", "ds-03", "g1", 2, SyncGenerationStatus.CLOSED.value, empty_hash, now, now, "ROTATION")
    g3 = GenerationDescriptorDTO("g3", "ds-03", "g2", 3, SyncGenerationStatus.ACTIVE.value, empty_hash, now)

    pkg = AuthenticatedBootstrapPackage("ds-03", "g3", [g1, g2, g3], {}, [])
    svc = SyncBootstrapService(session=db_session)
    svc.execute_joining_spoke_bootstrap("spoke-03", pkg)

    meta = db_session.execute(select(SyncDatasetMetadataModel).where(SyncDatasetMetadataModel.id == 1)).scalar_one()
    assert meta.current_generation_id == "g3"


def test_gen_ancestry_04_rejects_disconnected_ancestry(db_session):
    """GEN-ANCESTRY-04: Linhagem desconectada (parent não corresponde ao predecessor) é rejeitada."""
    now = datetime.now(UTC)
    g1 = GenerationDescriptorDTO("g1", "ds-04", None, 1, SyncGenerationStatus.CLOSED.value, "h", now, now)
    g2 = GenerationDescriptorDTO("g2", "ds-04", "gen-desconhecida", 2, SyncGenerationStatus.ACTIVE.value, "h", now)

    pkg = AuthenticatedBootstrapPackage("ds-04", "g2", [g1, g2], {}, [])
    svc = SyncBootstrapService(session=db_session)
    with pytest.raises(BootstrapValidationError, match="Descontinuidade de linhagem"):
        svc.execute_joining_spoke_bootstrap("spoke-04", pkg)


def test_gen_ancestry_05_rejects_cyclical_ancestry(db_session):
    """GEN-ANCESTRY-05: Linhagem contendo ciclo ou IDs repetidos é rejeitada."""
    now = datetime.now(UTC)
    g1 = GenerationDescriptorDTO("g1", "ds-05", None, 1, SyncGenerationStatus.CLOSED.value, "h", now, now)
    g1_dup = GenerationDescriptorDTO("g1", "ds-05", "g1", 2, SyncGenerationStatus.ACTIVE.value, "h", now)

    pkg = AuthenticatedBootstrapPackage("ds-05", "g1", [g1, g1_dup], {}, [])
    svc = SyncBootstrapService(session=db_session)
    with pytest.raises(BootstrapValidationError, match="ciclo ou geração duplicada"):
        svc.execute_joining_spoke_bootstrap("spoke-05", pkg)


def test_gen_ancestry_06_rejects_multiple_active_generations(db_session):
    """GEN-ANCESTRY-06: Múltiplas gerações marcadas ACTIVE são rejeitadas."""
    now = datetime.now(UTC)
    g1 = GenerationDescriptorDTO("g1", "ds-06", None, 1, SyncGenerationStatus.ACTIVE.value, "h", now)  # Intermediária ACTIVE!
    g2 = GenerationDescriptorDTO("g2", "ds-06", "g1", 2, SyncGenerationStatus.ACTIVE.value, "h", now)

    pkg = AuthenticatedBootstrapPackage("ds-06", "g2", [g1, g2], {}, [])
    svc = SyncBootstrapService(session=db_session)
    with pytest.raises(BootstrapValidationError, match="não pode estar ACTIVE"):
        svc.execute_joining_spoke_bootstrap("spoke-06", pkg)


def test_gen_ancestry_07_fails_closed_on_nonempty_business_database(db_session):
    """GEN-ANCESTRY-07: Path C Guard: banco com registros de negócio preexistentes falha fechado."""
    now = datetime.now(UTC)
    # Insere membro preexistente localmente
    db_session.add(MemberModel(id="m-local", name="Local Preexistente", cpf="000.111.222-33", admission_date=datetime.now(UTC), is_active=True))
    db_session.commit()

    g1 = GenerationDescriptorDTO("g1", "ds-07", None, 1, SyncGenerationStatus.ACTIVE.value, "h", now)
    pkg = AuthenticatedBootstrapPackage("ds-07", "g1", [g1], {}, [])

    svc = SyncBootstrapService(session=db_session)
    with pytest.raises(NonemptyDatabaseBootstrapError, match="FATAL: Banco local possui registros de negócio"):
        svc.execute_joining_spoke_bootstrap("spoke-07", pkg)


def test_gen_ancestry_08_fails_closed_on_snapshot_hash_mismatch(db_session):
    """GEN-ANCESTRY-08: Divergência entre hash do snapshot e baseline declarado falha fechada."""
    now = datetime.now(UTC)
    g1 = GenerationDescriptorDTO("g1", "ds-08", None, 1, SyncGenerationStatus.ACTIVE.value, "hash_falso_declarado", now)
    pkg = AuthenticatedBootstrapPackage("ds-08", "g1", [g1], {}, [])

    svc = SyncBootstrapService(session=db_session)
    with pytest.raises(BootstrapValidationError, match="diverge do baseline declarado"):
        svc.execute_joining_spoke_bootstrap("spoke-08", pkg)


def test_gen_ancestry_09_failure_rolls_back_atomically(db_session):
    """GEN-ANCESTRY-09: Falha em qualquer validação reverte todas as inserções no banco."""
    now = datetime.now(UTC)
    g1 = GenerationDescriptorDTO("g1", "ds-09", None, 1, SyncGenerationStatus.ACTIVE.value, "hash_errado", now)
    pkg = AuthenticatedBootstrapPackage("ds-09", "g1", [g1], {}, [])

    svc = SyncBootstrapService(session=db_session)
    with pytest.raises(BootstrapValidationError):
        svc.execute_joining_spoke_bootstrap("spoke-09", pkg)

    assert len(db_session.execute(select(SyncDatasetMetadataModel)).scalars().all()) == 0
    assert len(db_session.execute(select(SyncGenerationModel)).scalars().all()) == 0


def test_gen_ancestry_10_seeds_heads_and_local_counter(db_session):
    """GEN-ANCESTRY-10: Bootstrap semeia cabeças causais e inicializa alocador local em 0."""
    from coopera.application.sync.activation_service import compute_canonical_dataset_state_hash

    empty_hash, _ = compute_canonical_dataset_state_hash(db_session)
    now = datetime.now(UTC)

    head_ref = RevisionRefV1(
        revision_kind=RevisionKind.BASELINE,
        sync_generation_id="g1-seed",
        origin_device_id=None,
        event_id=None,
        sequence=0,
        entity_version=1,
        state_hash="hash_m1",
    )
    head_dto = EntityHeadDTO(entity_type="Member", entity_id="m-seed", revision_ref=head_ref)

    g1 = GenerationDescriptorDTO("g1-seed", "ds-10", None, 1, SyncGenerationStatus.ACTIVE.value, empty_hash, now)
    pkg = AuthenticatedBootstrapPackage("ds-10", "g1-seed", [g1], {}, [head_dto])

    svc = SyncBootstrapService(session=db_session)
    svc.execute_joining_spoke_bootstrap("spoke-10", pkg)

    # Verifica head semeada
    head_row = db_session.execute(
        select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == "g1-seed",
            SyncEntityHeadModel.entity_id == "m-seed",
        )
    ).scalar_one()
    assert head_row.entity_type == "Member"
    assert head_row.revision_kind == "BASELINE"

    # Verifica contador local inicializado em 0
    counter = db_session.execute(
        select(SyncSequenceCounterModel).where(
            SyncSequenceCounterModel.sync_generation_id == "g1-seed",
            SyncSequenceCounterModel.origin_device_id == "spoke-10",
        )
    ).scalar_one()
    assert counter.last_sequence == 0
