# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Migração 020 (Inc 146/147, decisões C1-a e C3-a do responsável pelo produto, 11/12/2026).

C1-a: ``cooperatives.state`` passa a anulável e sem padrão; o "sem UF" gravado como '' vira NULL.
      Quem já tinha "PA" (escolhido ou herdado do padrão antigo) continua com "PA".
C3-a: o pareamento ativo aceita a verificação ``JOIN_CODE`` (o código de adesão, que é o método
      realmente usado) além de ``QR_PLUS_SAS``. Pareamentos antigos cujo próprio histórico diz
      ``"method": "JOIN_CODE"`` são corrigidos, e a correção fica na auditoria.

As duas tabelas são refeitas por inteiro no SQLite; todas as restrições precisam continuar valendo.
A 020 sai junto com a 019 (ainda não publicada); cópias 018 e 019 continuam restauráveis.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from alembic import command

from coopera.config import config
from coopera.infrastructure.backup.validator import RESTORABLE_PREVIOUS_SCHEMAS
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    get_current_schema_revision,
    run_database_migrations,
)

REV_020 = "020_cooperative_state_and_pairing_method"
HEAD = "024_sale_ledger_sync_metadata"
PREV = "019_contract_links_acceptance_and_origins"
T0 = "2026-12-01 10:00:00"


def _url(path: Path) -> str:
    return f"sqlite:///{path.as_posix()}"


def _at_019(tmp_path: Path) -> tuple[Path, object]:
    db = tmp_path / "m020.db"
    cfg = get_alembic_config(_url(db))
    command.upgrade(cfg, PREV)
    return db, cfg


def _conn(db: Path) -> sqlite3.Connection:
    c = sqlite3.connect(db)
    c.execute("PRAGMA foreign_keys=ON")
    return c


def _coop(c, cid, cnpj, state_sql):
    cols = "id, created_at, updated_at, version, sync_status, trade_name, legal_name, cnpj, is_active"
    vals = f"'{cid}', '{T0}', '{T0}', 1, 'LOCAL_ONLY', 'Coop {cid}', 'Coop {cid}', '{cnpj}', 1"
    if state_sql is not None:
        cols += ", state"
        vals += f", {state_sql}"
    c.execute(f"INSERT INTO cooperatives ({cols}) VALUES ({vals})")


def _state_column(db: Path) -> tuple[int, object]:
    with sqlite3.connect(db) as c:
        col = next(r for r in c.execute("PRAGMA table_info(cooperatives)") if r[1] == "state")
    return col[3], col[4]  # notnull, dflt_value


def _peer_and_generation(c, peer, gen):
    c.execute(
        "INSERT INTO sync_peers (peer_id, device_name, role, public_identity_key, status, created_at_utc, "
        f"updated_at_utc) VALUES ('{peer}', 'Estação {peer}', 'SPOKE', 'k-{peer}', 'PAIRED', '{T0}', '{T0}')"
    )
    c.execute(
        "INSERT INTO sync_generations (generation_id, dataset_id, generation_number, status, "
        f"baseline_state_hash, activated_at_utc) VALUES ('{gen}', 'ds-{gen}', 1, 'ACTIVE', 'h', '{T0}')"
    )


def _pairing(c, pid, peer, gen, *, status="ACTIVE", method="QR_PLUS_SAS", transcript_method="JOIN_CODE",
             epoch=1, evidence=True):
    transcript = json.dumps({"method": transcript_method, "join_id": pid}) if evidence else None
    ev = (lambda v: f"'{v}'") if evidence else (lambda v: "NULL")
    c.execute(
        "INSERT INTO sync_pairings (pairing_id, peer_id, sync_generation_id, channel_epoch, status, "
        "peer_ephemeral_key, transcript_json, transcript_hash, local_transcript_signature, "
        "peer_transcript_signature, kdf_salt, kdf_version, oob_verification_method, oob_verified_at_utc, "
        "established_at_utc, channel_key_ref, created_at_utc) VALUES (?, ?, ?, ?, ?, "
        f"{ev('ek')}, ?, {ev('th')}, {ev('ls')}, {ev('ps')}, {ev('salt')}, 1, ?, "
        f"{ev(T0)}, {ev(T0)}, {ev('ref-' + pid)}, '{T0}')",
        (pid, peer, gen, epoch, status, transcript, method),
    )


