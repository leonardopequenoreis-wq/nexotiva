# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Varredura de código, rodada 8, etapa 4: conferência do extrato e telas que não enganam."""

import os
from datetime import date

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QTabWidget  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from coopera.application.bank_reconciliation_service import BankReconciliationService  # noqa: E402
from coopera.application.books_check_service import BooksCheckService  # noqa: E402
from coopera.application.bootstrap import build_application_services  # noqa: E402
from coopera.application.dtos import (  # noqa: E402
    AuditLogFilterDTO,
    BuyerCreateDTO,
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    TransactionCreateDTO,
)
from coopera.domain.value_objects import (  # noqa: E402
    BuyerType,
    MovementType,
    TitleOriginType,
    TitleType,
    TransactionType,
)
from coopera.presentation.dialogs import buyers_dialog, legacy_unit_dialog  # noqa: E402
from coopera.presentation.dialogs.inventory_dialog import InventoryDialog  # noqa: E402

TODAY = date.today()


@pytest.fixture(autouse=True)
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def notices(monkeypatch):
    shown = []
    for kind in ("warning", "critical", "information"):
        monkeypatch.setattr(QMessageBox, kind, lambda *args, _kind=kind, **_kw: shown.append((_kind, args[-1])))
    return shown


# ---------- E8B-06 ----------
def _bank_problems():
    return next(item for item in BooksCheckService().run().items if item.name == "Extrato do banco conciliado").problems


@pytest.mark.parametrize(
    "damage",
    ["UPDATE bank_statement_entries SET direction='CREDIT'", "UPDATE financial_transactions SET transaction_type='ENTRADA'"],
)
def test_books_check_accuses_a_match_in_the_opposite_direction(db_session, finance_service, damage):
    payment = finance_service.record_transaction(TransactionCreateDTO(TODAY, "Diesel", "100,00", TransactionType.SAIDA))
    service = BankReconciliationService()
    service.import_statement(f"Data;Valor;Tipo\n{TODAY};100,00;Débito\n", source_format="CSV")
    service.reconcile_entry(service.list_entries()[0].id, transaction_id=payment.id)
    assert not _bank_problems()
    db_session.execute(text(damage))
    db_session.commit()
    [problem] = _bank_problems()
    assert "contrário" in problem and "Desvincular" in problem


@pytest.mark.parametrize(("kind", "side"), [(TitleType.PAYABLE, "Débito"), (TitleType.RECEIVABLE, "Crédito")])
def test_books_check_accepts_and_accuses_title_settlements(db_session, kind, side):
    services = build_application_services()
    member = services.member_service.create_member(MemberCreateDTO(name="Pessoa Fictícia", cpf="529.982.247-25"))
    [title] = services.title_service.create_title(FinancialTitleCreateDTO(
        title_type=kind, issue_date=TODAY, first_due_date=TODAY, total_amount="50,00",
        origin_type=TitleOriginType.MANUAL, description="Adiantamento", member_id=member.id,
    ))
    settlement = services.title_service.settle_title(FinancialTitleSettlementCreateDTO(title.id, "b", TODAY, "50,00"))
    bank = services.bank_reconciliation_service
    bank.import_statement(f"Data;Valor;Tipo\n{TODAY};50,00;{side}\n", source_format="CSV")
    bank.reconcile_entry(bank.list_entries()[0].id, settlement_id=settlement.id)
    assert not _bank_problems()
    db_session.execute(text(
        "UPDATE financial_titles SET title_type = CASE title_type WHEN 'PAYABLE' THEN 'RECEIVABLE' ELSE 'PAYABLE' END"
    ))
    db_session.commit()
    assert len(_bank_problems()) == 1


# ---------- E8B-08 ----------
def test_no_screen_keeps_an_old_number_when_it_cannot_read(db_session, monkeypatch):
    """Todas as telas da janela principal: lida uma vez, a segunda leitura falha."""
    from coopera.application.session_context import SessionContext
    from coopera.presentation.components.screen_feedback import reads_screen
    from coopera.presentation.components.stat_card import StatCard
    from coopera.presentation.main_window import MainWindow

    services = build_application_services()
    product = services.product_service.create_product(ProductCreateDTO(name="Cacau"))
    services.inventory_service.register_movement(
        InventoryMovementCreateDTO(product.id, MovementType.ENTRY_INVENTORY_ADJUSTMENT, "500", "kg")
    )
    services.finance_service.record_transaction(TransactionCreateDTO(TODAY, "Diesel", "77,00", TransactionType.SAIDA))
    services.bank_reconciliation_service.import_statement(f"Data;Valor;Tipo\n{TODAY};50,00;Crédito\n", source_format="CSV")
    window = MainWindow(services=services)
    try:
        for tabs in window.findChildren(QTabWidget):
            for index in range(tabs.count()):
                tabs.setCurrentIndex(index)
        guarded = reads_screen(lambda _view: None).__code__  # toda tela que se protege, com ou sem clear_unread
        views = [
            view for view in window.findChildren(object)
            if getattr(getattr(type(view), "refresh", None), "__code__", None) is guarded and not isinstance(view, StatCard)
        ]
        before = {}
        for view in views:
            assert view.refresh() is not False, type(view).__name__
            before[view] = [(label, label.text()) for label in view.findChildren(QLabel) if any(c.isdigit() for c in label.text())]

        def fail(*_args, **_kwargs):
            raise OSError("leitura fictícia")

        monkeypatch.setattr(SessionContext, "validate_session", staticmethod(lambda *_a, **_k: None), raising=False)
        for name in ("execute", "scalars", "scalar", "get"):
            monkeypatch.setattr(Session, name, fail)
        old = [
            f"{type(view).__name__}: {shown[:90]}"
            for view in views if view.refresh() is False
            for label, shown in before[view] if label.text() == shown and not label.isHidden()
        ]
        monkeypatch.undo()
        explanations = (  # textos fixos, sem número lido do banco
            "ContributionPolicyPanel: Sem percentual", "EconomicView: • MB% = ", "ContractsSupplyPanel: Balanço de Oferta",
            "ReportsView: Conjunto de dados", "ReportsView: Demonstrativo A4", "ReportsView: Emita demonstrativos",
        )
        old = {line for line in old if not line.startswith(explanations)}
        assert len(views) >= 15 and not old, sorted(old)
    finally:
        monkeypatch.undo()
        window.deleteLater()


