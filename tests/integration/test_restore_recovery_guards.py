# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Caminhos alternativos não podem contornar a proteção após restauração."""

from contextlib import contextmanager
from uuid import uuid4

import pytest
from sqlalchemy import select

from coopera.application.dtos import MemberCreateDTO
from coopera.application.member_service import MemberService
from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.batch_export_service import SyncBatchExportService
from coopera.application.sync.inbox_service import SyncInboxService
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.application.sync.management_service import SyncManagementService
from coopera.application.sync.outbox_service import SyncOutboxService
from coopera.application.sync.reconciliation_service import SyncReconciliationService
from coopera.config import config
from coopera.domain.exceptions import SyncRecoveryRequiredError
from coopera.domain.value_objects import SyncOperation, SyncResolutionStrategy
from coopera.infrastructure.database.models import SyncEventModel, SyncGenerationModel
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository
from coopera.infrastructure.sync.package_transport import SyncPackageTransport
from tests.integration.test_sync_transport_and_recovery import _setup_paired_channel


@contextmanager
def _as_peer(monkeypatch, peer_id: str):
    """Exporta como o par pareado o faria; dois bancos no mesmo processo, não duas instalações."""
    with monkeypatch.context() as patch:
        patch.setattr(type(config.sync), "device_id", property(lambda _self: peer_id))
        yield


@pytest.mark.parametrize(
    "operation",
    [
        "prepare",
        "complete",
        "allocator_explicit",
        "allocator_implicit",
        "record_explicit",
        "batch",
        "legacy_batch",
        "legacy_json",
        "export_batch",
        "import_batch",
        "export_ack",
        "import_ack",
        "ingest",
        "apply_ack",
        "reconcile",
        "resolve",
        "reject_pending",
    ],
)
def test_recovery_blocks_every_causal_entry_point_without_side_effects(
    db_session, tmp_path, operation
):
    repo = SyncEventRepository(db_session)
    legacy = SyncOutboxService(repo).generate_export_batch()
    generation = SyncActivationService(db_session).execute_initial_hub_activation(
        config.sync.device_id
    )
    MemberService().create_member(MemberCreateDTO(name="Evento antes da recuperação"))
    batch = SyncBatchExportService(db_session).export_batch_from_sequence()
    sender, receiver = FakeSecureChannelKeyStore(), FakeSecureChannelKeyStore()
    pairing = _setup_paired_channel(db_session, generation, "par", sender, b"A" * 32, b"B" * 32)
    receiver.store_channel_keys(pairing.channel_key_ref, b"B" * 32, b"A" * 32)
    transport = SyncPackageTransport(db_session, sender)
    inbound = SyncPackageTransport(db_session, receiver)
    batch_path = tmp_path / "batch.coopera-data"
    ack_path = tmp_path / "ack.coopera-data"
    transport.export_batch_package(batch=batch, peer_id="par", output_path=batch_path)
    ack = SyncInboxService(db_session).ingest_batch(batch)
    inbound.export_ack_package(ack=ack, peer_id="par", output_path=ack_path)
    coordinator = LocalSyncMutationCoordinator(db_session)
    pending_id = str(uuid4())
    context = coordinator.prepare_mutation("Member", pending_id, SyncOperation.CREATE)
    db_session.commit()
    generation_row = db_session.get(SyncGenerationModel, generation)
    generation_row.status = "RECOVERY_INCOMPLETE"
    db_session.commit()
    events_before = list(db_session.scalars(select(SyncEventModel.event_id)))
    output = tmp_path / "must-not-exist.coopera-data"
    actions = {
        "prepare": lambda: coordinator.prepare_mutation(
            "Member", str(uuid4()), SyncOperation.CREATE
        ),
        "complete": lambda: coordinator.complete_mutation(
            context, {"id": pending_id, "name": "Novo", "version": 1}
        ),
        "allocator_explicit": lambda: repo.get_next_sequence(
            config.sync.device_id, sync_generation_id=generation
        ),
        "allocator_implicit": lambda: repo.get_next_sequence(config.sync.device_id),
        "record_explicit": lambda: repo.record_event(
            entity_type="Member",
            entity_id=pending_id,
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            raw_payload={"id": pending_id, "name": "Novo"},
            sync_generation_id=generation,
        ),
        "batch": lambda: SyncBatchExportService(db_session).export_batch_from_sequence(),
        "legacy_batch": lambda: SyncOutboxService(repo).generate_export_batch(),
        "legacy_json": lambda: SyncOutboxService(repo).export_batch_to_json(legacy, output),
        "export_batch": lambda: transport.export_batch_package(
            batch=batch, peer_id="par", output_path=output
        ),
        "import_batch": lambda: inbound.import_batch_package(
            package_path=batch_path, peer_id="par"
        ),
        "export_ack": lambda: inbound.export_ack_package(
            ack=ack, peer_id="par", output_path=output
        ),
        "import_ack": lambda: transport.import_ack_package(package_path=ack_path, peer_id="par"),
        "ingest": lambda: SyncInboxService(db_session).ingest_batch(batch),
        "apply_ack": lambda: SyncInboxService(db_session).apply_ack(ack, peer_id="par"),
        "reconcile": lambda: SyncReconciliationService(db_session).reconcile_origin_stream(
            config.sync.device_id
        ),
        "resolve": lambda: SyncReconciliationService(db_session).resolve_conflict(
            str(uuid4()), SyncResolutionStrategy.KEEP_LOCAL
        ),
        "reject_pending": lambda: SyncReconciliationService(
            db_session
        ).reject_pending_dependency_event(str(uuid4()), reason="Teste sintético"),
    }
    with pytest.raises(SyncRecoveryRequiredError, match="SYNC_RESTORE_RECOVERY_REQUIRED"):
        actions[operation]()
    db_session.rollback()
    assert list(db_session.scalars(select(SyncEventModel.event_id))) == events_before
    assert not output.exists()
    assert SyncManagementService(db_session, sender).get_overview().recovery_required
    assert SyncManagementService(db_session, sender).list_open_conflicts() == []


