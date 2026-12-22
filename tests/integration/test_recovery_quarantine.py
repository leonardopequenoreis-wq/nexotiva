# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Devolução dos próprios eventos perdidos por um par, guardados em quarentena sem aplicar.

R é a estação local (bloqueada após restauração). P é simulada num segundo arquivo SQLite no
mesmo processo, com a identidade substituída temporariamente. Os eventos de R que só P guarda
são construídos com hash de estado e impressão digital válidos e gravados na inbox de P: isso
simula "R produziu, P recebeu, R perdeu na restauração". O caminho real entre processos fica no
ensaio multiprocesso.
"""

import hashlib
import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from coopera.application.sync import management_service as management_module
from coopera.application.sync.batch_export_service import SyncBatchExportService
from coopera.application.sync.contracts import (
    SyncEventV1,
    compute_event_fingerprint_v1,
    jcs_canonical_bytes,
)
from coopera.application.sync.management_service import SyncManagementService
from coopera.application.sync.recovery_quarantine import (
    RecoveryEventsPackageDTO,
    classify_recovered_events,
    expand_ranges,
    expand_slots,
    parse_recovery_events,
    sequence_ranges,
    slots_by_origin,
)
from coopera.config import config
from coopera.domain.exceptions import SyncCausalError, ValidationError
from coopera.infrastructure.database.models import (
    MemberModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncInboxEventModel,
    SyncSequenceCounterModel,
)
from tests.integration import test_recovery_challenge as challenge_tests

R_MEMBER = "Registro sintético"
PEER = challenge_tests.PEER
_audit = challenge_tests._audit
_identity = challenge_tests._identity
stations = challenge_tests.stations  # mesma fixture de duas estações do pedido de atualidade


@pytest.fixture
def quarantine_dir(tmp_path, monkeypatch):
    path = tmp_path / "quarentena"
    monkeypatch.setattr(management_module, "recovery_quarantine_dir", lambda: path)
    return path


def _template(db_session, r_id) -> SyncEventV1:
    model = db_session.scalars(
        select(SyncEventModel).where(SyncEventModel.origin_device_id == r_id, SyncEventModel.sequence == 1)
    ).one()
    return SyncBatchExportService._model_to_event_v1(model)


def _forge(template: SyncEventV1, sequence: int, *, label: str, origin: str | None = None) -> SyncEventV1:
    """Evento CREATE válido (por padrão da origem de R) que R nunca guardou ou perdeu."""
    payload = {**template.payload, "name": f"Cooperada perdida {label}"}
    event = replace(
        template, event_id=str(uuid.uuid4()), sequence=sequence, entity_id=str(uuid.uuid4()), payload=payload,
        origin_device_id=origin or template.origin_device_id,
        new_state_hash=hashlib.sha256(jcs_canonical_bytes(payload)).hexdigest(),
    )
    fields = {k: v for k, v in event.to_dict().items() if k != "event_fingerprint"}
    fields.update(operation=event.operation, created_at_utc=event.created_at_utc)
    return replace(event, event_fingerprint=compute_event_fingerprint_v1(**fields))


def _into_inbox(session, event: SyncEventV1, status="APPLIED") -> None:
    session.add(SyncInboxEventModel(
        inbox_event_id=str(uuid.uuid4()), event_id=event.event_id, protocol_version=1,
        sync_generation_id=event.sync_generation_id, origin_device_id=event.origin_device_id,
        sequence=event.sequence, entity_type=event.entity_type, entity_id=event.entity_id,
        operation=event.operation.value, base_version=event.base_version, new_version=event.new_version,
        base_state_hash=event.base_state_hash, new_state_hash=event.new_state_hash,
        payload_json=json.dumps(event.payload), event_fingerprint=event.event_fingerprint,
        resolution_metadata_json=event.resolution_metadata_json, event_created_at_utc=event.created_at_utc,
        status=status, received_at_utc=datetime.now(UTC),
        applied_at_utc=datetime.now(UTC) if status == "APPLIED" else None,
    ))
    session.commit()


def _block(db_session, generation):
    db_session.get(SyncGenerationModel, generation).status = "RECOVERY_INCOMPLETE"
    db_session.commit()


def _ask_events(st, monkeypatch, tmp_path, name="devolucao"):
    st["r"].export_recovery_challenge(peer_id=PEER, output_path=tmp_path / f"pedido-{name}.coopera-data")
    with _identity(monkeypatch, PEER):
        return SyncManagementService(st["p_session"], st["p_keys"]).respond_recovery_events(
            peer_id=st["r_id"], challenge_path=tmp_path / f"pedido-{name}.coopera-data",
            output_path=tmp_path / f"{name}.coopera-data",
        )


def _snapshot(db_session):
    db_session.expire_all()
    return (
        db_session.scalar(select(func.count()).select_from(SyncEventModel)),
        db_session.scalar(select(func.count()).select_from(SyncInboxEventModel)),
        db_session.scalar(select(func.count()).select_from(MemberModel)),
        tuple(db_session.execute(select(SyncSequenceCounterModel.origin_device_id,
                                        SyncSequenceCounterModel.last_sequence)).all()),
    )


def test_own_lost_events_return_to_quarantine_without_applying(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    template = _template(db_session, st["r_id"])
    lost = [_forge(template, 2, label="2"), _forge(template, 3, label="3")]
    _into_inbox(st["p_session"], template)  # R:1 também está com P
    _into_inbox(st["p_session"], lost[0], "APPLIED")
    _into_inbox(st["p_session"], lost[1], "RECEIVED")
    _block(db_session, st["generation"])
    before = _snapshot(db_session)

    package = _ask_events(st, monkeypatch, tmp_path)
    result = st["r"].quarantine_recovery_events(peer_id=PEER, package_path=package)

    assert result.classification.recovered_sequences == (2, 3)
    assert result.classification.already_present_sequences == (1,)
    assert result.classification.divergent_sequences == ()
    assert result.freshness == "COMPROVADA" and not result.already_quarantined
    stored = quarantine_dir / f"{result.package_sha256}.coopera-data"
    assert stored.read_bytes() == package.read_bytes()
    assert hashlib.sha256(stored.read_bytes()).hexdigest() == result.package_sha256

    # Nada aplicado: journal, inbox, contadores, cadastro e geração inalterados.
    assert _snapshot(db_session) == before
    assert db_session.get(SyncGenerationModel, st["generation"]).status == "RECOVERY_INCOMPLETE"
    assert {m.name for m in db_session.scalars(select(MemberModel))} == {R_MEMBER}

    record = _audit(db_session, "SyncRecoveryQuarantine")[-1]
    assert record["recovered_ranges"] == [[2, 3]] and record["already_present_ranges"] == [[1, 1]]
    assert record["divergent_ranges"] == [] and record["freshness"] == "COMPROVADA"
    assert "Cooperada perdida" not in json.dumps(record)
    response = _audit(st["p_session"], "SyncRecoveryEventsResponse")[-1]
    assert response["slots_by_origin"] == {st["r_id"]: [[1, 3]]}
    assert "Cooperada perdida" not in json.dumps(response)
    assert result.classification.other_recovered == () and result.classification.other_divergent == ()

    coverage = st["r"].get_recovery_coverage()
    assert coverage.local_counter == 1 and coverage.journal_sequences_count == 1
    assert coverage.quarantined_sequences == (2, 3) and coverage.highest_known_sequence == 3
    assert coverage.missing_sequences == () and coverage.damaged_quarantine_packages == 0

    # Reimportar o mesmo pacote: nenhuma cópia ou registro novo.
    again = st["r"].quarantine_recovery_events(peer_id=PEER, package_path=package)
    assert again.already_quarantined and again.classification == result.classification
    assert len(_audit(db_session, "SyncRecoveryQuarantine")) == 1
    assert sorted(p.name for p in quarantine_dir.iterdir()) == [stored.name]


def test_coverage_shows_gap_nobody_returned_and_damaged_copy(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    template = _template(db_session, st["r_id"])
    _into_inbox(st["p_session"], _forge(template, 3, label="3"))  # R:2 não está em nenhum par
    _block(db_session, st["generation"])

    result = st["r"].quarantine_recovery_events(peer_id=PEER, package_path=_ask_events(st, monkeypatch, tmp_path))
    coverage = st["r"].get_recovery_coverage()
    assert result.classification.recovered_sequences == (3,)
    assert coverage.quarantined_sequences == (3,) and coverage.missing_sequences == (2,)

    stored = quarantine_dir / f"{result.package_sha256}.coopera-data"
    stored.write_bytes(stored.read_bytes() + b"x")
    coverage = st["r"].get_recovery_coverage()
    assert coverage.damaged_quarantine_packages == 1 and coverage.quarantined_sequences == ()
    assert coverage.missing_sequences == (2, 3)

    # Reimportar o pacote original repara a cópia guardada e registra a nova guarda.
    st["r"].quarantine_recovery_events(peer_id=PEER, package_path=tmp_path / "devolucao.coopera-data")
    assert st["r"].get_recovery_coverage().missing_sequences == (2,)


def test_divergent_slot_is_flagged_and_not_counted_as_recovered(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    template = _template(db_session, st["r_id"])
    # P é cópia da base de R; um par real não guarda eventos de R no próprio journal.
    st["p_session"].query(SyncEventModel).filter(SyncEventModel.origin_device_id == st["r_id"]).delete()
    st["p_session"].commit()
    _into_inbox(st["p_session"], _forge(template, 1, label="outra-1"))  # mesmo lugar, outro evento
    _block(db_session, st["generation"])

    result = st["r"].quarantine_recovery_events(peer_id=PEER, package_path=_ask_events(st, monkeypatch, tmp_path))
    assert result.classification.divergent_sequences == (1,) and result.classification.recovered_sequences == ()
    coverage = st["r"].get_recovery_coverage()
    assert coverage.divergent_sequences == (1,) and coverage.quarantined_sequences == ()


def test_peer_with_divergent_local_copies_refuses_to_answer(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """Falha fechada: P tem duas versões de R:1 (journal e inbox) e não escolhe uma."""
    st = stations
    _into_inbox(st["p_session"], _forge(_template(db_session, st["r_id"]), 1, label="outra-1"))
    with pytest.raises(SyncCausalError, match="divergentes"):
        _ask_events(st, monkeypatch, tmp_path)
    assert not (tmp_path / "devolucao.coopera-data").exists()
    assert _audit(st["p_session"], "SyncRecoveryEventsResponse") == []


def test_freshness_is_tracked_per_kind_and_reuse_is_detected(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    _into_inbox(st["p_session"], _forge(_template(db_session, st["r_id"]), 2, label="2"))
    st["r"].export_recovery_challenge(peer_id=PEER, output_path=tmp_path / "pedido.coopera-data")
    with _identity(monkeypatch, PEER):
        p = SyncManagementService(st["p_session"], st["p_keys"])
        evidence = p.respond_recovery_challenge(peer_id=st["r_id"], challenge_path=tmp_path / "pedido.coopera-data",
                                                output_path=tmp_path / "evidencia.coopera-data")
        first = p.respond_recovery_events(peer_id=st["r_id"], challenge_path=tmp_path / "pedido.coopera-data",
                                          output_path=tmp_path / "eventos-1.coopera-data")
        second = p.respond_recovery_events(peer_id=st["r_id"], challenge_path=tmp_path / "pedido.coopera-data",
                                           output_path=tmp_path / "eventos-2.coopera-data")
    # O mesmo pedido comprova uma evidência e uma devolução; um segundo arquivo do mesmo tipo, não.
    assert st["r"].compare_recovery_package(peer_id=PEER, package_path=evidence).freshness == "COMPROVADA"
    assert st["r"].quarantine_recovery_events(peer_id=PEER, package_path=first).freshness == "COMPROVADA"
    assert st["r"].quarantine_recovery_events(peer_id=PEER, package_path=second).freshness == "PEDIDO_JA_UTILIZADO"


def test_unauthenticated_or_misdirected_package_leaves_nothing(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    _into_inbox(st["p_session"], _forge(_template(db_session, st["r_id"]), 2, label="2"))
    package = _ask_events(st, monkeypatch, tmp_path)
    tampered = tmp_path / "adulterado.coopera-data"
    data = bytearray(package.read_bytes())
    data[len(data) // 2] ^= 0x01
    tampered.write_bytes(bytes(data))
    with pytest.raises((ValidationError, SyncCausalError)):
        st["r"].quarantine_recovery_events(peer_id=PEER, package_path=tampered)
    # Pacote autêntico de P apresentado como se viesse de outro par: chave errada.
    with pytest.raises((ValidationError, SyncCausalError)):
        st["r"].quarantine_recovery_events(peer_id="estacao-inexistente", package_path=package)
    assert not quarantine_dir.exists() or not any(quarantine_dir.iterdir())
    assert _audit(db_session, "SyncRecoveryQuarantine") == []


def test_peer_refuses_to_answer_events_for_itself(stations, quarantine_dir, tmp_path, monkeypatch):
    st = stations
    st["r"].export_recovery_challenge(peer_id=PEER, output_path=tmp_path / "pedido.coopera-data")
    # R tenta usar o próprio pedido para "devolver" eventos a si mesma (reflexo).
    with pytest.raises((ValidationError, SyncCausalError)):
        st["r"].respond_recovery_events(peer_id=PEER, challenge_path=tmp_path / "pedido.coopera-data",
                                        output_path=tmp_path / "reflexo.coopera-data")
    assert not (tmp_path / "reflexo.coopera-data").exists()


# --- validação estrita do conteúdo autenticado (função pura) ---

GEN = str(uuid.uuid4())
DATASET = str(uuid.uuid4())
LOCAL = "estacao-r"


def _pure_event(sequence: int, label: str = "x") -> SyncEventV1:
    payload = {"id": str(uuid.uuid4()), "name": f"Cooperada {label}"}
    base = SyncEventV1(
        event_id=str(uuid.uuid4()), protocol_version=1, sync_generation_id=GEN, origin_device_id=LOCAL,
        sequence=sequence, entity_type="Member", entity_id=payload["id"], operation="CREATE",
        base_version=0, new_version=1, base_state_hash=None,
        new_state_hash=hashlib.sha256(jcs_canonical_bytes(payload)).hexdigest(), payload=payload,
        event_fingerprint="0" * 64, created_at_utc=datetime(2026, 12, 3, 12, 0, tzinfo=UTC),
    )
    fields = {k: v for k, v in base.to_dict().items() if k != "event_fingerprint"}
    fields["created_at_utc"] = base.created_at_utc
    return replace(base, event_fingerprint=compute_event_fingerprint_v1(**fields))


def _raw(events=None) -> dict:
    events = events if events is not None else (_pure_event(1), _pure_event(2))
    return RecoveryEventsPackageDTO(
        dataset_id=DATASET, generation_id=GEN, producer_device_id=PEER, requester_device_id=LOCAL,
        captured_at_utc="2026-12-03T12:00:00.000000Z", events=tuple(events), challenge_nonce="a" * 64,
    ).to_dict()


def _parse(raw, **overrides):
    kwargs = {"expected_dataset_id": DATASET, "expected_generation_id": GEN,
              "expected_producer_device_id": PEER, "local_device_id": LOCAL}
    kwargs.update(overrides)
    return parse_recovery_events(raw, **kwargs)


def test_valid_package_parses_in_sequence_order():
    raw = _raw((_pure_event(2), _pure_event(1)))
    assert [event.sequence for event in _parse(raw).events] == [1, 2]


def _mutate(case: str) -> tuple[dict, dict]:
    raw, overrides = _raw(), {}
    first = raw["events"][0]
    if case == "payload_adulterado":
        first["payload"]["name"] = "Outra pessoa"
    elif case == "impressao_adulterada":
        first["event_fingerprint"] = "f" * 64
    elif case == "sequencia_texto":
        first["sequence"] = "1"
    elif case == "sequencia_bool":
        first["sequence"] = True
    elif case == "data_outro_formato":
        first["created_at_utc"] = "2026-12-03T12:00:00+00:00"
    elif case == "payload_texto":
        first["payload"] = json.dumps(first["payload"])
    elif case == "campo_extra_evento":
        first["extra"] = 1
    elif case == "evento_repetido":
        raw["events"].append(dict(first))
    elif case == "campo_extra":
        raw["extra"] = 1
    elif case == "outra_origem_pedida":
        raw["requester_device_id"] = "outra"
    elif case == "produtor_local":
        raw["producer_device_id"] = LOCAL
        overrides["expected_producer_device_id"] = LOCAL
    elif case == "outro_produtor":
        overrides["expected_producer_device_id"] = "estacao-q"
    elif case == "outra_geracao":
        overrides["expected_generation_id"] = str(uuid.uuid4())
    elif case == "nonce_malformado":
        raw["challenge_nonce"] = "A" * 64
    elif case == "captura_malformada":
        raw["captured_at_utc"] = "ontem"
    elif case == "eventos_nao_lista":
        raw["events"] = {}
    elif case == "limite":
        overrides["max_events"] = 1
    return raw, overrides


@pytest.mark.parametrize("case", [
    "payload_adulterado", "impressao_adulterada", "sequencia_texto", "sequencia_bool", "data_outro_formato",
    "payload_texto", "campo_extra_evento", "evento_repetido", "campo_extra", "outra_origem_pedida",
    "produtor_local", "outro_produtor", "outra_geracao", "nonce_malformado", "captura_malformada",
    "eventos_nao_lista", "limite",
])
def test_strict_validation_rejects(case):
    raw, overrides = _mutate(case)
    with pytest.raises(ValidationError, match="Devolução de eventos inválida"):
        _parse(raw, **overrides)


def _with_origin(event: SyncEventV1, origin: str) -> SyncEventV1:
    other = replace(event, origin_device_id=origin)
    fields = {k: v for k, v in other.to_dict().items() if k != "event_fingerprint"}
    fields["created_at_utc"] = other.created_at_utc
    return replace(other, event_fingerprint=compute_event_fingerprint_v1(**fields))


def test_events_of_other_origins_are_accepted_and_ordered():
    other = _with_origin(_pure_event(1), "estacao-q")
    parsed = _parse(_raw((other, _pure_event(1))))
    assert [(e.origin_device_id, e.sequence) for e in parsed.events] == [("estacao-q", 1), (LOCAL, 1)]


@pytest.mark.parametrize("origin", [" estacao-q", "x" * 65])
def test_malformed_origin_is_rejected_even_if_intact(origin):
    with pytest.raises(ValidationError, match="origem malformada"):
        _parse(_raw((_with_origin(_pure_event(1), origin),)))


def test_classification_and_ranges():
    a, b, c, d = (_pure_event(n) for n in (1, 2, 3, 5))
    q1, q2, q3 = (_with_origin(_pure_event(n), "estacao-q") for n in (1, 2, 3))
    known = {
        (LOCAL, 1): (a.event_id, a.event_fingerprint), (LOCAL, 3): ("outro", "f" * 64),
        (LOCAL, 9): (d.event_id, d.event_fingerprint),
        ("estacao-q", 1): (q1.event_id, q1.event_fingerprint), ("estacao-q", 3): ("outro-q", "e" * 64),
    }
    result = classify_recovered_events((a, b, c, d, q1, q2, q3), known, local_device_id=LOCAL)
    assert result.already_present_sequences == (1,)
    assert result.recovered_sequences == (2,)
    assert result.divergent_sequences == (3, 5)  # 5: identificador já usado na sequência 9
    assert result.other_recovered == (("estacao-q", 2),) and result.other_already_present_count == 1
    assert result.other_divergent == (("estacao-q", 3),)
    assert slots_by_origin([("b", 2), ("a", 1), ("b", 3)]) == {"a": [[1, 1]], "b": [[2, 3]]}
    assert expand_slots({"a": [[1, 1]], "b": [[2, 3]]}) == (("a", 1), ("b", 2), ("b", 3))
    for bad in ({"a": "x"}, {" a": [[1, 1]]}, [], None):
        assert expand_slots(bad) is None
    assert sequence_ranges([5, 1, 2, 3, 7]) == [[1, 3], [5, 5], [7, 7]]
    assert expand_ranges([[1, 3], [5, 5]]) == (1, 2, 3, 5)
    for bad in ([[3, 1]], [[0, 1]], [[1, True]], "1-3", [[1]]):
        assert expand_ranges(bad) is None


def test_ui_text_says_quarantine_is_not_applied(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    from coopera.presentation.views.sync_view import SyncView

    st = stations
    _into_inbox(st["p_session"], _forge(_template(db_session, st["r_id"]), 3, label="3"))
    _block(db_session, st["generation"])
    result = st["r"].quarantine_recovery_events(peer_id=PEER, package_path=_ask_events(st, monkeypatch, tmp_path))
    text = SyncView.format_recovery_quarantine(result)
    assert "não foram aplicados" in text and "3" in text
    coverage_text = SyncView.format_recovery_coverage(st["r"].get_recovery_coverage())
    assert "Sem cópia em nenhum par consultado: 2" in coverage_text
    assert "continua bloqueada" in coverage_text
    assert config.sync.device_id  # identidade restaurada após o contexto


def test_every_corrupted_byte_of_compressed_payload_is_a_validation_error(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """Regressão: byte corrompido no fluxo compactado gerava ``zlib.error`` cru antes do HMAC."""
    import zipfile

    st = stations
    _into_inbox(st["p_session"], _forge(_template(db_session, st["r_id"]), 2, label="2"))
    original = _ask_events(st, monkeypatch, tmp_path).read_bytes()
    with zipfile.ZipFile(tmp_path / "devolucao.coopera-data") as archive:
        info = archive.getinfo("events.json")
    assert info.compress_type == zipfile.ZIP_DEFLATED
    header = 30 + len(info.filename.encode()) + len(info.extra)
    start = info.header_offset + header
    with zipfile.ZipFile(tmp_path / "devolucao.coopera-data") as archive:
        payload = archive.read("events.json")
    corrupted = tmp_path / "corrompido.coopera-data"
    accepted = 0
    for position in range(start, start + info.compress_size):
        data = bytearray(original)
        data[position] ^= 0xFF
        corrupted.write_bytes(bytes(data))
        try:
            st["r"].quarantine_recovery_events(peer_id=PEER, package_path=corrupted)
        except (ValidationError, SyncCausalError):
            continue
        # Só é aceito se o deflate ignorou o byte (bits de preenchimento): conteúdo idêntico,
        # autenticado pelo HMAC. Qualquer outra exceção ou conteúdo diferente falha o teste.
        with zipfile.ZipFile(corrupted) as archive:
            assert archive.read("events.json") == payload
        accepted += 1
    assert accepted <= 2


def test_other_devices_events_lost_by_r_come_back_to_quarantine(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """Lançamento de Q que R tinha recebido e perdeu: P ainda o tem e o devolve, sem aplicar."""
    st = stations
    template = _template(db_session, st["r_id"])
    from_q = _forge(template, 1, label="de Q", origin="estacao-q")
    _into_inbox(st["p_session"], from_q)
    _block(db_session, st["generation"])
    before = _snapshot(db_session)

    result = st["r"].quarantine_recovery_events(peer_id=PEER, package_path=_ask_events(st, monkeypatch, tmp_path))
    assert result.classification.other_recovered == (("estacao-q", 1),)
    assert result.classification.recovered_sequences == ()
    assert _snapshot(db_session) == before
    record = _audit(db_session, "SyncRecoveryQuarantine")[-1]
    assert record["other_recovered"] == {"estacao-q": [[1, 1]]} and "de Q" not in json.dumps(record)
    coverage = st["r"].get_recovery_coverage()
    assert coverage.other_quarantined == (("estacao-q", 1),) and coverage.missing_sequences == ()

    # Se R já tem Q:1 com outra identidade, é divergência e não recuperação.
    _into_inbox(db_session, _forge(template, 1, label="outro Q", origin="estacao-q"), "RECEIVED")
    again = st["r"].quarantine_recovery_events(peer_id=PEER, package_path=tmp_path / "devolucao.coopera-data")
    assert again.already_quarantined  # mesmo arquivo: classificação recalculada, sem novo registro
    assert again.classification.other_divergent == (("estacao-q", 1),)
