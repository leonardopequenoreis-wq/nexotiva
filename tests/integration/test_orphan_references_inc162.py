# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 162 (decisão 7, 12/12/2026, "Teste de órfãos"): referências sem chave estrangeira.

As tabelas das migrações 016–019 guardam ``member_id``, ``product_id``, ``contract_id`` etc. sem
``FOREIGN KEY`` no SQLite (S15). O responsável pelo produto decidiu manter as verificações na camada de
aplicação, sem migração de FK, e cobrir com este teste:

* o mapa de referências cobre toda coluna relacional dessas tabelas (coluna nova sem mapa falha aqui);
* os cenários reais das Trilhas A, B e C, de entregas e de origens não deixam nenhum registro órfão;
* o próprio verificador acusa um órfão plantado, para que "nenhum órfão" signifique algo.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import text

from coopera.infrastructure.database.models import Base

TABLES_016_019 = (
    "operational_documents", "bank_statement_entries", "commercial_contracts", "commercial_contract_items",
    "member_supply_commitments", "collection_points", "collection_schedules", "price_fixations",
    "quality_inspections", "cooperative_feature_profiles", "contract_item_sale_links",
    "sale_item_member_origins", "commercial_operation_deliveries", "delivery_rejection_destinations",
)

REFERENCES: dict[tuple[str, str], str] = {
    ("bank_statement_entries", "matched_transaction_id"): "financial_transactions",
    ("bank_statement_entries", "matched_title_settlement_id"): "financial_title_settlements",
    ("commercial_contracts", "buyer_id"): "buyers",
    ("commercial_contract_items", "contract_id"): "commercial_contracts",
    ("commercial_contract_items", "product_id"): "products",
    ("member_supply_commitments", "contract_id"): "commercial_contracts",
    ("member_supply_commitments", "member_id"): "members",
    ("member_supply_commitments", "product_id"): "products",
    ("collection_points", "responsible_member_id"): "members",
    ("collection_schedules", "collection_point_id"): "collection_points",
    ("collection_schedules", "product_id"): "products",
    ("collection_schedules", "contract_id"): "commercial_contracts",
    ("collection_schedules", "receiving_id"): "receivings",
    ("price_fixations", "member_id"): "members",
    ("price_fixations", "product_id"): "products",
    ("price_fixations", "custody_authorization_id"): "custody_authorizations",
    ("price_fixations", "receiving_id"): "receivings",
    ("price_fixations", "payable_title_id"): "financial_titles",
    ("quality_inspections", "receiving_id"): "receivings",
    ("quality_inspections", "product_id"): "products",
    ("quality_inspections", "member_id"): "members",
    ("contract_item_sale_links", "contract_item_id"): "commercial_contract_items",
    ("contract_item_sale_links", "sale_id"): "sales",
    ("contract_item_sale_links", "sale_item_id"): "sale_items",
    ("sale_item_member_origins", "sale_item_id"): "sale_items",
    ("sale_item_member_origins", "member_id"): "members",
    ("sale_item_member_origins", "custody_authorization_id"): "custody_authorizations",
    ("sale_item_member_origins", "price_fixation_id"): "price_fixations",
    ("commercial_operation_deliveries", "operation_id"): "commercial_operations",
    ("delivery_rejection_destinations", "inventory_movement_id"): "inventory_movements",
}

# Referência cujo alvo depende de uma coluna de tipo. Tipo sem alvo exige id vazio.
POLYMORPHIC: dict[tuple[str, str], tuple[str, dict[str, str]]] = {
    ("operational_documents", "entity_id"): (
        "entity_type", {"MEMBER": "members", "SALE": "sales", "COMMERCIAL_OPERATION": "commercial_operations"},
    ),
    ("delivery_rejection_destinations", "source_id"): ("source_type", {"SALE_DELIVERY": "sale_deliveries"}),
}

# Colunas terminadas em _id que não apontam para outra linha.
NOT_REFERENCES = {
    "device_id": "identidade da estação",
    "command_id": "chave de idempotência do comando",
    "import_batch_id": "agrupa as linhas de uma importação de extrato; não há tabela de lotes",
}


def find_orphans(session) -> list[str]:
    """Lista ``tabela.coluna=valor`` de toda referência preenchida cujo alvo não existe."""
    found: list[str] = []
    for (table, column), target in REFERENCES.items():
        rows = session.execute(text(
            f"SELECT t.{column} FROM {table} t LEFT JOIN {target} r ON r.id = t.{column} "
            f"WHERE t.{column} IS NOT NULL AND r.id IS NULL"
        )).scalars().all()
        found += [f"{table}.{column}={value}" for value in rows]
    for (table, column), (type_column, targets) in POLYMORPHIC.items():
        for kind, value in session.execute(text(
            f"SELECT {type_column}, {column} FROM {table} WHERE {column} IS NOT NULL"
        )).all():
            target = targets.get(kind)
            exists = target is not None and session.execute(
                text(f"SELECT 1 FROM {target} WHERE id = :v"), {"v": value}
            ).first() is not None
            if not exists:
                found.append(f"{table}.{column}={value} ({type_column}={kind})")
    return found


def _count(session, table: str) -> int:
    return session.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one()


# --- Cobertura do mapa ----------------------------------------------------------------------


def test_reference_map_covers_every_relational_column_of_016_019():
    mapped = set(REFERENCES) | set(POLYMORPHIC)
    relational = {
        (table, column.name)
        for table in TABLES_016_019
        for column in Base.metadata.tables[table].columns
        if column.name.endswith("_id") and column.name not in NOT_REFERENCES
    }
    assert relational - mapped == set(), "coluna relacional nova sem referência mapeada"
    assert mapped - relational == set(), "referência mapeada que não existe mais"
    targets = set(REFERENCES.values()) | {t for _, m in POLYMORPHIC.values() for t in m.values()}
    for target in targets:
        assert "id" in Base.metadata.tables[target].columns, target