def test_recovery_state_is_visible_and_exchange_buttons_disabled(db_session):
    from PySide6.QtWidgets import QApplication

    from coopera.presentation.views.sync_view import SyncView

    generation = SyncActivationService(db_session).execute_initial_hub_activation(
        config.sync.device_id
    )
    db_session.get(SyncGenerationModel, generation).status = "RECOVERY_INCOMPLETE"
    db_session.commit()
    app = QApplication.instance() or QApplication([])
    view = SyncView(sync_service=SyncManagementService(db_session, FakeSecureChannelKeyStore()))
    try:
        view.refresh()
        app.processEvents()
        assert "Recuperação necessária" in view.lbl_generation.text()
        assert not view.btn_export_pkg.isEnabled()
        assert not view.btn_import_pkg.isEnabled()
        assert not view.btn_import_ack.isEnabled()
    finally:
        view.close()


def test_recovery_diagnostic_reports_preserved_local_events_without_reactivation(db_session):
    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    MemberService().create_member(MemberCreateDTO(name="Registro sintético"))
    db_session.expire_all()
    db_session.get(SyncGenerationModel, generation).status = "RECOVERY_INCOMPLETE"
    db_session.commit()
    service = SyncManagementService(db_session, FakeSecureChannelKeyStore())
    diagnostic = service.get_recovery_diagnostic()
    assert diagnostic.generation_id == generation
    assert diagnostic.local_event_count == 1
    assert diagnostic.last_local_sequence == 1
    assert diagnostic.recovery_required
    assert db_session.get(SyncGenerationModel, generation).status == "RECOVERY_INCOMPLETE"


def test_recovery_evidence_contains_ordered_event_fingerprints_without_business_data(db_session):
    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    MemberService().create_member(MemberCreateDTO(name="Nome privado sintético"))
    MemberService().create_member(MemberCreateDTO(name="Outro nome privado"))
    row = db_session.get(SyncGenerationModel, generation)
    row.status = "RECOVERY_INCOMPLETE"
    db_session.commit()
    service = SyncManagementService(db_session, FakeSecureChannelKeyStore())
    evidence = service.get_recovery_evidence()
    assert evidence.generation_id == generation
    assert evidence.dataset_id == row.dataset_id
    assert [item.sequence for item in evidence.events] == [1, 2]
    expected = db_session.scalars(select(SyncEventModel).order_by(SyncEventModel.sequence)).all()
    assert [item.fingerprint for item in evidence.events] == [item.event_fingerprint for item in expected]
    assert "Nome privado" not in repr(evidence)
    assert db_session.get(SyncGenerationModel, generation).status == "RECOVERY_INCOMPLETE"


