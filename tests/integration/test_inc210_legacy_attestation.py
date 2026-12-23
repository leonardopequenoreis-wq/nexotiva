# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 210 — parcelas antigas sem saldo confirmado: atestar o total recebido (critério 5).

Decisão D5 de 16/12/2026 (Nexotiva_Inc207_Regras_de_Baixa_Decisoes): o GESTOR ou ADMINISTRADOR vê
as evidências (total, entradas de caixa e auditoria), informa quanto foi recebido até hoje, a origem e
o motivo. Isso vira uma baixa "Saldo atestado" no livro e libera novos pagamentos. Valor acima do
total é recusado. Atestado errado se desfaz por estorno (Inc 209).
"""

from datetime import date
from decimal import Decimal

import pytest
from PySide6.QtWidgets import QApplication
from sqlalchemy import select

from coopera.application.bootstrap import build_application_services
from coopera.application.session_context import SessionContext
from coopera.application.sync.projections import project_sync_payload
from coopera.application.sync.reconciliation_service import _validate_projected_domain_invariants
from coopera.domain.entities import FinancialTransaction
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import AuditAction, PaymentStatus, TransactionType, UserRole
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    AuditLogModel,
    FinancialTransactionModel,
    SaleModel,
    SalePaymentModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.presentation.dialogs.sale_payments_dialog import SalePaymentsDialog
from coopera.presentation.views.sales_view import SalesView
from tests.integration.test_inc204_sale_payments import _receive, _send, _spoke
from tests.integration.test_sale_payment_settlement import _seed_pending_sale
from tests.integration.test_ux_jornada_09_sincronizacao import (
    _activate_and_pair_via_services,
    _as_device,
    _make_user,
    two_stations,  # noqa: F401
)

PAYMENT_ID = "e1fb2fb6-80b0-41eb-867f-73cc21775267"
SALE_ID = "0b8f5f0e-3c1d-4a8e-9d6e-2f0a4c5b7e11"


def _as(role, username="gestor.sede"):
    return SessionContext.scope_user(_make_user(role, username))


def _make_legacy(session, sale_id):
    """Venda parcial registrada antes da revisão 021: o sistema não sabe quanto foi recebido."""
    row = session.get(SaleModel, sale_id)
    row.payment_status = PaymentStatus.PARTIALLY_PAID.value
    session.commit()


def _legacy_sale(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    _make_legacy(db_session, sale.id)
    return sv, sale


# --- critério 5: bloqueada antes, atestado libera ---------------------------------------------------


def test_legacy_sale_is_blocked_until_manager_attests_the_received_total(db_session):
    sv, sale = _legacy_sale(db_session)
    assert sv.sale_service.get_sale(sale.id).review_flags == ("LEGACY_UNVERIFIED",)
    assert "Parcelas antigas sem saldo confirmado" in sv.sale_service.get_sale(sale.id).payment_alert
    with pytest.raises(ValidationError, match="conferência"):
        sv.sale_service.register_sale_payment(sale.id, received_amount="100")

    with _as(UserRole.GESTOR):
        ledger = sv.sale_service.attest_legacy_balance(
            sale.id, amount="500,00", origin="RECEIPT", reason="Dois recibos assinados pela prefeitura"
        )
    assert (ledger.received_amount, ledger.remaining_amount, ledger.review_flags) == (
        Decimal("500.00"), Decimal("725.00"), ()
    )
    (entry,) = ledger.entries
    assert (entry.kind, entry.method_label, entry.reversed) == ("ATTESTED", "Saldo atestado", False)
    row = db_session.get(SalePaymentModel, entry.id)
    assert row.financial_transaction_id is None and row.recorded_by == "gestor.sede"
    assert row.notes == "Origem: Comprovantes. Motivo: Dois recibos assinados pela prefeitura"
    assert db_session.scalars(select(FinancialTransactionModel)).all() == []  # não entra no caixa
    log = db_session.scalars(select(AuditLogModel).where(AuditLogModel.entity_id == entry.id)).one()
    assert log.entity_name == "SalePayment" and "ATTESTED" in log.details_json and "RECEIPT" in log.details_json

    assert sv.sale_service.get_sale_payment_progress(sale.id) == (Decimal("500.00"), Decimal("725.00"), 1)
    assert sv.title_service.list_sale_receivables()[0].remaining_amount == Decimal("725.00")
    assert sv.sale_service.register_sale_payment(sale.id).payment_status == PaymentStatus.PAID
    assert sv.sale_service.get_sale_payment_progress(sale.id) == (Decimal("1225.00"), Decimal("0.00"), 2)


def test_attestation_rules(db_session):
    sv, sale = _legacy_sale(db_session)
    _, other = _seed_pending_sale(sv, suffix="2")
    with _as(UserRole.FINANCEIRO, "caixa.sede"), pytest.raises(PermissionDeniedError):
        sv.sale_service.attest_legacy_balance(sale.id, amount="100", origin="CASH", reason="x")
    with _as(UserRole.GESTOR):
        for kwargs, message in (
            ({"amount": "100", "origin": "CASH", "reason": " "}, "motivo do atestado"),
            ({"amount": "100", "origin": "PALPITE", "reason": "x"}, "origem"),
            ({"amount": "0", "origin": "CASH", "reason": "x"}, "maior que zero"),
            ({"amount": "1.225,01", "origin": "CASH", "reason": "x"}, "passar do total"),
        ):
            with pytest.raises(ValidationError, match=message):
                sv.sale_service.attest_legacy_balance(sale.id, **kwargs)
        with pytest.raises(ValidationError, match="não tem parcelas antigas"):
            sv.sale_service.attest_legacy_balance(other.id, amount="100", origin="CASH", reason="x")
        ledger = sv.sale_service.attest_legacy_balance(sale.id, amount="1.225,00", origin="CASH", reason="Extrato")
        with pytest.raises(ValidationError, match="já foi atestado"):
            sv.sale_service.attest_legacy_balance(sale.id, amount="1", origin="CASH", reason="x")
    assert ledger.remaining_amount == Decimal("0.00")
    assert sv.sale_service.get_sale(sale.id).payment_status == PaymentStatus.PAID


def test_wrong_attestation_is_undone_by_reversal(db_session):
    sv, sale = _legacy_sale(db_session)
    with _as(UserRole.GESTOR):
        (entry,) = sv.sale_service.attest_legacy_balance(
            sale.id, amount="900", origin="OTHER", reason="Informado pelo tesoureiro"
        ).entries
        ledger = sv.sale_service.reverse_sale_payment(entry.id, reason="Valor digitado errado")
        assert ledger.review_flags == ("LEGACY_UNVERIFIED",)
        ledger = sv.sale_service.attest_legacy_balance(sale.id, amount="600", origin="CASH", reason="Extrato")
    assert ledger.received_amount == Decimal("600.00")
    assert db_session.scalars(select(FinancialTransactionModel)).all() == []  # estorno sem caixa


def test_evidence_shows_cash_entries_and_old_payment_audit(db_session):
    sv, sale = _legacy_sale(db_session)
    _, other = _seed_pending_sale(sv, suffix="2")
    finance = sv.sale_service.finance_repo
    for amount, notes in (("300.00", f"Venda {sale.id[:8]} | 1ª parcela"), ("50.00", f"Venda {other.id[:8]}")):
        finance.add_transaction(
            FinancialTransaction(
                transaction_date=date(2026, 11, 20), description="Recebimento de venda — Prefeitura",
                amount=Decimal(amount), transaction_type=TransactionType.ENTRADA, notes=notes,
            )
        )
    AuditRepository().log(
        action=AuditAction.UPDATE, entity_name="Sale", entity_id=sale.id, user="caixa.antigo",
        details={"received_amount": "300.00"},
    )
    with _as(UserRole.FINANCEIRO, "caixa.sede"), pytest.raises(PermissionDeniedError):
        sv.sale_service.get_legacy_attestation_evidence(sale.id)
    with _as(UserRole.GESTOR):
        evidence = sv.sale_service.get_legacy_attestation_evidence(sale.id)
    assert evidence.total_amount == Decimal("1225.00")
    assert [e.amount for e in evidence.cash_entries] == [Decimal("300.00")]
    assert evidence.cash_total == Decimal("300.00")
    (line,) = evidence.audit_lines
    assert "caixa.antigo" in line and "recebido R$ 300,00" in line


# --- duas estações atestam a mesma venda sem comunicação --------------------------------------------


def test_attestation_in_both_stations_blocks_until_one_is_reversed(two_stations, tmp_path, monkeypatch):  # noqa: F811
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    _send(st, "hub", "spoke", tmp_path / "venda.coopera-data")
    _make_legacy(st["hub_session"], sale.id)
    with _as_device(monkeypatch, st["spoke_id"]):
        _receive(st, "hub", "spoke", tmp_path / "venda.coopera-data")
        _make_legacy(st["spoke_session"], sale.id)
        with _as(UserRole.GESTOR, "gestor.posto"):
            _spoke(st).attest_legacy_balance(sale.id, amount="500", origin="CASH", reason="Caderno do posto")
        _send(st, "spoke", "hub", tmp_path / "posto.coopera-data")
    with _as(UserRole.GESTOR):
        sv.sale_service.attest_legacy_balance(sale.id, amount="500", origin="RECEIPT", reason="Recibos")
    _receive(st, "spoke", "hub", tmp_path / "posto.coopera-data")
    assert st["hub_sync"].list_open_conflicts() == []

    ledger = sv.sale_service.get_payment_ledger(sale.id)
    assert ledger.review_flags == ("POSSIBLE_DUPLICATE", "DUPLICATE_ATTESTATION")
    assert "Saldo atestado mais de uma vez" in ledger.payment_alert
    with pytest.raises(ValidationError, match="atestado mais de uma vez"):
        sv.sale_service.register_sale_payment(sale.id, received_amount="1")
    spoke_attest = next(e for e in ledger.entries if e.recorded_by == "gestor.posto")
    with _as(UserRole.GESTOR):
        after = sv.sale_service.reverse_sale_payment(spoke_attest.id, reason="Mesmo saldo atestado duas vezes")
    assert (after.received_amount, after.review_flags) == (Decimal("500.00"), ())


# --- tela ---------------------------------------------------------------------------------------------


def test_payments_dialog_offers_attestation_only_to_managers(test_engine):
    QApplication.instance() or QApplication([])
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    with get_session_factory()() as s:
        _make_legacy(s, sale.id)

    view = SalesView(sv.sale_service, sv.buyer_service, sv.product_service)
    view.period_combo.choose_silently(all_history=True)  # as vendas do teste têm data fixa ou antiga
    view.refresh()
    view.table.selectRow(0)
    QApplication.processEvents()
    assert view.table.item(0, 5).text() == "Conferir"
    assert "Parcelas antigas" in view.table.item(0, 5).toolTip()
    assert not view.btn_register_payment.isEnabled()
    assert "Baixas" in view.btn_register_payment.toolTip()

    with _as(UserRole.FINANCEIRO, "caixa.sede"):
        dlg = SalePaymentsDialog(sv.sale_service, view._selected_sale())
        assert not dlg.btn_attest.isEnabled() and "Gestor ou Administrador" in dlg.btn_attest.toolTip()
        dlg.close()
    with _as(UserRole.GESTOR):
        dlg = SalePaymentsDialog(sv.sale_service, view._selected_sale())
        assert dlg.btn_attest.isEnabled() and "Parcelas antigas" in dlg.lbl_alert.text()
        dlg.close()
    with _as(UserRole.GESTOR):
        sv.sale_service.attest_legacy_balance(sale.id, amount="100", origin="CASH", reason="Extrato")
        dlg = SalePaymentsDialog(sv.sale_service, view._selected_sale())
        assert dlg.btn_attest.isHidden() and not dlg.btn_attest.isEnabled()
        assert dlg.table.item(0, 2).text() == "Saldo atestado"
        dlg.close()
    view.close()


# --- entrada pela sincronização -------------------------------------------------------------------


def _remote(**changes):
    payload = {
        "id": PAYMENT_ID, "sale_id": SALE_ID, "amount": "500.00", "payment_date": "2026-12-17",
        "payment_method": "OUTRO", "kind": "ATTESTED", "financial_transaction_id": None,
        "recorded_by": "gestor.posto", "notes": "Origem: Comprovantes. Motivo: recibos", "version": 1,
        "deleted_at": None, "created_at": "2026-12-17T12:00:00+00:00", "updated_at": "2026-12-17T12:00:00+00:00",
    }
    return project_sync_payload("SalePayment", payload | changes)


def test_remote_attestation_needs_reason_and_no_cash_link():
    _validate_projected_domain_invariants("SalePayment", _remote())
    for bad in ({"notes": None}, {"notes": "  "}, {"financial_transaction_id": PAYMENT_ID}):
        with pytest.raises(ValidationError):
            _validate_projected_domain_invariants("SalePayment", _remote(**bad))
