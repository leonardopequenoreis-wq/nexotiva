# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 211 — correções da revisão automática do PR #13 (livro de baixas), 17/12/2026.

Cada teste corresponde a um comentário confirmado no código:

1. responsável da baixa fora do formato aceito pelas outras estações;
3. retratos de adesão e de bootstrap gravando baixas sem as regras dos lotes normais;
4. estação que ainda não conhece um tipo de registro o recusava para sempre;
5. alerta do painel com a situação gravada, não a efetiva;
6. títulos lendo o livro de baixas venda a venda;
9. migração 024: metadados de sincronização obrigatórios no livro de baixas;
10. restrição "valor maior que zero" também no modelo;
11. roteiro de atualização e README descrevendo a regra atual.

Os itens 2 e 7 esperam decisão de produto (marcados como DECISÃO PENDENTE). O item 8 (recebido a
mais visível) já foi resolvido no Inc 209.
"""

import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from coopera.application.bootstrap import build_application_services
from coopera.application.session_context import SessionContext
from coopera.application.sync import reconciliation_service
from coopera.application.sync.bootstrap_service import (
    AuthenticatedBootstrapPackage,
    GenerationDescriptorDTO,
    SyncBootstrapService,
)
from coopera.domain.entities import User
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import PaymentStatus, SyncGenerationStatus, UserRole
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    run_database_migrations,
)
from coopera.infrastructure.database.models import (
    Base,
    SalePaymentModel,
    SalePaymentReversalModel,
    SyncInboxEventModel,
)
from tests.integration.test_inc204_sale_payments import _cash, _receive, _send
from tests.integration.test_sale_payment_settlement import _seed_pending_sale
from tests.integration.test_spoke_join import (  # noqa: F401 - join é fixture
    _accept,
    _issue,
    _payload_doc,
    _resign,
    _untouched,
    join,
)
from tests.integration.test_ux_jornada_09_sincronizacao import (
    _activate_and_pair_via_services,
    _as_device,
    _make_user,
    two_stations,  # noqa: F401
)

ROOT = Path(__file__).resolve().parents[2]
PAYMENT_ID = "6f1c2d3e-4b5a-4c6d-8e7f-9a0b1c2d3e4f"
SALE_ID = "0b8f5f0e-3c1d-4a8e-9d6e-2f0a4c5b7e11"
LEDGER_TABLES = ("sale_payments", "sale_payment_reversals", "sale_payment_reviews")
REQUIRED = ("created_at", "updated_at", "version", "sync_status")


def _bad_payment(**changes):
    return {
        "id": PAYMENT_ID, "sale_id": SALE_ID, "amount": "100.00", "payment_date": "2026-12-16",
        "payment_method": "PIX", "kind": "ESTORNO", "financial_transaction_id": None,
        "recorded_by": "caixa.posto", "notes": None, "version": 1, "deleted_at": None,
        "created_at": "2026-12-16T12:00:00+00:00", "updated_at": "2026-12-16T12:00:00+00:00",
    } | changes


# --- item 1: responsável da baixa ------------------------------------------------------------------


def test_login_outside_the_sync_format_cannot_record_ledger_entries(db_session):
    for bad in ("a" * 101, "caixa\x07posto"):
        with pytest.raises(ValidationError, match="no máximo 100 caracteres"):
            User(username=bad, full_name="Operador", role=UserRole.FINANCEIRO).validate_new_login()

    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    long_login = _make_user(UserRole.ADMINISTRADOR, "a" * 101)
    with SessionContext.scope_user(long_login):
        with pytest.raises(ValidationError, match="não pode ser enviado às outras estações"):
            sv.sale_service.register_sale_payment(sale.id, received_amount="100,00")
    assert sv.sale_service.get_sale_payment_progress(sale.id)[2] == 0

    sv.sale_service.register_sale_payment(sale.id, received_amount="100,00")
    entry = sv.sale_service.get_payment_ledger(sale.id).entries[0]
    with SessionContext.scope_user(long_login):
        with pytest.raises(ValidationError, match="não pode ser enviado às outras estações"):
            sv.sale_service.reverse_sale_payment(entry.id, reason="Lançado em duplicidade")
    assert not sv.sale_service.get_payment_ledger(sale.id).entries[0].reversed


# --- item 3: retratos de adesão e bootstrap ----------------------------------------------------------


def test_bootstrap_snapshot_applies_ledger_rules(db_session):
    from coopera.application.sync.activation_service import compute_canonical_dataset_state_hash

    empty_hash, _ = compute_canonical_dataset_state_hash(db_session)
    g1 = GenerationDescriptorDTO(
        generation_id="gen-211", dataset_id="ds-211", parent_generation_id=None, generation_number=1,
        status=SyncGenerationStatus.ACTIVE.value, baseline_state_hash=empty_hash,
        activated_at_utc=datetime.now(UTC),
    )
    for bad in (_bad_payment(), _bad_payment(kind="PAYMENT", version=2)):
        package = AuthenticatedBootstrapPackage(
            dataset_id="ds-211", current_generation_id="gen-211", generation_ancestry=[g1],
            snapshot_entities={"SalePayment": [bad]}, entity_heads=[],
        )
        with pytest.raises(ValidationError, match="baixa de venda"):
            SyncBootstrapService(session=db_session).execute_joining_spoke_bootstrap("spoke-211", package)
        db_session.rollback()
    assert db_session.scalar(select(SalePaymentModel.id)) is None


def test_join_snapshot_applies_ledger_rules(join, tmp_path, monkeypatch):  # noqa: F811
    st = join
    issued = _issue(st, tmp_path)
    doc = _payload_doc(issued)
    doc["entities"].append({"entity_type": "SalePayment", "entity_id": PAYMENT_ID, "payload": _bad_payment()})
    _resign(issued, doc)
    with pytest.raises(ValidationError, match="Tipo de baixa de venda desconhecido"):
        _accept(st, monkeypatch, issued)
    _untouched(st)


# --- item 4: tipo de registro ainda desconhecido -----------------------------------------------------


def test_unknown_record_type_waits_and_is_applied_after_the_update(two_stations, tmp_path, monkeypatch):  # noqa: F811
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    sv = build_application_services()
    sv.sale_service.finance_repo.ensure_default_categories()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00")
    _send(st, "hub", "spoke", tmp_path / "sede.coopera-data")

    full_map = reconciliation_service.ENTITY_MODEL_MAP
    old_station = {name: model for name, model in full_map.items() if name != "SalePayment"}
    spoke = st["spoke_session"]
    with _as_device(monkeypatch, st["spoke_id"]):
        monkeypatch.setattr(reconciliation_service, "ENTITY_MODEL_MAP", old_station)
        _receive(st, "hub", "spoke", tmp_path / "sede.coopera-data")
        spoke.expire_all()
        statuses = dict(spoke.execute(select(SyncInboxEventModel.entity_type, SyncInboxEventModel.status)).all())
        assert statuses["SalePayment"] == "PENDING_DEPENDENCY"
        assert "REJECTED" not in statuses.values()
        # A baixa espera, e o caixa que veio depois dela espera junto: nada entra pela metade.
        assert spoke.scalar(select(SalePaymentModel.id)) is None
        assert _cash(spoke) == []

        monkeypatch.setattr(reconciliation_service, "ENTITY_MODEL_MAP", full_map)
        _receive(st, "hub", "spoke", tmp_path / "sede.coopera-data")
        spoke.expire_all()
        assert spoke.scalars(select(SalePaymentModel.amount)).all() == [Decimal("300.00")]
        assert _cash(spoke) == [Decimal("300.00")]


# --- itens 5 e 6: painel e títulos -------------------------------------------------------------------


def test_dashboard_alert_uses_the_effective_status(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="500,00")
    (alert,) = [a for a in sv.dashboard_service.get_metrics().receivable_alerts if a.sale_id == sale.id]
    assert alert.payment_status == PaymentStatus.PARTIALLY_PAID
    assert alert.total_amount == Decimal("725.00")


def _receivable_queries(engine, sv):
    queries = []

    def count(*_args):
        queries.append(1)

    event.listen(engine, "before_cursor_execute", count)
    try:
        sv.title_service.list_sale_receivables()
    finally:
        event.remove(engine, "before_cursor_execute", count)
    return len(queries)


def test_receivables_load_the_ledger_once_for_the_whole_list(test_engine):
    sv = build_application_services()
    for index in range(6):
        _, sale = _seed_pending_sale(sv, suffix=str(index))
        sv.sale_service.register_sale_payment(sale.id, received_amount="100")
        if index == 1:
            few = _receivable_queries(test_engine, sv)
    receivables = sv.title_service.list_sale_receivables()
    assert len(receivables) == 6 and {r.remaining_amount for r in receivables} == {Decimal("1125.00")}
    # Cada venda ainda busca o comprador; o livro de baixas não soma consultas por venda.
    assert _receivable_queries(test_engine, sv) - few == 4


# --- itens 9 e 10: esquema -----------------------------------------------------------------------------


def _not_null(conn, table):
    return {row[1]: row[3] for row in conn.execute(f"PRAGMA table_info({table})")}


def test_migration_024_fills_and_requires_sync_metadata(tmp_path):
    db = tmp_path / "livro.db"
    url = f"sqlite:///{db.as_posix()}"
    run_database_migrations(target_revision="023_sale_payment_reversals", db_url=url)
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO buyers (id,name,version,sync_status,buyer_type) VALUES ('b','Teste',1,'LOCAL_ONLY','OUTRO')")
        c.execute(
            "INSERT INTO sales (id,buyer_id,version,sync_status,status,payment_status,total_amount)"
            " VALUES ('v','b',1,'LOCAL_ONLY','CONFIRMED','PENDING',100)"
        )
        c.execute(
            "INSERT INTO sale_payments (id,sale_id,amount,payment_date,payment_method,kind,recorded_by,updated_at)"
            f" VALUES ('{PAYMENT_ID}','v',10,'2026-12-16','PIX','PAYMENT','t','2026-12-16 12:00:00')"
        )
    assert run_database_migrations(db_url=url) == ("023_sale_payment_reversals", "024_sale_ledger_sync_metadata")
    with sqlite3.connect(db) as c:
        row = c.execute("SELECT created_at, updated_at, version, sync_status FROM sale_payments").fetchone()
        assert row == ("2026-12-16 12:00:00", "2026-12-16 12:00:00", 1, "LOCAL_ONLY")
        for table in LEDGER_TABLES:
            flags = _not_null(c, table)
            assert all(flags[col] == 1 for col in REQUIRED), table
            assert flags["device_id"] == 0 and flags["deleted_at"] == 0
        indexes = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        for table in ("sale_payments", "sale_payment_reversals"):
            ddl = c.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
            assert ddl.count("amount > 0") == 1, table
        assert {"ix_sale_payments_sale_id", "ix_sale_payment_reversals_payment_id", "ix_sale_payment_reviews_sale_id"} <= indexes
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(
                "INSERT INTO sale_payments (id,sale_id,amount,payment_date,payment_method,kind,recorded_by,"
                "created_at,updated_at,version,sync_status) VALUES ('x','v',0,'2026-12-16','PIX','PAYMENT','t',"
                "'2026-12-16','2026-12-16',1,'LOCAL_ONLY')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(
                "INSERT INTO sale_payments (id,sale_id,amount,payment_date,payment_method,kind,recorded_by)"
                " VALUES ('y','v',5,'2026-12-16','PIX','PAYMENT','t')"
            )
    command.downgrade(get_alembic_config(url), "023_sale_payment_reversals")
    with sqlite3.connect(db) as c:
        assert all(_not_null(c, "sale_payments")[col] == 0 for col in REQUIRED)
        assert c.execute("SELECT COUNT(*) FROM sale_payments").fetchone()[0] == 1


def test_models_carry_the_positive_amount_rule():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    for model, extra in ((SalePaymentModel, {"payment_method": "PIX", "kind": "PAYMENT"}),
                         (SalePaymentReversalModel, {"payment_id": PAYMENT_ID, "reason": "Teste"})):
        with Session(engine) as session, pytest.raises(IntegrityError):
            session.execute(_zero_amount_insert(model, extra))


def _zero_amount_insert(model, extra):
    from datetime import date

    fields = {"id": "z", "sale_id": SALE_ID, "amount": Decimal("0.00"), "recorded_by": "t"} | extra
    if model is SalePaymentModel:
        fields["payment_date"] = date(2026, 12, 16)
    else:
        fields["reversal_date"] = date(2026, 12, 16)
    return model.__table__.insert().values(**fields)


# --- item 11: roteiro e README -----------------------------------------------------------------------


def test_upgrade_guide_describes_the_current_payment_rules():
    guide = (ROOT / "docs" / "atualizacao.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "pode haver um conflito" not in guide
    assert "Registre cada parcela em um único computador" not in readme
    for text in ("024_sale_ledger_sync_metadata", "as baixas se somam", "Atestar saldo antigo", "Estornar baixa"):
        assert text in guide
    assert "as baixas se somam" in readme
    assert "**Conferir**" in guide
