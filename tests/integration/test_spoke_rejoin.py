# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Readesão de estação com dados depois do recomeço (decisão do responsável pelo produto em 4/12/2026).

R (base de teste) recomeça em nova geração depois de divergência; P (segundo arquivo SQLite) ficou
na geração encerrada, com um lançamento que R nunca recebeu e outra versão de R:1. Regra
"Backup + planilha + trocar": backup completo conferido, planilha do que só P tinha e troca dos
dados de P pelos de R numa transação.
"""

import csv
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

from coopera.application.dtos import MemberCreateDTO
from coopera.application.member_service import MemberService
from coopera.application.session_context import SessionContext
from coopera.application.sync.management_service import SyncManagementService
from coopera.application.sync.readable_report import SITUATION_LABELS
from coopera.application.sync.reconciliation_service import _coerce_column_value
from coopera.application.sync.spoke_join import (
    LOCAL_ONLY_MISSING,
    LOCAL_ONLY_OTHER_VERSION,
    LOCAL_ONLY_REFUSED,
)
from coopera.domain.exceptions import PermissionDeniedError, SyncCausalError, ValidationError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.backup.archive import BackupArchive
from coopera.infrastructure.database.models import (
    AuditLogModel,
    MemberModel,
    SyncDatasetMetadataModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncPairingModel,
    SyncPeerModel,
    SyncSequenceCounterModel,
)
from tests.integration import test_generation_rotation as rotation_tests
from tests.integration import test_recovery_apply as apply_tests
from tests.integration.test_spoke_join import _identity

PEER = apply_tests.PEER
stations = apply_tests.stations
quarantine_dir = apply_tests.quarantine_dir


def _rotated(db_session, st, monkeypatch, tmp_path):
    rotation_tests._diverged(db_session, st, monkeypatch, tmp_path)
    st["r"].apply_recovery_quarantine(exclude_divergent=True)
    rotation_tests._confirm(st, monkeypatch, tmp_path, "depois")
    result = st["r"].rotate_generation_after_divergence(
        reason=rotation_tests.REASON, report_path=tmp_path / "descartadas.csv")
    st["p_only_event"] = _p_only(db_session, st)
    return result


def _p_only(db_session, st):
    """P continua lançando na geração antiga sem saber do recomeço: "Só em P" nunca chega a R."""
    template = apply_tests._template(db_session, st["r_id"])
    event = apply_tests._lost(template, 1, "Só em P", origin=PEER)
    p = st["p_session"]
    member = MemberModel()
    for col in MemberModel.__table__.columns:
        if col.name in event.payload:
            setattr(member, col.name, _coerce_column_value(col, event.payload[col.name]))
    now = datetime.now(UTC)
    member.created_at = member.created_at or now
    member.updated_at = member.updated_at or now
    p.add(member)
    p.add(SyncEventModel(
        event_id=event.event_id, protocol_version=1, origin_device_id=PEER, sequence=1,
        sync_generation_id=st["generation"], entity_type=event.entity_type, entity_id=event.entity_id,
        operation=event.operation.value, base_version=event.base_version, new_version=event.new_version,
        base_state_hash=event.base_state_hash, new_state_hash=event.new_state_hash,
        payload_json=json.dumps(event.payload), event_fingerprint=event.event_fingerprint,
        resolution_metadata_json=event.resolution_metadata_json, created_at_utc=event.created_at_utc,
    ))
    p.commit()
    return event


def _p(st):
    return SyncManagementService(st["p_session"], st["p_keys"])


def _issue(st, tmp_path, name="volta.coopera-join"):
    return st["r"].export_join_package(spoke_device_id=PEER, spoke_device_name="P de volta",
                                       output_path=tmp_path / name, hub_device_name="Sede")


def _rejoin(st, monkeypatch, issued, tmp_path, **kwargs):
    args = {"backup_dir": tmp_path / "backups", "report_path": tmp_path / "so-em-p.csv", **kwargs}
    with _identity(monkeypatch, PEER):
        return _p(st).import_join_package(
            package_path=issued.package_path, join_code=issued.join_code, replace_local_data=True, **args)


def _names(session):
    session.expire_all()
    return sorted(session.scalars(select(MemberModel.name)).all())


def _p_state(st):
    p = st["p_session"]
    p.expire_all()
    return (
        _names(p), p.get(SyncDatasetMetadataModel, 1).current_generation_id,
        p.scalar(select(func.count()).select_from(SyncGenerationModel)),
        p.scalar(select(func.count()).select_from(SyncPairingModel)),
        p.scalar(select(func.count()).select_from(SyncEventModel)),
        len(st["p_keys"]._store),
    )


def _join_audits(session, event):
    rows = session.scalars(select(AuditLogModel).where(AuditLogModel.entity_name == "SyncSpokeJoin")).all()
    return [d for d in (json.loads(row.details_json) for row in rows) if d.get("event") == event]


def test_station_with_data_rejoins_after_backup_and_report_and_sync_resumes(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    rotated = _rotated(db_session, st, monkeypatch, tmp_path)
    issued = _issue(st, tmp_path)
    issued_audit = _join_audits(db_session, "JOIN_PACKAGE_ISSUED")[-1]
    assert issued_audit["previous_generation_id"] == st["generation"]
    with _identity(monkeypatch, PEER):
        assert _p(st).join_needs_data_replacement() is True
        with pytest.raises(SyncCausalError, match="readesão com troca"):
            _p(st).import_join_package(package_path=issued.package_path, join_code=issued.join_code)
        with pytest.raises(ValidationError, match="pasta do backup"):
            _p(st).import_join_package(package_path=issued.package_path, join_code=issued.join_code,
                                       replace_local_data=True)
    assert "Só em P" in _names(st["p_session"])

    result = _rejoin(st, monkeypatch, issued, tmp_path)
    assert result.replaced_local_data and result.previous_generation_id == st["generation"]
    assert result.sync_generation_id == rotated.new_generation_id and result.local_only_events == 2

    # O que só P tinha está na planilha: o lançamento que não chegou e a outra versão de R:1.
    with open(result.report_path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter=";"))
    assert sorted((r["Identidade da estação de origem (suporte)"], r["Sequência (suporte)"], r["Situação"]) for r in rows) == sorted([
        (PEER, "1", SITUATION_LABELS[LOCAL_ONLY_MISSING]), (st["r_id"], "1", SITUATION_LABELS[LOCAL_ONLY_OTHER_VERSION]),
    ])
    names = {r["Resumo"] for r in rows}
    assert names == {"Só em P", "Outra versão de R1"}

    # Backup completo, conferível, guardado antes da troca.
    backup = result.backup_path
    BackupArchive.validate_structure(backup)
    accepted = _join_audits(st["p_session"], "JOIN_PACKAGE_ACCEPTED")[-1]
    with open(backup, "rb") as handle:
        assert accepted["backup_sha256"] == hashlib.sha256(handle.read()).hexdigest()
    with open(result.report_path, "rb") as handle:
        assert accepted["report_sha256"] == hashlib.sha256(handle.read()).hexdigest()
    assert accepted["replaced_local_data"] is True and accepted["local_only_events"] == 2
    assert "Só em P" not in json.dumps(accepted)

    # P agora tem exatamente os dados de R, na geração nova, pareada de novo.
    p = st["p_session"]
    assert _names(p) == _names(db_session) and "Só em P" not in _names(p)
    assert p.get(SyncDatasetMetadataModel, 1).current_generation_id == rotated.new_generation_id
    old = p.get(SyncGenerationModel, st["generation"])
    assert old.status == "CLOSED" and old.closure_reason == "DIVERGENCE_ROTATION"
    pairings = {(row.sync_generation_id, row.status) for row in p.scalars(select(SyncPairingModel))}
    assert pairings == {(st["generation"], "SUPERSEDED"), (rotated.new_generation_id, "ACTIVE")}
    assert p.get(SyncPeerModel, st["r_id"]).status == "PAIRED"
    # O histórico da geração antiga continua em P.
    assert p.scalar(select(func.count()).select_from(SyncEventModel).where(
        SyncEventModel.origin_device_id == PEER)) == 1

    # Sincronização retomada: o próximo lançamento de R chega a P.
    MemberService().create_member(MemberCreateDTO(name="Segundo da geração 2"))
    batch = st["r"].export_peer_package(peer_id=PEER, output_path=tmp_path / "lote.coopera-data")
    with _identity(monkeypatch, PEER):
        imported = _p(st).import_peer_package(
            peer_id=st["r_id"], package_path=batch.package_path, ack_output_path=tmp_path / "ack.coopera-data")
    assert imported.applied_count == 1 and imported.rejected_count == 0
    assert "Segundo da geração 2" in _names(p)

    # Uma segunda readesão com o mesmo pacote é recusada: ela já foi feita (P já está na geração nova).
    with pytest.raises(SyncCausalError, match="já foi aceito"):
        _rejoin(st, monkeypatch, issued, tmp_path, report_path=tmp_path / "outra.csv")


def test_event_the_main_station_did_not_apply_is_still_listed(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """R recebeu "Só em P" mas não aplicou: na geração encerrada não aplicará mais, e a planilha diz isso."""
    st = stations
    _rotated(db_session, st, monkeypatch, tmp_path)
    event = st["p_only_event"]
    apply_tests._into_inbox(db_session, replace(event, sync_generation_id=st["generation"]), status="RECEIVED")
    result = _rejoin(st, monkeypatch, _issue(st, tmp_path), tmp_path)
    with open(result.report_path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter=";"))
    assert (PEER, "1", SITUATION_LABELS[LOCAL_ONLY_REFUSED]) in {
        (r["Identidade da estação de origem (suporte)"], r["Sequência (suporte)"], r["Situação"]) for r in rows}


def test_refusals_before_backup_change_nothing(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    st = stations
    _rotated(db_session, st, monkeypatch, tmp_path)
    issued = _issue(st, tmp_path)
    before = _p_state(st)

    # Estação principal revogada aqui: recusado, sem backup nem planilha.
    st["p_session"].get(SyncPeerModel, st["r_id"]).status = "REVOKED"
    st["p_session"].commit()
    with pytest.raises(SyncCausalError, match="não é um dispositivo conhecido"):
        _rejoin(st, monkeypatch, issued, tmp_path)
    st["p_session"].get(SyncPeerModel, st["r_id"]).status = "PAIRED"
    st["p_session"].commit()
    assert _p_state(st) == before
    assert not (tmp_path / "backups").exists() and not (tmp_path / "so-em-p.csv").exists()

    # Código errado: recusado antes de ler a base.
    with _identity(monkeypatch, PEER), pytest.raises(SyncCausalError, match="Código de adesão incorreto"):
        _p(st).import_join_package(package_path=issued.package_path, join_code="0" * 20, replace_local_data=True,
                                   backup_dir=tmp_path / "backups", report_path=tmp_path / "so-em-p.csv")

    # Sem permissão de administrador.
    SessionContext.set_current_user(replace(SessionContext.get_current_user(), role=UserRole.GESTOR))
    with pytest.raises(PermissionDeniedError):
        _rejoin(st, monkeypatch, issued, tmp_path)
    assert _p_state(st) == before and not (tmp_path / "backups").exists()


def test_a_station_the_main_one_does_not_know_joins_again_after_the_restart(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """R voltou a uma cópia de antes de conhecer esta estação, que já numerou na geração encerrada.

    27/12/2026: era recusada, porque R não sabia dizer o que tinha dela. Agora o pacote diz o que R guarda, de
    qualquer estação, e a planilha sai certa. Só a mesma geração continua fechada: ali o número se repetiria.
    """
    st = stations
    _rotated(db_session, st, monkeypatch, tmp_path)
    issued = st["r"].export_join_package(spoke_device_id="outra-estacao", spoke_device_name="Outra",
                                         output_path=tmp_path / "outra.coopera-join")
    from coopera.application.sync.spoke_join import SpokeJoinImporter, read_join_package

    manifest, payload = read_join_package(tmp_path / "outra.coopera-join")
    _keys, payload = SpokeJoinImporter.open_package(manifest, payload, issued.join_code, "outra-estacao")
    data = json.loads(payload)
    assert data["previous_generation"] is None and st["generation"] in data["held_events"]
    st["p_session"].add(SyncSequenceCounterModel(
        sync_generation_id=st["generation"], origin_device_id="outra-estacao", last_sequence=3,
        updated_at_utc=datetime.now(UTC)))
    st["p_session"].commit()
    before = _p_state(st)
    importer = SpokeJoinImporter(st["p_session"], st["p_keys"])
    with _identity(monkeypatch, "outra-estacao"):
        plan = importer.plan_rejoin(manifest=manifest, payload=payload, local_device_id="outra-estacao")
        assert not plan.new_computer and [
            item for item in plan.local_only if item.event_id == st["p_only_event"].event_id]
        st["p_session"].get(SyncDatasetMetadataModel, 1).current_generation_id = None
        with pytest.raises(SyncCausalError, match="não participa de nenhuma"):
            importer.plan_rejoin(manifest=manifest, payload=payload, local_device_id="outra-estacao")
        st["p_session"].rollback()
    assert _p_state(st) == before


def test_change_after_backup_refuses_swap_and_keeps_backup(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    _rotated(db_session, st, monkeypatch, tmp_path)
    issued = _issue(st, tmp_path)
    original = SyncManagementService._backup_before_rejoin

    def backup_then_change(session, backup_dir):
        path = original(session, backup_dir)
        member = session.scalars(select(MemberModel)).first()
        member.name = "Alterado depois do backup"
        session.commit()
        return path

    monkeypatch.setattr(SyncManagementService, "_backup_before_rejoin", staticmethod(backup_then_change))
    with pytest.raises(SyncCausalError, match="mudou depois do backup"):
        _rejoin(st, monkeypatch, issued, tmp_path)
    monkeypatch.undo()
    p = st["p_session"]
    p.expire_all()
    assert "Só em P" in _names(p) and "Alterado depois do backup" in _names(p)
    assert p.get(SyncDatasetMetadataModel, 1).current_generation_id == st["generation"]
    assert not (tmp_path / "so-em-p.csv").exists()
    assert len(list((tmp_path / "backups").glob("*.coopera-backup"))) == 1


def test_failure_during_swap_undoes_data_report_and_keys(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    _rotated(db_session, st, monkeypatch, tmp_path)
    issued = _issue(st, tmp_path)
    before = _p_state(st)

    def broken_audit(*_args, **_kwargs):
        raise RuntimeError("falha simulada")

    monkeypatch.setattr(SyncManagementService, "_audit", staticmethod(broken_audit))
    with pytest.raises(RuntimeError, match="falha simulada"):
        _rejoin(st, monkeypatch, issued, tmp_path)
    monkeypatch.undo()
    assert _p_state(st) == before
    assert not (tmp_path / "so-em-p.csv").exists()
    assert len(list((tmp_path / "backups").glob("*.coopera-backup"))) == 1


def _failed_rejoin_keeping_report(st, monkeypatch, issued, tmp_path) -> bytes:
    """Readesão que falha depois de gravar a planilha; devolve o conteúdo que ela tinha."""
    from coopera.application.sync import generation_rotation as gr

    real_write, captured = gr.write_csv_report, {}

    def write_and_keep(*args, **kwargs):
        written = real_write(*args, **kwargs)
        captured["bytes"] = written.read_bytes()
        return written

    def broken_audit(*_args, **_kwargs):
        raise RuntimeError("falha simulada")

    with monkeypatch.context() as patched:
        patched.setattr(gr, "write_csv_report", write_and_keep)
        patched.setattr(SyncManagementService, "_audit", staticmethod(broken_audit))
        with pytest.raises(RuntimeError, match="falha simulada"):
            _rejoin(st, monkeypatch, issued, tmp_path)
    assert not (tmp_path / "so-em-p.csv").exists()  # gravada por esta tentativa: desfeita
    return captured["bytes"]


def test_retry_after_crash_reuses_identical_report_and_never_deletes_it(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """Queda depois da planilha: ela fica pronta e os dados intactos. A nova tentativa a reaproveita."""
    st = stations
    _rotated(db_session, st, monkeypatch, tmp_path)
    issued = _issue(st, tmp_path)
    before = _p_state(st)
    content = _failed_rejoin_keeping_report(st, monkeypatch, issued, tmp_path)
    report = tmp_path / "so-em-p.csv"
    report.write_bytes(content)  # o que a queda teria deixado

    def broken_audit(*_args, **_kwargs):
        raise RuntimeError("falha simulada")

    with monkeypatch.context() as patched:
        patched.setattr(SyncManagementService, "_audit", staticmethod(broken_audit))
        with pytest.raises(RuntimeError, match="falha simulada"):
            _rejoin(st, monkeypatch, issued, tmp_path)
    assert _p_state(st) == before and report.read_bytes() == content  # nova falha: planilha fica

    result = _rejoin(st, monkeypatch, issued, tmp_path)
    assert result.replaced_local_data and result.report_path == str(report)
    assert report.read_bytes() == content
    audit = _join_audits(st["p_session"], "JOIN_PACKAGE_ACCEPTED")[-1]
    assert audit["report_sha256"] == hashlib.sha256(content).hexdigest()


def test_retry_refuses_report_with_same_name_and_different_content(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    _rotated(db_session, st, monkeypatch, tmp_path)
    issued = _issue(st, tmp_path)
    before = _p_state(st)
    altered = _failed_rejoin_keeping_report(st, monkeypatch, issued, tmp_path) + b"\r\n"
    report = tmp_path / "so-em-p.csv"
    report.write_bytes(altered)
    with pytest.raises(ValidationError, match="Já existe"):
        _rejoin(st, monkeypatch, issued, tmp_path)
    assert _p_state(st) == before and report.read_bytes() == altered


def test_backup_that_fails_its_check_stops_everything(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    _rotated(db_session, st, monkeypatch, tmp_path)
    issued = _issue(st, tmp_path)
    before = _p_state(st)

    original = BackupArchive.verify_content

    def bad_backup(path):  # só o arquivo final, já na pasta escolhida, "falha" na conferência
        if Path(path).parent == tmp_path / "backups":
            raise ValueError("estrutura inválida simulada")
        return original(path)

    monkeypatch.setattr(BackupArchive, "verify_content", staticmethod(bad_backup))
    with pytest.raises(ValidationError, match="não passou na conferência"):
        _rejoin(st, monkeypatch, issued, tmp_path)
    monkeypatch.undo()
    assert _p_state(st) == before and not (tmp_path / "so-em-p.csv").exists()


def test_lineage_not_matching_this_station_is_refused_and_undone(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    _rotated(db_session, st, monkeypatch, tmp_path)
    issued = _issue(st, tmp_path)
    p = st["p_session"]
    p.get(SyncGenerationModel, st["generation"]).generation_number = 7
    p.commit()
    before = _p_state(st)
    with pytest.raises(Exception, match="linhagem de gerações do pacote não confere"):
        _rejoin(st, monkeypatch, issued, tmp_path)
    assert _p_state(st) == before and not (tmp_path / "so-em-p.csv").exists()
    assert len(st["p_keys"]._store) == before[-1]


def test_rejoin_texts_are_plain_portuguese():
    from coopera.application.sync.spoke_join import JoinAcceptedDTO
    from coopera.presentation.views.sync_view import SyncView

    warning = SyncView.rejoin_warning()
    assert "backup" in warning and "planilha" in warning and "substituídos" in warning
    text = SyncView.format_join_accepted(JoinAcceptedDTO(
        join_id="j", hub_device_id="h", hub_device_name="Sede", sync_generation_id="g", entities_count=3,
        origin_frontiers=(), replaced_local_data=True, previous_generation_id="g0",
        backup_path=r"C:\backups\b.coopera-backup", report_path=r"C:\rel\so-aqui.csv", local_only_events=2,
        removed_records=4,
    ))
    assert "b.coopera-backup" in text and "so-aqui.csv" in text and "2 lançamentos" in text


def _journal_in_p(st, event):
    """Grava em P um lançamento próprio (registro e histórico), como se P o tivesse feito."""
    p = st["p_session"]
    member = MemberModel()
    for col in MemberModel.__table__.columns:
        if col.name in event.payload:
            setattr(member, col.name, _coerce_column_value(col, event.payload[col.name]))
    now = datetime.now(UTC)
    member.created_at = member.created_at or now
    member.updated_at = member.updated_at or now
    p.add(member)
    p.add(SyncEventModel(
        event_id=event.event_id, protocol_version=1, origin_device_id=PEER, sequence=event.sequence,
        sync_generation_id=st["generation"], entity_type=event.entity_type, entity_id=event.entity_id,
        operation=event.operation.value, base_version=event.base_version, new_version=event.new_version,
        base_state_hash=event.base_state_hash, new_state_hash=event.new_state_hash,
        payload_json=json.dumps(event.payload), event_fingerprint=event.event_fingerprint,
        resolution_metadata_json=event.resolution_metadata_json, created_at_utc=event.created_at_utc,
    ))
    p.commit()
    return event


def test_rejoined_station_keeps_owning_what_it_created(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """Decisão "Quem lançou a criação" (4/12/2026).

    P criou um cadastro na geração antiga e R o recebeu. Depois do recomeço e da readesão de P com
    troca de dados, o cadastro continua de P (local, com a identidade de P), como antes; os demais
    vieram da principal. Em R, o cadastro continua marcado como recebido.
    """
    st = stations
    template = apply_tests._template(db_session, st["r_id"])
    created = _journal_in_p(st, apply_tests._lost(template, 1, "Criada em P", origin=PEER))
    rotation_tests._diverged(db_session, st, monkeypatch, tmp_path)
    applied = st["r"].apply_recovery_quarantine(exclude_divergent=True)
    assert applied.applied_other == ((PEER, 1),)
    rotation_tests._confirm(st, monkeypatch, tmp_path, "depois")
    st["r"].rotate_generation_after_divergence(reason=rotation_tests.REASON,
                                               report_path=tmp_path / "descartadas.csv")
    db_session.expire_all()
    assert db_session.get(MemberModel, created.entity_id).sync_status == "SYNCED"

    _rejoin(st, monkeypatch, _issue(st, tmp_path), tmp_path)

    p = st["p_session"]
    p.expire_all()
    rows = {row.name: row for row in p.scalars(select(MemberModel))}
    assert set(rows) == set(_names(db_session))
    assert (rows["Criada em P"].sync_status, rows["Criada em P"].device_id) == ("LOCAL_ONLY", PEER)
    others = {(row.sync_status, row.device_id) for name, row in rows.items() if name != "Criada em P"}
    assert others == {("SYNCED", st["r_id"])}
    assert _join_audits(p, "JOIN_PACKAGE_ACCEPTED")[-1]["own_created_records"] == 1
