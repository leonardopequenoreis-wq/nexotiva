# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import event

from coopera.application.dtos import TransactionCreateDTO
from coopera.domain.value_objects import TransactionType


def test_management_reconciles_chart_details_and_previous_period(finance_service, test_engine):
    from coopera.application.management_service import ManagementService

    # Comparação com o mesmo período do ano anterior (decisão do Inc 151): fevereiro de 2026 compara
    # com fevereiro de 2025; 31/01/2026 (véspera do período) não entra mais.
    for day, amount, kind in (
        (date(2025, 2, 10), "70.00", TransactionType.ENTRADA),
        (date(2026, 1, 31), "55.00", TransactionType.ENTRADA),
        (date(2026, 2, 1), "100.01", TransactionType.ENTRADA),
        (date(2026, 2, 28), "40.01", TransactionType.SAIDA),
    ):
        finance_service.record_transaction(
            TransactionCreateDTO(
                transaction_date=day,
                description="Operação gerencial",
                amount=amount,
                transaction_type=kind,
            )
        )
    queries = []

    def count(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    event.listen(test_engine, "before_cursor_execute", count)
    try:
        result = ManagementService().analyze(date(2026, 2, 1), date(2026, 2, 28))
    finally:
        event.remove(test_engine, "before_cursor_execute", count)
    assert result.income == Decimal("100.01")
    assert result.expenses == Decimal("40.01")
    assert result.net_cash == Decimal("60.00")
    assert result.previous_income == Decimal("70.00")
    assert (result.previous_start, result.previous_end) == (date(2025, 2, 1), date(2025, 2, 28))
    assert sum(point.income for point in result.months) == result.income
    assert sum(row.amount for row in result.entries if row.kind == "ENTRADA") == result.income
    assert len(queries) <= 5  # 23/12/2026: +1 consulta fixa, que separa os estornos
    assert len(result.entries) == 2


def test_management_rejects_invalid_period(test_engine):
    from coopera.application.management_service import ManagementService
    from coopera.domain.exceptions import ValidationError

    with pytest.raises(ValidationError):
        ManagementService().analyze(date(2026, 2, 1), date(2026, 1, 1))


def test_management_navigation_and_chart_empty_state(test_engine):
    from PySide6.QtWidgets import QApplication

    from coopera.presentation.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.resize(980, 620)
        window.sidebar.buttons["management"].click()
        app.processEvents()
        view = window.view_management
        assert window.stack.currentWidget() is view
        assert view.chart.accessibleName()
        assert view.details.rowCount() == 0
        assert not view.grab().isNull()
        window.sidebar.buttons["planning"].click()
        assert window.stack.currentWidget() is window.view_planning
    finally:
        window.close()


@pytest.mark.parametrize(("width", "height"), [(980, 620), (1280, 720), (1440, 900)])
def test_professional_views_render_and_have_named_inputs(test_engine, width, height):
    from PySide6.QtWidgets import QApplication, QComboBox, QDateEdit, QLineEdit, QSpinBox

    from coopera.presentation.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.resize(width, height)
    window.show()
    try:
        for key in ("management", "planning"):
            window.sidebar.buttons[key].click()
            app.processEvents()
            view = window.stack.currentWidget()
            for field in (
                view.findChildren(QLineEdit)
                + view.findChildren(QComboBox)
                + view.findChildren(QDateEdit)
                + view.findChildren(QSpinBox)
            ):
                # Editors owned by spin/date widgets inherit the parent's accessible name.
                if isinstance(field.parent(), (QDateEdit, QSpinBox)):
                    continue
                assert field.accessibleName()
            assert not view.grab().isNull()
        window.view_planning.calculate.click()
        assert window.view_planning.results.rowCount() == 7
        window.view_planning.pin.click()
        window.view_planning.fields["unit_price"].setText("12,00")
        assert not window.view_planning.export_button.isEnabled()
        window.view_planning.calculate.click()
        assert (
            window.view_planning.results.item(0, 1).text()
            != window.view_planning.results.item(0, 2).text()
        )
    finally:
        window.close()


def test_chart_drilldown_keyboard_and_search_use_same_records(finance_service, test_engine):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from coopera.application.management_service import ManagementService
    from coopera.presentation.views.management_view import ManagementView

    for month in (1, 2):
        finance_service.record_transaction(
            TransactionCreateDTO(
                transaction_date=date(2026, month, 10),
                description=f"Serviço {month}",
                amount="120.00",
                transaction_type=TransactionType.ENTRADA,
            )
        )
    app = QApplication.instance() or QApplication([])
    view = ManagementView(ManagementService())
    try:
        view.start.setDate(date(2026, 1, 1))
        view.end.setDate(date(2026, 2, 28))
        view.refresh()
        assert view.details.rowCount() == 2
        QTest.keyClick(view.chart, Qt.Key.Key_End)
        assert view.details.rowCount() == 1
        assert view.details.item(0, 1).text() == "Serviço 2"
        view.clear_month.click()
        view.search.setText("Serviço 1")
        app.processEvents()
        assert view.details.rowCount() == 1
        assert view.details.item(0, 1).text() == "Serviço 1"
        view.start.setDate(date(2027, 1, 1))
        view.refresh()
        assert view.report is None
        assert view.details.rowCount() == 0
        assert not view.chart.points
    finally:
        view.close()


def test_management_and_planning_enforce_permissions(test_engine):
    from dataclasses import replace

    from coopera.application.management_service import ManagementService
    from coopera.application.planning_service import PlanningService
    from coopera.application.session_context import SessionContext
    from coopera.domain.exceptions import PermissionDeniedError
    from coopera.domain.planning import PlanningInput
    from coopera.domain.value_objects import UserRole

    current = SessionContext.get_current_user()
    SessionContext.set_current_user(replace(current, role=UserRole.TECNICO))
    with pytest.raises(PermissionDeniedError):
        ManagementService().analyze(date(2026, 1, 1), date(2026, 1, 31))
    with pytest.raises(PermissionDeniedError):
        PlanningService().calculate(PlanningInput())


def test_professional_exports_preserve_values_and_assumptions(finance_service, tmp_path):
    from openpyxl import load_workbook

    from coopera.application.management_service import ManagementService

    finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date(2026, 2, 1),
            description="=Comprovante",
            amount="10.01",
            transaction_type=TransactionType.ENTRADA,
        )
    )
    report = tmp_path / "management.xlsx"
    ManagementService().export(date(2026, 2, 1), date(2026, 2, 28), report)
    workbook = load_workbook(report)
    try:
        assert len(workbook.sheetnames) == 5
        assert not any(cell.data_type == "f" for row in workbook["Lançamentos"] for cell in row)
    finally:
        workbook.close()


