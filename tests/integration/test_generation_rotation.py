# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Divergência resolvida com nova geração (decisão do responsável pelo produto em 4/12/2026).

R (restaurada) e P (par simulado em segundo arquivo SQLite). P devolve uma versão diferente de
R:1 e a versão perdida de R:2. O administrador mantém a versão de R, aplica o resto, pede nova
confirmação e recomeça numa geração nova; P precisa aderir de novo.
"""

import csv
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from coopera.application.dtos import MemberCreateDTO
from coopera.application.member_service import MemberService
from coopera.application.session_context import SessionContext
from coopera.application.sync.recovery_readiness import (
    OWN_DIVERGENCES,
    PEER_NOT_CONFIRMED_AFTER_APPLY,
    QUARANTINE_NOT_APPLIED,
)
from coopera.domain.exceptions import (
    PermissionDeniedError,
    SyncCausalError,
    SyncOperationAlreadyDoneError,
    SyncRecoveryBlockedError,
    ValidationError,
)
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import (
    AuditLogModel,
    MemberModel,
    SyncDatasetMetadataModel,
    SyncEntityHeadModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncInboxEventModel,
    SyncPairingModel,
    SyncSequenceCounterModel,
)
from tests.integration import test_recovery_apply as apply_tests
from tests.integration import test_recovery_readiness as readiness_tests

PEER = apply_tests.PEER
stations = apply_tests.stations
quarantine_dir = apply_tests.quarantine_dir
_mark_restored = readiness_tests._mark_restored
_confirm = readiness_tests._confirm
REASON = "P guardava outra versão do cadastro 1; mantemos a da sede."


def _diverged(db_session, st, monkeypatch, tmp_path):
    template = apply_tests._template(db_session, st["r_id"])
    st["p_session"].query(SyncEventModel).filter(SyncEventModel.origin_device_id == st["r_id"]).delete()
    st["p_session"].commit()
    _mark_restored(db_session, st["generation"], datetime.now(UTC))
    apply_tests._quarantine(st, monkeypatch, tmp_path, [
        apply_tests._lost(template, 1, "Outra versão de R1"), apply_tests._lost(template, 2, "Perdida R2"),
    ])
    assert st["r"].get_recovery_coverage().divergent_sequences == (1,)


def _codes(st):
    return {blocker.code for blocker in st["r"].get_recovery_readiness().blockers}


def _snapshot(db_session):
    db_session.expire_all()
    return (
        db_session.scalar(select(func.count()).select_from(SyncGenerationModel)),
        db_session.get(SyncDatasetMetadataModel, 1).current_generation_id,
        db_session.scalar(select(func.count()).select_from(AuditLogModel).where(
            AuditLogModel.entity_name == "SyncGenerationRotation")),
    )


def test_divergence_is_resolved_by_new_generation_and_peer_rejoins(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    _diverged(db_session, st, monkeypatch, tmp_path)
    with pytest.raises(SyncCausalError, match="divergên"):
        st["r"].apply_recovery_quarantine()

    _confirm(st, monkeypatch, tmp_path, "antes-da-aplicacao")
    applied = st["r"].apply_recovery_quarantine(exclude_divergent=True)
    assert applied.applied_own_sequences == (2,) and applied.excluded_slots == ((st["r_id"], 1),)
    record = apply_tests._audit(db_session, "SyncRecoveryQuarantineApply")[-1]
    assert record["excluded_divergent"] == {st["r_id"]: [[1, 1]]}

    # Sem nova confirmação depois da aplicação, não recomeça.
    assert PEER_NOT_CONFIRMED_AFTER_APPLY in _codes(st)
    before = _snapshot(db_session)
    with pytest.raises(SyncCausalError, match="PAR_SEM_CONFIRMACAO_APOS_APLICACAO"):
        st["r"].rotate_generation_after_divergence(reason=REASON, report_path=tmp_path / "descartadas.csv")
    assert _snapshot(db_session) == before and not (tmp_path / "descartadas.csv").exists()

    _confirm(st, monkeypatch, tmp_path, "depois-da-aplicacao")
    assert OWN_DIVERGENCES in _codes(st)
    # A liberação normal continua recusada com divergência.
    with pytest.raises(SyncCausalError, match="impedimentos"):
        st["r"].release_recovered_generation(confirmed_peer_ids=(PEER,))

    result = st["r"].rotate_generation_after_divergence(reason=REASON, report_path=tmp_path / "descartadas.csv")
    assert result.new_generation_number == 2 and result.previous_generation_id == st["generation"]
    assert result.discarded_slots == ((st["r_id"], 1),) and result.discarded_versions == 1
    assert result.peers_to_rejoin == (PEER,)

    db_session.expire_all()
    old = db_session.get(SyncGenerationModel, st["generation"])
    new = db_session.get(SyncGenerationModel, result.new_generation_id)
    assert old.status == "CLOSED" and old.closure_reason == "DIVERGENCE_ROTATION" and old.closed_at_utc
    metadata = json.loads(old.recovery_metadata_json)
    assert metadata["rotation_id"] == result.rotation_id
    assert metadata["previous_recovery_metadata"]["reason"] == "RESTORE_REQUIRES_RECOVERY"
    assert new.status == "ACTIVE" and new.parent_generation_id == st["generation"] and new.generation_number == 2
    assert db_session.get(SyncDatasetMetadataModel, 1).current_generation_id == new.generation_id
    members = db_session.scalar(select(func.count()).select_from(MemberModel))
    heads = db_session.scalars(select(SyncEntityHeadModel).where(
        SyncEntityHeadModel.sync_generation_id == new.generation_id)).all()
    assert len(heads) == members == result.entities_in_baseline and {h.revision_kind for h in heads} == {"BASELINE"}
    pairing = db_session.scalars(select(SyncPairingModel).where(SyncPairingModel.peer_id == PEER)).one()
    assert pairing.status == "SUPERSEDED"
    assert "Perdida R2" in db_session.scalars(select(MemberModel.name)).all()
    assert "Outra versão de R1" not in db_session.scalars(select(MemberModel.name)).all()

    with open(result.report_path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter=";"))
    assert len(rows) == 1 and rows[0]["Sequência (suporte)"] == "1" and rows[0]["Identidade de quem devolveu (suporte)"] == PEER
    assert rows[0]["Resumo"] == "Outra versão de R1"
    audit = apply_tests._audit(db_session, "SyncGenerationRotation")[-1]
    assert audit["reason"] == REASON and audit["peers_to_rejoin"] == [PEER]
    assert audit["discarded_slots"] == {st["r_id"]: [[1, 1]]} and "Outra versão" not in json.dumps(audit)
    with open(result.report_path, "rb") as handle:
        assert audit["report_sha256"] == hashlib.sha256(handle.read()).hexdigest()

    # Operação volta com numeração do zero na geração nova; P não troca pacotes até aderir de novo.
    MemberService().create_member(MemberCreateDTO(name="Primeiro da geração 2"))
    db_session.expire_all()
    assert db_session.scalar(select(SyncSequenceCounterModel.last_sequence).where(
        SyncSequenceCounterModel.sync_generation_id == new.generation_id)) == 1
    with pytest.raises(SyncCausalError):
        st["r"].export_peer_package(peer_id=PEER, output_path=tmp_path / "lote.coopera-data")
    issued = st["r"].export_join_package(spoke_device_id=PEER, spoke_device_name="P reinstalada",
                                         output_path=tmp_path / "volta.coopera-join")
    assert issued.sync_generation_id == new.generation_id
    # Recomeçar de novo (ex.: queda sem ver o resultado): avisa que o recomeço já foi feito.
    with pytest.raises(SyncOperationAlreadyDoneError, match="já foi feito") as done:
        st["r"].rotate_generation_after_divergence(reason=REASON, report_path=tmp_path / "outra.csv")
    assert done.value.report_path == result.report_path and not (tmp_path / "outra.csv").exists()
    assert audit["report_path"] == result.report_path


def test_rotation_refused_without_divergence(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    st = stations
    _mark_restored(db_session, st["generation"], datetime.now(UTC))
    _confirm(st, monkeypatch, tmp_path)
    before = _snapshot(db_session)
    with pytest.raises(SyncCausalError, match="Não há divergência"):
        st["r"].rotate_generation_after_divergence(reason=REASON, report_path=tmp_path / "r.csv")
    assert _snapshot(db_session) == before and not (tmp_path / "r.csv").exists()


def test_rotation_requires_reason_and_administrator(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    st = stations
    _diverged(db_session, st, monkeypatch, tmp_path)
    with pytest.raises(ValidationError, match="motivo"):
        st["r"].rotate_generation_after_divergence(reason="curto", report_path=tmp_path / "r.csv")
    SessionContext.set_current_user(replace(SessionContext.get_current_user(), role=UserRole.GESTOR))
    with pytest.raises(PermissionDeniedError):
        st["r"].apply_recovery_quarantine(exclude_divergent=True)
    with pytest.raises(PermissionDeniedError):
        st["r"].rotate_generation_after_divergence(reason=REASON, report_path=tmp_path / "r.csv")


def test_rotation_failure_undoes_report_and_database(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    st = stations
    _diverged(db_session, st, monkeypatch, tmp_path)
    st["r"].apply_recovery_quarantine(exclude_divergent=True)
    _confirm(st, monkeypatch, tmp_path, "nova")
    before = _snapshot(db_session)

    def broken_audit(*_args, **_kwargs):
        raise RuntimeError("falha simulada")

    monkeypatch.setattr(type(st["r"]), "_audit", staticmethod(broken_audit))
    with pytest.raises(RuntimeError, match="falha simulada"):
        st["r"].rotate_generation_after_divergence(reason=REASON, report_path=tmp_path / "r.csv")
    monkeypatch.undo()
    assert _snapshot(db_session) == before and not (tmp_path / "r.csv").exists()
    db_session.expire_all()
    assert db_session.get(SyncGenerationModel, st["generation"]).status == "RECOVERY_INCOMPLETE"


def test_retry_reuses_identical_report_left_by_crash_and_never_deletes_it(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """Queda depois da planilha: ela fica pronta, o banco não muda. A nova tentativa a reaproveita."""
    from coopera.application.sync import management_service as ms

    st = stations
    _diverged(db_session, st, monkeypatch, tmp_path)
    st["r"].apply_recovery_quarantine(exclude_divergent=True)
    _confirm(st, monkeypatch, tmp_path, "nova")
    report = tmp_path / "descartadas.csv"
    kept = tmp_path / "copia-da-queda.csv"
    real_write = ms.write_discarded_report

    def write_and_keep(path, versions, names):
        written = real_write(path, versions, names)
        kept.write_bytes(written.read_bytes())
        return written

    def broken_audit(*_args, **_kwargs):
        raise RuntimeError("falha simulada")

    before = _snapshot(db_session)
    with monkeypatch.context() as patched:
        patched.setattr(ms, "write_discarded_report", write_and_keep)
        patched.setattr(type(st["r"]), "_audit", staticmethod(broken_audit))
        with pytest.raises(RuntimeError):
            st["r"].rotate_generation_after_divergence(reason=REASON, report_path=report)
        assert not report.exists()  # gravada por esta tentativa: desfeita
        report.write_bytes(kept.read_bytes())  # o que a queda teria deixado

        # Nova falha com a planilha já existente: o banco volta, a planilha fica.
        with pytest.raises(RuntimeError):
            st["r"].rotate_generation_after_divergence(reason=REASON, report_path=report)
    assert _snapshot(db_session) == before and report.read_bytes() == kept.read_bytes()

    result = st["r"].rotate_generation_after_divergence(reason=REASON, report_path=report)
    assert result.new_generation_number == 2 and result.report_path == str(report)
    assert report.read_bytes() == kept.read_bytes()
    audit = apply_tests._audit(db_session, "SyncGenerationRotation")[-1]
    assert audit["report_sha256"] == hashlib.sha256(kept.read_bytes()).hexdigest()


def test_retry_refuses_report_with_same_name_and_one_byte_different(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    from coopera.application.sync import management_service as ms

    st = stations
    _diverged(db_session, st, monkeypatch, tmp_path)
    st["r"].apply_recovery_quarantine(exclude_divergent=True)
    _confirm(st, monkeypatch, tmp_path, "nova")
    report = tmp_path / "descartadas.csv"
    real_write = ms.write_discarded_report
    captured = {}

    def write_and_keep(path, versions, names):
        written = real_write(path, versions, names)
        captured["bytes"] = written.read_bytes()
        return written

    def broken_audit(*_args, **_kwargs):
        raise RuntimeError("falha simulada")

    with monkeypatch.context() as patched:
        patched.setattr(ms, "write_discarded_report", write_and_keep)
        patched.setattr(type(st["r"]), "_audit", staticmethod(broken_audit))
        with pytest.raises(RuntimeError):
            st["r"].rotate_generation_after_divergence(reason=REASON, report_path=report)
    altered = captured["bytes"] + b"\r\n"
    report.write_bytes(altered)
    before = _snapshot(db_session)
    with pytest.raises(ValidationError, match="Já existe"):
        st["r"].rotate_generation_after_divergence(reason=REASON, report_path=report)
    assert _snapshot(db_session) == before and report.read_bytes() == altered


def test_rotation_refused_while_recoverable_events_still_wait(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """R:2 voltou sem divergência e ainda não foi aplicado: recomeçar agora o perderia."""
    st = stations
    _diverged(db_session, st, monkeypatch, tmp_path)
    _confirm(st, monkeypatch, tmp_path, "sem-aplicar")
    assert QUARANTINE_NOT_APPLIED in _codes(st)
    before = _snapshot(db_session)
    with pytest.raises(SyncCausalError, match=QUARANTINE_NOT_APPLIED) as refused:
        st["r"].rotate_generation_after_divergence(reason=REASON, report_path=tmp_path / "r.csv")
    assert isinstance(refused.value, SyncRecoveryBlockedError) and refused.value.operation == "rotate"
    assert [code for code, _, _ in refused.value.blockers] == [QUARANTINE_NOT_APPLIED]
    assert _snapshot(db_session) == before and not (tmp_path / "r.csv").exists()


def test_rotation_refuses_existing_report_file_and_keeps_it(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    _diverged(db_session, st, monkeypatch, tmp_path)
    st["r"].apply_recovery_quarantine(exclude_divergent=True)
    _confirm(st, monkeypatch, tmp_path, "nova")
    existing = tmp_path / "ja-existe.csv"
    existing.write_text("planilha do operador", encoding="utf-8")
    before = _snapshot(db_session)
    with pytest.raises(ValidationError, match="Já existe"):
        st["r"].rotate_generation_after_divergence(reason=REASON, report_path=existing)
    assert _snapshot(db_session) == before
    assert existing.read_text(encoding="utf-8") == "planilha do operador"


def test_two_versions_of_a_slot_missing_here_are_both_set_aside_and_listed(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    """Duas devoluções trazem versões diferentes de R:2, que não está aqui: nenhuma é aplicada."""
    st = stations
    _diverged(db_session, st, monkeypatch, tmp_path)
    template = apply_tests._template(db_session, st["r_id"])
    st["p_session"].query(SyncInboxEventModel).filter(
        SyncInboxEventModel.origin_device_id == st["r_id"], SyncInboxEventModel.sequence == 2,
    ).delete()
    st["p_session"].commit()
    second = apply_tests._lost(template, 2, "Segunda versão de R2")
    apply_tests._into_inbox(st["p_session"], second)
    package = apply_tests._ask_events(st, monkeypatch, tmp_path, name="segunda")
    st["r"].quarantine_recovery_events(peer_id=PEER, package_path=package)

    with pytest.raises(SyncCausalError):
        st["r"].apply_recovery_quarantine()
    applied = st["r"].apply_recovery_quarantine(exclude_divergent=True)
    assert applied.applied_own_sequences == () and applied.applied_other == ()
    assert applied.excluded_slots == ((st["r_id"], 1), (st["r_id"], 2))
    names = db_session.scalars(select(MemberModel.name)).all()
    assert "Perdida R2" not in names and "Segunda versão de R2" not in names

    _confirm(st, monkeypatch, tmp_path, "depois")
    result = st["r"].rotate_generation_after_divergence(reason=REASON, report_path=tmp_path / "duas.csv")
    assert result.discarded_slots == ((st["r_id"], 1), (st["r_id"], 2))
    with open(result.report_path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter=";"))
    by_sequence = sorted((row["Sequência (suporte)"], row["Resumo"]) for row in rows)
    assert by_sequence == [("1", "Outra versão de R1"), ("2", "Perdida R2"), ("2", "Segunda versão de R2")]


def test_rotation_texts_are_plain_portuguese():
    from coopera.application.sync.generation_rotation import GenerationRotationResultDTO
    from coopera.presentation.views.sync_view import SyncView

    assert "versão desta base é mantida" in SyncView.exclusion_warning(2)
    warning = SyncView.rotation_warning()
    assert "aderir de novo" in warning and "se perdem" in warning
    text = SyncView.format_rotation(GenerationRotationResultDTO(
        rotation_id="x", previous_generation_id="g1", new_generation_id="g2", new_generation_number=2,
        discarded_versions=1, discarded_slots=(("r", 1),), peer_divergences=(("estacao-p", 1),),
        peers_to_rejoin=("estacao-p",), report_path="D:/descartadas.csv", entities_in_baseline=3,
    ))
    assert "geração 2" in text and "D:/descartadas.csv" in text and "Precisam aderir de novo: estacao-p" in text
