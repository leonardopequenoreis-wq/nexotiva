# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Cooperativa sem UF escolhida (incremento 61, 5/12/2026).

Decisão do responsável pelo produto: "Bases novas sem UF". Antes, numa base criada pelas migrações:
- o primeiro salvamento com "— UF —" gravava "PA" sem ninguém escolher (o "(PA)" do cabeçalho);
- limpar a UF depois de escolhida falhava com ``NOT NULL constraint failed: cooperatives.state``.
As bases que já têm "PA" gravado continuam com "PA": não há como saber se foi escolha.
Bases sintéticas, criadas pelas migrações reais em pasta descartável.
"""

from __future__ import annotations

import sqlite3
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from coopera.application.cooperative_service import CooperativeService, CooperativeUpdateDTO
from coopera.infrastructure.database.migration_service import run_database_migrations
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.cooperative_repo import CooperativeRepository


@pytest.fixture
def migrated(tmp_path):
    """Base criada pelas migrações (a coluna ``state`` nasce ``NOT NULL`` com padrão 'PA')."""
    db_path = tmp_path / "cooperativa.db"
    url = f"sqlite:///{db_path.as_posix()}"
    run_database_migrations(db_url=url)
    engine = create_engine(url)
    session = sessionmaker(bind=engine)()
    try:
        yield session, db_path
    finally:
        session.close()
        engine.dispose()


def _service(session) -> CooperativeService:
    return CooperativeService(coop_repo=CooperativeRepository(session=session),
                              audit_repo=AuditRepository(session=session))


def _stored_state(db_path):
    with sqlite3.connect(db_path) as conn:
        return conn.execute("SELECT state FROM cooperatives").fetchone()[0]


def test_first_save_without_uf_does_not_invent_pa(migrated):
    session, db_path = migrated
    saved = _service(session).update_cooperative(CooperativeUpdateDTO(trade_name="Cooperativa Rio Claro", state=""))
    assert saved.state is None and saved.location_label == ""
    assert _service(session).get_current().state is None
    assert _stored_state(db_path) is None  # C1-a (migração 020): NULL, não ''


def test_uf_can_be_cleared_after_being_chosen(migrated):
    session, _db_path = migrated
    service = _service(session)
    chosen = service.update_cooperative(CooperativeUpdateDTO(trade_name="Cooperativa Rio Claro", city="Manaus",
                                                             state="am"))
    assert chosen.location_label == "Manaus/AM"
    cleared = service.update_cooperative(CooperativeUpdateDTO(trade_name="Cooperativa Rio Claro", city="Manaus",
                                                              state=""))
    assert cleared.state is None and cleared.location_label == "Manaus"
    assert service.get_current().location_label == "Manaus"


def test_chosen_uf_is_stored_as_chosen(migrated):
    session, db_path = migrated
    saved = _service(session).update_cooperative(CooperativeUpdateDTO(trade_name="Cooperativa Rio Claro", state="pa"))
    assert saved.state == "PA" and _stored_state(db_path) == "PA"


def test_base_that_already_has_pa_keeps_it(tmp_path):
    """Base antiga: a linha nasceu com o padrão 'PA' do banco (antes da 020). Nada é reescrito."""
    from alembic import command

    from coopera.infrastructure.database.migration_service import get_alembic_config

    db_path = tmp_path / "antiga.db"
    url = f"sqlite:///{db_path.as_posix()}"
    command.upgrade(get_alembic_config(url), "019_contract_links_acceptance_and_origins")
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO cooperatives (id, created_at, updated_at, version, sync_status, trade_name, legal_name, "
            "is_active) VALUES ('c-antiga', '2026-01-01', '2026-01-01', 1, 'LOCAL_ONLY', 'Coop Antiga', "
            "'Coop Antiga', 1)"
        )
    run_database_migrations(db_url=url)
    engine = create_engine(url)
    session = sessionmaker(bind=engine)()
    try:
        assert _service(session).get_current().state == "PA"
    finally:
        session.close()
        engine.dispose()
    assert _stored_state(db_path) == "PA"


def test_base_created_from_models_has_no_uf_default(db_session):
    saved = _service(db_session).update_cooperative(CooperativeUpdateDTO(trade_name="Cooperativa Rio Claro"))
    assert saved.state is None and saved.location_label == ""


def test_model_itself_has_no_uf_default(db_session):
    """Prevenção: código que crie a linha sem passar pelo repositório também não inventa "PA"."""
    from coopera.infrastructure.database.models import CooperativeModel

    row = CooperativeModel(id=str(uuid.uuid4()), trade_name="Cooperativa Rio Claro", legal_name="Cooperativa Rio Claro")
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    assert row.state is None
