# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Corrigir ou anular sobre a lista velha: a mudança de outra pessoa não pode sumir (23/12/2026)."""

import os
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal as D

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from coopera.application import dtos as d  # noqa: E402
from coopera.application.bootstrap import build_application_services  # noqa: E402
from coopera.domain.exceptions import StaleRecordError, ValidationError  # noqa: E402
from coopera.domain.value_objects import (  # noqa: E402
    AllocationMethod,
    CostCategory,
    TransactionType,
)
from coopera.infrastructure.database.models import (  # noqa: E402
    FinancialTransactionModel,
    ProductionCostModel,
    ProductionRecordModel,
)
from coopera.presentation.components import correction  # noqa: E402
from coopera.presentation.dialogs.cost_dialog import CostDialog  # noqa: E402
from coopera.presentation.dialogs.production_dialog import ProductionDialog  # noqa: E402
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog  # noqa: E402

DAY = date.today()
WHY = "Digitei errado"


class Case:
    """Um registro de R$ 100 (ou 100 kg), a lista que a pessoa abriu e a outra estação, que grava 80."""

    def __init__(self, kind, services, path):
        self.kind, self.s, self.path = kind, services, path
        product = services.product_service.create_product(d.ProductCreateDTO(name="Cacau"))
        member = services.member_service.create_member(d.MemberCreateDTO(name="Pessoa Fictícia", cpf="529.982.247-25"))
        if kind == "custo":
            self.table, self.column, self.dialog, self.model = "production_costs", "amount", CostDialog, ProductionCostModel
            services.cost_service.create_cost(d.ProductionCostCreateDTO(
                category=CostCategory.OTHER_DIRECT, allocation_method=AllocationMethod.DIRECT, description="Adubo",
                amount="100,00", cost_date=DAY, product_id=product.id,
            ))
        elif kind == "lançamento":
            self.table, self.column, self.dialog = "financial_transactions", "amount", TransactionDialog
            self.model = FinancialTransactionModel
            services.finance_service.record_transaction(d.TransactionCreateDTO(DAY, "Diesel", "100,00", TransactionType.SAIDA))
        else:
            self.table, self.column, self.dialog = "production_records", "quantity", ProductionDialog
            self.model = ProductionRecordModel
            services.production_service.record_production(d.ProductionRecordCreateDTO(
                production_date=DAY, member_id=member.id, product_id=product.id, quantity="100", unit="kg",
            ))

    def read(self):
        reader = {
            "custo": lambda: self.s.cost_service.list_costs(),
            "lançamento": lambda: self.s.finance_service.list_transactions(),
            "colheita": lambda: self.s.production_service.list_records(),
        }[self.kind]
        [shown] = reader()
        return shown

    def other_station(self, annul=False):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            if annul:
                conn.execute(  # noqa: S608 - nomes fixos
                    f"UPDATE {self.table} SET deleted_at = '2026-12-23 12:00:00.000000', version = version + 1"
                )
                return
            conn.execute(f"UPDATE {self.table} SET {self.column} = 80, version = version + 1")  # noqa: S608 - nomes fixos

    def stored(self):
        with closing(sqlite3.connect(self.path)) as conn:
            return conn.execute(f"SELECT {self.column}, notes, deleted_at FROM {self.table}").fetchone()  # noqa: S608

    def correct(self, shown, notes="Nota nova"):
        if self.kind == "custo":
            dto = d.ProductionCostUpdateDTO(
                shown.id, shown.category, shown.allocation_method, shown.description, shown.amount, shown.cost_date,
                product_id=shown.product_id, notes=notes,
            )
            return self.s.cost_service.update_cost(dto, reason=WHY, expected_version=shown.version)
        if self.kind == "lançamento":
            dto = d.TransactionCreateDTO(DAY, shown.description, shown.amount, shown.transaction_type, notes=notes)
            return self.s.finance_service.correct_transaction(shown.id, dto, reason=WHY, expected_version=shown.version)
        dto = d.ProductionRecordCreateDTO(
            production_date=DAY, member_id=shown.member_id, product_id=shown.product_id, quantity=shown.quantity,
            unit=shown.unit, notes=notes,
        )
        return self.s.production_service.correct_production(shown.id, dto, reason=WHY, expected_version=shown.version)

    def annul(self, shown):
        action = {
            "custo": self.s.cost_service.delete_cost, "lançamento": self.s.finance_service.annul_transaction,
            "colheita": self.s.production_service.annul_production,
        }[self.kind]
        action(shown.id, reason=WHY, expected_version=shown.version)


@pytest.fixture(params=["custo", "lançamento", "colheita"])
def case(request, test_engine, temp_db_path):
    QApplication.instance() or QApplication([])
    return Case(request.param, build_application_services(), temp_db_path)


@pytest.mark.parametrize("action", ["correct", "annul"])
def test_old_list_never_overwrites_what_someone_else_saved(case, action):
    shown = case.read()
    in_memory = {  # a sessão que ainda guarda o registro não pode responder pela versão velha
        name: repo.session.query(case.model).all()
        for name, repo in (
            ("custo", case.s.cost_service.cost_repo), ("lançamento", case.s.finance_service.finance_repo),
            ("colheita", case.s.production_service.production_repo),
        ) if name == case.kind
    }
    case.other_station()
    with pytest.raises(StaleRecordError, match="Nada foi gravado"):
        getattr(case, action)(shown)
    assert case.stored() == (80, None, None)
    assert in_memory
    fresh = case.read()  # com a lista atualizada, a mesma ação vale
    getattr(case, action)(fresh)
    value, notes, deleted = case.stored()
    assert value == 80 and (notes == "Nota nova" if action == "correct" else deleted is not None)


