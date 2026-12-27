# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Aviso de operação já feita depois de uma queda (4/12/2026).

Uma queda logo depois da confirmação no banco deixa o recomeço (ou a adesão/readesão) feito, mas
a tela não mostra o resultado. Quando o operador tenta de novo, em vez de uma recusa técnica
("Não há sincronização bloqueada…", "A estação principal não reconhece a geração…"), o programa
avisa que a operação já foi feita, quando, onde está a planilha, e que nada foi alterado agora.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from coopera.application.sync.refusal_messages import describe_sync_refusal
from coopera.domain.exceptions import SyncCausalError, SyncOperationAlreadyDoneError
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SyncGenerationModel,
    SyncPairingModel,
)
from coopera.utils.formatting import format_local_datetime
from tests.integration import test_spoke_join as join_tests
from tests.integration import test_spoke_rejoin as rejoin_tests
from tests.integration.test_generation_rotation import REASON
from tests.integration.test_spoke_join import join  # noqa: F401 - fixture
from tests.integration.test_spoke_rejoin import quarantine_dir, stations  # noqa: F401 - fixtures


def _count(session, model):
    session.expire_all()
    return session.scalar(select(func.count()).select_from(model))


def test_rotation_retry_after_it_was_done_says_so(db_session, stations, quarantine_dir, tmp_path,  # noqa: F811
                                                  monkeypatch):
    st = stations
    rotated = rejoin_tests._rotated(db_session, st, monkeypatch, tmp_path)
    generations, audits = _count(db_session, SyncGenerationModel), _count(db_session, AuditLogModel)

    with pytest.raises(SyncOperationAlreadyDoneError) as done:
        st["r"].rotate_generation_after_divergence(reason=REASON, report_path=tmp_path / "de-novo.csv")
    error = done.value
    assert isinstance(error, SyncCausalError)
    assert error.operation == "rotate" and error.report_path == rotated.report_path
    new = db_session.get(SyncGenerationModel, rotated.new_generation_id)
    assert error.done_at_utc == new.activated_at_utc
    assert not (tmp_path / "de-novo.csv").exists()
    assert (_count(db_session, SyncGenerationModel), _count(db_session, AuditLogModel)) == (generations, audits)

    text = describe_sync_refusal(error)
    assert "já foi feito" in text and "Nada foi alterado" in text
    assert format_local_datetime(new.activated_at_utc, "%d/%m/%Y às %H:%M") in text
    assert rotated.report_path in text and "readesão" in text
    assert text.endswith("Código para o suporte: ALREADY_DONE")


def test_rejoin_retry_after_it_was_done_says_so(db_session, stations, quarantine_dir, tmp_path,  # noqa: F811
                                                monkeypatch):
    st = stations
    rejoin_tests._rotated(db_session, st, monkeypatch, tmp_path)
    issued = rejoin_tests._issue(st, tmp_path)
    result = rejoin_tests._rejoin(st, monkeypatch, issued, tmp_path)
    p = st["p_session"]
    pairings, audits = _count(p, SyncPairingModel), _count(p, AuditLogModel)
    keys = dict(st["p_keys"]._store)

    with pytest.raises(SyncOperationAlreadyDoneError) as done:
        rejoin_tests._rejoin(st, monkeypatch, issued, tmp_path, report_path=tmp_path / "de-novo.csv",
                             backup_dir=tmp_path / "outros-backups")
    error = done.value
    assert error.operation == "rejoin"
    assert error.report_path == result.report_path and error.backup_path == result.backup_path
    assert error.peer_device_id == st["r_id"] and error.peer_name == "Sede"
    assert not (tmp_path / "de-novo.csv").exists() and not (tmp_path / "outros-backups").exists()
    assert (_count(p, SyncPairingModel), _count(p, AuditLogModel)) == (pairings, audits)
    assert st["p_keys"]._store == keys

    text = describe_sync_refusal(error, {st["r_id"]: "Sede principal"})
    assert "readesão" in text and "já foi feita" in text and "Nada foi alterado" in text
    assert "«Sede principal»" in text
    assert result.report_path in text and result.backup_path in text
    assert format_local_datetime(error.done_at_utc, "%d/%m/%Y às %H:%M") in text
    assert text.endswith("Código para o suporte: ALREADY_DONE")


def test_join_retry_with_the_same_package_says_it_was_done(join, tmp_path, monkeypatch):  # noqa: F811
    st = join
    issued = join_tests._issue(st, tmp_path)
    join_tests._accept(st, monkeypatch, issued)
    with pytest.raises(SyncOperationAlreadyDoneError) as done:
        join_tests._accept(st, monkeypatch, issued)
    assert done.value.operation == "join" and done.value.peer_name == "Sede"
    text = describe_sync_refusal(done.value)
    assert "adesão" in text and "já foi feita" in text and "«Sede»" in text
    assert "planilha" not in text


def test_texts_without_report_and_unknown_operation():
    when = datetime(2026, 12, 4, 19, 47, tzinfo=UTC)
    old_rotation = SyncOperationAlreadyDoneError("x", operation="rotate", done_at_utc=when)
    text = describe_sync_refusal(old_rotation)
    assert "já foi feito" in text and "planilha" not in text
    assert describe_sync_refusal(SyncOperationAlreadyDoneError("x", operation="outra", done_at_utc=when)) is None


def test_screens_title_the_notice_as_already_done(monkeypatch):
    from unittest.mock import Mock

    from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

    from tests.integration.test_sync_recovery_refusal_messages import _view, divergence_readiness

    app = QApplication.instance() or QApplication([])
    when = datetime(2026, 12, 4, 19, 47, tzinfo=UTC)
    service = Mock()
    service.get_recovery_readiness.return_value = divergence_readiness()
    service.rotate_generation_after_divergence.side_effect = SyncOperationAlreadyDoneError(
        "x", operation="rotate", done_at_utc=when, report_path="C:/rel/descartadas.csv")
    service.join_needs_data_replacement.return_value = False
    service.import_join_package.side_effect = SyncOperationAlreadyDoneError(
        "x", operation="join", done_at_utc=when, peer_device_id="estacao-sede", peer_name="Sede")
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *args, **kw: ("Motivo de ensaio bem explicado", True))
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kw: ("ABCD-EFGH", True))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: ("descartadas.csv", ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: ("volta.coopera-join", ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[1:3]))
    view = _view(service)

    view._on_rotate_generation()
    view._on_join()
    app.processEvents()

    assert [title for title, _ in shown] == ["Recomeço já feito", "Adesão já feita"]
    assert "já foi feito" in shown[0][1] and "C:/rel/descartadas.csv" in shown[0][1]
    assert "já foi feita" in shown[1][1] and "«Sede»" in shown[1][1]
    view.close()