def test_compare_recovery_evidence_identifies_missing_and_divergent_slots(db_session):
    from dataclasses import replace

    from coopera.application.sync.management_service import RecoveryEventEvidenceDTO
    from coopera.domain.exceptions import SyncCausalError

    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    MemberService().create_member(MemberCreateDTO(name="Cooperado sintético"))
    service = SyncManagementService(db_session, FakeSecureChannelKeyStore())
    local = service.get_recovery_evidence()
    original = local.events[0]
    extra = RecoveryEventEvidenceDTO(
        original.origin_device_id, original.sequence + 1, str(uuid4()), "b" * 64, "JOURNAL"
    )
    remote = replace(local, events=(replace(original, fingerprint="a" * 64), extra))
    compared = service.compare_recovery_evidence(remote)
    assert compared.divergent == ((original.origin_device_id, original.sequence),)
    assert compared.only_remote == ((extra.origin_device_id, extra.sequence),)
    assert compared.only_local == ()
    identical = service.compare_recovery_evidence(local)
    assert identical.matching_count == 1
    assert identical.only_local == identical.only_remote == identical.divergent == ()
    with pytest.raises(SyncCausalError, match="dataset ou geração"):
        service.compare_recovery_evidence(replace(local, dataset_id=str(uuid4())))
    with pytest.raises(SyncCausalError, match="duplicado"):
        service.compare_recovery_evidence(replace(local, events=(original, original)))
    assert db_session.get(SyncGenerationModel, generation).status == "ACTIVE"


def test_recovery_comparison_rejects_malformed_origin_and_event_id(db_session):
    from dataclasses import replace

    from coopera.domain.exceptions import SyncCausalError

    SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    MemberService().create_member(MemberCreateDTO(name="Sintético"))
    service = SyncManagementService(db_session, FakeSecureChannelKeyStore())
    evidence = service.get_recovery_evidence()
    original = evidence.events[0]
    for invalid in (replace(original, origin_device_id=["x"]), replace(original, event_id={"x": 1})):
        with pytest.raises(SyncCausalError, match="inválida"):
            service.compare_recovery_evidence(replace(evidence, events=(invalid,)))


def test_authenticated_recovery_evidence_rejects_tampering_while_generation_blocked(db_session, tmp_path, monkeypatch):
    import zipfile

    from coopera.domain.exceptions import SyncCausalError
    from coopera.infrastructure.sync.recovery_transport import RecoveryEvidenceTransport

    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    MemberService().create_member(MemberCreateDTO(name="Pessoa sintética"))
    sender, receiver = FakeSecureChannelKeyStore(), FakeSecureChannelKeyStore()
    pairing = _setup_paired_channel(db_session, generation, "par-rec", sender, b"A" * 32, b"B" * 32)
    receiver.store_channel_keys(pairing.channel_key_ref, b"B" * 32, b"A" * 32)
    db_session.get(SyncGenerationModel, generation).status = "RECOVERY_INCOMPLETE"
    db_session.commit()
    path = tmp_path / "evidencia.coopera-data"
    with _as_peer(monkeypatch, "par-rec"):
        original = SyncManagementService(db_session, sender).get_recovery_evidence()
        RecoveryEvidenceTransport(db_session, sender).export_evidence(original, "par-rec", path)
    imported = RecoveryEvidenceTransport(db_session, receiver).import_evidence("par-rec", path)
    assert imported == original
    with zipfile.ZipFile(path) as archive:
        manifest, payload = archive.read("manifest.json"), archive.read("evidence.json")
    altered = tmp_path / "alterado.coopera-data"
    with zipfile.ZipFile(altered, "w") as archive:
        archive.writestr("manifest.json", manifest)
        archive.writestr("evidence.json", payload + b" ")
    with pytest.raises(SyncCausalError, match="HMAC"):
        RecoveryEvidenceTransport(db_session, receiver).import_evidence("par-rec", altered)
    assert db_session.get(SyncGenerationModel, generation).status == "RECOVERY_INCOMPLETE"


def test_recovery_evidence_facade_compares_authenticated_file(db_session, tmp_path, monkeypatch):
    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    MemberService().create_member(MemberCreateDTO(name="Cooperado sintético"))
    sender, receiver = FakeSecureChannelKeyStore(), FakeSecureChannelKeyStore()
    pairing = _setup_paired_channel(db_session, generation, "par-rec", sender, b"A" * 32, b"B" * 32)
    receiver.store_channel_keys(pairing.channel_key_ref, b"B" * 32, b"A" * 32)
    db_session.get(SyncGenerationModel, generation).status = "RECOVERY_INCOMPLETE"
    db_session.commit()
    path = tmp_path / "evidencia.coopera-data"
    with _as_peer(monkeypatch, "par-rec"):
        SyncManagementService(db_session, sender).export_recovery_evidence(peer_id="par-rec", output_path=path)
    result = SyncManagementService(db_session, receiver).compare_recovery_package(peer_id="par-rec", package_path=path)
    assert result.matching_count == 1
    assert not result.divergent and not result.only_local and not result.only_remote
    assert db_session.get(SyncGenerationModel, generation).status == "RECOVERY_INCOMPLETE"