def test_scenarios_are_cleared_on_login_but_preserved_on_navigation(test_engine):
    from PySide6.QtWidgets import QApplication

    from coopera.application.session_context import SessionContext
    from coopera.presentation.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        view = window.view_planning
        window.sidebar.buttons["planning"].click()
        view.fields["fixed_cost"].setText("98765,43")
        view.calculate.click()
        view.pin.click()
        window.sidebar.buttons["management"].click()
        window.sidebar.buttons["planning"].click()
        assert view.saved is not None
        window.set_authenticated_operator(SessionContext.get_current_user())
        app.processEvents()
        assert view.fields["fixed_cost"].text() == "200,00"
        assert view.saved is None
        assert view.current is None
    finally:
        window.close()


def test_management_pagination_250_251_and_changed_period_disables_export(test_engine, db_session):
    from uuid import uuid4

    from PySide6.QtWidgets import QApplication

    from coopera.application.management_service import ManagementService
    from coopera.infrastructure.database.models import FinancialTransactionModel
    from coopera.presentation.views.management_view import ManagementView

    db_session.add_all(
        [
            FinancialTransactionModel(
                id=str(uuid4()),
                transaction_date=date(2026, 2, 1),
                description=f"Registro {i}",
                amount=Decimal("1.01"),
                transaction_type="ENTRADA",
            )
            for i in range(251)
        ]
    )
    db_session.commit()
    app = QApplication.instance() or QApplication([])
    view = ManagementView(ManagementService())
    try:
        view.start.setDate(date(2026, 2, 1))
        view.end.setDate(date(2026, 2, 28))
        view.refresh()
        assert view.details.rowCount() == 250
        view.next_page.click()
        assert view.details.rowCount() == 1
        view.previous_page.click()
        assert view.details.rowCount() == 250
        view._select_month("2026-02")
        assert view.chart.selected == 0
        view.clear_month.click()
        assert view.chart.selected == -1
        view.start.setDate(date(2026, 2, 2))
        app.processEvents()
        assert not view.export_button.isEnabled()
    finally:
        view.close()


def test_management_does_not_mix_sales_with_cash_or_count_cancelled_sales(test_engine, db_session):
    from uuid import uuid4

    from coopera.application.management_service import ManagementService
    from coopera.domain.entities import Buyer, Product, Sale, SaleItem
    from coopera.domain.value_objects import SaleStatus
    from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
    from coopera.infrastructure.repositories.product_repo import ProductRepository
    from coopera.infrastructure.repositories.sale_repo import SaleRepository

    buyer = BuyerRepository(session=db_session).add(Buyer(name="Comprador institucional"))
    product = ProductRepository(session=db_session).add(
        Product(name="Produto teste", default_unit="kg")
    )
    repo = SaleRepository(session=db_session)
    for status, price in ((SaleStatus.CONFIRMED, "100.01"), (SaleStatus.CANCELLED, "200.00")):
        sale = Sale(
            buyer_id=buyer.id,
            sale_date=date(2026, 2, 1),
            status=status,
            total_amount=Decimal(price),
        )
        item = SaleItem(
            id=str(uuid4()),
            sale_id=sale.id,
            product_id=product.id,
            quantity=Decimal("1.000"),
            unit="kg",
            unit_price=Decimal(price),
            subtotal=Decimal(price),
        )
        repo.add_with_items(sale, [item])
    report = ManagementService().analyze(date(2026, 2, 1), date(2026, 2, 28))
    assert report.sales == Decimal("100.01")
    assert report.income == 0
    assert report.sold_products[0].amount == report.sales
    assert report.sales_reconciliation_gap == 0


def test_planning_export_contains_unit_and_assumptions(test_engine, tmp_path):
    from openpyxl import load_workbook

    from coopera.application.planning_service import PlanningService
    from coopera.domain.planning import PlanningInput

    scenario = tmp_path / "scenario.xlsx"
    PlanningService().export(PlanningInput(quantity=Decimal("100.000")), scenario, unit="L")
    workbook = load_workbook(scenario)
    try:
        assert len(workbook.sheetnames) == 3
        assert any(cell.value == "L" for row in workbook["Premissas"] for cell in row)
    finally:
        workbook.close()
