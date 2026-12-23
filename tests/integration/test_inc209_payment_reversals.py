# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 209 — estorno de baixa, recebido a mais e possível duplicidade (critérios 2 a 4).

Decisões de 16/12/2026 (Nexotiva_Inc207_Regras_de_Baixa_Decisoes): D3 nunca descartar dinheiro
sozinho (duplicidade e recebido a mais ficam marcados e se resolvem por estorno ou conferência);
D4 estorno só por GESTOR ou ADMINISTRADOR, motivo obrigatório, sem exigir pessoa diferente.
O estorno e a conferência são registros novos e imutáveis; nada é apagado.
"""

import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from alembic import command
from PySide6.QtWidgets import QApplication
from sqlalchemy import select

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import AUDIT_ENTITY_LABELS
from coopera.application.session_context import SessionContext
from coopera.application.sync.projections import project_sync_payload
from coopera.application.sync.readable_report import describe_payload
from coopera.application.sync.reconciliation_service import (
    SyncReconciliationService,
    _validate_projected_domain_invariants,
)
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import PaymentStatus, TransactionType, UserRole
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    run_database_migrations,
)
from coopera.infrastructure.database.models import (
    AuditLogModel,
    FinancialTransactionModel,
    SalePaymentModel,
    SalePaymentReversalModel,
    SalePaymentReviewModel,
)
from coopera.presentation.dialogs.sale_payments_dialog import SalePaymentsDialog
from coopera.presentation.views.sales_view import SalesView
from tests.integration.test_inc204_sale_payments import _receive, _send, _spoke
from tests.integration.test_inc208_payment_ledger import _offline_payments
from tests.integration.test_sale_payment_settlement import _seed_pending_sale
from tests.integration.test_ux_jornada_09_sincronizacao import (
    _activate_and_pair_via_services,
    _as_device,
    _make_user,
    two_stations,  # noqa: F401
)

PAYMENT_ID = "e1fb2fb6-80b0-41eb-867f-73cc21775267"
OTHER_ID = "5d0c7a4e-1b2f-4c3d-8e9f-0a1b2c3d4e5f"
SALE_ID = "0b8f5f0e-3c1d-4a8e-9d6e-2f0a4c5b7e11"


def _as(role, username="gestor.sede"):
    return SessionContext.scope_user(_make_user(role, username))


def _cash(session):
    rows = session.execute(
        select(FinancialTransactionModel.transaction_type, FinancialTransactionModel.amount)
    ).all()
    return sorted((kind, amount) for kind, amount in rows)


def _payment_ids(session, sale_id):
    return session.scalars(
        select(SalePaymentModel.id).where(SalePaymentModel.sale_id == sale_id).order_by(SalePaymentModel.created_at)
    ).all()


# --- critério 2: recebido a mais, estorno pelo gestor, as duas bases convergem ---------------------


def test_overpayment_is_flagged_and_manager_reversal_releases_both_stations(two_stations, tmp_path, monkeypatch):  # noqa: F811
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    _offline_payments(st, tmp_path, monkeypatch, sv, sale, "1.225,00", "1.225,00")

    ledger = sv.sale_service.get_payment_ledger(sale.id)
    # Mesmo valor e mesma data nas duas estações: também é possível duplicidade.
    assert ledger.review_flags == ("OVERPAID", "POSSIBLE_DUPLICATE")
    assert ledger.overpaid_amount == Decimal("1225.00")
    assert ledger.payment_alert == "Recebido a mais: R$ 1.225,00 — conferir; Possível duplicidade — conferir"
    assert sv.sale_service.get_sale(sale.id).payment_alert == ledger.payment_alert
    with pytest.raises(ValidationError, match="Recebido a mais"):
        sv.sale_service.register_sale_payment(sale.id, received_amount="1,00")

    spoke_payment = next(e for e in ledger.entries if e.recorded_by == "caixa.posto")
    with _as(UserRole.GESTOR):
        after = sv.sale_service.reverse_sale_payment(spoke_payment.id, reason="Mesmo Pix lançado nos dois postos")
    assert (after.received_amount, after.remaining_amount, after.review_flags) == (
        Decimal("1225.00"), Decimal("0.00"), ()
    )
    assert sv.sale_service.get_sale(sale.id).payment_status == PaymentStatus.PAID

    _send(st, "hub", "spoke", tmp_path / "estorno.coopera-data")
    with _as_device(monkeypatch, st["spoke_id"]):
        _receive(st, "hub", "spoke", tmp_path / "estorno.coopera-data")
        spoke_ledger = _spoke(st).get_payment_ledger(sale.id)
        assert st["spoke_sync"].list_open_conflicts() == []
    assert (spoke_ledger.received_amount, spoke_ledger.review_flags) == (Decimal("1225.00"), ())
    assert [e.reversed for e in spoke_ledger.entries] == [e.reversed for e in after.entries]
    expected_cash = sorted([
        (TransactionType.ENTRADA.value, Decimal("1225.00")),
        (TransactionType.ENTRADA.value, Decimal("1225.00")),
        (TransactionType.SAIDA.value, Decimal("1225.00")),
    ])
    assert _cash(st["hub_session"]) == _cash(st["spoke_session"]) == expected_cash


# --- critério 3: possível duplicidade, conferência registrada nas duas bases -----------------------


def test_same_amount_same_day_from_two_stations_is_a_possible_duplicate(two_stations, tmp_path, monkeypatch):  # noqa: F811
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    _offline_payments(st, tmp_path, monkeypatch, sv, sale, "300,00", "300,00")

    ledger = sv.sale_service.get_payment_ledger(sale.id)
    assert ledger.review_flags == ("POSSIBLE_DUPLICATE",)
    assert ledger.received_amount == Decimal("600.00")  # as duas contam até a conferência (D3)
    first, second = ledger.entries
    assert first.duplicate_of == (second.id,) and second.duplicate_of == (first.id,)
    assert {e.situation_label for e in ledger.entries} == {"Possível duplicidade"}
    with _as_device(monkeypatch, st["spoke_id"]):
        assert _spoke(st).get_payment_ledger(sale.id).review_flags == ("POSSIBLE_DUPLICATE",)

    with _as(UserRole.GESTOR):
        with pytest.raises(ValidationError, match="motivo"):
            sv.sale_service.confirm_distinct_payments(first.id, second.id, reason="   ")
        done = sv.sale_service.confirm_distinct_payments(first.id, second.id, reason="Duas notas de empenho")
    assert done.review_flags == () and done.received_amount == Decimal("600.00")
    assert all(e.duplicate_of == () for e in done.entries)

    _send(st, "hub", "spoke", tmp_path / "conferencia.coopera-data")
    with _as_device(monkeypatch, st["spoke_id"]):
        _receive(st, "hub", "spoke", tmp_path / "conferencia.coopera-data")
        assert _spoke(st).get_payment_ledger(sale.id).review_flags == ()
    for session in (st["hub_session"], st["spoke_session"]):
        (review,) = session.scalars(select(SalePaymentReviewModel)).all()
        assert (review.decision, review.reason) == ("DISTINCT", "Duas notas de empenho")
        assert session.scalars(
            select(AuditLogModel).where(AuditLogModel.entity_name == "SalePaymentReview")
        ).first() is not None


def test_duplicate_resolved_by_reversal_and_reviewed_pair_cannot_be_reviewed_again(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00")
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00")
    first, second = sv.sale_service.get_payment_ledger(sale.id).entries
    # Mesma estação: não é marcada (a regra só olha baixas vindas de estações diferentes).
    assert first.duplicate_of == () and second.duplicate_of == ()
    with _as(UserRole.GESTOR), pytest.raises(ValidationError, match="possível duplicidade"):
        sv.sale_service.confirm_distinct_payments(first.id, second.id, reason="teste")

    db_session.get(SalePaymentModel, second.id).device_id = "outra-estacao"
    db_session.commit()
    assert sv.sale_service.get_payment_ledger(sale.id).review_flags == ("POSSIBLE_DUPLICATE",)
    with _as(UserRole.GESTOR):
        ledger = sv.sale_service.reverse_sale_payment(second.id, reason="Era a mesma transferência")
    assert ledger.review_flags == () and ledger.received_amount == Decimal("300.00")


# --- critério 4: quem estorna, motivo, caixa na mesma transação ------------------------------------


def test_reversal_permissions_reason_and_cash_outflow(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="500,00")
    (payment,) = sv.sale_service.get_payment_ledger(sale.id).entries

    with _as(UserRole.FINANCEIRO, "caixa.sede"), pytest.raises(PermissionDeniedError):
        sv.sale_service.reverse_sale_payment(payment.id, reason="Pix devolvido")
    with _as(UserRole.GESTOR):
        for blank in ("", "  \n "):
            with pytest.raises(ValidationError, match="motivo do estorno"):
                sv.sale_service.reverse_sale_payment(payment.id, reason=blank)
        ledger = sv.sale_service.reverse_sale_payment(
            payment.id, reason="Pix devolvido\npelo banco", receipt_reference=" E2E-123 "
        )
        with pytest.raises(ValidationError, match="já foi estornada"):
            sv.sale_service.reverse_sale_payment(payment.id, reason="de novo")

    (entry,) = ledger.entries
    assert entry.reversed and entry.situation_label == "Estornada"
    assert (entry.reversal_reason, entry.reversal_receipt, entry.reversed_by) == (
        "Pix devolvido pelo banco", "E2E-123", "gestor.sede"
    )
    assert (ledger.received_amount, ledger.remaining_amount) == (Decimal("0.00"), Decimal("1225.00"))
    (reversal,) = db_session.scalars(select(SalePaymentReversalModel)).all()
    assert (reversal.payment_id, reversal.amount, reversal.version) == (payment.id, Decimal("500.00"), 1)
    outflow = db_session.get(FinancialTransactionModel, reversal.financial_transaction_id)
    assert (outflow.transaction_type, outflow.amount) == (TransactionType.SAIDA.value, Decimal("500.00"))
    assert outflow.description.startswith("Estorno de recebimento")
    assert db_session.get(SalePaymentModel, payment.id) is not None  # nada é apagado
    log = db_session.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_name == "SalePaymentReversal")
    ).one()
    assert "Pix devolvido pelo banco" in log.details_json and payment.id in log.details_json
    assert sv.sale_service.get_sale(sale.id).payment_status == PaymentStatus.PENDING
    assert sv.sale_service.register_sale_payment(sale.id).payment_status == PaymentStatus.PAID


def test_admin_can_reverse_own_payment_without_cash_link(db_session):
    """Sem separação de funções (D4) e sem saída de caixa quando a baixa não entrou no caixa."""
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    with _as(UserRole.ADMINISTRADOR, "admin.sede"):
        sv.sale_service.register_sale_payment(sale.id, received_amount="100", record_in_finance=False)
        (payment,) = sv.sale_service.get_payment_ledger(sale.id).entries
        sv.sale_service.reverse_sale_payment(payment.id, reason="Valor digitado errado")
    (reversal,) = db_session.scalars(select(SalePaymentReversalModel)).all()
    assert reversal.financial_transaction_id is None
    assert db_session.scalars(select(FinancialTransactionModel)).all() == []


def test_failed_cash_outflow_undoes_the_reversal(db_session, monkeypatch):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="100")
    (payment,) = sv.sale_service.get_payment_ledger(sale.id).entries

    def fail(*args, **kwargs):
        raise RuntimeError("falha simulada")

    monkeypatch.setattr(sv.sale_service.finance_repo, "add_transaction", fail)
    with _as(UserRole.GESTOR), pytest.raises(RuntimeError, match="simulada"):
        sv.sale_service.reverse_sale_payment(payment.id, reason="teste")
    assert db_session.scalars(select(SalePaymentReversalModel)).all() == []
    assert sv.sale_service.get_payment_ledger(sale.id).received_amount == Decimal("100.00")


# --- estorno simultâneo da mesma baixa nas duas estações -------------------------------------------


def test_same_payment_reversed_in_both_stations_counts_once_and_is_flagged(two_stations, tmp_path, monkeypatch):  # noqa: F811
    """Com saída de caixa nas duas estações: alerta até compensar (decisão D3, 21/12/2026)."""
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.finance_repo.ensure_default_categories()
    sv.sale_service.register_sale_payment(sale.id, received_amount="400,00", record_in_finance=True)
    (payment_id,) = _payment_ids(st["hub_session"], sale.id)
    _send(st, "hub", "spoke", tmp_path / "venda.coopera-data")
    with _as_device(monkeypatch, st["spoke_id"]):
        _receive(st, "hub", "spoke", tmp_path / "venda.coopera-data")
        with _as(UserRole.GESTOR, "gestor.posto"):
            _spoke(st).reverse_sale_payment(payment_id, reason="Cheque devolvido")
        _send(st, "spoke", "hub", tmp_path / "posto.coopera-data")
    with _as(UserRole.GESTOR):
        sv.sale_service.reverse_sale_payment(payment_id, reason="Cheque devolvido")
    _receive(st, "spoke", "hub", tmp_path / "posto.coopera-data")

    ledger = sv.sale_service.get_payment_ledger(sale.id)
    assert ledger.received_amount == Decimal("0.00")
    assert ledger.review_flags == ("DUPLICATE_REVERSAL",)
    assert "estornada mais de uma vez" in ledger.payment_alert
    assert len(st["hub_session"].scalars(select(SalePaymentReversalModel)).all()) == 2

    # D3: a sede compensa a saída duplicada; a compensação viaja e o posto também fica sem alerta.
    with _as(UserRole.GESTOR):
        after = sv.sale_service.compensate_duplicate_reversal(payment_id, reason="Estornada nas duas estações")
    assert after.review_flags == ()
    _send(st, "hub", "spoke", tmp_path / "compensacao.coopera-data")
    with _as_device(monkeypatch, st["spoke_id"]):
        _receive(st, "hub", "spoke", tmp_path / "compensacao.coopera-data")
        with _as(UserRole.GESTOR, "gestor.posto"):
            assert _spoke(st).get_payment_ledger(sale.id).review_flags == ()
    for session in (st["hub_session"], st["spoke_session"]):
        session.expire_all()
        signed = [
            tx.amount if tx.transaction_type == TransactionType.ENTRADA.value else -tx.amount
            for tx in session.scalars(select(FinancialTransactionModel))
        ]
        assert sum(signed, Decimal("0.00")) == Decimal("0.00")  # entrada, duas saídas e a compensação


# --- tela ---------------------------------------------------------------------------------------------


def test_sales_view_flags_review_and_dialog_follows_profile(test_engine):
    QApplication.instance() or QApplication([])
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00")
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00")
    with get_session_factory()() as s:
        second = s.scalars(select(SalePaymentModel).order_by(SalePaymentModel.created_at)).all()[1]
        second.device_id = "outra-estacao"
        s.commit()

    view = SalesView(sv.sale_service, sv.buyer_service, sv.product_service)
    view.period_combo.choose_silently(all_history=True)  # as vendas do teste têm data fixa ou antiga
    view.refresh()
    view.table.selectRow(0)
    QApplication.processEvents()
    assert view.table.item(0, 5).text() == "Conferir"
    assert "Possível duplicidade" in view.table.item(0, 5).toolTip()
    assert view.btn_payments_ledger.isEnabled()

    with _as(UserRole.FINANCEIRO, "caixa.sede"):
        dlg = SalePaymentsDialog(sv.sale_service, view._selected_sale())
        dlg.table.selectRow(0)
        assert not dlg.btn_reverse.isEnabled() and not dlg.btn_distinct.isEnabled()
        assert "Gestor ou Administrador" in dlg.btn_reverse.toolTip()
        dlg.close()
    with _as(UserRole.GESTOR):
        dlg = SalePaymentsDialog(sv.sale_service, view._selected_sale())
        assert dlg.table.rowCount() == 2 and "Possível duplicidade" in dlg.lbl_alert.text()
        dlg.table.selectRow(0)
        assert dlg.btn_reverse.isEnabled() and dlg.btn_distinct.isEnabled()
        dlg.close()
    view.close()


# --- entrada pela sincronização -------------------------------------------------------------------


def _remote_reversal(**changes):
    payload = {
        "id": OTHER_ID, "sale_id": SALE_ID, "payment_id": PAYMENT_ID, "amount": "100.00",
        "reversal_date": "2026-12-17", "reason": "Pix devolvido", "receipt_reference": None,
        "financial_transaction_id": None, "recorded_by": "gestor.posto", "version": 1, "deleted_at": None,
        "created_at": "2026-12-17T12:00:00+00:00", "updated_at": "2026-12-17T12:00:00+00:00",
    }
    return project_sync_payload("SalePaymentReversal", payload | changes)


def _remote_review(**changes):
    payload = {
        "id": OTHER_ID, "sale_id": SALE_ID, "first_payment_id": PAYMENT_ID,
        "second_payment_id": "9a8b7c6d-5e4f-4a3b-9c2d-1e0f9a8b7c6d", "decision": "DISTINCT",
        "reason": "Duas notas", "reviewed_by": "gestor.posto", "version": 1, "deleted_at": None,
        "created_at": "2026-12-17T12:00:00+00:00", "updated_at": "2026-12-17T12:00:00+00:00",
    }
    return project_sync_payload("SalePaymentReview", payload | changes)


def test_remote_reversal_and_review_shapes_are_validated():
    _validate_projected_domain_invariants("SalePaymentReversal", _remote_reversal())
    _validate_projected_domain_invariants("SalePaymentReversal", _remote_reversal(receipt_reference="E2E-1"))
    _validate_projected_domain_invariants("SalePaymentReview", _remote_review())
    bad_reversals = (
        {"amount": "0.00"}, {"amount": "10.001"}, {"reason": ""}, {"reason": "a\nb"},
        {"payment_id": "nao-e-uuid"}, {"recorded_by": None}, {"version": 2},
        {"deleted_at": "2026-12-17T13:00:00+00:00"}, {"receipt_reference": "x" * 101},
    )
    for bad in bad_reversals:
        with pytest.raises(ValidationError):
            _validate_projected_domain_invariants("SalePaymentReversal", _remote_reversal(**bad))
    for bad in (
        {"decision": "DUPLICATE"}, {"reason": ""}, {"second_payment_id": PAYMENT_ID}, {"version": 2},
    ):
        with pytest.raises(ValidationError):
            _validate_projected_domain_invariants("SalePaymentReview", _remote_review(**bad))


def test_reversal_and_review_are_named_in_portuguese():
    assert AUDIT_ENTITY_LABELS.get("SalePaymentReversal") == "Estorno de Baixa"
    assert AUDIT_ENTITY_LABELS.get("SalePaymentReview") == "Conferência de Baixas"
    _summary, details = describe_payload(_remote_reversal(), entity_type="SalePaymentReversal")
    for text in ("Motivo: Pix devolvido", "Data do estorno", "Baixa estornada"):
        assert text in details
    _summary, details = describe_payload(_remote_review(), entity_type="SalePaymentReview")
    assert "Decisão: Conferido: são pagamentos diferentes" in details


# --- migração 023 -----------------------------------------------------------------------------------


def test_migration_023_adds_tables_and_refuses_downgrade_with_reversals(tmp_path):
    db = tmp_path / "estornos.db"
    url = f"sqlite:///{db.as_posix()}"
    run_database_migrations(target_revision="022_sale_payment_ledger", db_url=url)
    assert run_database_migrations(target_revision="023_sale_payment_reversals", db_url=url) == (
        "022_sale_payment_ledger", "023_sale_payment_reversals"
    )
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO buyers (id,name,version,sync_status,buyer_type) VALUES ('b','Teste',1,'LOCAL_ONLY','OUTRO')")
        c.execute(
            "INSERT INTO sales (id,buyer_id,version,sync_status,status,payment_status,total_amount)"
            " VALUES ('v','b',1,'LOCAL_ONLY','CONFIRMED','PENDING',100)"
        )
        c.execute(
            "INSERT INTO sale_payments (id,sale_id,amount,payment_date,payment_method,kind,recorded_by,"
            f"version,sync_status) VALUES ('{PAYMENT_ID}','v',10,'2026-12-16','PIX','PAYMENT','t',1,'LOCAL_ONLY')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(
                "INSERT INTO sale_payment_reversals (id,sale_id,payment_id,amount,reversal_date,reason,"
                f"recorded_by,version) VALUES ('{OTHER_ID}','v','{PAYMENT_ID}',0,'2026-12-17','x','g',1)"
            )
        c.execute(
            "INSERT INTO sale_payment_reversals (id,sale_id,payment_id,amount,reversal_date,reason,"
            f"recorded_by,version) VALUES ('{OTHER_ID}','v','{PAYMENT_ID}',10,'2026-12-17','x','g',1)"
        )
    with pytest.raises(Exception, match="apagaria estornos"):
        command.downgrade(get_alembic_config(url), "022_sale_payment_ledger")


def test_same_amount_on_different_days_is_not_a_possible_duplicate(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00", payment_date=date(2026, 12, 1))
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00", payment_date=date(2026, 12, 2))
    second = db_session.scalars(select(SalePaymentModel).order_by(SalePaymentModel.payment_date)).all()[1]
    second.device_id = "outra-estacao"
    db_session.commit()
    ledger = sv.sale_service.get_payment_ledger(sale.id)
    assert ledger.review_flags == () and all(e.duplicate_of == () for e in ledger.entries)


@pytest.mark.parametrize("entity_type", ["SalePaymentReversal", "SalePaymentReview"])
def test_recorded_reversal_or_review_cannot_be_changed_by_sync(db_session, entity_type):
    """Um pacote remoto com o mesmo identificador não reescreve estorno nem conferência gravados."""
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00")
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00")
    first, second = sv.sale_service.get_payment_ledger(sale.id).entries
    db_session.get(SalePaymentModel, second.id).device_id = "outra-estacao"
    db_session.commit()
    with _as(UserRole.GESTOR):
        if entity_type == "SalePaymentReversal":
            sv.sale_service.reverse_sale_payment(second.id, reason="Original")
        else:
            sv.sale_service.confirm_distinct_payments(first.id, second.id, reason="Original")
    model = SalePaymentReversalModel if entity_type == "SalePaymentReversal" else SalePaymentReviewModel
    (row,) = db_session.scalars(select(model)).all()
    columns = {c.name: getattr(row, c.name) for c in model.__table__.columns}
    payload = project_sync_payload(entity_type, columns | {"reason": "Reescrito por outra estação"})
    recon = SyncReconciliationService(db_session)
    with pytest.raises(ValidationError, match="não podem ser alterados"):
        recon._apply_payload_to_orm(
            entity_type=entity_type,
            entity_id=row.id,
            payload=payload,
            device_id="dev-remoto",
            now=datetime.now(UTC),
        )
    db_session.rollback()
    assert db_session.get(model, row.id).reason == "Original"
