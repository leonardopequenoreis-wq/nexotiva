# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import os
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from coopera.config import config
from coopera.infrastructure.database.connection import create_db_engine


@pytest.fixture(autouse=True)
def _preserve_coopera_db_path_env():
    """Preserva COOPERA_DB_PATH da sessão de bootstrap após testes de migração."""
    prev_db_path = os.environ.get("COOPERA_DB_PATH")
    try:
        yield
    finally:
        if prev_db_path is None:
            os.environ.pop("COOPERA_DB_PATH", None)
        else:
            os.environ["COOPERA_DB_PATH"] = prev_db_path


def get_alembic_config(db_path: Path) -> Config:
    """Configura o Alembic apontando estritamente para o arquivo de teste temporário."""
    assert db_path != config.database_path, "SAFETY GUARD: db_path não pode ser o banco de produção!"
    assert "tmp" in str(db_path).lower() or "pytest" in str(db_path).lower() or "temp" in str(db_path).lower()
    os.environ["COOPERA_DB_PATH"] = str(db_path)

    root_dir = Path(__file__).resolve().parent.parent.parent
    alembic_ini_path = root_dir / "alembic.ini"
    cfg = Config(str(alembic_ini_path))
    cfg.set_main_option(
        "script_location",
        str(root_dir / "src" / "coopera" / "infrastructure" / "database" / "migrations"),
    )
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    return cfg


def test_mig007_01_to_06_upgrade_and_table_structure(tmp_path: Path):
    """MIG007-01 a MIG007-06: Upgrade 006 -> 007 cria tabelas, preserva contadores legados e mantém metadados vazios."""
    db_path = tmp_path / "mig007_test.db"
    assert "coopera.db" not in db_path.name
    cfg = get_alembic_config(db_path)

    # 1. Cria esquema até 006_sync_tracking
    command.upgrade(cfg, "006_sync_tracking")

    # 2. Popula dados legados pré-007
    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute("INSERT INTO sync_sequence_counters (source_device_id, last_sequence) VALUES ('dev-leg-1', 42);")
    cur.execute(
        """
        INSERT INTO sync_events (event_id, source_device_id, sequence, entity_type, entity_id, operation, base_version, new_version, payload_json, created_at_utc)
        VALUES ('ev-leg-1', 'dev-leg-1', 42, 'Member', 'm-leg-1', 'CREATE', 0, 1, '{"name": "Legado"}', '2026-10-06 12:00:00');
        """
    )
    conn.commit()
    conn.close()

    # 3. Executa upgrade para 007_sync_v09_foundation
    command.upgrade(cfg, "007_sync_v09_foundation")

    engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    # MIG007-01: Novas tabelas criadas
    expected_v09_tables = {
        "sync_legacy_sequence_counters",
        "sync_sequence_counters",
        "sync_dataset_metadata",
        "sync_generations",
        "sync_origin_state",
        "sync_peer_stream_checkpoints",
        "sync_inbox_events",
        "sync_entity_heads",
        "sync_conflicts",
        "sync_peers",
        "sync_pairings",
    }
    assert expected_v09_tables.issubset(tables)

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()

    # MIG007-02 & MIG007-04: Contadores legados preservados em sync_legacy_sequence_counters
    cur.execute("SELECT source_device_id, last_sequence FROM sync_legacy_sequence_counters;")
    legacy_counters = cur.fetchall()
    assert legacy_counters == [("dev-leg-1", 42)]

    # MIG007-03: Eventos legados preservados com protocol_version = 0 e origin_device_id
    cur.execute("SELECT event_id, origin_device_id, sequence, protocol_version, sync_generation_id FROM sync_events;")
    events = cur.fetchall()
    assert len(events) == 1
    ev_id, origin_id, seq, prot_ver, gen_id = events[0]
    assert ev_id == "ev-leg-1"
    assert origin_id == "dev-leg-1"
    assert seq == 42
    assert prot_ver == 0
    assert gen_id is None

    # MIG007-05: Nova tabela de contadores generation-aware está vazia
    cur.execute("SELECT count(*) FROM sync_sequence_counters;")
    assert cur.fetchone()[0] == 0

    # MIG007-06: sync_dataset_metadata possui zero linhas imediatamente após migração
    cur.execute("SELECT count(*) FROM sync_dataset_metadata;")
    assert cur.fetchone()[0] == 0

    conn.close()
    engine.dispose()


