# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Adesão de estação nova com pacote autenticado por código de uso único.

Decisão do responsável pelo produto (4/12/2026, "Código de adesão"). H é a estação principal
(base de teste). N é a estação nova, simulada num segundo arquivo SQLite no mesmo processo: uma
cópia da base de H feita **antes** da ativação (instalação nova, só com usuários), com a
identidade de dispositivo substituída temporariamente. O ensaio entre processos independentes
fica em ``test_recovery_multiprocess.py``.
"""

import hashlib
import json
import sqlite3
import zipfile
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from coopera.application.dtos import MemberCreateDTO
from coopera.application.member_service import MemberService
from coopera.application.session_context import SessionContext
from coopera.application.sync import spoke_join
from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.management_service import SyncManagementService
from coopera.application.sync.spoke_join import (
    derive_join_keys,
    generate_join_code,
    normalize_join_code,
)
from coopera.config import config
from coopera.domain.exceptions import (
    PermissionDeniedError,
    SyncCausalError,
    SyncOperationAlreadyDoneError,
    ValidationError,
)
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.models import (
    AuditLogModel,
    MemberModel,
    SyncDatasetMetadataModel,
    SyncEntityHeadModel,
    SyncGenerationModel,
    SyncOriginStateModel,
    SyncPairingModel,
    SyncPeerModel,
    SyncPeerStreamCheckpointModel,
    SyncSequenceCounterModel,
)

NEW = "estacao-nova"


@contextmanager
def _identity(monkeypatch, device_id: str):
    with monkeypatch.context() as patch:
        patch.setattr(type(config.sync), "device_id", property(lambda _self: device_id))
        patch.setenv("COOPERA_DEVICE_ID", device_id)
        yield


@pytest.fixture
def join(db_session, tmp_path):
    """H ativada com dois cadastros; N é uma instalação nova (cópia anterior à ativação)."""
    n_path = tmp_path / "estacao-nova.sqlite"
    with sqlite3.connect(DatabaseManager.get_active_db_path()) as source, sqlite3.connect(n_path) as target:
        source.backup(target)
    source.close()
    target.close()
    h_id = config.sync.device_id
    generation = SyncActivationService(db_session).execute_initial_hub_activation(h_id)
    for name in ("Cooperada sintética A", "Cooperada sintética B"):
        MemberService().create_member(MemberCreateDTO(name=name))
    h_keys, n_keys = FakeSecureChannelKeyStore(), FakeSecureChannelKeyStore()
    engine = create_engine(f"sqlite:///{n_path.as_posix()}")
    n_session = Session(engine)
    try:
        yield {
            "h_id": h_id, "generation": generation, "h": SyncManagementService(db_session, h_keys),
            "h_keys": h_keys, "n_session": n_session, "n_keys": n_keys,
            "n": SyncManagementService(n_session, n_keys),
        }
    finally:
        n_session.close()
        engine.dispose()


def _issue(st, tmp_path, name="adesao.coopera-join"):
    return st["h"].export_join_package(
        spoke_device_id=NEW, spoke_device_name="Estação nova", output_path=tmp_path / name,
        hub_device_name="Sede",
    )


def _accept(st, monkeypatch, issued, code=None, identity=NEW):
    with _identity(monkeypatch, identity):
        return st["n"].import_join_package(package_path=issued.package_path, join_code=code or issued.join_code)


def _members(session):
    session.expire_all()
    return sorted(session.scalars(select(MemberModel.name)).all())


def _untouched(st):
    n = st["n_session"]
    n.expire_all()
    assert n.scalar(select(func.count()).select_from(SyncDatasetMetadataModel)) == 0
    assert n.scalar(select(func.count()).select_from(SyncPeerModel)) == 0
    assert n.scalar(select(func.count()).select_from(SyncGenerationModel)) == 0
    assert st["n_keys"]._store == {}


# Inc 218: o pacote de adesão leva as 12 categorias financeiras padrão, criadas na principal antes de
# gerar o pacote; o retrato tem as 2 cooperadas e as categorias (sequências 1 a 14 da principal).
SNAPSHOT = 2 + 12


def _audits(session, event):
    rows = session.scalars(select(AuditLogModel).where(AuditLogModel.entity_name == "SyncSpokeJoin")).all()
    details = [json.loads(row.details_json) for row in rows]
    return [item for item in details if item.get("event") == event]


def test_join_adopts_snapshot_pairs_both_sides_and_sync_resumes(db_session, join, tmp_path, monkeypatch):
    st = join
    issued = _issue(st, tmp_path)
    assert len(issued.join_code) == 23 and issued.join_code.count("-") == 3
    assert issued.entities_count == SNAPSHOT and dict(issued.origin_frontiers) == {st["h_id"]: SNAPSHOT}

    # H já registra N como par pareado e começa a entrega depois do que está no retrato.
    db_session.expire_all()
    peer = db_session.get(SyncPeerModel, NEW)
    assert peer.role == "SPOKE" and peer.status == "PAIRED"
    pairing = db_session.scalars(select(SyncPairingModel).where(SyncPairingModel.peer_id == NEW)).one()
    assert pairing.status == "ACTIVE" and json.loads(pairing.transcript_json)["method"] == "JOIN_CODE"
    assert pairing.oob_verification_method == "JOIN_CODE"  # C3-a: o método real, não QR_PLUS_SAS
    checkpoint = db_session.get(SyncPeerStreamCheckpointModel, (NEW, st["generation"], st["h_id"]))
    assert checkpoint.last_acknowledged_custody_sequence == checkpoint.last_sent_sequence == SNAPSHOT

    # O código nunca é gravado: nem na auditoria, nem no pacote.
    code_raw = normalize_join_code(issued.join_code)
    issued_audit = _audits(db_session, "JOIN_PACKAGE_ISSUED")[-1]
    assert issued_audit["spoke_device_id"] == NEW and issued_audit["entities_count"] == SNAPSHOT
    assert code_raw not in json.dumps(issued_audit) and issued.join_code not in json.dumps(issued_audit)
    with open(issued.package_path, "rb") as package_file:
        package_bytes = package_file.read()
    assert code_raw.encode() not in package_bytes and issued.join_code.encode() not in package_bytes
    with zipfile.ZipFile(issued.package_path) as zf:
        assert code_raw.encode() not in zf.read("join.json") + zf.read("manifest.json")
    assert issued_audit["package_sha256"] == hashlib.sha256(package_bytes).hexdigest()

    accepted = _accept(st, monkeypatch, issued)
    assert accepted.hub_device_id == st["h_id"] and accepted.hub_device_name == "Sede"
    assert accepted.entities_count == SNAPSHOT and accepted.join_id == issued.join_id

    n = st["n_session"]
    n.expire_all()
    assert _members(n) == ["Cooperada sintética A", "Cooperada sintética B"]
    meta = n.get(SyncDatasetMetadataModel, 1)
    assert meta.current_generation_id == st["generation"]
    assert n.get(SyncGenerationModel, st["generation"]).status == "ACTIVE"
    h_heads = {(h.entity_type, h.entity_id, h.event_id, h.sequence, h.state_hash)
               for h in db_session.scalars(select(SyncEntityHeadModel))}
    n_heads = {(h.entity_type, h.entity_id, h.event_id, h.sequence, h.state_hash)
               for h in n.scalars(select(SyncEntityHeadModel))}
    assert n_heads == h_heads
    counters = {c.origin_device_id: c.last_sequence for c in n.scalars(select(SyncSequenceCounterModel))}
    assert counters == {NEW: 0}
    states = {s.origin_device_id: (s.baseline_frontier_sequence, s.last_applied_contiguous_sequence,
                                   s.custody_contiguous_sequence) for s in n.scalars(select(SyncOriginStateModel))}
    assert states == {NEW: (0, 0, 0), st["h_id"]: (SNAPSHOT, SNAPSHOT, SNAPSHOT)}
    hub_peer = n.get(SyncPeerModel, st["h_id"])
    assert hub_peer.role == "HUB" and hub_peer.device_name == "Sede"
    n_pairing = n.scalars(select(SyncPairingModel)).one()
    assert n_pairing.status == "ACTIVE" and n_pairing.transcript_hash == pairing.transcript_hash
    assert n_pairing.oob_verification_method == "JOIN_CODE"
    # Chaves direcionais cruzadas: o que H envia, N recebe, e vice-versa.
    h_tx, h_rx = st["h_keys"]._store[pairing.channel_key_ref]
    n_tx, n_rx = st["n_keys"]._store[n_pairing.channel_key_ref]
    assert (h_tx, h_rx) == (n_rx, n_tx) and h_tx != h_rx
    assert _audits(n, "JOIN_PACKAGE_ACCEPTED")[-1]["snapshot_state_hash"] == issued_audit["snapshot_state_hash"]

    # Sincronização normal: só o lançamento novo vai no lote (o retrato já tem os anteriores).
    MemberService().create_member(MemberCreateDTO(name="Cooperada sintética C"))
    batch = st["h"].export_peer_package(peer_id=NEW, output_path=tmp_path / "lote.coopera-data")
    assert batch.events_count == 1
    with _identity(monkeypatch, NEW):
        imported = st["n"].import_peer_package(
            peer_id=st["h_id"], package_path=batch.package_path, ack_output_path=tmp_path / "ack.coopera-data")
    assert imported.applied_count == 1 and imported.conflict_count == 0 and imported.rejected_count == 0
    assert _members(n) == ["Cooperada sintética A", "Cooperada sintética B", "Cooperada sintética C"]
    assert st["h"].import_ack_package(peer_id=NEW, package_path=imported.ack_path).events_count == SNAPSHOT + 1
    db_session.expire_all()
    checkpoint = db_session.get(SyncPeerStreamCheckpointModel, (NEW, st["generation"], st["h_id"]))
    assert checkpoint.last_acknowledged_custody_sequence == SNAPSHOT + 1

    # O mesmo pacote de novo (ex.: queda sem ver o resultado): avisa que a adesão já foi feita.
    with pytest.raises(SyncOperationAlreadyDoneError, match="já foi aceito"):
        _accept(st, monkeypatch, issued)


def test_wrong_code_is_refused_and_nothing_is_written(join, tmp_path, monkeypatch):
    st = join
    issued = _issue(st, tmp_path)
    other = generate_join_code()
    assert other != issued.join_code
    with pytest.raises(SyncCausalError, match="Código de adesão incorreto"):
        _accept(st, monkeypatch, issued, code=other)
    _untouched(st)
    with pytest.raises(ValidationError, match="Código de adesão inválido"):
        _accept(st, monkeypatch, issued, code="ABC")
    _untouched(st)
    # Digitação tolerante: minúsculas, espaços, O no lugar de 0, I/L no lugar de 1.
    typed = issued.join_code.lower().replace("-", " ").replace("0", "o").replace("1", "l")
    assert _accept(st, monkeypatch, issued, code=typed).join_id == issued.join_id


def test_package_for_another_station_is_refused(join, tmp_path, monkeypatch):
    st = join
    issued = _issue(st, tmp_path)
    with pytest.raises(ValidationError, match="preparado para outra estação"):
        _accept(st, monkeypatch, issued, identity="outra-estacao")
    _untouched(st)


def _rewrite(path, *, manifest=None, payload=None, target=None):
    with zipfile.ZipFile(path) as zf:
        original_manifest = json.loads(zf.read("manifest.json"))
        original_payload = zf.read("join.json")
    target = target or path
    with zipfile.ZipFile(target, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest or original_manifest))
        zf.writestr("join.json", payload if payload is not None else original_payload)
    return original_manifest, original_payload


def test_tampered_package_is_refused(join, tmp_path, monkeypatch):
    st = join
    issued = _issue(st, tmp_path)
    manifest, payload = _rewrite(issued.package_path)
    # Conteúdo cifrado (S02, Inc 159): um bit trocado no meio do texto cifrado.
    middle = len(payload) // 2
    tampered = payload[:middle] + bytes([payload[middle] ^ 0x01]) + payload[middle + 1:]
    assert tampered != payload
    _rewrite(issued.package_path, payload=tampered)
    with pytest.raises(SyncCausalError, match="incorreto ou pacote alterado"):
        _accept(st, monkeypatch, issued)
    _untouched(st)
    # Trocar o nome da estação principal no manifesto também invalida a autenticação.
    _rewrite(issued.package_path, manifest={**manifest, "hub_device_name": "Impostora"}, payload=payload)
    with pytest.raises(SyncCausalError, match="incorreto ou pacote alterado"):
        _accept(st, monkeypatch, issued)
    _untouched(st)
    # Arquivo que não é pacote de adesão.
    (tmp_path / "lixo.coopera-join").write_bytes(b"isto nao e zip")
    with _identity(monkeypatch, NEW), pytest.raises(ValidationError, match="corrompido"):
        st["n"].import_join_package(package_path=tmp_path / "lixo.coopera-join", join_code=issued.join_code)
    _untouched(st)


def _resign(issued, payload_doc):
    """Simula uma estação principal com defeito: conteúdo incoerente, mas autenticado com o código."""
    from coopera.application.sync.payload_crypto import (
        ENCRYPTION_FIELD,
        new_encryption_header,
        seal_payload,
    )

    with zipfile.ZipFile(issued.package_path) as zf:
        manifest = json.loads(zf.read("manifest.json"))
    keys = derive_join_keys(issued.join_code, bytes.fromhex(manifest["kdf"]["salt_hex"]),
                            manifest["hub_device_id"], manifest["spoke_device_id"])
    core = {k: v for k, v in manifest.items() if k not in ("hmac_sha256", "payload_sha256")}
    core[ENCRYPTION_FIELD] = new_encryption_header()
    payload = seal_payload(keys.package_key, core, json.dumps(payload_doc, ensure_ascii=False).encode("utf-8"))
    core["payload_sha256"] = hashlib.sha256(payload).hexdigest()
    manifest = {**core, "hmac_sha256": spoke_join._package_hmac(keys.package_key, core, payload)}
    _rewrite(issued.package_path, manifest=manifest, payload=payload)


def _payload_doc(issued):
    manifest, payload = spoke_join.read_join_package(issued.package_path)
    _keys, plaintext = spoke_join.SpokeJoinImporter.open_package(manifest, payload, issued.join_code, NEW)
    return json.loads(plaintext)


def test_incoherent_snapshot_is_refused_even_when_authenticated(join, tmp_path, monkeypatch):
    st = join
    issued = _issue(st, tmp_path)
    doc = _payload_doc(issued)
    changed = json.loads(json.dumps(doc))
    changed["entities"][0]["payload"]["name"] = "Nome trocado"
    _resign(issued, changed)
    with pytest.raises(ValidationError, match="não conferem com o resumo"):
        _accept(st, monkeypatch, issued)
    _untouched(st)

    without_head = json.loads(json.dumps(doc))
    without_head["heads"] = without_head["heads"][1:]
    _resign(issued, without_head)
    with pytest.raises(ValidationError, match="cabeças do pacote"):
        _accept(st, monkeypatch, issued)
    _untouched(st)

    own_frontier = json.loads(json.dumps(doc))
    own_frontier["origin_frontiers"][NEW] = 5
    _resign(issued, own_frontier)
    with pytest.raises(ValidationError, match="Fronteiras de origem"):
        _accept(st, monkeypatch, issued)
    _untouched(st)


def test_station_already_in_another_sync_is_refused(join, tmp_path, monkeypatch):
    """Pacote nunca aceito aqui, numa base que já participa de outra sincronização."""
    st = join
    issued = _issue(st, tmp_path)
    n = st["n_session"]
    now = datetime.now(UTC)
    n.add(SyncDatasetMetadataModel(id=1, dataset_id="outro-conjunto", current_generation_id=None,
                                   created_at_utc=now, updated_at_utc=now))
    n.commit()
    with pytest.raises(SyncCausalError, match="já participa") as refused:
        _accept(st, monkeypatch, issued)
    assert not isinstance(refused.value, SyncOperationAlreadyDoneError)
    assert st["n_keys"]._store == {}


def test_station_with_data_or_sync_is_refused(join, tmp_path, monkeypatch):
    st = join
    issued = _issue(st, tmp_path)
    n = st["n_session"]
    n.add(MemberModel(id="m-local", name="Cadastro local", cpf="000.111.222-33", admission_date=datetime.now(UTC), is_active=True))
    n.commit()
    with pytest.raises(SyncCausalError, match="já tem cadastros"):
        _accept(st, monkeypatch, issued)
    n.expire_all()
    assert n.scalar(select(func.count()).select_from(SyncDatasetMetadataModel)) == 0
    assert st["n_keys"]._store == {}


def test_hub_refusals_leave_nothing_behind(db_session, join, tmp_path, monkeypatch):
    st = join
    _issue(st, tmp_path)
    before = (db_session.scalar(select(func.count()).select_from(SyncPeerModel)),
              db_session.scalar(select(func.count()).select_from(SyncPairingModel)), len(st["h_keys"]._store))
    # Pacote anterior sem uso: outro só com confirmação (test_join_reissue_lost_code.py).
    with pytest.raises(SyncCausalError, match="deixa de valer"):
        _issue(st, tmp_path, "segunda.coopera-join")
    assert not (tmp_path / "segunda.coopera-join").exists()
    with pytest.raises(ValidationError, match="deste computador"):
        st["h"].export_join_package(spoke_device_id=st["h_id"], spoke_device_name="X",
                                    output_path=tmp_path / "propria.coopera-join")
    with pytest.raises(ValidationError, match="Identidade da estação nova inválida"):
        st["h"].export_join_package(spoke_device_id="com espaço", spoke_device_name="X",
                                    output_path=tmp_path / "invalida.coopera-join")
    with pytest.raises(ValidationError, match="Já existe um arquivo"):
        st["h"].export_join_package(spoke_device_id="outra", spoke_device_name="X",
                                    output_path=tmp_path / "adesao.coopera-join")
    db_session.expire_all()
    assert (db_session.scalar(select(func.count()).select_from(SyncPeerModel)),
            db_session.scalar(select(func.count()).select_from(SyncPairingModel)), len(st["h_keys"]._store)) == before

    db_session.get(SyncGenerationModel, st["generation"]).status = "RECOVERY_INCOMPLETE"
    db_session.commit()
    with pytest.raises(SyncCausalError, match="não está ativa"):
        st["h"].export_join_package(spoke_device_id="outra", spoke_device_name="X",
                                    output_path=tmp_path / "bloqueada.coopera-join")
    assert not (tmp_path / "bloqueada.coopera-join").exists()

    SessionContext.set_current_user(replace(SessionContext.get_current_user(), role=UserRole.GESTOR))
    with pytest.raises(PermissionDeniedError):
        st["h"].export_join_package(spoke_device_id="outra", spoke_device_name="X",
                                    output_path=tmp_path / "gestor.coopera-join")


def test_hub_failure_after_writing_undoes_file_and_keys(db_session, join, tmp_path, monkeypatch):
    st = join

    def broken_audit(*_args, **_kwargs):
        raise RuntimeError("falha simulada na auditoria")

    monkeypatch.setattr(SyncManagementService, "_audit", staticmethod(broken_audit))
    with pytest.raises(RuntimeError, match="falha simulada"):
        _issue(st, tmp_path)
    assert not (tmp_path / "adesao.coopera-join").exists()
    assert st["h_keys"]._store == {}
    db_session.expire_all()
    assert db_session.get(SyncPeerModel, NEW) is None


def test_spoke_failure_after_keys_undoes_everything(join, tmp_path, monkeypatch):
    st = join
    issued = _issue(st, tmp_path)

    def broken_audit(*_args, **_kwargs):
        raise RuntimeError("falha simulada na auditoria")

    monkeypatch.setattr(SyncManagementService, "_audit", staticmethod(broken_audit))
    with pytest.raises(RuntimeError, match="falha simulada"):
        _accept(st, monkeypatch, issued)
    _untouched(st)


def test_join_requires_device_management_permission(join, tmp_path, monkeypatch):
    st = join
    issued = _issue(st, tmp_path)
    SessionContext.set_current_user(replace(SessionContext.get_current_user(), role=UserRole.GESTOR))
    with pytest.raises(PermissionDeniedError):
        _accept(st, monkeypatch, issued)
    _untouched(st)


def test_join_code_shape_and_key_separation():
    code = generate_join_code()
    raw = normalize_join_code(code)
    assert len(raw) == 20 and set(raw) <= set(spoke_join.JOIN_CODE_ALPHABET)
    salt = b"s" * 16
    keys = derive_join_keys(code, salt, "hub", "spoke")
    assert len({keys.package_key, keys.hub_to_spoke, keys.spoke_to_hub}) == 3
    assert derive_join_keys(code, salt, "hub", "outra") != keys
    assert derive_join_keys(code, b"t" * 16, "hub", "spoke") != keys
    with pytest.raises(ValidationError):
        normalize_join_code("U" * 20)  # U não pertence ao alfabeto


def test_join_texts_are_plain_portuguese():
    from coopera.application.sync.spoke_join import JoinAcceptedDTO, JoinPackageIssuedDTO
    from coopera.presentation.views.sync_view import SyncView

    issued = SyncView.format_join_issued(JoinPackageIssuedDTO(
        join_id="j", package_path="D:/adesao.coopera-join", join_code="ABCDE-FGHJK-MNPQR-STVWX",
        spoke_device_id=NEW, spoke_device_name="Estação do barracão", sync_generation_id="g",
        entities_count=7, origin_frontiers=(("h", 2),),
    ))
    assert "ABCDE-FGHJK-MNPQR-STVWX" in issued and "não será mostrado de novo" in issued
    assert "Estação do barracão" in issued and "Não envie o código junto com o arquivo" in issued
    accepted = SyncView.format_join_accepted(JoinAcceptedDTO(
        join_id="j", hub_device_id="h", hub_device_name="Sede", sync_generation_id="g",
        entities_count=7, origin_frontiers=(("h", 2),),
    ))
    assert "Sede" in accepted and "pareada" in accepted and "Registros recebidos: 7" in accepted


def test_hub_commit_failure_undoes_file_and_keys(db_session, join, tmp_path, monkeypatch):
    st = join

    def failing_commit():
        raise RuntimeError("falha simulada ao confirmar a transação")

    monkeypatch.setattr(db_session, "commit", failing_commit)
    with pytest.raises(RuntimeError, match="falha simulada ao confirmar"):
        _issue(st, tmp_path)
    monkeypatch.undo()
    assert not (tmp_path / "adesao.coopera-join").exists()
    assert st["h_keys"]._store == {}
    db_session.expire_all()
    assert db_session.get(SyncPeerModel, NEW) is None


def test_identity_already_used_in_this_sync_cannot_join(db_session, join, tmp_path):
    st = join
    db_session.add(SyncOriginStateModel(
        sync_generation_id=st["generation"], origin_device_id="estacao-usada", status="ACTIVE",
        baseline_frontier_sequence=0, last_applied_contiguous_sequence=3, custody_contiguous_sequence=3,
        highest_seen_sequence=3, updated_at_utc=datetime.now(UTC),
    ))
    db_session.commit()
    with pytest.raises(SyncCausalError, match="já fez lançamentos"):
        st["h"].export_join_package(spoke_device_id="estacao-usada", spoke_device_name="Usada",
                                    output_path=tmp_path / "usada.coopera-join")
    assert not (tmp_path / "usada.coopera-join").exists()
    # Outra origem conhecida entra no pacote com a fronteira aplicada.
    issued = st["h"].export_join_package(spoke_device_id=NEW, spoke_device_name="Nova",
                                         output_path=tmp_path / "nova.coopera-join")
    assert dict(issued.origin_frontiers) == {st["h_id"]: SNAPSHOT, "estacao-usada": 3}
