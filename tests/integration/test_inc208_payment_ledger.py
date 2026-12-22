# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 208 — livro de baixas: cada recebimento é um registro próprio e imutável.

Decisões de 16/12/2026 (Nexotiva_Inc207_Regras_de_Baixa_Decisoes): D1 livro de baixas, D2 qualquer
estação, D3 nunca descartar dinheiro sozinho. O recebido é a base congelada da venda (acumulado da
revisão 021 ou a regra antiga) mais a soma das baixas do livro. A baixa não altera a linha da venda,
então duas estações sem comunicação que recebem a mesma venda não entram em conflito: as baixas se somam.
"""

import sqlite3
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import event, select

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import AUDIT_ENTITY_LABELS
from coopera.application.session_context import SessionContext
from coopera.application.sync.projections import project_sync_payload
from coopera.application.sync.readable_report import describe_payload
from coopera.application.sync.reconciliation_service import _validate_projected_domain_invariants
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import PaymentStatus, UserRole
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    run_database_migrations,
)
from coopera.infrastructure.database.models import (
    FinancialTransactionModel,
    SaleModel,
    SalePaymentModel,
)
from tests.integration.test_inc204_sale_payments import _cash, _receive, _send, _spoke
from tests.integration.test_sale_payment_settlement import _seed_pending_sale
from tests.integration.test_ux_jornada_09_sincronizacao import (
    _activate_and_pair_via_services,
    _as_device,
    _make_user,
    two_stations,  # noqa: F401
)

PAYMENT_ID = "e1fb2fb6-80b0-41eb-867f-73cc21775267"
SALE_ID = "0b8f5f0e-3c1d-4a8e-9d6e-2f0a4c5b7e11"


def _ledger(session, sale_id):
    return sorted(
        session.scalars(select(SalePaymentModel.amount).where(SalePaymentModel.sale_id == sale_id)).all()
    )


def _offline_payments(st, tmp_path, monkeypatch, sv, sale, hub_amount, spoke_amount):
    """Sede e posto recebem a mesma venda sem se comunicar e depois trocam os lotes.

    As categorias financeiras padrão já existem na sede antes do primeiro pacote, como numa
    cooperativa que usava o caixa antes de parear. Desde o Inc 218 elas também vão no pacote de
    adesão (``tests/integration/test_inc218_default_categories.py``).
    """
    sv.sale_service.finance_repo.ensure_default_categories()
    _send(st, "hub", "spoke", tmp_path / "venda.coopera-data")
    sv.sale_service.register_sale_payment(sale.id, received_amount=hub_amount)
    with _as_device(monkeypatch, st["spoke_id"]):
        _receive(st, "hub", "spoke", tmp_path / "venda.coopera-data")
        with SessionContext.scope_user(_make_user(UserRole.FINANCEIRO, "caixa.posto")):
            _spoke(st).register_sale_payment(sale.id, received_amount=spoke_amount)
        _send(st, "spoke", "hub", tmp_path / "posto.coopera-data")
    _send(st, "hub", "spoke", tmp_path / "sede.coopera-data")
    _receive(st, "spoke", "hub", tmp_path / "posto.coopera-data")
    with _as_device(monkeypatch, st["spoke_id"]):
        _receive(st, "hub", "spoke", tmp_path / "sede.coopera-data")


# --- critério 1: baixas simultâneas se somam, sem conflito ----------------------------------------


def test_concurrent_payments_add_up_without_conflict(two_stations, tmp_path, monkeypatch):  # noqa: F811
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    _offline_payments(st, tmp_path, monkeypatch, sv, sale, "300,00", "200,00")

    expected = (Decimal("500.00"), Decimal("725.00"), 2)
    assert st["hub_sync"].list_open_conflicts() == []
    assert sv.sale_service.get_sale_payment_progress(sale.id) == expected
    with _as_device(monkeypatch, st["spoke_id"]):
        assert st["spoke_sync"].list_open_conflicts() == []
        assert _spoke(st).get_sale_payment_progress(sale.id) == expected
    amounts = [Decimal("200.00"), Decimal("300.00")]
    assert _ledger(st["hub_session"], sale.id) == _ledger(st["spoke_session"], sale.id) == amounts
    assert _cash(st["hub_session"]) == _cash(st["spoke_session"]) == amounts
    assert sv.title_service.list_sale_receivables()[0].remaining_amount == Decimal("725.00")


# --- critério 6 e D3: reimportação não duplica; excesso nunca é descartado ------------------------


def test_reimport_does_not_duplicate_payments(two_stations, tmp_path, monkeypatch):  # noqa: F811
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    _offline_payments(st, tmp_path, monkeypatch, sv, sale, "300,00", "200,00")
    _receive(st, "spoke", "hub", tmp_path / "posto.coopera-data")
    with _as_device(monkeypatch, st["spoke_id"]):
        _receive(st, "hub", "spoke", tmp_path / "sede.coopera-data")
    assert _ledger(st["hub_session"], sale.id) == _ledger(st["spoke_session"], sale.id)
    assert len(_ledger(st["hub_session"], sale.id)) == 2
    assert sv.sale_service.get_sale_payment_progress(sale.id)[2] == 2


def test_overpayment_from_two_stations_is_kept_and_blocks_new_payments(two_stations, tmp_path, monkeypatch):  # noqa: F811
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    _offline_payments(st, tmp_path, monkeypatch, sv, sale, "1.225,00", "1.225,00")

    received, remaining, count = sv.sale_service.get_sale_payment_progress(sale.id)
    assert (received, remaining, count) == (Decimal("2450.00"), Decimal("-1225.00"), 2)
    assert _ledger(st["hub_session"], sale.id) == [Decimal("1225.00"), Decimal("1225.00")]
    with pytest.raises(ValidationError):
        sv.sale_service.register_sale_payment(sale.id, received_amount="1,00")
    assert sv.sale_service.get_sale(sale.id).payment_status == PaymentStatus.PAID


# --- a baixa vive no livro, não na linha da venda --------------------------------------------------


def test_payment_is_a_ledger_row_and_leaves_the_sale_row_untouched(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    before = db_session.get(SaleModel, sale.id)
    version, status = before.version, before.payment_status
    db_session.expire_all()

    result = sv.sale_service.register_sale_payment(sale.id, received_amount="500,00")

    row = db_session.get(SaleModel, sale.id)
    assert (row.version, row.payment_status, row.paid_amount) == (version, status, None)
    (payment,) = db_session.scalars(select(SalePaymentModel)).all()
    assert payment.sale_id == sale.id and payment.amount == Decimal("500.00")
    assert payment.kind == "PAYMENT" and payment.recorded_by
    cash = db_session.get(FinancialTransactionModel, payment.financial_transaction_id)
    assert cash is not None and cash.amount == Decimal("500.00")
    assert result.payment_status == PaymentStatus.PARTIALLY_PAID
    (receivable,) = sv.title_service.list_sale_receivables()
    assert receivable.payment_status == PaymentStatus.PARTIALLY_PAID
    assert [a.sale_id for a in sv.dashboard_service.get_metrics().receivable_alerts] == [sale.id]
    assert sv.sale_service.register_sale_payment(sale.id).payment_status == PaymentStatus.PAID
    assert db_session.get(SaleModel, sale.id).version == version
    # A coluna da venda continua "aguardando"; título e painel seguem a situação efetiva (paga).
    assert sv.title_service.list_sale_receivables() == []
    assert sv.dashboard_service.get_metrics().receivable_alerts == []


def test_payment_without_cash_entry_has_no_transaction_link(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="100", record_in_finance=False)
    (payment,) = db_session.scalars(select(SalePaymentModel)).all()
    assert payment.financial_transaction_id is None
    assert _cash(db_session) == []


def test_revision_021_aggregate_is_the_frozen_base(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    row = db_session.get(SaleModel, sale.id)
    row.paid_amount, row.installment_count, row.last_payment_id = Decimal("500.00"), 1, PAYMENT_ID
    row.payment_status = PaymentStatus.PARTIALLY_PAID.value
    db_session.commit()

    sv.sale_service.register_sale_payment(sale.id, received_amount="100,00")
    assert sv.sale_service.get_sale_payment_progress(sale.id) == (Decimal("600.00"), Decimal("625.00"), 2)
    with pytest.raises(ValidationError, match="excede"):
        sv.sale_service.register_sale_payment(sale.id, received_amount="625,01")
    assert sv.sale_service.register_sale_payment(sale.id).payment_status == PaymentStatus.PAID


def test_failed_cash_entry_leaves_no_ledger_row(db_session, monkeypatch):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)

    def fail(*args, **kwargs):
        raise RuntimeError("falha simulada")

    monkeypatch.setattr(sv.sale_service.finance_repo, "add_transaction", fail)
    with pytest.raises(RuntimeError, match="simulada"):
        sv.sale_service.register_sale_payment(sale.id, received_amount="100")
    assert db_session.scalars(select(SalePaymentModel)).all() == []


def _list_queries(engine, sv):
    queries = []

    def count(*_args):
        queries.append(1)

    event.listen(engine, "before_cursor_execute", count)
    try:
        sv.sale_service.list_sales()
        sv.dashboard_service.get_metrics()
    finally:
        event.remove(engine, "before_cursor_execute", count)
    return len(queries)


def test_ledger_is_loaded_once_for_all_listed_sales(test_engine):
    """O livro é lido numa consulta para a lista inteira: mais vendas pagas não somam consultas."""
    sv = build_application_services()
    for index in range(8):
        _, sale = _seed_pending_sale(sv, suffix=str(index))
        sv.sale_service.register_sale_payment(sale.id, received_amount="100")
        if index == 1:
            few = _list_queries(test_engine, sv)
    assert _list_queries(test_engine, sv) == few


# --- entrada pela sincronização ---------------------------------------------------------------------


def _remote(**changes):
    payload = {
        "id": PAYMENT_ID, "sale_id": SALE_ID, "amount": "100.00", "payment_date": "2026-12-16",
        "payment_method": "PIX", "kind": "PAYMENT", "financial_transaction_id": None,
        "recorded_by": "caixa.posto", "notes": None, "version": 1, "deleted_at": None,
        "created_at": "2026-12-16T12:00:00+00:00", "updated_at": "2026-12-16T12:00:00+00:00",
    }
    return project_sync_payload("SalePayment", payload | changes)


def test_remote_payment_shape_is_validated():
    _validate_projected_domain_invariants("SalePayment", _remote())
    for bad in (
        {"amount": "0.00"}, {"amount": "-1.00"}, {"amount": "10.001"}, {"kind": "ESTORNO"},
        {"payment_method": "CHEQUE_VOADOR"}, {"sale_id": "nao-e-uuid"},
        {"deleted_at": "2026-12-16T13:00:00+00:00"}, {"version": 2},
    ):
        with pytest.raises(ValidationError):
            _validate_projected_domain_invariants("SalePayment", _remote(**bad))


def test_payment_ledger_is_named_in_portuguese():
    assert AUDIT_ENTITY_LABELS.get("SalePayment") == "Baixa de Venda"
    _summary, details = describe_payload(_remote(), entity_type="SalePayment")
    for text in ("Tipo de baixa: Recebimento", "Forma de pagamento: Pix", "Registrada por: caixa.posto"):
        assert text in details


# --- migração 022 -----------------------------------------------------------------------------------


def test_migration_022_adds_the_ledger_without_touching_sales(tmp_path):
    db = tmp_path / "legado.db"
    url = f"sqlite:///{db.as_posix()}"
    old = "021_sale_payment_progress"
    run_database_migrations(target_revision=old, db_url=url)
    with sqlite3.connect(db) as c:
        c.row_factory = sqlite3.Row
        c.execute("INSERT INTO buyers (id,name,version,sync_status,buyer_type) VALUES ('b','Teste',1,'LOCAL_ONLY','OUTRO')")
        c.execute(
            "INSERT INTO sales (id,buyer_id,version,sync_status,status,payment_status,total_amount,"
            "paid_amount,installment_count,last_payment_id)"
            f" VALUES ('v','b',3,'SYNCED','CONFIRMED','PARTIALLY_PAID',1225,500,1,'{PAYMENT_ID}')"
        )
        before = dict(c.execute("SELECT * FROM sales").fetchone())
    assert run_database_migrations(target_revision="022_sale_payment_ledger", db_url=url) == (
        old, "022_sale_payment_ledger"
    )
    with sqlite3.connect(db) as c:
        c.row_factory = sqlite3.Row
        after = dict(c.execute("SELECT * FROM sales").fetchone())
        assert c.execute("SELECT COUNT(*) FROM sale_payments").fetchone()[0] == 0
    assert after == before
    assert project_sync_payload("Sale", after) == project_sync_payload("Sale", before)


def test_migration_022_refuses_downgrade_that_would_erase_payments(tmp_path):
    db = tmp_path / "baixas.db"
    url = f"sqlite:///{db.as_posix()}"
    run_database_migrations(db_url=url)
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO buyers (id,name,version,sync_status,buyer_type) VALUES ('b','Teste',1,'LOCAL_ONLY','OUTRO')")
        c.execute(
            "INSERT INTO sales (id,buyer_id,version,sync_status,status,payment_status,total_amount)"
            " VALUES ('v','b',1,'LOCAL_ONLY','CONFIRMED','PENDING',100)"
        )
        c.execute(
            "INSERT INTO sale_payments (id,sale_id,amount,payment_date,payment_method,kind,recorded_by,"
            "version,sync_status,created_at,updated_at) VALUES "
            f"('{PAYMENT_ID}','v',10,'2026-12-16','PIX','PAYMENT','t',1,'LOCAL_ONLY',"
            "'2026-12-16 12:00:00','2026-12-16 12:00:00')"
        )
    with pytest.raises(Exception, match="apagaria baixas"):
        command.downgrade(get_alembic_config(url), "021_sale_payment_progress")