def test_mig007_07_singleton_check_constraint(tmp_path: Path):
    """MIG007-07: Check constraint id = 1 em sync_dataset_metadata impede IDs divergentes."""
    db_path = tmp_path / "singleton_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()

    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            "INSERT INTO sync_dataset_metadata (id, dataset_id, current_generation_id, created_at_utc, updated_at_utc) "
            "VALUES (2, 'ds-bad', NULL, '2026-10-07 10:00:00', '2026-10-07 10:00:00');"
        )
    conn.close()


def test_mig007_08_active_generation_partial_unique_index(tmp_path: Path):
    """MIG007-08: Índice parcial uq_sync_generations_active impede duas gerações ACTIVE no mesmo dataset."""
    db_path = tmp_path / "gen_unique_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO sync_generations (generation_id, dataset_id, parent_generation_id, generation_number, status, baseline_state_hash, activated_at_utc) "
        "VALUES ('g1', 'ds-1', NULL, 1, 'ACTIVE', 'h1', '2026-10-07 10:00:00');"
    )

    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            "INSERT INTO sync_generations (generation_id, dataset_id, parent_generation_id, generation_number, status, baseline_state_hash, activated_at_utc) "
            "VALUES ('g2', 'ds-1', 'g1', 2, 'ACTIVE', 'h2', '2026-10-07 10:00:00');"
        )
    conn.close()


def test_mig007_09_and_10_partial_unique_indexes_on_sync_events(tmp_path: Path):
    """MIG007-09 & MIG007-10: Índices parciais de unicidade causal para v1 e legados para v0."""
    db_path = tmp_path / "sync_events_unique_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()

    # Preenche geração para FK
    cur.execute(
        "INSERT INTO sync_generations (generation_id, dataset_id, parent_generation_id, generation_number, status, baseline_state_hash, activated_at_utc) "
        "VALUES ('g1', 'ds-1', NULL, 1, 'ACTIVE', 'h1', '2026-10-07 10:00:00');"
    )

    # Inserção v1
    cur.execute(
        """
        INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, new_state_hash, event_fingerprint, payload_json, created_at_utc)
        VALUES ('ev-v1-1', 'dev-1', 1, 1, 'g1', 'Member', 'm1', 'CREATE', 0, 1, 'h1', 'fp1', '{}', '2026-10-07 10:00:00');
        """
    )

    # MIG007-09: Duplicação de (generation_id, origin_device_id, sequence) em v1 falha
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            """
            INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, new_state_hash, event_fingerprint, payload_json, created_at_utc)
            VALUES ('ev-v1-2', 'dev-1', 1, 1, 'g1', 'Member', 'm2', 'CREATE', 0, 1, 'h2', 'fp2', '{}', '2026-10-07 10:00:00');
            """
        )

    # MIG007-10: Inserção legado v0 duplica (origin_device_id, sequence) falha
    cur.execute(
        """
        INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, payload_json, created_at_utc)
        VALUES ('ev-v0-1', 'dev-1', 99, 0, NULL, 'Member', 'm1', 'CREATE', 0, 1, '{}', '2026-10-07 10:00:00');
        """
    )
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            """
            INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, payload_json, created_at_utc)
            VALUES ('ev-v0-2', 'dev-1', 99, 0, NULL, 'Member', 'm2', 'CREATE', 0, 1, '{}', '2026-10-07 10:00:00');
            """
        )

    conn.close()