def test_the_same_person_corrects_twice_in_a_row(case):
    assert case.read().version == 1
    second = case.correct(case.read())
    assert second.version == 2
    assert case.correct(second, notes="Outra nota").version == 3
    with pytest.raises(ValidationError, match="Nada foi alterado"):
        case.correct(case.read(), notes="Outra nota")
    case.correct(case.read(), notes="Depois da recusa")  # a recusa solta a vez de gravar
    assert case.stored()[1] == "Depois da recusa"


def test_member_link_never_replaces_the_one_someone_else_chose(test_engine):
    services = build_application_services()
    finance = services.finance_service
    ana, bia = (services.member_service.create_member(d.MemberCreateDTO(name=n)).id for n in ("Ana Fictícia", "Bia Fictícia"))
    shown = finance.record_transaction(d.TransactionCreateDTO(DAY, "Doação", "10,00", TransactionType.ENTRADA))
    saved = finance.update_transaction_member(shown.id, ana, expected_version=shown.version)
    with pytest.raises(StaleRecordError, match="Nada foi gravado"):
        finance.update_transaction_member(shown.id, bia, expected_version=shown.version)
    assert finance.list_transactions()[0].member_id == ana
    assert finance.update_transaction_member(shown.id, bia, expected_version=saved.version).member_id == bia


def test_link_window_closes_and_the_list_shows_the_other_choice(test_engine, monkeypatch):
    from coopera.presentation.main_window import MainWindow
    from coopera.presentation.views import finance_view

    QApplication.instance() or QApplication([])
    services = build_application_services()
    ana, bia = (services.member_service.create_member(d.MemberCreateDTO(name=n)).id for n in ("Ana Fictícia", "Bia Fictícia"))
    shown = services.finance_service.record_transaction(d.TransactionCreateDTO(DAY, "Doação", "10,00", TransactionType.ENTRADA))
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **_kw: messages.append(args[-1]))
    window = MainWindow(services=services)
    view = window.view_finance

    def choose(dialog):
        services.finance_service.update_transaction_member(shown.id, ana)
        dialog.member_combo.setCurrentIndex(dialog.member_combo.findData(bia))
        dialog._on_save()
        return dialog.result()

    monkeypatch.setattr(finance_view.LinkTransactionMemberDialog, "exec", choose)
    try:
        view.refresh()
        view.table.setCurrentCell(0, 0)
        view.open_link_member_dialog()
        assert len(messages) == 1 and "foi alterado depois" in messages[0]
        assert [tx.member_id for tx in view.current_transactions] == [ana]
    finally:
        window.deleteLater()


@pytest.mark.parametrize("change", ["changed", "annulled"])
@pytest.mark.parametrize("action", ["correct", "annul"])
def test_screen_warns_once_and_shows_the_new_value(case, action, change, monkeypatch):
    from coopera.presentation.main_window import MainWindow

    messages, opened = [], []
    for kind in ("warning", "critical", "information"):
        monkeypatch.setattr(QMessageBox, kind, lambda *args, **_kw: messages.append(args[-1]))
    window = MainWindow(services=case.s)
    view, correct, annul = {
        "custo": lambda w: (w.view_costs, w.view_costs._edit_selected_cost, w.view_costs._annul_selected_cost),
        "lançamento": lambda w: (w.view_finance, w.view_finance.correct_selected, w.view_finance.annul_selected),
        "colheita": lambda w: (w.view_production, w.view_production.correct_selected, w.view_production.annul_selected),
    }[case.kind](window)

    def fill(dialog):
        opened.append(dialog)
        case.other_station(annul=change == "annulled")
        dialog.notes_input.setPlainText("Nota nova")
        dialog.reason_input.setText(WHY)
        (dialog._on_confirm if case.kind == "custo" else dialog._on_save)()
        return dialog.result()

    def ask(*_args, **_kwargs):
        opened.append(None)
        case.other_station(annul=change == "annulled")
        return WHY

    monkeypatch.setattr(case.dialog, "exec", fill)
    monkeypatch.setattr(correction, "ask_reason", ask)
    try:
        view.refresh()
        view.table.setCurrentCell(0, 0)
        (correct if action == "correct" else annul)()
        assert len(opened) == 1 and len(messages) == 1, messages
        if change == "annulled":
            assert "foi anulado ou retirado" in messages[0]
            assert case.stored()[:2] == (100, None) and view.table.rowCount() == 0
            return
        assert "foi alterado depois" in messages[0]
        assert case.stored() == (80, None, None)
        cells = [view.table.item(0, c).text() for c in range(view.table.columnCount()) if view.table.item(0, c)]
        assert any(text.startswith(("R$ 80", "- R$ 80", "-R$ 80", "80")) or "80,0" in text for text in cells), cells
        assert D(str(case.stored()[0])) == 80
    finally:
        window.deleteLater()
