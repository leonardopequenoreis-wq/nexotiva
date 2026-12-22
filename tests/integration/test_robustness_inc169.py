# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 169 — robustez (N05, N08, N10 e N12a da auditoria Antigravity de seg.164.1).

N05: ``--init-db``/``--migrate`` rodavam antes de ligar o log técnico, e não havia gancho para erro
     não tratado (``sys.excepthook``/``threading.excepthook``): a falha sumia sem rastro.
N08: a suspensão de uma origem por equívoco não deixava linha na trilha de auditoria; o registro de
     produção aceitava o nome do operador passado pelo chamador mesmo com sessão autenticada (o
     defeito que o Inc 156 corrigiu em ``MemberService``).
N10: JSON aninhado demais escapava como ``RecursionError`` no conteúdo da adesão e nos contratos de
     sincronização, em vez de virar recusa com mensagem.
N12a: se o commit da suspensão por equívoco falhasse, a sessão ficava sem ``rollback``.
"""

from __future__ import annotations

import logging
import sys
import threading
import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from coopera.application.dtos import MemberCreateDTO, ProductCreateDTO, ProductionRecordCreateDTO
from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.contracts import SyncEventV1, compute_event_fingerprint_v1
from coopera.application.sync.inbox_service import SyncInboxService
from coopera.config import config
from coopera.domain.exceptions import SyncCausalError, ValidationError
from coopera.domain.value_objects import SyncOperation
from coopera.infrastructure.database.models import SyncOriginStateModel
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from tests.integration.test_sync_inbox_and_ack import _make_batch
from tests.integration.test_sync_inbox_atomic_rejection_inc153 import _event, _with_event_id

DEEP_JSON = "[" * 200_000 + "]" * 200_000


# --- N05: log antes de --init-db e ganchos de erro não tratado ------------------------------------


def _run_main(monkeypatch, argv, *, log=None):
    from coopera import main as entry

    calls: list[str] = []
    monkeypatch.setattr(entry, "setup_technical_logging", log or (lambda *a, **k: calls.append("log")))
    monkeypatch.setattr(entry, "install_exception_hooks", lambda: calls.append("hooks"))
    monkeypatch.setattr(entry, "initialize_database_schema", lambda: calls.append("init") or ("a", "b"))
    monkeypatch.setattr(entry, "run_desktop_app", lambda: calls.append("app") or 0)
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exit_info:
        entry.main()
    return calls, exit_info.value.code


@pytest.mark.parametrize("flag", ["--init-db", "--migrate"])
def test_database_commands_run_with_the_technical_log_on(monkeypatch, flag):
    calls, code = _run_main(monkeypatch, ["coopera", flag])
    assert code == 0
    assert calls == ["log", "hooks", "init"]


def test_desktop_turns_on_log_and_hooks_before_the_window(monkeypatch):
    calls, code = _run_main(monkeypatch, ["coopera"])
    assert code == 0
    assert calls == ["log", "hooks", "app"]


def test_database_command_still_runs_when_the_log_folder_fails(monkeypatch):
    def broken(*_a, **_k):
        raise PermissionError("pasta de logs sem permissão")

    calls, code = _run_main(monkeypatch, ["coopera", "--init-db"], log=broken)
    assert code == 0
    assert calls == ["hooks", "init"]


@pytest.fixture
def hooks(monkeypatch):
    """Ganchos originais trocados por registradores; o monkeypatch devolve os verdadeiros no fim."""
    from coopera.utils.logging import install_exception_hooks

    seen: dict[str, list] = {"sys": [], "thread": []}
    monkeypatch.setattr(sys, "excepthook", lambda *args: seen["sys"].append(args))
    monkeypatch.setattr(threading, "excepthook", lambda args: seen["thread"].append(args))
    install_exception_hooks()
    install_exception_hooks()  # chamar de novo não pode empilhar ganchos
    return seen


def _unhandled(caplog):
    return [r for r in caplog.records if r.name == "coopera.unhandled"]


def test_unhandled_error_is_logged_and_still_reaches_the_previous_hook(hooks, caplog):
    with caplog.at_level(logging.CRITICAL, logger="coopera.unhandled"):
        try:
            raise ValueError("falha na janela")
        except ValueError as exc:
            sys.excepthook(type(exc), exc, exc.__traceback__)

    [record] = _unhandled(caplog)
    assert record.levelno == logging.CRITICAL and record.exc_info[0] is ValueError
    assert len(hooks["sys"]) == 1


def test_ctrl_c_is_not_logged_as_an_error(hooks, caplog):
    with caplog.at_level(logging.CRITICAL, logger="coopera.unhandled"):
        sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
    assert _unhandled(caplog) == []
    assert len(hooks["sys"]) == 1


def test_unhandled_error_in_a_thread_is_logged(hooks, caplog):
    exc = RuntimeError("falha na tarefa")
    args = SimpleNamespace(
        exc_type=RuntimeError, exc_value=exc, exc_traceback=None, thread=SimpleNamespace(name="sinc-169")
    )
    with caplog.at_level(logging.CRITICAL, logger="coopera.unhandled"):
        threading.excepthook(args)

    [record] = _unhandled(caplog)
    assert "sinc-169" in record.getMessage() and record.exc_info[0] is RuntimeError
    assert hooks["thread"] == [args]


# --- N08: trilha da suspensão e operador da produção ------------------------------------------------


def _equivocating_batch(db_session, origin):
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    a = _event(gen_id, origin, 1, "A")
    b = _with_event_id(_event(gen_id, origin, 2, "B reaproveita o id de A"), a.event_id)
    return gen_id, _make_batch(gen_id, origin, [a, b])


def test_suspension_by_equivocation_is_audited(db_session):
    origin = "spoke-i169-audit"
    gen_id, batch = _equivocating_batch(db_session, origin)
    with pytest.raises(SyncCausalError, match="EQUIVOCATION_DETECTED"):
        SyncInboxService(db_session).ingest_batch(batch)

    db_session.expire_all()
    [log] = AuditRepository(db_session).list_for_entity("SyncOriginState", origin)
    assert "EQUIVOCATION_DETECTED" in log.details_json and gen_id in log.details_json
    assert "SUSPENDED" in log.details_json


def test_production_audit_uses_the_authenticated_operator(
    production_service, member_service, product_service, audit_repo
):
    member = member_service.create_member(MemberCreateDTO(name="Cooperado I169"))
    product = product_service.create_product(ProductCreateDTO(name="Cupuaçu I169", default_unit="kg"))
    record = production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=date(2026, 12, 13), member_id=member.id, product_id=product.id,
            quantity=10, unit="kg",
        ),
        user="outra.pessoa",
    )
    [log] = [entry for entry in audit_repo.list_recent(limit=20) if entry.entity_id == record.id]
    assert log.user == "administrador"  # operador autenticado pelo conftest


# --- N10: JSON aninhado demais ----------------------------------------------------------------------


def test_join_content_too_deeply_nested_is_refused_with_a_message():
    from coopera.application.sync.spoke_join import _parse_join_payload

    manifest = {"dataset_id": "d", "sync_generation_id": "g", "hub_device_id": "h"}
    with pytest.raises(ValidationError, match="ilegível"):
        _parse_join_payload(manifest, DEEP_JSON.encode(), "spoke-i169")


@pytest.mark.parametrize("payload", [DEEP_JSON, "{ quebrado"], ids=["aninhado", "quebrado"])
def test_event_payload_text_that_is_not_json_is_refused(payload):
    with pytest.raises(ValidationError, match="payload"):
        SyncEventV1.from_dict({"operation": SyncOperation.CREATE.value, "payload": payload})


@pytest.mark.parametrize("metadata", [DEEP_JSON, "{ quebrado"], ids=["aninhado", "quebrado"])
def test_resolution_metadata_text_that_is_not_json_is_refused(metadata):
    with pytest.raises(ValidationError, match="resolution_metadata_json"):
        compute_event_fingerprint_v1(
            event_id=str(uuid.uuid4()), protocol_version=1, sync_generation_id=str(uuid.uuid4()),
            origin_device_id="spoke-i169", sequence=1, entity_type="Member", entity_id=str(uuid.uuid4()),
            operation=SyncOperation.CREATE, base_version=0, new_version=1, base_state_hash=None,
            new_state_hash="0" * 64, payload={}, created_at_utc=datetime(2026, 12, 13, tzinfo=UTC),
            resolution_metadata_json=metadata,
        )


# --- N12a: commit da suspensão que falha -----------------------------------------------------------


def test_failed_suspension_commit_rolls_the_session_back(db_session, monkeypatch):
    origin = "spoke-i169-commit"
    _gen_id, batch = _equivocating_batch(db_session, origin)
    real_commit, real_rollback = db_session.commit, db_session.rollback
    rollbacks: list[bool] = []

    def commit():
        suspending = any(
            isinstance(obj, SyncOriginStateModel) and obj.suspension_reason == "EQUIVOCATION_DETECTED"
            for obj in db_session.identity_map.values()
        )
        if suspending:
            raise OperationalError("COMMIT", {}, Exception("disco cheio"))
        real_commit()

    def rollback():
        rollbacks.append(True)
        real_rollback()

    monkeypatch.setattr(db_session, "commit", commit)
    monkeypatch.setattr(db_session, "rollback", rollback)
    with pytest.raises(OperationalError, match="disco cheio"):
        SyncInboxService(db_session).ingest_batch(batch)
    assert rollbacks, "a sessão precisa ser desfeita quando o commit da suspensão falha"
    assert not db_session.in_transaction() or not (db_session.dirty or db_session.new)