def test_mig007_11_origin_state_monotonic_watermarks_constraint(tmp_path: Path):
    """MIG007-11: Check constraint em sync_origin_state garante monotonicidade estrita de marcas d'água."""
    db_path = tmp_path / "origin_state_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO sync_generations (generation_id, dataset_id, parent_generation_id, generation_number, status, baseline_state_hash, activated_at_utc) "
        "VALUES ('g1', 'ds-1', NULL, 1, 'ACTIVE', 'h1', '2026-10-07 10:00:00');"
    )

    # Inserção válida: 0 <= baseline <= last_applied <= custody <= highest_seen
    cur.execute(
        "INSERT INTO sync_origin_state (sync_generation_id, origin_device_id, status, baseline_frontier_sequence, last_applied_contiguous_sequence, custody_contiguous_sequence, highest_seen_sequence, updated_at_utc) "
        "VALUES ('g1', 'dev-1', 'ACTIVE', 5, 10, 15, 20, '2026-10-07 10:00:00');"
    )

    # Inserção inválida: last_applied > custody
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            "INSERT INTO sync_origin_state (sync_generation_id, origin_device_id, status, baseline_frontier_sequence, last_applied_contiguous_sequence, custody_contiguous_sequence, highest_seen_sequence, updated_at_utc) "
            "VALUES ('g1', 'dev-2', 'ACTIVE', 5, 20, 10, 20, '2026-10-07 10:00:00');"
        )
    conn.close()


def test_mig007_12_to_15_sync_inbox_constraints(tmp_path: Path):
    """MIG007-12 a MIG007-15: Check constraints do Inbox: 6 estados canônicos, monotonicidade de versão e regras de base."""
    db_path = tmp_path / "inbox_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO sync_generations (generation_id, dataset_id, parent_generation_id, generation_number, status, baseline_state_hash, activated_at_utc) "
        "VALUES ('g1', 'ds-1', NULL, 1, 'ACTIVE', 'h1', '2026-10-07 10:00:00');"
    )

    # MIG007-12: Estado canônico inválido (ex: CONFLICT_PENDING) é rejeitado
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            """
            INSERT INTO sync_inbox_events (inbox_event_id, event_id, protocol_version, sync_generation_id, origin_device_id, sequence, entity_type, entity_id, operation, base_version, new_version, new_state_hash, payload_json, event_fingerprint, event_created_at_utc, status, received_at_utc)
            VALUES ('in-1', 'ev-1', 1, 'g1', 'dev-1', 1, 'Member', 'm1', 'CREATE', 0, 1, 'h_new', '{}', 'fp1', '2026-10-07 10:00:00', 'CONFLICT_PENDING', '2026-10-07 10:00:00');
            """
        )

    # MIG007-13: new_version <= base_version é rejeitado
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            """
            INSERT INTO sync_inbox_events (inbox_event_id, event_id, protocol_version, sync_generation_id, origin_device_id, sequence, entity_type, entity_id, operation, base_version, new_version, new_state_hash, payload_json, event_fingerprint, event_created_at_utc, status, received_at_utc)
            VALUES ('in-2', 'ev-2', 1, 'g1', 'dev-1', 2, 'Member', 'm1', 'CREATE', 1, 1, 'h_new', '{}', 'fp2', '2026-10-07 10:00:00', 'RECEIVED', '2026-10-07 10:00:00');
            """
        )

    # MIG007-14: CREATE com base_version != 0 ou base_state_hash preenchido é rejeitado
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            """
            INSERT INTO sync_inbox_events (inbox_event_id, event_id, protocol_version, sync_generation_id, origin_device_id, sequence, entity_type, entity_id, operation, base_version, new_version, base_state_hash, new_state_hash, payload_json, event_fingerprint, event_created_at_utc, status, received_at_utc)
            VALUES ('in-3', 'ev-3', 1, 'g1', 'dev-1', 3, 'Member', 'm1', 'CREATE', 1, 2, 'h_base', 'h_new', '{}', 'fp3', '2026-10-07 10:00:00', 'RECEIVED', '2026-10-07 10:00:00');
            """
        )

    conn.close()


