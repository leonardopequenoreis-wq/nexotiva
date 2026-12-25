# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Conferir Números: base certa passa, e cada estrago é apontado (etapa 6, 22/12/2026)."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication
from sqlalchemy import text

from coopera.application.books_check_service import BooksCheckService
from coopera.application.dtos import (
    FinancialTitleSettlementCreateDTO,
    PriceFixationCreateDTO,
    SaleDeliveryCreateDTO,
    StockReservationCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import RejectionDestination, SaleDeliveryType, UserRole
from coopera.presentation.dialogs.books_check_dialog import BooksCheckDialog
from coopera.presentation.views.audit_view import AuditLogView
from tests.integration.test_numbers_on_paper_r6 import _Coop

D = Decimal
TODAY = date.today()


@pytest.fixture
def coop(db_session):
    """Um pouco de tudo: venda paga e estornada, venda cancelada com descarte, preço fixado e pago em parte."""
    app = QApplication.instance() or QApplication([])
    coop = _Coop()
    svcs, product = coop.svcs, coop.product("Cacau")
    coop.deliver(product, "100")
    release = coop.release(product, "80")
    sale = coop.sell(product, "10", "3.33")
    svcs.sale_service.register_sale_payment(sale.id, payment_date=TODAY, received_amount=D("20"))
    svcs.sale_service.register_sale_payment(sale.id, payment_date=TODAY, received_amount=D("13.30"))
    payment = svcs.sale_service.get_payment_ledger(sale.id).entries[0]
    svcs.sale_service.reverse_sale_payment(payment.id, reason="Cheque devolvido")

    lost = coop.sell(product, "30", "5")
    deliveries = svcs.sale_delivery_service

    def event(kind, quantity, accepted=None):
        return deliveries.record_event(
            SaleDeliveryCreateDTO(
                command_id=str(uuid4()), sale_id=lost.id, sale_item_id=lost.items[0].id, delivery_type=kind,
                quantity=D(quantity), delivery_date=TODAY, accepted_quantity=accepted,
            )
        )

    event(SaleDeliveryType.RETURN, "12")
    again = event(SaleDeliveryType.DELIVERY, "12", D("5"))
    for where, quantity in ((RejectionDestination.LOSS_OR_DISCARD, "3"), (RejectionDestination.RETURNED_TO_STOCK, "4")):
        deliveries.register_rejection_destination(
            command_id=str(uuid4()), delivery_id=again.id, destination=where, quantity=D(quantity), destination_date=TODAY,
        )
    svcs.sale_service.cancel_sale(lost.id)

    fixation = svcs.price_fixation_service.create_fixation(
        PriceFixationCreateDTO(
            command_id=str(uuid4()), member_id=coop.member, product_id=product, fixation_date=TODAY,
            fixed_quantity=D("7.5"), unit_price=D("3.33"), custody_authorization_id=release.id,
        )
    )
    svcs.title_service.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=fixation.payable_title_id, command_id=str(uuid4()), settlement_date=TODAY, amount=D("10")
        )
    )
    svcs.stock_reservation_service.create_reservation(
        StockReservationCreateDTO(command_id=str(uuid4()), product_id=product, quantity=D("5"))
    )
    svcs.bank_reconciliation_service.import_statement(
        f"data;descricao;valor\n{TODAY:%d/%m/%Y};PIX;13,30\n", source_format="CSV"
    )
    [entry] = svcs.bank_reconciliation_service.list_entries()
    [match] = svcs.bank_reconciliation_service.suggest_matches(entry.id)
    svcs.bank_reconciliation_service.reconcile_entry(entry.id, transaction_id=match.target_id)
    yield coop
    app.processEvents()


def test_a_correct_base_passes_every_check(coop):
    result = BooksCheckService().run()
    assert result.problems == 0, result.as_text()
    assert {item.name for item in result.items if item.checked == 0} == {
        "Origem do produto vendido", "Entregas de venda em mais de uma estação", "Contribuições dos cooperados"  # em test_books_check_r7
    }


@pytest.mark.parametrize(
    ("damage", "said"),
    [
        ("UPDATE sales SET total_amount = 99 WHERE status = 'CONFIRMED'", "os itens somam R$ 33,30"),
        ("UPDATE sale_items SET unit_price = 4 WHERE subtotal = 33.3", "quantidade × preço dá R$ 40,00"),
        ("UPDATE financial_transactions SET amount = 200 WHERE amount = 20 AND transaction_type = 'ENTRADA'", "o caixa tem R$ 200,00"),
        ("UPDATE financial_transactions SET deleted_at = created_at WHERE amount = 10", "sem o lançamento correspondente"),
        ("UPDATE financial_titles SET settled_amount = 0", "as baixas somam R$ 10,00"),
        ("UPDATE financial_titles SET status = 'SETTLED'", "a situação gravada não corresponde"),
        ("UPDATE price_fixations SET status = 'CANCELLED'", "o título de R$ 24,98 continua"),
        ("UPDATE inventory_movements SET quantity = 30 WHERE reference_type = 'SALE_REVERSAL'", "a mais. Confira com uma Contagem"),
        ("UPDATE stock_reservations SET quantity = 999", "reservado 999,0 kg"),
        ("UPDATE inventory_movements SET quantity = 1 WHERE custody_regime = 'OWN' AND quantity = 80", "estoque próprio negativo"),
        ("UPDATE inventory_movements SET quantity = 1 WHERE reference_type = 'SALE_RETURN'", "sem o movimento de estoque"),
        ("UPDATE receivings SET accepted_quantity = 90", "os cooperados somam 10,0 kg"),
        ("UPDATE bank_statement_entries SET amount = 13.31", "está conciliado com R$ 13,30"),
        ("UPDATE financial_transactions SET deleted_at = created_at WHERE amount = 13.3", "conciliado com dinheiro estornado"),
        ("UPDATE sales SET total_amount = 33.305 WHERE status = 'CONFIRMED'", "Valor gravado fora do padrão"),
    ],
)
def test_each_kind_of_damage_is_pointed_out(coop, db_session, damage, said):
    db_session.execute(text(damage))
    db_session.commit()
    result = BooksCheckService().run()
    assert result.problems > 0
    assert said in result.as_text()


def test_nothing_recorded_is_not_reported_as_checked(db_session):
    text_shown = BooksCheckService().run().as_text()
    assert "Total das vendas: sem registros" in text_shown
    assert "confere" not in text_shown


def test_only_who_sees_everything_can_check(coop):
    for role in (UserRole.CONSULTA, UserRole.TECNICO, UserRole.FINANCEIRO):
        SessionContext.set_current_user(UserDTO(id=str(uuid4()), username="sem.acesso", full_name="S", role=role))
        with pytest.raises(CooperaDomainError):
            BooksCheckService().run()


def test_audit_screen_shows_the_result(coop, monkeypatch):
    shown = []
    monkeypatch.setattr(BooksCheckDialog, "exec", lambda self: shown.append(self))
    view = AuditLogView(coop.svcs.audit_service)
    view._check_books()
    (dialog,) = shown
    assert dialog.lbl_result.text().startswith("Tudo confere")
    assert "Custódia por cooperado: confere" in dialog.text.toPlainText()
