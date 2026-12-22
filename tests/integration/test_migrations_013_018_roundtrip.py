# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A09/A12 (Inc 124): descida 018 -> 012 e nova subida, com a perda de dados documentada.

A descida dos esquemas 013-018 usa ``drop_table``: a estrutura volta idêntica, mas os dados dessas
tabelas são apagados. Por isso a descida não é oferecida ao usuário (nenhum código do aplicativo
chama ``downgrade``) e a documentação exige backup antes.
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from sqlalchemy import create_engine, inspect, text

from coopera.config import config
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    get_current_schema_revision,
    run_database_migrations,
)

ROOT = Path(__file__).resolve().parents[2]
NEW_TABLES = {
    "financial_titles", "financial_title_settlements", "contribution_policies", "contribution_assessments",
    "commercial_operations", "custody_authorizations", "stock_reservations", "sale_deliveries",
    "operational_documents", "bank_statement_entries", "commercial_contracts", "commercial_contract_items",
    "member_supply_commitments", "collection_points", "collection_schedules", "price_fixations",
    "quality_inspections", "cooperative_feature_profiles",
}


def _schema(db_url: str) -> dict[str, list[tuple[str, str]]]:
    engine = create_engine(db_url)
    try:
        insp = inspect(engine)
        return {
            t: sorted((c["name"], str(c["type"])) for c in insp.get_columns(t))
            for t in sorted(insp.get_table_names())
        }
    finally:
        engine.dispose()


def test_down_to_012_and_up_again_restores_structure_but_drops_data(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'roundtrip.db').as_posix()}"
    run_database_migrations(db_url=db_url)
    assert get_current_schema_revision(db_url=db_url) == config.schema_version
    before = _schema(db_url)
    assert set(before) >= NEW_TABLES

    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO collection_points (id, name, community, is_active, version, sync_status, created_at, updated_at) "
            "VALUES ('p1', 'Ponto sintético', 'Gleba', 1, 1, 'LOCAL_ONLY', '2026-12-09 12:00:00', '2026-12-09 12:00:00')"
        ))
    engine.dispose()

    cfg = get_alembic_config(db_url)
    command.downgrade(cfg, "012_receiving_inventory_bridge")
    assert get_current_schema_revision(db_url=db_url) == "012_receiving_inventory_bridge"
    assert not (NEW_TABLES & set(_schema(db_url)))

    command.upgrade(cfg, "head")
    assert _schema(db_url) == before
    engine = create_engine(db_url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM collection_points")).scalar() == 0
    engine.dispose()


def test_app_never_offers_downgrade_and_docs_warn_it_is_destructive():
    offenders = [
        p.relative_to(ROOT).as_posix()
        for p in (ROOT / "src" / "coopera").rglob("*.py")
        if "migrations" not in p.parts and "downgrade" in p.read_text(encoding="utf-8")
    ]
    assert offenders == []
    dev = (ROOT / "docs" / "development.md").read_text(encoding="utf-8")
    assert "apaga os dados" in dev and "backup" in dev.lower()