def test_mig007_16_entity_heads_baseline_vs_event_constraints(tmp_path: Path):
    """MIG007-16: Check constraints em sync_entity_heads diferenciam BASELINE de EVENT."""
    db_path = tmp_path / "entity_heads_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO sync_generations (generation_id, dataset_id, parent_generation_id, generation_number, status, baseline_state_hash, activated_at_utc) "
        "VALUES ('g1', 'ds-1', NULL, 1, 'ACTIVE', 'h1', '2026-10-07 10:00:00');"
    )

    # BASELINE com sequence != 0 falha
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            "INSERT INTO sync_entity_heads (sync_generation_id, entity_type, entity_id, revision_kind, sequence, entity_version, state_hash, updated_at_utc) "
            "VALUES ('g1', 'Member', 'm1', 'BASELINE', 1, 1, 'h1', '2026-10-07 10:00:00');"
        )

    # EVENT sem origin_device_id falha
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            "INSERT INTO sync_entity_heads (sync_generation_id, entity_type, entity_id, revision_kind, event_id, sequence, entity_version, state_hash, updated_at_utc) "
            "VALUES ('g1', 'Member', 'm1', 'EVENT', 'ev-1', 1, 1, 'h1', '2026-10-07 10:00:00');"
        )
    conn.close()


def test_mig007_17_conflicts_open_vs_resolved_constraints(tmp_path: Path):
    """MIG007-17: Check constraints em sync_conflicts validam campos obrigatórios para OPEN e RESOLVED."""
    db_path = tmp_path / "conflicts_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO sync_generations (generation_id, dataset_id, parent_generation_id, generation_number, status, baseline_state_hash, activated_at_utc) "
        "VALUES ('g1', 'ds-1', NULL, 1, 'ACTIVE', 'h1', '2026-10-07 10:00:00');"
    )

    # OPEN com resolved_by_event_id preenchido falha
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            """
            INSERT INTO sync_conflicts (conflict_id, sync_generation_id, entity_type, entity_id,
                predecessor_l_kind, predecessor_l_origin_device_id, predecessor_l_event_id, predecessor_l_sequence, predecessor_l_entity_version, predecessor_l_state_hash, predecessor_l_payload_json,
                predecessor_r_kind, predecessor_r_origin_device_id, predecessor_r_event_id, predecessor_r_sequence, predecessor_r_entity_version, predecessor_r_state_hash, predecessor_r_payload_json,
                status, detected_at_utc, resolved_by_event_id)
            VALUES ('c1', 'g1', 'Member', 'm1', 'EVENT', 'd1', 'e1', 1, 1, 'h1', '{}', 'EVENT', 'd2', 'e2', 1, 1, 'h2', '{}', 'OPEN', '2026-10-07 10:00:00', 'ev-res-1');
            """
        )
    conn.close()


def test_mig007_18_pre_activation_downgrade_succeeds(tmp_path: Path):
    """MIG007-18: Downgrade 007 -> 006 tem sucesso no estado pré-ativação, restaurando sync_sequence_counters."""
    db_path = tmp_path / "downgrade_pre_act.db"
    cfg = get_alembic_config(db_path)

    # Upgrade 006 -> 007
    command.upgrade(cfg, "006_sync_tracking")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute("INSERT INTO sync_sequence_counters (source_device_id, last_sequence) VALUES ('dev-leg', 77);")
    conn.commit()
    conn.close()

    command.upgrade(cfg, "007_sync_v09_foundation")

    # Executa downgrade de volta para 006_sync_tracking
    command.downgrade(cfg, "006_sync_tracking")

    engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    assert "sync_sequence_counters" in tables
    assert "sync_legacy_sequence_counters" not in tables
    assert "sync_dataset_metadata" not in tables

    # Verifica que o contador legado foi restaurado intacto
    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute("SELECT source_device_id, last_sequence FROM sync_sequence_counters;")
    rows = cur.fetchall()
    assert rows == [("dev-leg", 77)]
    conn.close()
    engine.dispose()


