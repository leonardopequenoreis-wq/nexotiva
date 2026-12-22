# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Aplicação controlada da quarentena: os eventos devolvidos voltam à base, a geração continua bloqueada.

R é a estação restaurada (bloqueada). P é um par simulado num segundo arquivo SQLite (ver
``test_recovery_quarantine``). Os eventos perdidos são construídos com payload, hash de estado e
impressão digital coerentes, como um lançamento real.
"""

import hashlib
import json
import uuid
from dataclasses import replace

import pytest
from sqlalchemy import func, select

from coopera.application.session_context import SessionContext
from coopera.application.sync.contracts import (
    SyncEventV1,
    compute_event_fingerprint_v1,
    jcs_canonical_bytes,
)
from coopera.application.sync.projections import project_sync_payload
from coopera.application.sync.reconciliation_service import SyncReconciliationService
from coopera.domain.exceptions import PermissionDeniedError, SyncCausalError, ValidationError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import (
    AuditLogModel,
    MemberModel,
    SyncEntityHeadModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncInboxEventModel,
    SyncOriginStateModel,
    SyncSequenceCounterModel,
)
from tests.integration import test_recovery_quarantine as quarantine_tests

PEER = quarantine_tests.PEER
OTHER = "estacao-q"
R_MEMBER = quarantine_tests.R_MEMBER
_audit = quarantine_tests._audit
_template = quarantine_tests._template
_into_inbox = quarantine_tests._into_inbox
_block = quarantine_tests._block
_ask_events = quarantine_tests._ask_events
stations = quarantine_tests.stations
quarantine_dir = quarantine_tests.quarantine_dir


def _lost(template: SyncEventV1, sequence: int, name: str, *, origin: str | None = None) -> SyncEventV1:
    """CREATE coerente (payload.id = entity_id, hash do estado projetado) que R perdeu."""
    entity_id = str(uuid.uuid4())
    payload = project_sync_payload("Member", {**template.payload, "id": entity_id, "name": name})
    state_hash = hashlib.sha256(jcs_canonical_bytes(payload)).hexdigest()
    event = replace(
        template, event_id=str(uuid.uuid4()), sequence=sequence, entity_id=entity_id, payload=payload,
        origin_device_id=origin or template.origin_device_id,
        new_state_hash=state_hash,
    )
    fields = {k: v for k, v in event.to_dict().items() if k != "event_fingerprint"}
    fields.update(operation=event.operation, created_at_utc=event.created_at_utc)
    return replace(event, event_fingerprint=compute_event_fingerprint_v1(**fields))


def _state(db_session):
    db_session.expire_all()
    return (
        db_session.scalar(select(func.count()).select_from(SyncEventModel)),
        db_session.scalar(select(func.count()).select_from(SyncInboxEventModel)),
        tuple(sorted(db_session.scalars(select(MemberModel.name)))),
        tuple(sorted(db_session.execute(select(SyncSequenceCounterModel.origin_device_id,
                                               SyncSequenceCounterModel.last_sequence)).all())),
        tuple(sorted(db_session.execute(select(
            SyncOriginStateModel.origin_device_id, SyncOriginStateModel.last_applied_contiguous_sequence,
            SyncOriginStateModel.custody_contiguous_sequence, SyncOriginStateModel.highest_seen_sequence,
        )).all())),
        db_session.scalar(select(func.count()).select_from(SyncEntityHeadModel)),
    )


def _quarantine(st, monkeypatch, tmp_path, events):
    for event in events:
        _into_inbox(st["p_session"], event)
    package = _ask_events(st, monkeypatch, tmp_path)
    return st["r"].quarantine_recovery_events(peer_id=PEER, package_path=package)


def test_recovered_events_are_applied_in_causal_order_and_generation_stays_blocked(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    template = _template(db_session, st["r_id"])
    own = [_lost(template, 2, "Perdida R2"), _lost(template, 3, "Perdida R3")]
    other = _lost(template, 1, "Lançada em Q", origin=OTHER)
    _block(db_session, st["generation"])
    _quarantine(st, monkeypatch, tmp_path, [*own, other])
    assert st["r"].get_recovery_coverage().quarantined_sequences == (2, 3)

    result = st["r"].apply_recovery_quarantine()

    assert result.applied_own_sequences == (2, 3)
    assert result.applied_other == ((OTHER, 1),)
    assert result.generation_status == "RECOVERY_INCOMPLETE"
    db_session.expire_all()
    assert db_session.get(SyncGenerationModel, st["generation"]).status == "RECOVERY_INCOMPLETE"
    assert {m.name for m in db_session.scalars(select(MemberModel))} == {
        R_MEMBER, "Perdida R2", "Perdida R3", "Lançada em Q",
    }
    # Os próprios voltam ao journal com a identidade original; contador e fronteira acompanham.
    journal = {
        row.sequence: row for row in db_session.scalars(
            select(SyncEventModel).where(SyncEventModel.origin_device_id == st["r_id"])
        )
    }
    assert sorted(journal) == [1, 2, 3]
    for event in own:
        assert journal[event.sequence].event_id == event.event_id
        assert journal[event.sequence].event_fingerprint == event.event_fingerprint
    counters = dict(db_session.execute(select(SyncSequenceCounterModel.origin_device_id,
                                              SyncSequenceCounterModel.last_sequence)).all())
    assert counters == {st["r_id"]: 3}
    own_state = db_session.scalars(select(SyncOriginStateModel).where(
        SyncOriginStateModel.origin_device_id == st["r_id"])).one()
    assert (own_state.highest_seen_sequence, own_state.custody_contiguous_sequence,
            own_state.last_applied_contiguous_sequence) == (3, 3, 3)
    # O de outro dispositivo entra na inbox como aplicado, com a fronteira da origem avançada.
    inbox = db_session.scalars(select(SyncInboxEventModel).where(
        SyncInboxEventModel.origin_device_id == OTHER)).one()
    assert (inbox.event_id, inbox.status, inbox.event_fingerprint) == (other.event_id, "APPLIED",
                                                                        other.event_fingerprint)
    other_state = db_session.scalars(select(SyncOriginStateModel).where(
        SyncOriginStateModel.origin_device_id == OTHER)).one()
    assert (other_state.last_applied_contiguous_sequence, other_state.custody_contiguous_sequence) == (1, 1)
    # Cabeças apontam para os eventos e conferem com o estado gravado.
    for event in [*own, other]:
        head = db_session.scalars(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.entity_id == event.entity_id)).one()
        assert (head.event_id, head.sequence, head.state_hash) == (
            event.event_id, event.sequence, event.new_state_hash)

    coverage = st["r"].get_recovery_coverage()
    assert coverage.quarantined_sequences == () and coverage.other_quarantined == ()
    assert coverage.missing_sequences == ()
    codes = {blocker.code for blocker in st["r"].get_recovery_readiness().blockers}
    assert "QUARENTENA_AINDA_NAO_APLICADA" not in codes

    record = _audit(db_session, "SyncRecoveryQuarantineApply")[-1]
    assert record["applied_own_ranges"] == [[2, 3]]
    assert record["applied_other"] == {OTHER: [[1, 1]]}
    assert record["counter_before"] == 1 and record["counter_after"] == 3
    assert record["generation_status"] == "RECOVERY_INCOMPLETE"
    assert "Perdida" not in json.dumps(record) and "Lançada" not in json.dumps(record)

    # Segunda execução: nada a aplicar, nenhum registro novo, nada muda.
    before = _state(db_session)
    again = st["r"].apply_recovery_quarantine()
    assert again.nothing_to_apply and again.applied_own_sequences == () and again.applied_other == ()
    assert _state(db_session) == before
    assert len(_audit(db_session, "SyncRecoveryQuarantineApply")) == 1


def test_refuses_outside_coordinated_recovery(db_session, stations, quarantine_dir):
    before = _state(db_session)
    with pytest.raises(SyncCausalError, match="recuperação coordenada"):
        stations["r"].apply_recovery_quarantine()
    assert _state(db_session) == before


def test_requires_device_management_permission(db_session, stations, quarantine_dir):
    _block(db_session, stations["generation"])
    current = SessionContext.get_current_user()
    SessionContext.set_current_user(replace(current, role=UserRole.GESTOR))
    with pytest.raises(PermissionDeniedError):
        stations["r"].apply_recovery_quarantine()


def test_gap_in_own_sequence_refuses_everything(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    """R:2 não voltou de nenhum par: R:3 não pode ser aplicado antes dele, e nada é aplicado."""
    st = stations
    template = _template(db_session, st["r_id"])
    _block(db_session, st["generation"])
    _quarantine(st, monkeypatch, tmp_path, [_lost(template, 3, "Perdida R3"),
                                             _lost(template, 1, "Lançada em Q", origin=OTHER)])
    before = _state(db_session)
    with pytest.raises(SyncCausalError, match="ordem causal") as refused:
        st["r"].apply_recovery_quarantine()
    assert "Nada foi aplicado" in str(refused.value)
    assert _state(db_session) == before
    assert _audit(db_session, "SyncRecoveryQuarantineApply") == []


def test_stored_state_not_matching_event_refuses_everything(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """O protocolo já garante payload e hash coerentes; aqui o estado *gravado* sai diferente
    (por exemplo, perda na conversão para o banco) no segundo evento: nada pode ficar aplicado."""
    st = stations
    template = _template(db_session, st["r_id"])
    _block(db_session, st["generation"])
    _quarantine(st, monkeypatch, tmp_path, [_lost(template, 2, "Perdida R2"), _lost(template, 3, "Perdida R3")])
    original = SyncReconciliationService._current_entity_canonical_payload_json
    calls = []

    def stored_payload(self, entity_type, entity_id):
        calls.append(entity_id)
        text = original(self, entity_type, entity_id)
        return text.replace("Perdida R3", "Perdida R3 alterada") if len(calls) == 2 else text

    monkeypatch.setattr(SyncReconciliationService, "_current_entity_canonical_payload_json", stored_payload)
    before = _state(db_session)
    with pytest.raises(ValidationError, match="não confere"):
        st["r"].apply_recovery_quarantine()
    assert _state(db_session) == before
    assert _audit(db_session, "SyncRecoveryQuarantineApply") == []


def test_damaged_copy_refuses_everything(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    st = stations
    template = _template(db_session, st["r_id"])
    _block(db_session, st["generation"])
    result = _quarantine(st, monkeypatch, tmp_path, [_lost(template, 2, "Perdida R2")])
    stored = quarantine_dir / f"{result.package_sha256}.coopera-data"
    stored.write_bytes(stored.read_bytes() + b"x")
    before = _state(db_session)
    with pytest.raises(ValidationError, match="danificad"):
        st["r"].apply_recovery_quarantine()
    assert _state(db_session) == before


def test_divergence_refuses_everything(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    """Sem a decisão do administrador (``exclude_divergent``), qualquer divergência bloqueia tudo."""
    st = stations
    template = _template(db_session, st["r_id"])
    st["p_session"].query(SyncEventModel).filter(SyncEventModel.origin_device_id == st["r_id"]).delete()
    st["p_session"].commit()
    _block(db_session, st["generation"])
    _quarantine(st, monkeypatch, tmp_path, [_lost(template, 1, "Outra R1"), _lost(template, 2, "Perdida R2")])
    assert st["r"].get_recovery_coverage().divergent_sequences == (1,)
    before = _state(db_session)
    with pytest.raises(SyncCausalError, match="divergên"):
        st["r"].apply_recovery_quarantine()
    assert _state(db_session) == before


def test_tampered_copy_with_same_name_is_refused(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    """A cópia é reaberta com autenticação: trocar o arquivo guardado não passa despercebido."""
    st = stations
    template = _template(db_session, st["r_id"])
    _block(db_session, st["generation"])
    result = _quarantine(st, monkeypatch, tmp_path, [_lost(template, 2, "Perdida R2")])
    stored = quarantine_dir / f"{result.package_sha256}.coopera-data"
    data = bytearray(stored.read_bytes())
    data[len(data) // 2] ^= 0x01
    stored.write_bytes(bytes(data))
    before = _state(db_session)
    with pytest.raises((ValidationError, SyncCausalError)):
        st["r"].apply_recovery_quarantine()
    assert _state(db_session) == before


def test_result_text_is_plain_portuguese_and_says_still_blocked():
    from coopera.application.sync.recovery_apply import RecoveryApplyResultDTO
    from coopera.presentation.views.sync_view import SyncView

    result = RecoveryApplyResultDTO(
        generation_id="g", generation_status="RECOVERY_INCOMPLETE", applied_own_sequences=(2, 3),
        applied_other=((OTHER, 1),), packages_used=1, counter_before=1, counter_after=3, nothing_to_apply=False,
    )
    text = SyncView.format_recovery_apply(result)
    assert "2 a 3" in text and f"{OTHER}: 1" in text and "de 1 para 3" in text
    assert "continua bloqueada" in text
    nothing = SyncView.format_recovery_apply(replace(result, nothing_to_apply=True))
    assert nothing.startswith("Não há eventos guardados") and "continua bloqueada" in nothing


def test_guard_record_not_matching_reopened_copy_refuses_everything(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """Registro de guarda adulterado (intervalos editados, mesmo SHA-256): a cópia reaberta não
    coincide com o registrado, e nada é aplicado."""
    st = stations
    template = _template(db_session, st["r_id"])
    _block(db_session, st["generation"])
    _quarantine(st, monkeypatch, tmp_path, [_lost(template, 2, "Perdida R2"), _lost(template, 3, "Perdida R3")])
    row = db_session.scalars(select(AuditLogModel).where(
        AuditLogModel.entity_name == "SyncRecoveryQuarantine")).one()
    details = json.loads(row.details_json)
    details["recovered_ranges"] = [[2, 2]]
    row.details_json = json.dumps(details)
    db_session.commit()
    assert st["r"].get_recovery_coverage().quarantined_sequences == (2,)
    before = _state(db_session)
    with pytest.raises(SyncCausalError, match="não coincide"):
        st["r"].apply_recovery_quarantine()
    assert _state(db_session) == before


def _lost_origin(template: SyncEventV1, sequence: int, member_id: str, *, origin: str,
                 created_at_utc) -> SyncEventV1:
    """CREATE de ``ProductionOrigin`` (chave estrangeira para ``members``) lançado em outra estação."""
    entity_id = str(uuid.uuid4())
    payload = project_sync_payload("ProductionOrigin", {
        "id": entity_id, "member_id": member_id, "description": "Lote sintético da várzea",
        "version": template.payload["version"], "deleted_at": None,
        "created_at": template.payload["created_at"], "updated_at": template.payload["updated_at"],
    })
    event = replace(
        template, event_id=str(uuid.uuid4()), sequence=sequence, entity_type="ProductionOrigin",
        entity_id=entity_id, payload=payload, origin_device_id=origin, created_at_utc=created_at_utc,
        new_state_hash=hashlib.sha256(jcs_canonical_bytes(payload)).hexdigest(),
    )
    fields = {k: v for k, v in event.to_dict().items() if k != "event_fingerprint"}
    fields.update(operation=event.operation, created_at_utc=event.created_at_utc)
    return replace(event, event_fingerprint=compute_event_fingerprint_v1(**fields))


def test_dependent_event_from_station_with_late_clock_waits_for_its_dependency(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """Relógio atrasado (ensaio com vendas, 4/12/2026): a ordem por data não basta.

    Q lançou uma origem de produção para a cooperada que R cadastrou (R:2), mas o relógio de Q
    estava atrasado e o evento de Q tem data anterior ao cadastro. A aplicação precisa esperar a
    cooperada existir em vez de recusar ou gravar a origem órfã.
    """
    from datetime import timedelta

    from coopera.infrastructure.database.models import ProductionOriginModel

    st = stations
    template = _template(db_session, st["r_id"])
    member = _lost(template, 2, "Cooperada da origem")
    early = template.created_at_utc - timedelta(hours=6)
    origin = _lost_origin(template, 1, member.entity_id, origin=OTHER, created_at_utc=early)
    assert origin.created_at_utc < member.created_at_utc
    _block(db_session, st["generation"])
    _quarantine(st, monkeypatch, tmp_path, [member, origin])

    result = st["r"].apply_recovery_quarantine()

    assert result.applied_own_sequences == (2,) and result.applied_other == ((OTHER, 1),)
    db_session.expire_all()
    stored = db_session.get(ProductionOriginModel, origin.entity_id)
    assert stored is not None and stored.member_id == member.entity_id
    record = _audit(db_session, "SyncRecoveryQuarantineApply")[-1]
    assert record["applied_own_ranges"] == [[2, 2]] and record["applied_other"] == {OTHER: [[1, 1]]}


def test_own_recovered_records_stay_local_and_others_stay_synced(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """Ensaio com cancelamentos (4/12/2026): a estação continua dona dos próprios lançamentos.

    Sem isso, uma venda própria recuperada ficava marcada como vinda de outra estação e ninguém
    mais conseguia cancelá-la. A marcação não entra no estado conferido pelo hash.
    """
    st = stations
    template = _template(db_session, st["r_id"])
    own = _lost(template, 2, "Própria recuperada")
    other = _lost(template, 1, "De outra estação", origin=OTHER)
    _block(db_session, st["generation"])
    _quarantine(st, monkeypatch, tmp_path, [own, other])

    st["r"].apply_recovery_quarantine()

    db_session.expire_all()
    rows = {m.id: m for m in db_session.scalars(select(MemberModel))}
    assert (rows[own.entity_id].sync_status, rows[own.entity_id].device_id) == ("LOCAL_ONLY", st["r_id"])
    assert (rows[other.entity_id].sync_status, rows[other.entity_id].device_id) == ("SYNCED", OTHER)
    for event in (own, other):
        stored = SyncReconciliationService(db_session)._current_entity_canonical_payload_json(
            "Member", event.entity_id)
        assert hashlib.sha256(stored.encode("utf-8")).hexdigest() == event.new_state_hash
