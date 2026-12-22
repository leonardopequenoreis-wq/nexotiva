# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 181 — robustez da rodada 4 de auditoria (onda 3): C-05, C-08, C-09 e C-11.

C-05: a fixação com autorização de custódia de um lote aceitava um recebimento de outro lote do mesmo
      cooperado/produto e conferia o laudo só do recebimento informado; com autorização geral,
      também só o recebimento informado era conferido.
C-08: se a gravação da trilha da suspensão por equívoco falhasse, a sessão ficava sem ``rollback``
      (a trilha era gravada fora do ``try`` do commit).
C-09: a rotação de geração lia a cópia guardada no formato antigo (sem criptografia) e travava; a
      aplicação da quarentena já a pulava (Inc 170).
C-11: ``main.py`` usava o logger ``__main__`` quando rodava como programa, e o erro de ``--init-db``
      e ``--migrate`` não chegava ao ``coopera.log``.
"""

from __future__ import annotations

import hashlib
import logging
import runpy
import sys
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from coopera.application.sync.inbox_service import SyncInboxService
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import AuditAction, CustodyAuthorizationStatus, QualityVerdict
from coopera.infrastructure.database.models import SyncOriginStateModel
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from tests.integration import test_generation_rotation as rotation
from tests.integration.test_fixation_quality_block_inc171 import _fix
from tests.integration.test_legacy_quarantine_inc170 import _legacy_zip
from tests.integration.test_quality_rejection_blocks_custody import (
    _authorize,
    _inspect,
    _receive,
    _setup,
)
from tests.integration.test_recovery_quarantine import _audit
from tests.integration.test_robustness_inc169 import _equivocating_batch

stations = rotation.stations
quarantine_dir = rotation.quarantine_dir

# --- C-05: fixação com dois vínculos ---------------------------------------------------------------


def test_receiving_of_another_lot_than_the_authorization_is_refused(db_session):
    svcs, member, product = _setup()
    authorized = _receive(svcs, member, product, day=1)
    other = _receive(svcs, member, product, day=2)
    _inspect(svcs, product, QualityVerdict.APPROVED, receiving_id=authorized)
    auth = _authorize(svcs, member, product, receiving_id=authorized)
    assert auth.status == CustodyAuthorizationStatus.ACTIVE

    with pytest.raises(ValidationError, match="não é o lote da autorização"):
        _fix(svcs, member, product, auth_id=auth.id, receiving_id=other)
    fixed = _fix(svcs, member, product, auth_id=auth.id, receiving_id=authorized)
    assert fixed.receiving_id == authorized and fixed.custody_authorization_id == auth.id


def test_revised_lot_of_the_authorization_is_checked_even_with_another_receiving(db_session):
    svcs, member, product = _setup()
    authorized = _receive(svcs, member, product, day=1)
    other = _receive(svcs, member, product, day=2)
    inspection = _inspect(svcs, product, QualityVerdict.APPROVED, receiving_id=authorized)
    _inspect(svcs, product, QualityVerdict.APPROVED, receiving_id=other)
    auth = _authorize(svcs, member, product, receiving_id=authorized)
    svcs.quality_inspection_service.update_verdict(
        inspection.id, QualityVerdict.REJECTED, notes="Nova análise reprovou o lote"
    )
    # Antes, o laudo aprovado do outro lote liberava a fixação do lote reprovado.
    with pytest.raises(ValidationError):
        _fix(svcs, member, product, auth_id=auth.id, receiving_id=other)


def test_general_authorization_checks_every_lot_even_with_a_receiving(db_session):
    svcs, member, product = _setup()
    good = _receive(svcs, member, product, day=1)
    bad = _receive(svcs, member, product, day=2)
    auth = _authorize(svcs, member, product)
    _inspect(svcs, product, QualityVerdict.REJECTED, receiving_id=bad, day=4)

    with pytest.raises(ValidationError, match="reprovado"):
        _fix(svcs, member, product, auth_id=auth.id, receiving_id=good)


# --- C-08: trilha da suspensão que falha -----------------------------------------------------------


def test_failed_suspension_audit_rolls_the_session_back(db_session, monkeypatch):
    origin = "spoke-i181-trilha"
    _gen_id, batch = _equivocating_batch(db_session, origin)
    real_log, real_rollback = AuditRepository.log, db_session.rollback
    rollbacks: list[bool] = []

    def log(self, *args, **kwargs):
        if kwargs.get("entity_name") == "SyncOriginState":
            raise OperationalError("INSERT", {}, Exception("trilha indisponível"))
        return real_log(self, *args, **kwargs)

    def rollback():
        rollbacks.append(True)
        real_rollback()

    monkeypatch.setattr(AuditRepository, "log", log)
    monkeypatch.setattr(db_session, "rollback", rollback)
    with pytest.raises(OperationalError, match="trilha indisponível"):
        SyncInboxService(db_session).ingest_batch(batch)
    assert rollbacks, "a sessão precisa ser desfeita quando a trilha da suspensão falha"
    assert not (db_session.dirty or db_session.new)
    states = db_session.scalars(
        select(SyncOriginStateModel).where(SyncOriginStateModel.origin_device_id == origin)
    ).all()
    assert all(state.status != "SUSPENDED" for state in states)


def test_failed_batch_savepoint_rollback_also_rolls_the_session_back(db_session, monkeypatch):
    """Qualquer falha depois do equívoco, não só a da trilha, desfaz a sessão (except externo)."""
    origin = "spoke-i181-savepoint"
    _gen_id, batch = _equivocating_batch(db_session, origin)
    real_begin_nested, real_rollback = db_session.begin_nested, db_session.rollback
    rollbacks: list[bool] = []

    class _BrokenSavepoint:
        def __init__(self, inner):
            self._inner = inner

        def rollback(self):
            raise OperationalError("ROLLBACK TO SAVEPOINT", {}, Exception("disco cheio"))

        def __getattr__(self, name):
            return getattr(self._inner, name)

    def rollback():
        rollbacks.append(True)
        real_rollback()

    monkeypatch.setattr(db_session, "begin_nested", lambda: _BrokenSavepoint(real_begin_nested()))
    monkeypatch.setattr(db_session, "rollback", rollback)
    with pytest.raises(OperationalError, match="disco cheio"):
        SyncInboxService(db_session).ingest_batch(batch)
    assert rollbacks, "a sessão precisa ser desfeita quando o ponto de salvamento falha"


# --- C-09: rotação de geração com cópia guardada no formato antigo ----------------------------------


def _store_legacy_copy(db_session, quarantine_dir, tmp_path) -> str:  # noqa: F811
    legacy = _legacy_zip(tmp_path / "antigo.coopera-data")
    digest = hashlib.sha256(legacy.read_bytes()).hexdigest()
    (quarantine_dir / f"{digest}.coopera-data").write_bytes(legacy.read_bytes())
    record = dict(_audit(db_session, "SyncRecoveryQuarantine")[-1])
    record.update(package_sha256=digest, recovered_ranges=[[1, 1]])
    AuditRepository(db_session).log(
        action=AuditAction.CREATE,
        entity_name="SyncRecoveryQuarantine",
        entity_id=digest,
        user="administrador",
        details=record,
        session=db_session,
        commit=True,
    )
    db_session.commit()
    return digest


def test_rotation_skips_the_legacy_copy(
    db_session,
    stations,
    quarantine_dir,
    tmp_path,
    monkeypatch,  # noqa: F811
):
    st = stations
    rotation._diverged(db_session, st, monkeypatch, tmp_path)
    digest = _store_legacy_copy(db_session, quarantine_dir, tmp_path)
    rotation._confirm(st, monkeypatch, tmp_path, "antes-da-aplicacao")
    st["r"].apply_recovery_quarantine(exclude_divergent=True)
    rotation._confirm(st, monkeypatch, tmp_path, "depois-da-aplicacao")

    result = st["r"].rotate_generation_after_divergence(
        reason=rotation.REASON, report_path=tmp_path / "descartadas.csv"
    )
    assert result.new_generation_number == 2
    assert result.discarded_slots == ((st["r_id"], 1),) and result.discarded_versions == 1
    assert (quarantine_dir / f"{digest}.coopera-data").is_file()  # continua guardada como evidência


# --- C-11: logger do ponto de entrada ---------------------------------------------------------------


def test_database_command_error_reaches_the_coopera_log_when_run_as_a_program(monkeypatch):
    import coopera.application.bootstrap as bootstrap
    import coopera.utils.logging as technical_logging

    def broken_schema():
        raise RuntimeError("falha sintética do banco")

    monkeypatch.setattr(technical_logging, "setup_technical_logging", lambda *a, **k: None)
    monkeypatch.setattr(technical_logging, "install_exception_hooks", lambda: None)
    monkeypatch.setattr(bootstrap, "initialize_database_schema", broken_schema)
    monkeypatch.setattr(sys, "argv", ["coopera", "--init-db"])
    records: list[logging.LogRecord] = []
    handler = logging.Handler(level=logging.ERROR)
    handler.emit = records.append
    coopera_logger = logging.getLogger("coopera")
    coopera_logger.addHandler(handler)
    main_path = Path(technical_logging.__file__).resolve().parent.parent / "main.py"
    try:
        with pytest.raises(SystemExit) as exit_info:
            runpy.run_path(str(main_path), run_name="__main__")
    finally:
        coopera_logger.removeHandler(handler)
    assert exit_info.value.code == 1
    assert any("falha sintética do banco" in r.getMessage() for r in records)
    assert all(r.name.startswith("coopera") for r in records)