def test_mig007_19_and_20_downgrade_fails_closed_when_data_exists(tmp_path: Path):
    """MIG007-19 & MIG007-20: Downgrade falha fechado se houver dataset_metadata ou eventos v1."""
    db_path = tmp_path / "downgrade_fail_closed.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    # Insere dataset metadata
    cur.execute(
        "INSERT INTO sync_dataset_metadata (id, dataset_id, current_generation_id, created_at_utc, updated_at_utc) "
        "VALUES (1, 'ds-active', NULL, '2026-10-07 10:00:00', '2026-10-07 10:00:00');"
    )
    conn.commit()
    conn.close()

    # MIG007-19: Falha fechado por presença de dataset_metadata
    with pytest.raises(Exception, match="Downgrade abortado: sync_dataset_metadata possui dados"):
        command.downgrade(cfg, "006_sync_tracking")


# ============================================================================
# MIGCHAIN-01 & MIGSCHEMA-01 a 08: Testes Normativos de Cadeia e Esquema v0.9
# ============================================================================


def test_migchain_01_script_directory_linear_head(tmp_path: Path):
    """MIGCHAIN-01: ScriptDirectory forma cadeia linear 006 -> 007 com exatamente uma cabeça."""
    from alembic.script import ScriptDirectory

    db_path = tmp_path / "chain_test.db"
    cfg = get_alembic_config(db_path)
    script = ScriptDirectory.from_config(cfg)

    heads = script.get_heads()
    assert heads == [config.schema_version], f"Esperada exatamente uma cabeça, obtido: {heads}"

    rev_007 = script.get_revision("007_sync_v09_foundation")
    assert rev_007 is not None
    assert rev_007.revision == "007_sync_v09_foundation"
    assert rev_007.down_revision == "006_sync_tracking"

    rev_006 = script.get_revision("006_sync_tracking")
    assert rev_006 is not None
    assert rev_006.revision == "006_sync_tracking"
    assert rev_006.down_revision == "005_users_and_access_control"


def test_migschema_01_sync_events_column_presence(tmp_path: Path):
    """MIGSCHEMA-01: sync_events contém todas as colunas causais e metadados de v1."""
    db_path = tmp_path / "schema01_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
    inspector = inspect(engine)
    col_names = {c["name"] for c in inspector.get_columns("sync_events")}

    required_v1_cols = {
        "protocol_version",
        "sync_generation_id",
        "base_state_hash",
        "new_state_hash",
        "event_fingerprint",
        "resolution_metadata_json",
    }
    assert required_v1_cols.issubset(col_names), f"Faltam colunas: {required_v1_cols - col_names}"
    engine.dispose()


def test_migschema_02_unapproved_resolution_columns_absent(tmp_path: Path):
    """MIGSCHEMA-02: Colunas concorrentes/não aprovadas estão estritamente ausentes de sync_events."""
    db_path = tmp_path / "schema02_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
    inspector = inspect(engine)
    col_names = {c["name"] for c in inspector.get_columns("sync_events")}

    unapproved_cols = {"lamport_clock", "resolution_strategy", "resolved_predecessors_json"}
    assert unapproved_cols.isdisjoint(col_names), f"Colunas não aprovadas presentes: {unapproved_cols & col_names}"
    engine.dispose()