def _methods(db: Path) -> dict[str, str | None]:
    with sqlite3.connect(db) as c:
        return dict(c.execute("SELECT pairing_id, oob_verification_method FROM sync_pairings"))


# --- cabeça, configuração e restauração ---


def test_020_and_019_backups_stay_restorable(tmp_path: Path):
    assert config.schema_version == HEAD
    assert {REV_020, PREV, "018_price_fixation_quality_and_profiles"} <= RESTORABLE_PREVIOUS_SCHEMAS
    assert run_database_migrations(db_url=_url(tmp_path / "fresh.db")) == (None, HEAD)


# --- C1 ---


def test_c1_state_becomes_nullable_without_default_and_empty_becomes_null(tmp_path: Path):
    db, cfg = _at_019(tmp_path)
    with sqlite3.connect(db) as c:
        _coop(c, "vazia", "11", "''")
        _coop(c, "herdou-pa", "22", None)  # nasce com o padrão 'PA' da 001
        _coop(c, "escolheu-am", "33", "'AM'")
    assert _state_column(db) == (1, "'PA'")

    command.upgrade(cfg, "head")
    assert get_current_schema_revision(db_url=_url(db)) == HEAD
    assert _state_column(db) == (0, None)
    with sqlite3.connect(db) as c:
        rows = dict(c.execute("SELECT id, state FROM cooperatives"))
        assert rows == {"vazia": None, "herdou-pa": "PA", "escolheu-am": "AM"}
        kept = c.execute("SELECT trade_name, cnpj FROM cooperatives WHERE id='escolheu-am'").fetchone()
        assert kept == ("Coop escolheu-am", "33")
        _coop(c, "nova", "44", None)
        assert c.execute("SELECT state FROM cooperatives WHERE id='nova'").fetchone() == (None,)
        with pytest.raises(sqlite3.IntegrityError):  # CNPJ continua único
            _coop(c, "repetida", "44", None)


def test_c1_downgrade_restores_not_null_default_and_keeps_empty_as_empty(tmp_path: Path):
    db, cfg = _at_019(tmp_path)
    command.upgrade(cfg, "head")
    with sqlite3.connect(db) as c:
        _coop(c, "sem-uf", "11", None)
        _coop(c, "am", "22", "'AM'")
    command.downgrade(cfg, PREV)
    assert _state_column(db) == (1, "'PA'")
    with sqlite3.connect(db) as c:
        assert dict(c.execute("SELECT id, state FROM cooperatives")) == {"sem-uf": "", "am": "AM"}


# --- C3 ---


def test_c3_old_pairings_are_corrected_from_their_own_transcript_and_audited(tmp_path: Path):
    db, cfg = _at_019(tmp_path)
    with _conn(db) as c:
        _peer_and_generation(c, "p1", "g1")
        _peer_and_generation(c, "p2", "g2")
        _pairing(c, "ativo-codigo", "p1", "g1")
        _pairing(c, "antigo-codigo", "p1", "g2", status="SUPERSEDED")
        _pairing(c, "ativo-qr", "p2", "g2", transcript_method="QR_PLUS_SAS")
        _pairing(c, "pendente", "p2", "g1", status="PENDING", method=None, evidence=False)

    command.upgrade(cfg, "head")
    assert _methods(db) == {
        "ativo-codigo": "JOIN_CODE", "antigo-codigo": "JOIN_CODE", "ativo-qr": "QR_PLUS_SAS", "pendente": None,
    }
    with sqlite3.connect(db) as c:
        logs = c.execute(
            "SELECT user, action, entity_name, details_json FROM audit_logs WHERE entity_name='SyncPairing'"
        ).fetchall()
    assert len(logs) == 1
    user, action, _entity, details = logs[0]
    d = json.loads(details)
    assert (user, action) == ("sistema", "UPDATE")
    assert d["migration"] == REV_020 and d["corrected_pairings"] == 2
    assert sorted(d["pairing_ids"]) == ["antigo-codigo", "ativo-codigo"]


