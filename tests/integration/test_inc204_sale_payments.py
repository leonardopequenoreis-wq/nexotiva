# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 204 — baixas locais e intercâmbio real entre dois bancos descartáveis."""

import sqlite3
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from coopera.application.bootstrap import build_application_services
from coopera.application.sale_service import SaleService
from coopera.application.session_context import SessionContext
from coopera.application.sync.projections import project_sync_payload
from coopera.application.sync.reconciliation_service import validate_sale_payment
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import PaymentStatus, UserRole
from coopera.infrastructure.database.migration_service import run_database_migrations
from coopera.infrastructure.database.models import FinancialTransactionModel, SaleModel
from coopera.infrastructure.repositories.sale_repo import SaleRepository
from tests.integration.test_sale_payment_settlement import _seed_pending_sale
from tests.integration.test_ux_jornada_09_sincronizacao import (
    _activate_and_pair_via_services,
    _as_device,
    _make_user,
    two_stations,  # noqa: F401
)


def _send(st, source, target, path):
    st[source + "_sync"].export_peer_package(peer_id=st[target + "_id"], output_path=path)


def _receive(st, source, target, path):
    st[target + "_sync"].import_peer_package(peer_id=st[source + "_id"], package_path=path)


def _spoke(st):
    session = st["spoke_session"]
    return SaleService(sale_repo=SaleRepository(session=session), session_factory=sessionmaker(bind=session.get_bind()))


def _cash(session):
    return sorted(session.scalars(select(FinancialTransactionModel.amount)).all())


@pytest.mark.parametrize("finance", [True, False])
def test_roundtrip(two_stations, tmp_path, monkeypatch, finance):  # noqa: F811
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    hub = sv.sale_service
    hub.register_sale_payment(sale.id, received_amount="500,00", record_in_finance=finance)
    expected = Decimal("500.00"), Decimal("725.00"), 1
    assert hub.get_sale_payment_progress(sale.id) == expected
    ack = tmp_path / "comprovante.coopera-data"
    pkg = tmp_path / "sede.coopera-data"
    back = tmp_path / "posto.coopera-data"
    _send(st, "hub", "spoke", pkg)
    with _as_device(monkeypatch, st["spoke_id"]):
        st["spoke_sync"].import_peer_package(peer_id=st["hub_id"], package_path=pkg, ack_output_path=ack)
        _receive(st, "hub", "spoke", pkg)
        post = _spoke(st)
        with SessionContext.scope_user(_make_user(UserRole.FINANCEIRO, "caixa")):
            assert post.get_sale_payment_progress(sale.id) == expected
            with pytest.raises(ValidationError, match="excede"):
                post.register_sale_payment(sale.id, received_amount="725,01")
            assert post.get_sale_payment_progress(sale.id) == expected
            post.register_sale_payment(sale.id, received_amount="25,01", record_in_finance=finance)
            assert post.get_sale_payment_progress(sale.id) == (Decimal("525.01"), Decimal("699.99"), 2)
        _send(st, "spoke", "hub", back)
    st["hub_sync"].import_ack_package(peer_id=st["spoke_id"], package_path=ack)
    _receive(st, "spoke", "hub", back)
    assert hub.get_sale_payment_progress(sale.id) == (Decimal("525.01"), Decimal("699.99"), 2)
    assert sv.title_service.list_sale_receivables()[0].remaining_amount == Decimal("699.99")
    assert sv.dashboard_service.get_metrics().total_receivable_amount == Decimal("699.99")
    assert hub.register_sale_payment(sale.id, record_in_finance=finance).payment_status == PaymentStatus.PAID
    final = tmp_path / "final.coopera-data"
    _send(st, "hub", "spoke", final)
    with _as_device(monkeypatch, st["spoke_id"]):
        _receive(st, "hub", "spoke", final)
        _receive(st, "hub", "spoke", final)
        assert post.get_sale_payment_progress(sale.id) == (Decimal("1225.00"), Decimal("0.00"), 3)
        with pytest.raises(ValidationError, match="paga"):
            post.register_sale_payment(sale.id)
    amounts = [Decimal("25.01"), Decimal("500.00"), Decimal("699.99")] if finance else []
    assert _cash(st["hub_session"]) == _cash(st["spoke_session"]) == amounts


def test_mark_paid_cannot_erase_balance(test_engine):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    result = sv.sale_service.register_sale_payment(sale.id, received_amount="500", mark_as_paid=True)
    assert result.payment_status == PaymentStatus.PARTIALLY_PAID
    assert sv.sale_service.get_sale_payment_progress(sale.id) == (Decimal(500), Decimal(725), 1)
    assert sv.sale_service.register_sale_payment(sale.id, mark_as_paid=False).payment_status == PaymentStatus.PAID