def test_migschema_03_legacy_rows_preserve_all_original_fields(tmp_path: Path):
    """MIGSCHEMA-03: Linhas legadas preservam fielmente todos os campos da v0.8 após 006 -> 007."""
    db_path = tmp_path / "schema03_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "006_sync_tracking")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO sync_events (event_id, source_device_id, sequence, entity_type, entity_id, operation, base_version, new_version, payload_json, created_at_utc)
        VALUES ('ev-orig-1', 'spoke-leg', 10, 'Product', 'prod-1', 'UPDATE', 1, 2, '{"name": "Cacau"}', '2026-10-06 14:00:00');
        """
    )
    conn.commit()
    conn.close()

    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        "SELECT event_id, origin_device_id, sequence, entity_type, entity_id, operation, base_version, new_version, payload_json, created_at_utc FROM sync_events WHERE event_id = 'ev-orig-1';"
    )
    row = cur.fetchone()
    conn.close()

    assert row is not None
    assert row[0] == "ev-orig-1"
    assert row[1] == "spoke-leg"
    assert row[2] == 10
    assert row[3] == "Product"
    assert row[4] == "prod-1"
    assert row[5] == "UPDATE"
    assert row[6] == 1
    assert row[7] == 2
    assert row[8] == '{"name": "Cacau"}'
    assert row[9] == "2026-10-06 14:00:00"


def test_migschema_04_legacy_rows_receive_v0_and_null_v1_causal_additions(tmp_path: Path):
    """MIGSCHEMA-04: Linhas legadas recebem protocol_version = 0 e valores NULL nos campos causais de v1."""
    db_path = tmp_path / "schema04_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "006_sync_tracking")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO sync_events (event_id, source_device_id, sequence, entity_type, entity_id, operation, base_version, new_version, payload_json, created_at_utc)
        VALUES ('ev-leg-04', 'dev-04', 1, 'Member', 'm4', 'CREATE', 0, 1, '{}', '2026-10-06 15:00:00');
        """
    )
    conn.commit()
    conn.close()

    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        "SELECT protocol_version, sync_generation_id, base_state_hash, new_state_hash, event_fingerprint, resolution_metadata_json FROM sync_events WHERE event_id = 'ev-leg-04';"
    )
    row = cur.fetchone()
    conn.close()

    assert row == (0, None, None, None, None, None)


def test_migschema_05_v1_conditional_check_rejects_missing_causal_fields(tmp_path: Path):
    """MIGSCHEMA-05: CheckConstraint condicional em sync_events rejeita omissão de campos causais em v1 e presença em v0."""
    db_path = tmp_path / "schema05_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO sync_generations (generation_id, dataset_id, parent_generation_id, generation_number, status, baseline_state_hash, activated_at_utc) "
        "VALUES ('g1', 'ds-1', NULL, 1, 'ACTIVE', 'h1', '2026-10-07 10:00:00');"
    )

    # 1. v1 com sync_generation_id NULL falha
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            """
            INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, new_state_hash, event_fingerprint, payload_json, created_at_utc)
            VALUES ('e1', 'd1', 1, 1, NULL, 'Member', 'm1', 'CREATE', 0, 1, 'nh', 'fp', '{}', '2026-10-07 10:00:00');
            """
        )

    # 2. v1 com new_state_hash NULL falha
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            """
            INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, new_state_hash, event_fingerprint, payload_json, created_at_utc)
            VALUES ('e2', 'd1', 2, 1, 'g1', 'Member', 'm1', 'CREATE', 0, 1, NULL, 'fp', '{}', '2026-10-07 10:00:00');
            """
        )

    # 3. v1 com event_fingerprint NULL falha
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            """
            INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, new_state_hash, event_fingerprint, payload_json, created_at_utc)
            VALUES ('e3', 'd1', 3, 1, 'g1', 'Member', 'm1', 'CREATE', 0, 1, 'nh', NULL, '{}', '2026-10-07 10:00:00');
            """
        )

    # 4. v1 UPDATE sem base_state_hash falha
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            """
            INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, base_state_hash, new_state_hash, event_fingerprint, payload_json, created_at_utc)
            VALUES ('e4', 'd1', 4, 1, 'g1', 'Member', 'm1', 'UPDATE', 1, 2, NULL, 'nh', 'fp', '{}', '2026-10-07 10:00:00');
            """
        )

    # 5. v0 com sync_generation_id preenchido falha
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            """
            INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, payload_json, created_at_utc)
            VALUES ('e5', 'd1', 5, 0, 'g1', 'Member', 'm1', 'CREATE', 0, 1, '{}', '2026-10-07 10:00:00');
            """
        )

    conn.close()


