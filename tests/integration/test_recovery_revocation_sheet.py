# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""X-03 e a identidade nova, segunda volta (27/12/2026): o que a revogação e a cópia danificada deixam para trás.

Nada some sem planilha, e a identidade só muda no posto que voltou de uma cópia de segurança.
"""

from __future__ import annotations

import json

import pytest
from PySide6.QtWidgets import QFileDialog
from sqlalchemy import select

from coopera.application.sync import management_service as management
from coopera.application.sync.recovery_guidance import (
    BTN_APPLY,
    BTN_KEEP_EVENTS,
    next_recovery_step,
)
from coopera.domain.exceptions import (
    SyncCausalError,
    SyncDeviceIdentityError,
    SyncQuarantineNotAppliedError,
)
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SyncEventModel,
    SyncPeerModel,
)
from coopera.utils import device
from tests.integration.test_recovery_disagreement_r9 import _fetch_events, disagreeing  # noqa: F401
from tests.integration.test_recovery_second_loss import _apply
from tests.integration.test_recovery_ways_out import (  # noqa: F401
    CPF,
    NO,
    YES,
    _codes_now,
    _guarded,
    _inbox,
    _package,
    _person,
    _preview,
    _rejoin,
    _release,
    _restart,
    _talk,
    _view,
    _working,
    moved,
    rede,
)
from tests.integration.test_stage4_sync_r7 import (  # noqa: F401
    Station,
    _confirm,
    _copy,
    _restore,
    net,
)


# ------------------------------------------------------------------ revogar não esconde versões divergentes
@pytest.mark.parametrize("disagreeing", [3], indirect=True)
def test_left_out_versions_of_a_revoked_post_go_to_a_spreadsheet(disagreeing, tmp_path):  # noqa: F811
    hub, a, b, _later = disagreeing
    _apply(hub, exclude_divergent=True)
    report = tmp_path / "de-a.csv"
    with hub.here():
        with pytest.raises(SyncQuarantineNotAppliedError, match="só sai numa planilha") as refused:
            hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou")
        assert (refused.value.count, refused.value.versions) == (4, 4)
        assert "Aplicar eventos guardados" not in str(refused.value), "aplicar não traz essas de volta"
        assert hub.session.get(SyncPeerModel, a.id).status == "PAIRED"
        result = hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou", report_path=report)
    text = report.read_text(encoding="utf-8-sig")
    assert result.discarded_events == 4 and result.report_path == str(report)
    assert all(name in text for name in ("Versão que A tem", "Depois 0", "Depois 1", "Depois 2"))
    assert "Versão que B recebeu" not in text, "a de B ainda se abre: sai no recomeço"
    _confirm(hub, b)
    restart = tmp_path / "recomeco.csv"
    assert _codes_now(hub) == {"DIVERGENCIAS_EM_EVENTOS_DE_OUTROS"}
    _restart(hub, report_path=restart)
    assert "Versão que B recebeu" in restart.read_text(encoding="utf-8-sig") and _working(hub)


def test_an_own_divergence_of_a_revoked_post_goes_to_a_spreadsheet(rede):  # noqa: F811
    hub, a, b = rede.hub, rede.a, rede.b
    lost = hub.member("Perdida na Sede, A tem")
    number = hub.session.scalar(select(SyncEventModel.sequence).where(SyncEventModel.entity_id == lost))
    hub.send(a)
    hub.session.rollback()
    hub.session.expire_all()
    hub.session.get_bind().dispose()
    _copy(rede.folder / "antes.sqlite", rede.database)
    hub.member("Mesmo número, outra pessoa")
    rede.copy()
    rede.restore()
    for post in (a, b):
        _confirm(hub, post)
    _fetch_events(hub, a)
    report = rede.folder / "de-a.csv"
    with hub.here():
        with pytest.raises(SyncQuarantineNotAppliedError):
            hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou")
        hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou", report_path=report)
        record = json.loads(hub.session.scalars(select(AuditLogModel.details_json).where(
            AuditLogModel.entity_name == management.PEER_REVOCATION_ENTITY, AuditLogModel.entity_id == a.id)).one())
    assert record["discarded_quarantine"] == {hub.id: [[number, number]]}
    assert "Perdida na Sede, A tem" in report.read_text(encoding="utf-8-sig")
    _release(hub, b)


def test_a_failed_revocation_leaves_no_spreadsheet_behind(rede, monkeypatch):  # noqa: F811
    hub, a = rede.hub, rede.a
    a.member("De A")
    rede.restore()
    _guarded(rede, a)
    report = rede.folder / "perdidos.csv"
    monkeypatch.setattr(type(hub.sync), "_audit", staticmethod(lambda *_a, **_k: 1 / 0))
    with hub.here(), pytest.raises(ZeroDivisionError):
        hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou", report_path=report)
    hub.session.expire_all()
    assert not report.exists() and hub.session.get(SyncPeerModel, a.id).status == "PAIRED"


# ------------------------------------------------------------------ cópia guardada danificada
def test_a_new_return_takes_the_place_of_the_damaged_copy(rede):  # noqa: F811
    hub, a, b = rede.hub, rede.a, rede.b
    a.member("De A")
    b.member("De B")
    rede.restore()
    _guarded(rede, a, b)
    for path in (rede.folder / "quarentena").iterdir():
        path.write_bytes(b"danificada")
    with hub.here():
        assert next_recovery_step(hub.sync.get_recovery_readiness(), {}).button == BTN_KEEP_EVENTS
    _guarded(rede, a)
    with hub.here():
        assert hub.sync.get_recovery_coverage().damaged_quarantine_packages == 1, "a de B continua faltando"
    _guarded(rede, b)
    with hub.here():
        assert hub.sync.get_recovery_coverage().damaged_quarantine_packages == 0
        assert next_recovery_step(hub.sync.get_recovery_readiness(), {}).button == BTN_APPLY
    assert set(_apply(hub).applied_other) == {(a.id, 1), (b.id, 1)}
    _release(hub, a, b)


def test_a_new_return_with_less_does_not_take_the_place(rede):  # noqa: F811
    """O posto devolveu de novo, mas menos do que a cópia danificada tinha: ela continua fazendo falta."""
    hub, a = rede.hub, rede.a
    a.member("De A 1")
    a.member("De A 2")
    rede.restore()
    _guarded(rede, a)
    first = {path.name for path in (rede.folder / "quarentena").iterdir()}
    for path in (rede.folder / "quarentena").iterdir():
        path.write_bytes(b"danificada")
    _guarded(rede, a)
    records = [row for row in hub.session.scalars(select(AuditLogModel).where(
        AuditLogModel.entity_name == "SyncRecoveryQuarantine"))
        if f"{json.loads(row.details_json)['package_sha256']}.coopera-data" not in first]
    details = json.loads(records[0].details_json)
    assert len(records) == 1 and details["other_recovered"] == {a.id: [[1, 2]]}
    for ranges, damaged in (([[1, 1]], 1), ([[1, 2]], 0)):
        records[0].details_json = json.dumps({**details, "other_recovered": {a.id: ranges}})
        hub.session.commit()
        with hub.here():
            assert hub.sync.get_recovery_coverage().damaged_quarantine_packages == damaged


def test_a_copy_lost_after_it_was_applied_does_not_block(rede):  # noqa: F811
    hub, a, b = rede.hub, rede.a, rede.b
    a.member("De A")
    rede.restore()
    _guarded(rede, a, b)
    _apply(hub)
    for path in (rede.folder / "quarentena").iterdir():
        path.unlink()
    _release(hub, a, b)
    assert "De A" in hub.people()


@pytest.mark.parametrize("disagreeing", [0], indirect=True)
def test_a_damaged_copy_with_a_version_left_out_still_matters(disagreeing, tmp_path):  # noqa: F811
    """A versão deixada de fora só existe nela, e ainda precisa sair na planilha do recomeço."""
    hub, *_rest = disagreeing
    _apply(hub, exclude_divergent=True)
    for path in (tmp_path / "quarentena").iterdir():
        path.write_bytes(b"danificada")
    with hub.here():
        assert hub.sync.get_recovery_coverage().damaged_quarantine_packages == 2


# ------------------------------------------------------------------ a identidade nova
def test_the_identity_only_changes_on_a_restored_post(rede, moved, monkeypatch):  # noqa: F811
    monkeypatch.setattr(management, "renew_device_id", lambda: pytest.fail("não pode trocar"))
    hub, a = rede.hub, rede.a
    moved_hub = moved(hub, "sede-computador-novo-01")
    rede.restore()
    for station in (a, hub, moved_hub):  # em uso; Sede restaurada; Sede em outro computador
        with station.here():
            assert not station.sync.get_rejoin_identity().renewable
            with pytest.raises(SyncCausalError, match="Nada foi alterado"):
                station.sync.renew_rejoin_identity()


def test_the_identity_file_changes_and_the_old_one_is_kept(tmp_path, monkeypatch):
    monkeypatch.delenv("COOPERA_DEVICE_ID", raising=False)
    old = device.get_or_create_device_id(data_dir=tmp_path, db_path=tmp_path / "nenhum.db")
    new = device.renew_device_id(tmp_path)
    assert new != old and device.get_or_create_device_id(data_dir=tmp_path, db_path=tmp_path / "nenhum.db") == new
    [kept] = tmp_path.glob("device_id.anterior.*")
    assert kept.read_text(encoding="utf-8").strip() == old
    monkeypatch.setenv("COOPERA_DEVICE_ID", old)
    with pytest.raises(SyncDeviceIdentityError, match="Nada foi alterado"):
        device.renew_device_id(tmp_path)
    assert (tmp_path / "device_id").read_text(encoding="utf-8").strip() == new


def test_the_screen_offers_a_new_identity_when_the_old_one_cannot_be_used(rede, moved, monkeypatch):  # noqa: F811
    hub, a = rede.hub, rede.a
    a.member("De A")
    a.send(hub)
    second = moved(a, "posto-computador-novo-1")
    _rejoin(hub, second)
    back = moved(second, a.id)
    monkeypatch.setattr(management, "renew_device_id", lambda: "posto-computador-novo-2")
    with back.here():
        view, said, asked = _view(back, monkeypatch, [NO, YES])
        view._on_rejoin()
        assert len(asked) == 1 and "já participou" in asked[0] and said == []
        view._on_rejoin()
        assert "posto-computador-novo-2" in said[-1] and "Preparar adesão de estação" in said[-1]
        view.close()


def test_the_screen_asks_about_the_hub_refusal_before_changing_the_identity(rede, moved, monkeypatch):  # noqa: F811
    new = moved(rede.a, "posto-computador-novo-1")
    monkeypatch.setattr(management, "renew_device_id", lambda: "posto-computador-novo-2")
    with new.here():
        view, said, asked = _view(new, monkeypatch, [NO, NO, NO, YES, YES])
        view._on_rejoin()
        assert len(asked) == 2 and "recusou esta identidade" in asked[1] and said == []
        view._on_rejoin()
        assert "posto-computador-novo-2" in said[-1]
        view.close()
    with rede.b.here():  # posto em uso: sem pacote, a tela só informa a identidade
        view, said, asked = _view(rede.b, monkeypatch, [NO])
        view._on_rejoin()
        assert len(asked) == 1 and said == []
        view.close()


def test_the_screen_saves_the_spreadsheet_before_revoking(rede, monkeypatch):  # noqa: F811
    hub, a = rede.hub, rede.a
    a.member("De A")
    rede.restore()
    _guarded(rede, a)
    chosen = [("", ""), (str(rede.folder / "perdidos.csv"), "")]
    with hub.here():
        view, said, asked = _view(hub, monkeypatch, [YES] * 4)
        monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *_a, **_k: chosen.pop(0)))
        view.combo_peers.setCurrentIndex(view.combo_peers.findData(a.id))
        view._on_revoke_peer()
        assert "grava antes uma planilha" in asked[-1] and said == [], "sem escolher o arquivo, nada muda"
        assert hub.session.get(SyncPeerModel, a.id).status == "PAIRED"
        view._on_revoke_peer()
        assert "1 lançamento devolvido por ele não entrou" in said[-1] and "perdidos.csv" in said[-1]
        view.close()
    assert "De A" in (rede.folder / "perdidos.csv").read_text(encoding="utf-8-sig")
