# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Evidência de recuperação V2: estado, fronteiras, emissor e validação estrita.

Todos os ensaios usam bases SQLite sintéticas e descartáveis. Quando há "duas estações",
são dois arquivos SQLite abertos no mesmo processo, não duas instalações independentes.
"""

import json
import sqlite3
import uuid
from dataclasses import asdict, replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from coopera.application.dtos import MemberCreateDTO
from coopera.application.member_service import MemberService
from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.contracts import jcs_canonical_bytes
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.management_service import (
    RecoveryEventEvidenceDTO,
    SyncManagementService,
)
from coopera.application.sync.reconciliation_service import SyncReconciliationService
from coopera.config import config
from coopera.domain.exceptions import SyncCausalError, ValidationError
from coopera.infrastructure.database.models import (
    SyncGenerationModel,
    SyncPairingModel,
    SyncPeerModel,
)
from coopera.infrastructure.sync import recovery_transport
from coopera.infrastructure.sync.package_transport import SyncPackageTransport
from coopera.infrastructure.sync.recovery_transport import RecoveryEvidenceTransport
from tests.integration.sync_wire import wire_complete
from tests.integration.test_sync_three_stations import _event, _ingest
from tests.integration.test_sync_transport_and_recovery import _setup_paired_channel

PEER = "estacao-par"


def _member_raw(name: str) -> dict:
    now = datetime.now(UTC)
    return wire_complete("Member", {
        "id": str(uuid.uuid4()), "name": name, "is_active": True, "version": 1,
        "deleted_at": None, "created_at": now, "updated_at": now,
    })


def _paired(db_session):
    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    sender, receiver = FakeSecureChannelKeyStore(), FakeSecureChannelKeyStore()
    pairing = _setup_paired_channel(db_session, generation, PEER, sender, b"A" * 32, b"B" * 32)
    receiver.store_channel_keys(pairing.channel_key_ref, b"B" * 32, b"A" * 32)
    return generation, pairing, sender, receiver


def _valid_payload(db_session, generation: str) -> dict:
    meta_dataset = db_session.get(SyncGenerationModel, generation).dataset_id
    return {
        "dataset_id": meta_dataset,
        "generation_id": generation,
        "producer_device_id": PEER,
        "generation_status": "ACTIVE",
        "captured_at_utc": "2026-12-03T10:00:00.000000Z",
        "challenge_nonce": None,
        "frontiers": [{
            "origin_device_id": PEER, "counter_last_sequence": 1, "highest_seen_sequence": None,
            "custody_contiguous_sequence": None, "last_applied_contiguous_sequence": None,
        }],
        "events": [{
            "origin_device_id": PEER, "sequence": 1, "event_id": str(uuid.uuid4()),
            "fingerprint": "c" * 64, "state": "JOURNAL",
        }],
    }


def _write_signed(db_session, sender, payload, path, *, kind="RECOVERY_EVIDENCE_V2"):
    """Simula o par autêntico produzindo conteúdo arbitrário com a chave legítima."""
    raw = payload if isinstance(payload, bytes) else jcs_canonical_bytes(payload)
    return RecoveryEvidenceTransport(db_session, sender)._write_package(
        output_path=path, peer_id=PEER,
        sync_generation_id=db_session.get(SyncPairingModel, _pairing_id(db_session)).sync_generation_id,
        package_kind=kind, payload_filename="evidence.json", payload_bytes=raw,
    )


def _pairing_id(db_session) -> str:
    return db_session.scalar(select(SyncPairingModel.pairing_id).where(SyncPairingModel.peer_id == PEER))


def test_evidence_distinguishes_received_applied_and_local_journal(db_session):
    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    MemberService().create_member(MemberCreateDTO(name="Pessoa sintética local"))
    remote = _event(gen_id=generation, origin="estacao-a", sequence=1, entity_type="Member",
                    raw=_member_raw("Pessoa sintética remota"))
    _ingest(db_session, generation, "estacao-a", [remote])
    service = SyncManagementService(db_session, FakeSecureChannelKeyStore())

    received = service.get_recovery_evidence()
    states = {(e.origin_device_id, e.sequence): e.state for e in received.events}
    assert states == {(config.sync.device_id, 1): "JOURNAL", ("estacao-a", 1): "RECEIVED"}
    assert received.producer_device_id == config.sync.device_id
    assert received.generation_status == "ACTIVE"
    frontiers = {f.origin_device_id: f for f in received.frontiers}
    assert frontiers[config.sync.device_id].counter_last_sequence == 1
    assert frontiers["estacao-a"].highest_seen_sequence == 1
    assert frontiers["estacao-a"].last_applied_contiguous_sequence == 0

    SyncReconciliationService(db_session).reconcile_origin_stream("estacao-a")
    applied = service.get_recovery_evidence()
    assert {(e.origin_device_id, e.sequence): e.state for e in applied.events}[("estacao-a", 1)] == "APPLIED"
    assert {f.origin_device_id: f for f in applied.frontiers}["estacao-a"].last_applied_contiguous_sequence == 1

    # A mesma identidade com estado diferente não é divergência de evento, mas é exibida.
    comparison = service.compare_recovery_evidence(received)
    assert comparison.divergent == ()
    assert comparison.matching_count == 2
    assert comparison.state_differences == (("estacao-a", 1, "APPLIED", "RECEIVED"),)
    assert "Pessoa sintética" not in repr(applied)


def test_restored_base_reports_local_sequences_known_only_by_peer(
    db_session, backup_service, restore_coordinator, tmp_path
):
    """Após restaurar, sequências próprias vistas pelos pares devem aparecer como risco explícito."""
    from sqlalchemy.orm import Session

    from coopera.application.session_context import SessionContext
    from coopera.infrastructure.database.connection import DatabaseManager

    operator = SessionContext.get_current_user()
    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    MemberService().create_member(MemberCreateDTO(name="Antes do backup 1"))
    MemberService().create_member(MemberCreateDTO(name="Antes do backup 2"))
    backup = backup_service.create_backup(destination_dir=tmp_path)
    MemberService().create_member(MemberCreateDTO(name="Depois do backup"))
    # O par recebeu as três sequências; aqui a evidência dele é simulada sem transporte.
    peer_view = replace(
        SyncManagementService(db_session, FakeSecureChannelKeyStore()).get_recovery_evidence(),
        producer_device_id=PEER,
    )
    db_session.close()
    assert restore_coordinator.restore_backup(backup.file_path).success
    SessionContext.set_current_user(operator)
    with Session(DatabaseManager.get_engine()) as session:
        assert session.get(SyncGenerationModel, generation).status == "RECOVERY_INCOMPLETE"
        comparison = SyncManagementService(session, FakeSecureChannelKeyStore()).compare_recovery_evidence(peer_view)
        assert comparison.local_origin_unknown_locally == ((config.sync.device_id, 3),)
        assert comparison.local_origin_counter == 2
        assert comparison.remote_highest_local_origin_sequence == 3
        assert comparison.sequence_reuse_risk
        assert session.get(SyncGenerationModel, generation).status == "RECOVERY_INCOMPLETE"


def test_authenticated_evidence_binds_producer_peer_and_capture_time(db_session, tmp_path):
    generation, _, sender, receiver = _paired(db_session)
    path = _write_signed(db_session, sender, _valid_payload(db_session, generation), tmp_path / "ok.coopera-data")
    comparison = SyncManagementService(db_session, receiver).compare_recovery_package(peer_id=PEER, package_path=path)
    assert comparison.peer_device_id == PEER
    assert comparison.remote_captured_at_utc == "2026-12-03T10:00:00.000000Z"
    assert comparison.only_remote == ((PEER, 1),)
    assert not comparison.sequence_reuse_risk


def _mutations(base: dict):
    def ev(**changes):
        data = json.loads(json.dumps(base))
        data["events"][0].update(changes)
        return data

    def top(**changes):
        data = json.loads(json.dumps(base))
        data.update(changes)
        return data

    dup = json.loads(json.dumps(base))
    dup["events"].append(dict(dup["events"][0], event_id=str(uuid.uuid4())))
    extra_event_key = ev()
    extra_event_key["events"][0]["payload"] = {"name": "não deveria existir"}
    bad_frontier = json.loads(json.dumps(base))
    bad_frontier["frontiers"][0]["counter_last_sequence"] = "1"
    dup_frontier = json.loads(json.dumps(base))
    dup_frontier["frontiers"].append(dict(dup_frontier["frontiers"][0]))
    return {
        "produtor_diferente": top(producer_device_id="outra-estacao"),
        "produtor_local": top(producer_device_id=config.sync.device_id),
        "sequencia_bool": ev(sequence=True),
        "sequencia_texto": ev(sequence="1"),
        "sequencia_zero": ev(sequence=0),
        "estado_invalido": ev(state="QUALQUER"),
        "impressao_maiuscula": ev(fingerprint="C" * 64),
        "impressao_curta": ev(fingerprint="c" * 10),
        "event_id_nao_uuid": ev(event_id="x"),
        "slot_duplicado": dup,
        "campo_extra_evento": extra_event_key,
        "status_geracao_invalido": top(generation_status="CLOSED"),
        "data_invalida": top(captured_at_utc="ontem"),
        "fronteira_tipo_invalido": bad_frontier,
        "fronteira_duplicada": dup_frontier,
        "evento_nao_objeto": top(events=["x"]),
        "raiz_nao_objeto": [1, 2],
        "geracao_divergente": top(generation_id=str(uuid.uuid4())),
        "desafio_invalido": top(challenge_nonce="X" * 64),
        "desafio_tipo": top(challenge_nonce=1),
    }


@pytest.mark.parametrize("case", list(_mutations({"events": [{}], "frontiers": [{}]}).keys()))
def test_authenticated_but_inconsistent_evidence_is_rejected(db_session, tmp_path, case):
    generation, _, sender, receiver = _paired(db_session)
    payload = _mutations(_valid_payload(db_session, generation))[case]
    path = _write_signed(db_session, sender, payload, tmp_path / f"{case}.coopera-data")
    with pytest.raises(ValidationError, match="Evidência de recuperação inválida"):
        RecoveryEvidenceTransport(db_session, receiver).import_evidence(PEER, path)


def test_evidence_with_too_many_events_is_rejected_before_building_dtos(db_session, tmp_path, monkeypatch):
    generation, _, sender, receiver = _paired(db_session)
    payload = _valid_payload(db_session, generation)
    payload["events"] = [
        dict(payload["events"][0], sequence=i, event_id=str(uuid.uuid4())) for i in range(1, 5)
    ]
    path = _write_signed(db_session, sender, payload, tmp_path / "grande.coopera-data")
    monkeypatch.setattr(recovery_transport, "MAX_RECOVERY_EVIDENCE_EVENTS", 3)
    with pytest.raises(ValidationError, match="limite"):
        RecoveryEvidenceTransport(db_session, receiver).import_evidence(PEER, path)
    monkeypatch.setattr(recovery_transport, "MAX_RECOVERY_EVIDENCE_EVENTS", 4)
    assert len(RecoveryEvidenceTransport(db_session, receiver).import_evidence(PEER, path).events) == 4


def test_previous_evidence_format_is_not_accepted(db_session, tmp_path):
    generation, _, sender, receiver = _paired(db_session)
    old = {"dataset_id": "x", "generation_id": generation, "events": []}
    path = _write_signed(db_session, sender, old, tmp_path / "v1.coopera-data", kind="RECOVERY_EVIDENCE_V1")
    with pytest.raises(ValidationError, match="Tipo de pacote divergente"):
        RecoveryEvidenceTransport(db_session, receiver).import_evidence(PEER, path)


def test_reflected_own_evidence_fails_authentication(db_session, tmp_path):
    _, _, sender, _ = _paired(db_session)
    path = tmp_path / "propria.coopera-data"
    SyncManagementService(db_session, sender).export_recovery_evidence(peer_id=PEER, output_path=path)
    with pytest.raises(SyncCausalError, match="HMAC"):
        SyncManagementService(db_session, sender).compare_recovery_package(peer_id=PEER, package_path=path)


@pytest.mark.parametrize("failure", ["peer_revogado", "pareamento_inativo", "chaves_ausentes"])
def test_evidence_validation_fails_closed_without_trust(db_session, tmp_path, failure):
    generation, pairing, sender, receiver = _paired(db_session)
    path = _write_signed(db_session, sender, _valid_payload(db_session, generation), tmp_path / "e.coopera-data")
    if failure == "peer_revogado":
        db_session.get(SyncPeerModel, PEER).status = "REVOKED"
    elif failure == "pareamento_inativo":
        db_session.get(SyncPairingModel, pairing.pairing_id).status = "SUPERSEDED"
    else:
        receiver.delete_channel_keys(pairing.channel_key_ref)
    db_session.commit()
    with pytest.raises(SyncCausalError):
        SyncManagementService(db_session, receiver).compare_recovery_package(peer_id=PEER, package_path=path)
    assert db_session.get(SyncGenerationModel, generation).status == "ACTIVE"


def test_non_integer_channel_epoch_is_a_validation_error_before_hmac(db_session, tmp_path):
    import zipfile

    generation, _, sender, receiver = _paired(db_session)
    path = _write_signed(db_session, sender, _valid_payload(db_session, generation), tmp_path / "e.coopera-data")
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        payload = archive.read("evidence.json")
    for bad in ("x", 1.0, True, None):
        manifest["channel_epoch"] = bad
        altered = tmp_path / "epoca.coopera-data"
        with zipfile.ZipFile(altered, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            archive.writestr("evidence.json", payload)
        with pytest.raises(ValidationError, match="channel_epoch"):
            SyncPackageTransport(db_session, receiver)._read_and_verify_package(
                package_path=altered, expected_peer_id=PEER,
                expected_kind="RECOVERY_EVIDENCE_V2", expected_payload_filename="evidence.json",
            )
        with pytest.raises(ValidationError, match="channel_epoch"):
            RecoveryEvidenceTransport(db_session, receiver).import_evidence(PEER, altered)


def test_evidence_capture_uses_one_read_snapshot(db_session, monkeypatch):
    """Um commit concorrente entre as leituras não pode misturar fotografias diferentes."""
    from coopera.application.sync import management_service as module
    from coopera.infrastructure.database.connection import DatabaseManager

    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    MemberService().create_member(MemberCreateDTO(name="Sintético"))
    db_session.close()
    original = module._read_evidence_events

    def read_then_concurrent_commit(session, generation_id):
        rows = original(session, generation_id)
        with sqlite3.connect(DatabaseManager.get_active_db_path(), timeout=5) as other:
            other.execute(
                "UPDATE sync_sequence_counters SET last_sequence = last_sequence + 5 "
                "WHERE sync_generation_id = ? AND origin_device_id = ?",
                (generation, config.sync.device_id),
            )
        other.close()
        return rows

    monkeypatch.setattr(module, "_read_evidence_events", read_then_concurrent_commit)
    evidence = SyncManagementService(keystore=FakeSecureChannelKeyStore()).get_recovery_evidence()
    counter = {f.origin_device_id: f for f in evidence.frontiers}[config.sync.device_id]
    assert counter.counter_last_sequence == max(e.sequence for e in evidence.events) == 1


def test_comparison_dto_has_no_business_payload(db_session):
    SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    MemberService().create_member(MemberCreateDTO(name="Nome sigiloso", cpf=None))
    evidence = SyncManagementService(db_session, FakeSecureChannelKeyStore()).get_recovery_evidence()
    serialized = json.dumps(asdict(evidence))
    assert "Nome sigiloso" not in serialized
    assert set(asdict(evidence.events[0])) == {"origin_device_id", "sequence", "event_id", "fingerprint", "state"}
    assert isinstance(evidence.events[0], RecoveryEventEvidenceDTO)


def test_ui_text_explains_risk_and_limits_of_the_comparison():
    from coopera.application.sync.management_service import RecoveryComparisonDTO
    from coopera.presentation.views.sync_view import SyncView

    base = RecoveryComparisonDTO(
        matching_count=2, only_local=(), only_remote=(("local", 3),), divergent=(),
        local_origin_unknown_locally=(("local", 3),), local_origin_counter=2,
        remote_highest_local_origin_sequence=3, local_device_id="local",
        remote_producer_device_id=PEER, remote_generation_status="ACTIVE",
        remote_captured_at_utc="2026-12-03T10:00:00.000000Z", peer_device_id=PEER,
    )
    risky = SyncView.format_recovery_comparison(base)
    assert "ATENÇÃO" in risky and "maior número conhecido lá: 3" in risky and "aqui: 2" in risky
    assert PEER in risky and "2026-12-03T10:00:00.000000Z" in risky
    assert "não significa “aplicado”" in risky and "continua bloqueada" in risky
    calm = SyncView.format_recovery_comparison(replace(
        base, only_remote=(), local_origin_unknown_locally=(), remote_highest_local_origin_sequence=2,
    ))
    assert "ATENÇÃO" not in calm and "momento da captura" in calm and "continua bloqueada" in calm