def test_legacy_unknown_balance_blocks_collection(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    row = db_session.get(SaleModel, sale.id)
    row.payment_status = PaymentStatus.PARTIALLY_PAID.value
    db_session.commit()
    with pytest.raises(ValidationError, match="confer"):
        sv.sale_service.register_sale_payment(sale.id)
    assert not _cash(db_session)
    assert sv.title_service.list_sale_receivables()[0].remaining_amount is None
    assert sv.dashboard_service.get_metrics().unverified_receivables_count == 1


def test_concurrent_equal_payments_add_up_in_the_ledger(two_stations, tmp_path, monkeypatch):  # noqa: F811
    """Inc 208 (decisão D1, 16/12/2026): até o Inc 207 duas baixas iguais sem comunicação viravam
    conflito e travavam a cobrança. Com o livro de baixas, cada recebimento é um registro próprio e
    os dois se somam."""
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    sv = build_application_services()
    sv.sale_service.finance_repo.ensure_default_categories()
    _, sale = _seed_pending_sale(sv)
    pkg = tmp_path / "antes.coopera-data"
    back = tmp_path / "baixas.coopera-data"
    _send(st, "hub", "spoke", pkg)
    sv.sale_service.register_sale_payment(sale.id, received_amount="500")
    with _as_device(monkeypatch, st["spoke_id"]):
        _receive(st, "hub", "spoke", pkg)
        _spoke(st).register_sale_payment(sale.id, received_amount="500")
        _send(st, "spoke", "hub", back)
    _receive(st, "spoke", "hub", back)
    assert st["hub_sync"].list_open_conflicts() == []
    assert sv.sale_service.get_sale_payment_progress(sale.id) == (Decimal("1000.00"), Decimal("225.00"), 2)
    assert _cash(st["hub_session"]) == [Decimal("500.00"), Decimal("500.00")]
    assert sv.title_service.list_sale_receivables()[0].remaining_amount == Decimal("225.00")
    assert sv.sale_service.register_sale_payment(sale.id).payment_status == PaymentStatus.PAID


def test_rollback_after_cash_failure(test_engine, monkeypatch):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="500")

    def fail(*args, **kwargs):
        raise RuntimeError("falha simulada")

    monkeypatch.setattr(sv.sale_service.finance_repo, "add_transaction", fail)
    with pytest.raises(RuntimeError, match="simulada"):
        sv.sale_service.register_sale_payment(sale.id)
    assert sv.sale_service.get_sale_payment_progress(sale.id) == (Decimal(500), Decimal(725), 1)


def test_migration_preserves_old_projection(tmp_path):
    db = tmp_path / "legado.db"
    url = f"sqlite:///{db.as_posix()}"
    old = "020_cooperative_state_and_pairing_method"
    run_database_migrations(target_revision=old, db_url=url)
    with sqlite3.connect(db) as c:
        c.row_factory = sqlite3.Row
        c.execute("INSERT INTO buyers (id,name,version,sync_status,buyer_type) VALUES ('b','Teste',1,'LOCAL_ONLY','OUTRO')")
        c.execute(
            "INSERT INTO sales (id,buyer_id,version,sync_status,status,payment_status,total_amount)"
            " VALUES ('v','b',2,'SYNCED','CONFIRMED','PARTIALLY_PAID',1225)"
        )
        before = dict(c.execute("SELECT * FROM sales").fetchone())
    assert run_database_migrations(target_revision="021_sale_payment_progress", db_url=url) == (
        old, "021_sale_payment_progress"
    )
    with sqlite3.connect(db) as c:
        c.row_factory = sqlite3.Row
        after = dict(c.execute("SELECT * FROM sales").fetchone())
    assert after["paid_amount"] is after["installment_count"] is after["last_payment_id"] is None
    assert project_sync_payload("Sale", after) == project_sync_payload("Sale", before)


@pytest.mark.parametrize("invalid", [
    {"paid_amount": "1225.01"}, {"installment_count": 0}, {"last_payment_id": "inválido"},
    {"payment_status": "PAID"}, {"paid_amount": None}, {"paid_amount": "500.001"},
])
def test_inconsistent_snapshot_is_rejected(invalid):
    payload = {
        "total_amount": "1225.00",
        "paid_amount": "500.00",
        "installment_count": 1,
        "last_payment_id": "e1fb2fb6-80b0-41eb-867f-73cc21775267",
        "payment_status": "PARTIALLY_PAID",
    }
    validate_sale_payment(payload)
    with pytest.raises(ValidationError):
        validate_sale_payment(payload | invalid)


def test_join_after_payment_and_exact_settlement(two_stations, tmp_path, monkeypatch):  # noqa: F811
    st = two_stations
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="500")
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    with _as_device(monkeypatch, st["spoke_id"]):
        post = _spoke(st)
        assert post.get_sale_payment_progress(sale.id) == (Decimal(500), Decimal(725), 1)
        with pytest.raises(ValidationError, match="excede"):
            post.register_sale_payment(sale.id, received_amount="1.225,00")
        assert post.register_sale_payment(sale.id, received_amount="725,00").payment_status == PaymentStatus.PAID
        assert _cash(st["spoke_session"]) == [Decimal("500.00"), Decimal("725.00")]


def test_new_partial_sale_requires_first_payment(test_engine):
    sv = build_application_services()
    with pytest.raises(ValidationError, match="primeira parcela"):
        _seed_pending_sale(sv, payment_status=PaymentStatus.PARTIALLY_PAID)
    assert sv.sale_service.list_sales() == []