def test_columns_016_019_still_have_no_foreign_keys():
    """A decisão foi não migrar FK: se uma FK aparecer, esta decisão e o teste precisam ser revistos."""
    for (table, column) in set(REFERENCES) | set(POLYMORPHIC):
        assert not Base.metadata.tables[table].columns[column].foreign_keys, (table, column)


# --- Cenários reais sem órfãos --------------------------------------------------------------


def _origin_scenario(db_session):
    from tests.integration.test_a05_ui_sale_item_origin import Q, _world

    svcs, raimunda, _jorge, fixation, sale = _world()
    svcs.automatic_contribution_service.register_sale_item_origin(
        command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=raimunda.id,
        quantity=Q("200.000"), price_fixation_id=fixation.id,
    )


def _scenario(module: str, name: str):
    def run(db_session, tmp_path):
        import importlib
        import inspect

        func = getattr(importlib.import_module(f"tests.integration.{module}"), name)
        kwargs = {"db_session": db_session}
        if "tmp_path" in inspect.signature(func).parameters:
            kwargs["tmp_path"] = tmp_path
        func(**kwargs)
    return run


SCENARIOS = [
    pytest.param(_scenario("test_trilha_a_documents_reconciliation_accountability",
                           "test_cnd10_operational_documents_lifecycle_rbac_and_alerts"),
                 {"operational_documents"}, id="documentos"),
    pytest.param(_scenario("test_trilha_a_documents_reconciliation_accountability",
                           "test_f02_bank_reconciliation_idempotent_ofx_csv_matching_and_guards"),
                 {"bank_statement_entries"}, id="conciliacao"),
    pytest.param(_scenario("test_trilha_b_contracts_supply_and_logistics",
                           "test_f23_f29_contracts_delivery_tracking_and_supply_overview"),
                 {"commercial_contracts", "commercial_contract_items", "member_supply_commitments"},
                 id="contratos"),
    pytest.param(_scenario("test_trilha_b_contracts_supply_and_logistics",
                           "test_cnd09_f26_collection_points_schedules_rbac_and_ui_980x620"),
                 {"collection_points", "collection_schedules"}, id="coleta"),
    pytest.param(_scenario("test_trilha_c_fixation_quality_and_profiles",
                           "test_f08_price_fixation_partial_overfix_guard_idempotency_and_title_generation"),
                 {"price_fixations"}, id="fixacao"),
    pytest.param(_scenario("test_trilha_c_fixation_quality_and_profiles",
                           "test_f13_quality_inspection_cnd13_profile_d04_templates_and_ui_980x620"),
                 {"quality_inspections"}, id="qualidade"),
    pytest.param(_scenario("test_contract_fulfillment_on_accepted_delivery",
                           "test_rejected_quantity_destination_is_recorded_once"),
                 {"contract_item_sale_links", "delivery_rejection_destinations"}, id="aceite_e_rejeicao"),
    pytest.param(_scenario("test_contribution_on_accepted_delivery",
                           "test_rule_example_150_is_assessed_not_received_and_repeat_does_not_duplicate"),
                 {"commercial_operation_deliveries"}, id="entrega_mediada"),
    pytest.param(lambda db_session, tmp_path: _origin_scenario(db_session),
                 {"sale_item_member_origins"}, id="origem_do_item"),
]


@pytest.mark.parametrize(("scenario", "populated"), SCENARIOS)
def test_real_scenarios_leave_no_orphan_references(db_session, tmp_path, scenario, populated):
    scenario(db_session, tmp_path)
    db_session.expire_all()
    for table in populated:
        assert _count(db_session, table) > 0, f"o cenário deveria gravar em {table}"
    assert find_orphans(db_session) == []


def test_all_relational_tables_are_exercised_by_some_scenario():
    covered = set().union(*(param.values[1] for param in SCENARIOS))
    relational_tables = {table for table, _ in set(REFERENCES) | set(POLYMORPHIC)}
    assert relational_tables - covered == set()


# --- O verificador acusa órfãos ------------------------------------------------------------


@pytest.mark.parametrize(("table", "column", "kind"), [
    ("member_supply_commitments", "member_id", None),
    ("contract_item_sale_links", "sale_item_id", None),
    ("operational_documents", "entity_id", None),
    ("operational_documents", "entity_id", "TIPO_DESCONHECIDO"),
])
def test_checker_reports_a_planted_orphan(db_session, tmp_path, table, column, kind):
    scenario = {
        "member_supply_commitments": SCENARIOS[2], "contract_item_sale_links": SCENARIOS[6],
        "operational_documents": SCENARIOS[0],
    }[table].values[0]
    scenario(db_session, tmp_path)
    db_session.expire_all()
    assert find_orphans(db_session) == []
    ghost = str(uuid4())
    row_id = db_session.execute(text(f"SELECT id FROM {table} WHERE {column} IS NOT NULL LIMIT 1")).scalar_one()
    db_session.execute(text(f"UPDATE {table} SET {column} = :g WHERE id = :i"), {"g": ghost, "i": row_id})
    if kind is not None:
        existing = db_session.execute(text("SELECT id FROM members LIMIT 1")).scalar_one()
        db_session.execute(text(f"UPDATE {table} SET entity_type = :k, {column} = :e WHERE id = :i"),
                           {"k": kind, "e": existing, "i": row_id})
        ghost = existing
    orphans = find_orphans(db_session)
    assert len(orphans) == 1 and orphans[0].startswith(f"{table}.{column}={ghost}"), orphans