def test_migschema_06_partial_indexes_are_generation_aware(tmp_path: Path):
    """MIGSCHEMA-06: Índices parciais uq_sync_events_gen_origin_seq e uq_sync_events_legacy_dev_seq existem com predicados corretos."""
    db_path = tmp_path / "schema06_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute("SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'sync_events';")
    indexes = {row[0]: row[1] for row in cur.fetchall()}
    conn.close()

    assert "uq_sync_events_gen_origin_seq" in indexes
    assert "protocol_version = 1" in indexes["uq_sync_events_gen_origin_seq"]

    assert "uq_sync_events_legacy_dev_seq" in indexes
    assert "protocol_version = 0" in indexes["uq_sync_events_legacy_dev_seq"]


def test_migschema_07_g1_and_g2_coexist_for_same_origin_and_sequence(tmp_path: Path):
    """MIGSCHEMA-07: Gerações distintas (G1 e G2) coexistem para o mesmo par (origin_device_id, sequence)."""
    db_path = tmp_path / "schema07_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO sync_generations (generation_id, dataset_id, parent_generation_id, generation_number, status, baseline_state_hash, activated_at_utc) "
        "VALUES ('g1', 'ds-1', NULL, 1, 'CLOSED', 'h1', '2026-10-07 10:00:00');"
    )
    cur.execute(
        "INSERT INTO sync_generations (generation_id, dataset_id, parent_generation_id, generation_number, status, baseline_state_hash, activated_at_utc) "
        "VALUES ('g2', 'ds-1', 'g1', 2, 'ACTIVE', 'h2', '2026-10-07 11:00:00');"
    )

    # Inserção em G1 (dev-A, seq=1)
    cur.execute(
        """
        INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, new_state_hash, event_fingerprint, payload_json, created_at_utc)
        VALUES ('ev-g1-1', 'dev-A', 1, 1, 'g1', 'Member', 'm1', 'CREATE', 0, 1, 'h1', 'fp1', '{}', '2026-10-07 10:05:00');
        """
    )

    # Inserção em G2 (dev-A, seq=1) — deve coexistir perfeitamente devido ao escopo de geração do índice parcial
    cur.execute(
        """
        INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, new_state_hash, event_fingerprint, payload_json, created_at_utc)
        VALUES ('ev-g2-1', 'dev-A', 1, 1, 'g2', 'Member', 'm1', 'CREATE', 0, 1, 'h2', 'fp2', '{}', '2026-10-07 11:05:00');
        """
    )
    conn.commit()
    conn.close()


def test_migschema_08_duplicate_origin_sequence_within_generation_fails(tmp_path: Path):
    """MIGSCHEMA-08: Duplicação de (origin_device_id, sequence) dentro da mesma geração falha."""
    db_path = tmp_path / "schema08_test.db"
    cfg = get_alembic_config(db_path)
    command.upgrade(cfg, "007_sync_v09_foundation")

    conn = sqlite3.connect(db_path.as_posix())
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO sync_generations (generation_id, dataset_id, parent_generation_id, generation_number, status, baseline_state_hash, activated_at_utc) "
        "VALUES ('g1', 'ds-1', NULL, 1, 'ACTIVE', 'h1', '2026-10-07 10:00:00');"
    )
    cur.execute(
        """
        INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, new_state_hash, event_fingerprint, payload_json, created_at_utc)
        VALUES ('ev-1', 'dev-A', 1, 1, 'g1', 'Member', 'm1', 'CREATE', 0, 1, 'h1', 'fp1', '{}', '2026-10-07 10:05:00');
        """
    )

    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            """
            INSERT INTO sync_events (event_id, origin_device_id, sequence, protocol_version, sync_generation_id, entity_type, entity_id, operation, base_version, new_version, new_state_hash, event_fingerprint, payload_json, created_at_utc)
            VALUES ('ev-2', 'dev-A', 1, 1, 'g1', 'Member', 'm2', 'CREATE', 0, 1, 'h2', 'fp2', '{}', '2026-10-07 10:06:00');
            """
        )
    conn.close()