def test_c3_no_audit_when_nothing_to_correct(tmp_path: Path):
    db, cfg = _at_019(tmp_path)
    command.upgrade(cfg, "head")
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT count(*) FROM audit_logs WHERE entity_name='SyncPairing'").fetchone() == (0,)


def test_c3_every_pairing_rule_still_holds_after_rebuild(tmp_path: Path):
    db, cfg = _at_019(tmp_path)
    command.upgrade(cfg, "head")
    with _conn(db) as c:
        _peer_and_generation(c, "p1", "g1")
        _pairing(c, "ok-codigo", "p1", "g1", method="JOIN_CODE")
    bad = [  # (pareamento, par, geração, campos)
        ("status", "p1", "g1", {"status": "QUALQUER", "method": "JOIN_CODE"}),
        ("epoca", "p1", "g1", {"status": "PENDING", "epoch": 0, "method": None, "evidence": False}),
        ("sem-prova", "p1", "g1", {"status": "ACTIVE", "evidence": False, "method": "JOIN_CODE"}),
        ("metodo", "p1", "g1", {"status": "SUPERSEDED", "method": "METODO_INVALIDO"}),
        ("ativo-x", "p1", "g1", {"status": "ACTIVE", "method": "METODO_INVALIDO"}),
        ("dois-ativos", "p1", "g1", {"status": "ACTIVE", "method": "QR_PLUS_SAS"}),
        ("sem-par", "ninguem", "g1", {"status": "PENDING", "method": None, "evidence": False}),
    ]
    for pid, peer, gen, fields in bad:
        with _conn(db) as c, pytest.raises(sqlite3.IntegrityError):
            _pairing(c, pid, peer, gen, **fields)
    assert set(_methods(db)) == {"ok-codigo"}


def test_c3_downgrade_reverts_method_and_old_rule(tmp_path: Path):
    db, cfg = _at_019(tmp_path)
    command.upgrade(cfg, "head")
    with _conn(db) as c:
        _peer_and_generation(c, "p1", "g1")
        _pairing(c, "codigo", "p1", "g1", method="JOIN_CODE")
    command.downgrade(cfg, PREV)
    assert _methods(db) == {"codigo": "QR_PLUS_SAS"}
    with _conn(db) as c:
        _peer_and_generation(c, "p2", "g2")
        with pytest.raises(sqlite3.IntegrityError):
            _pairing(c, "codigo-2", "p2", "g2", method="JOIN_CODE")


def test_c3_database_created_from_models_follows_the_same_method_rule(tmp_path: Path):
    """Bases criadas direto dos modelos (como nos testes) seguem a mesma regra da migração 020."""
    from sqlalchemy import create_engine

    from coopera.infrastructure.database.models import Base

    db = tmp_path / "modelos.db"
    engine = create_engine(_url(db))
    Base.metadata.create_all(engine)
    engine.dispose()
    with _conn(db) as c:
        _peer_and_generation(c, "p1", "g1")
        _pairing(c, "ok-codigo", "p1", "g1", method="JOIN_CODE")
    for status in ("SUPERSEDED", "ACTIVE"):
        with _conn(db) as c, pytest.raises(sqlite3.IntegrityError):
            _pairing(c, f"invalido-{status}", "p1", "g1", status=status, method="METODO_INVALIDO")
    assert set(_methods(db)) == {"ok-codigo"}
