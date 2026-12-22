# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 etapa 2 (Inc 126): migração 019, somente ligações locais da estação.

- ``sale_deliveries`` ganha aceito/recusado/destino; entregas antigas ficam com aceite NULO
  ("aceite não registrado"), sem presumir que tudo foi aceito.
- Tabelas novas: vínculo item de contrato ↔ item de venda, origem do item de venda por cooperado,
  entregas aceitas das operações mediadas e destinação de recusas.
- ``collection_schedules.receiving_id`` liga a coleta ao recebimento gerado.
Tudo fica só na estação (A02); vendas e recebimentos sincronizados não ganham colunas.
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from sqlalchemy import create_engine, inspect, text

from coopera.application.sync.activation_service import SYNCABLE_ENTITY_MODELS
from coopera.application.sync.station_local import STATION_LOCAL_MODELS
from coopera.config import config
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    get_current_schema_revision,
    run_database_migrations,
)

HEAD = "019_contract_links_acceptance_and_origins"
NEW_TABLES = {
    "contract_item_sale_links",
    "sale_item_member_origins",
    "commercial_operation_deliveries",
    "delivery_rejection_destinations",
}
NEW_DELIVERY_COLUMNS = {"accepted_quantity", "rejected_quantity", "rejection_destination"}


def _columns(db_url: str, table: str) -> set[str]:
    engine = create_engine(db_url)
    try:
        return {c["name"] for c in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def _tables(db_url: str) -> set[str]:
    engine = create_engine(db_url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_019_is_in_the_chain_right_before_020():
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(get_alembic_config("sqlite:///:memory:"))
    assert script.get_revision("020_cooperative_state_and_pairing_method").down_revision == HEAD
    assert config.schema_version == "024_sale_ledger_sync_metadata"


def test_019_creates_local_links_and_keeps_old_deliveries_unaccepted(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'm019.db').as_posix()}"
    cfg = get_alembic_config(db_url)
    command.upgrade(cfg, "018_price_fixation_quality_and_profiles")
    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO sale_deliveries (id, created_at, updated_at, version, device_id, sync_status, "
            "command_id, sale_id, sale_item_id, product_id, delivery_type, quantity, unit, delivery_date) "
            "VALUES ('d1', '2026-12-01 10:00:00', '2026-12-01 10:00:00', 1, 'x', 'LOCAL_ONLY', "
            "'c1', 's1', 'i1', 'p1', 'DELIVERY', 200, 'kg', '2026-12-01')"
        ))
    engine.dispose()

    command.upgrade(cfg, HEAD)
    assert get_current_schema_revision(db_url=db_url) == HEAD
    assert _tables(db_url) >= NEW_TABLES
    assert _columns(db_url, "sale_deliveries") >= NEW_DELIVERY_COLUMNS
    assert "receiving_id" in _columns(db_url, "collection_schedules")
    engine = create_engine(db_url)
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT quantity, accepted_quantity, rejected_quantity, rejection_destination FROM sale_deliveries"
        )).one()
    engine.dispose()
    assert float(row[0]) == 200 and row[1] is None and row[2] is None and row[3] is None

    command.downgrade(cfg, "018_price_fixation_quality_and_profiles")
    assert not (NEW_TABLES & _tables(db_url))
    assert not (NEW_DELIVERY_COLUMNS & _columns(db_url, "sale_deliveries"))
    assert "receiving_id" not in _columns(db_url, "collection_schedules")
    engine = create_engine(db_url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM sale_deliveries")).scalar() == 1
    engine.dispose()


def test_fresh_database_reaches_019_on_the_way_to_head(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'fresh.db').as_posix()}"
    command.upgrade(get_alembic_config(db_url), HEAD)
    assert get_current_schema_revision(db_url=db_url) == HEAD
    assert _tables(db_url) >= NEW_TABLES
    assert run_database_migrations(db_url=db_url) == (HEAD, config.schema_version)


def test_new_tables_stay_on_the_station_and_synced_entities_do_not_change():
    local_tables = {model.__tablename__ for _name, model in STATION_LOCAL_MODELS}
    assert local_tables >= NEW_TABLES
    synced_tables = {model.__tablename__ for _name, model in SYNCABLE_ENTITY_MODELS}
    assert "sale_deliveries" not in synced_tables
    assert "collection_schedules" not in synced_tables
