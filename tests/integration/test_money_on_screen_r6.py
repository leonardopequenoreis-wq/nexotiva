# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Dinheiro como a pessoa vê: arredondamento, atraso, venda sem valor e recebimento repetido.

D03 (aviso), D16, D18, D19 e D20, 22/12/2026.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QLineEdit, QMessageBox

from coopera.application.dtos import SaleCreateDTO, SaleItemCreateDTO
from coopera.application.report_service import ReportService
from coopera.domain.value_objects import PaymentMethod, SaleDeliveryType
from coopera.utils.formatting import format_currency, format_quantity
from tests.integration.test_numbers_on_paper_r6 import _Coop, _Renderer

D = Decimal
TODAY = date.today()


class _Screens(_Coop):
    def sale(self, quantity="10", price="10", days_ago=0):
        product = self.product(f"Produto {quantity} {price} {days_ago}")
        self.deliver(product, quantity)
        self.release(product, quantity)
        return self.svcs.sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=self.buyer, sale_date=TODAY - timedelta(days=days_ago),
                items=[SaleItemCreateDTO(product_id=product, quantity=D(quantity), unit_price=D(price), unit="kg")],
            ),
            allow_negative_stock=True,
        )

    def sales_view(self):
        from coopera.presentation.views.sales_view import SalesView

        view = SalesView(self.svcs.sale_service, self.svcs.buyer_service, self.svcs.product_service)
        view.refresh()
        return view


@pytest.fixture
def coop(db_session):
    app = QApplication.instance() or QApplication([])
    yield _Screens()
    app.processEvents()


# --- D18 ---
def test_half_cent_goes_up_everywhere(coop, tmp_path):
    assert [format_currency(D(v)) for v in ("2.345", "2.355", "-2.345", "1234.565")] == [
        "R$ 2,35", "R$ 2,36", "R$ -2,35", "R$ 1.234,57"
    ]
    assert format_quantity(D("1.0005")) == "1,001"

    product = coop.product("Cacau")
    coop.harvest(product, "1000")
    coop.cost(product, "2345")
    shown = coop.indicator(product).formatted_cup
    renderer = _Renderer()
    ReportService(pdf_renderer=renderer).generate_economic_indicators_pdf(None, None, tmp_path / "i.pdf")
    assert shown == "R$ 2,3450/kg" and shown in renderer.text

    average = coop.svcs.economic_service._calc_avg_sale_price
    assert average(product, D("0.0001"), D("2")) == D("0.0001")


# --- D19 e D20 ---
def test_dashboard_counts_late_sales_after_thirty_days_and_skips_free_ones(coop):
    from coopera.presentation.views.dashboard_view import DashboardView

    coop.sale("1", "7", days_ago=30)
    late = coop.sale("2", "7", days_ago=31)
    free = coop.sale("0.001", "1", days_ago=60)
    assert free.total_amount == D(0)
    metrics = coop.svcs.dashboard_service.get_metrics()
    assert {a.total_amount: a.is_overdue for a in metrics.receivable_alerts} == {D(7): False, D(14): True}
    assert metrics.overdue_receivables_count == 1
    assert next(a for a in metrics.receivable_alerts if a.is_overdue).sale_id == late.id
    view = DashboardView(coop.svcs.dashboard_service)
    view.refresh()
    text = " ".join(w.text() + w.toolTip() for w in view.findChildren(QLabel))
    assert "2 vendas em aberto totalizando R$ 21,00 (1 em atraso há mais de 30 dias)" in text


def test_free_sale_is_not_listed_as_receivable(coop):
    free, normal = coop.sale("0.001", "1"), coop.sale()
    view = coop.sales_view()
    combo = view.payment_filter_combo
    combo.setCurrentIndex(combo.findData("receivable"))
    assert [s.id for s in view.current_sales] == [normal.id]
    assert coop.svcs.sale_service.cancel_sale(free.id).total_amount == D(0)


# --- D16 ---
def test_repeated_payment_asks_before_saving(coop, monkeypatch):
    sale = coop.sale()
    service = coop.svcs.sale_service
    view = coop.sales_view()
    view.table.selectRow(0)
    asked, accepted, answers = [], [], []

    def fill(dialog):
        if not accepted:
            return QDialog.DialogCode.Rejected
        field = next(w for w in dialog.findChildren(QLineEdit) if w.accessibleName() == "Valor recebido em reais")
        field.setText(accepted.pop())
        return QDialog.DialogCode.Accepted

    def ask(_parent, _title, text, *_args):
        asked.append(text)
        return answers.pop()

    monkeypatch.setattr(QDialog, "exec", fill)
    monkeypatch.setattr(QMessageBox, "question", ask)
    monkeypatch.setattr(QMessageBox, "information", lambda *a: None)

    def receive(amount, answer=None):
        accepted.append(amount)
        answers[:] = [answer] if answer else []
        view.table.selectRow(0)
        view._open_register_payment_dialog()
        return service.get_payment_ledger(sale.id).received_amount

    assert receive("20,00") == D(20)
    assert receive("15,00") == D(35) and asked == []  # valor diferente não pergunta
    assert receive("20,00", QMessageBox.StandardButton.No) == D(35)
    assert len(asked) == 1 and "R$ 20,00" in asked[0] and f"{TODAY:%d/%m/%Y}" in asked[0]
    assert receive("20,00", QMessageBox.StandardButton.Yes) == D(55)

    first = next(e for e in service.get_payment_ledger(sale.id).entries if e.amount == D(15))
    service.reverse_sale_payment(first.id, reason="Lançado errado")
    asked.clear()
    assert receive("15,00") == D(55) and asked == []  # o igual foi estornado
    assert PaymentMethod.TRANSFERENCIA.value in {e.payment_method for e in service.get_payment_ledger(sale.id).entries}


# --- D03: só o aviso; abater a dívida é decisão do dono ---
def test_return_dialog_says_that_the_debt_does_not_change(coop):
    from coopera.presentation.dialogs.sale_deliveries_dialog import SaleDeliveryEventDialog

    sale = coop.sale()
    seen = {}
    for kind in (SaleDeliveryType.RETURN, SaleDeliveryType.DELIVERY):
        dialog = SaleDeliveryEventDialog(coop.svcs.sale_delivery_service, sale, kind)
        dialog.show()
        seen[kind] = dialog.value_notice.isVisible()
        dialog.close()
    assert seen == {SaleDeliveryType.RETURN: True, SaleDeliveryType.DELIVERY: False}
    text = dialog.value_notice.text()
    assert "O valor da venda não muda" in text and "R$ 100,00" in text
    assert "a contribuição do cooperado cai na mesma proporção" in text  # D1, 23/12/2026