def test_recovery_ui_allows_evidence_exchange_but_not_normal_sync(db_session):
    from PySide6.QtWidgets import QApplication

    from coopera.presentation.views.sync_view import SyncView

    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    keystore = FakeSecureChannelKeyStore()
    _setup_paired_channel(db_session, generation, "par-rec", keystore, b"A" * 32, b"B" * 32)
    db_session.get(SyncGenerationModel, generation).status = "RECOVERY_INCOMPLETE"
    db_session.commit()
    app = QApplication.instance() or QApplication([])
    view = SyncView(sync_service=SyncManagementService(db_session, keystore))
    try:
        view.refresh()
        app.processEvents()
        assert view.btn_export_evidence.isEnabled()
        assert view.btn_compare_evidence.isEnabled()
        assert not view.btn_export_pkg.isEnabled()
        assert not view.btn_import_pkg.isEnabled()
    finally:
        view.close()


def test_recovery_evidence_includes_events_received_by_an_independent_station(db_session, tmp_path, monkeypatch):
    import sqlite3

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from coopera.infrastructure.database.connection import DatabaseManager

    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    sender_keys, receiver_keys = FakeSecureChannelKeyStore(), FakeSecureChannelKeyStore()
    pairing = _setup_paired_channel(db_session, generation, "par-rec", sender_keys, b"A" * 32, b"B" * 32)
    receiver_keys.store_channel_keys(pairing.channel_key_ref, b"B" * 32, b"A" * 32)
    receiver_path = tmp_path / "independent.sqlite"
    with sqlite3.connect(DatabaseManager.get_active_db_path()) as source, sqlite3.connect(receiver_path) as destination:
        source.backup(destination)
    source.close()
    destination.close()
    MemberService().create_member(MemberCreateDTO(name="Registro sintético"))
    batch = SyncBatchExportService(db_session).export_batch_from_sequence()
    package = tmp_path / "independent.coopera-data"
    with _as_peer(monkeypatch, "par-rec"):
        SyncManagementService(db_session, sender_keys).export_recovery_evidence(peer_id="par-rec", output_path=package)
    engine = create_engine(f"sqlite:///{receiver_path.as_posix()}")
    try:
        with Session(engine) as receiver:
            comparison = SyncManagementService(receiver, receiver_keys).compare_recovery_package(peer_id="par-rec", package_path=package)
            assert comparison.matching_count == 0
            assert comparison.only_remote == ((batch.origin_device_id, batch.events[0].sequence),)
            SyncInboxService(receiver).ingest_batch(batch)
            service = SyncManagementService(receiver, receiver_keys)
            evidence = service.get_recovery_evidence()
            assert evidence.generation_id == generation
            assert [(e.event_id, e.fingerprint) for e in evidence.events] == [
                (batch.events[0].event_id, batch.events[0].event_fingerprint)
            ]
            comparison = service.compare_recovery_package(peer_id="par-rec", package_path=package)
            assert comparison.matching_count == 1
            assert not comparison.only_remote and not comparison.divergent
    finally:
        engine.dispose()


def test_failed_restore_preserves_original_operational_generation(
    db_session,
    backup_service,
    restore_coordinator,
    tmp_path,
    monkeypatch,
):
    from coopera.application.session_context import SessionContext
    from coopera.domain.backup_exceptions import RestoreFailedError

    operator = SessionContext.get_current_user()
    generation = SyncActivationService(db_session).execute_initial_hub_activation(
        config.sync.device_id
    )
    first = MemberService().create_member(MemberCreateDTO(name="Antes do backup"))
    backup = backup_service.create_backup(destination_dir=tmp_path)
    later = MemberService().create_member(MemberCreateDTO(name="Depois do backup"))
    db_session.close()
    validate = restore_coordinator._validate_active_database
    attempts = 0

    def fail_first_validation():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("falha sintética após substituição")
        return validate()

    monkeypatch.setattr(restore_coordinator, "_validate_active_database", fail_first_validation)
    with pytest.raises(RestoreFailedError, match="base original foi recuperada"):
        restore_coordinator.restore_backup(backup.file_path)
    SessionContext.set_current_user(operator)
    fresh = SyncEventRepository()
    assert fresh.session.get(SyncGenerationModel, generation).status == "ACTIVE"
    resumed = MemberService().create_member(MemberCreateDTO(name="Após rollback"))
    assert {m.id for m in MemberService().list_members()} == {first.id, later.id, resumed.id}
    sequences = fresh.session.scalars(
        select(SyncEventModel.sequence)
        .where(SyncEventModel.protocol_version == 1)
        .order_by(SyncEventModel.sequence)
    ).all()
    assert sequences == [1, 2, 3]