# ---------- compradores e unidade antiga ----------
def _fail(*_args, **_kwargs):
    raise OSError("leitura fictícia")


def test_saved_buyer_is_announced_even_if_the_list_cannot_be_read(buyer_service, monkeypatch, notices):
    dialog = buyers_dialog.BuyersDialog(buyer_service)
    monkeypatch.setattr(buyers_dialog.BuyerDialog, "exec", lambda _self: 1)
    monkeypatch.setattr(buyers_dialog.BuyerDialog, "get_create_dto", lambda _self: BuyerCreateDTO("Mercado", BuyerType.MERCADO))
    with monkeypatch.context() as broken:
        broken.setattr(buyer_service, "list_buyers", _fail)
        dialog._new()
    assert [buyer.name for buyer in buyer_service.list_buyers()] == ["Mercado"]
    assert len(notices) == 1 and "não lance de novo" in notices[0][1].lower(), notices
    dialog.deleteLater()


def test_bringing_a_buyer_back_is_recorded_as_such(buyer_service, audit_service):
    buyer = buyer_service.create_buyer(BuyerCreateDTO("Mercado", BuyerType.MERCADO, phone="(91) 90000-0000"))
    buyer_service.deactivate_buyer(buyer.id)
    dialog = buyers_dialog.BuyersDialog(buyer_service)
    dialog.table.selectRow(0)
    dialog._toggle()
    dialog.deleteLater()
    [saved] = buyer_service.list_buyers()
    assert saved.is_active and saved.phone == buyer.phone
    actions = [log.action.value for log in audit_service.query_logs(AuditLogFilterDTO()) if log.entity_id == buyer.id]
    assert actions[0] == "ACTIVATE", actions


def test_legacy_unit_screen_does_not_keep_a_list_it_could_not_read(db_session, inventory_service, monkeypatch, notices):
    product = build_application_services().product_service.create_product(ProductCreateDTO(name="Cacau"))
    move = inventory_service.register_movement(
        InventoryMovementCreateDTO(product.id, MovementType.ENTRY_INVENTORY_ADJUSTMENT, "5", "kg")
    )
    db_session.execute(text("UPDATE inventory_movements SET unit=NULL WHERE id=:i"), {"i": move.id})
    db_session.commit()
    dialog = legacy_unit_dialog.LegacyUnitDialog(inventory_service)
    dialog.table.selectRow(0)
    dialog.unit.setCurrentIndex(dialog.unit.findData("kg"))
    dialog.evidence.setText("Conferido no caderno")
    dialog.confirmed.setChecked(True)
    with monkeypatch.context() as broken:
        broken.setattr(inventory_service, "legacy_unit_report", _fail)
        dialog._apply()
    assert dialog.regularized == 1 and dialog.table.rowCount() == 0 and not dialog.apply_button.isEnabled()
    assert notices[-1][0] == "warning"
    dialog.deleteLater()


# ---------- J-E18 ----------
def test_enter_in_the_quantity_does_not_record_a_loss_nobody_chose(product_service, notices, qt_app):
    dialog = InventoryDialog(product_service.list_products())
    dialog.show()
    dialog.qty_input.setFocus()
    dialog.qty_input.setText("5")
    QTest.keyClick(dialog.qty_input, Qt.Key.Key_Return)
    assert dialog.isVisible() and "tipo de operação" in notices[0][1]
    dialog.type_combo.setCurrentIndex(dialog.type_combo.findData(MovementType.EXIT_LOSS))
    dialog._on_save()
    assert dialog.result() == InventoryDialog.DialogCode.Accepted
    assert dialog.get_create_dto().movement_type is MovementType.EXIT_LOSS
    dialog.deleteLater()
