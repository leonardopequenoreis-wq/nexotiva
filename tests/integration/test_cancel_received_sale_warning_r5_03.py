"""R5-03 (rodada 5 de auditoria, 21/12/2026): cancelar venda já recebida avisa o valor.

Pela decisão A2 (Inc 219), a venda com baixa ativa pode ser cancelada e fica "Conferir" até um
Gestor ou Administrador estornar. A confirmação falava só do estoque: o Financeiro cancelava sem
saber que o valor continuava no caixa. Agora ela mostra o valor recebido.
"""

import os
from decimal import Decimal

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.domain.exceptions import CooperaDomainError
from coopera.presentation.views import sales_view
from coopera.presentation.views.sales_view import SalesView, cancel_confirmation_text


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_text_without_payment_talks_only_about_stock():
    text = cancel_confirmation_text(Decimal("0.00"))
    assert "estoque" in text
    assert "caixa" not in text


def test_text_with_payment_shows_amount_and_who_reverses():
    text = cancel_confirmation_text(Decimal("300.00"))
    assert "R$ 300,00" in text
    assert "continua no caixa" in text
    assert '"Conferir"' in text
    assert "Gestor ou Administrador" in text


def test_text_when_amount_is_unknown_still_warns():
    text = cancel_confirmation_text(None)
    assert "continua no caixa" in text


class _FakeSaleService:
    def __init__(self, progress=None, error=None):
        self.progress = progress
        self.error = error
        self.cancelled: list[str] = []

    def get_sale_payment_progress(self, sale_id):
        if self.error is not None:
            raise self.error
        return self.progress

    def cancel_sale(self, sale_id):
        self.cancelled.append(sale_id)


class _FakeView:
    def __init__(self, service):
        self.sale_service = service


@pytest.mark.parametrize(
    ("service", "expected"),
    [
        (_FakeSaleService(progress=(Decimal("300.00"), Decimal("200.00"), 1)), "R$ 300,00"),
        (_FakeSaleService(error=CooperaDomainError("sem acesso")), "Se esta venda já tiver"),
    ],
)
def test_cancel_dialog_shows_received_amount(qapp, monkeypatch, service, expected):
    shown: list[str] = []

    def fake_question(parent, title, text, *args):
        shown.append(text)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(sales_view.SessionContext, "has_permission", lambda _perm: True)
    monkeypatch.setattr(sales_view.QMessageBox, "question", fake_question)
    SalesView._cancel_sale(_FakeView(service), "venda-1")
    assert len(shown) == 1
    assert expected in shown[0]
    assert service.cancelled == []  # respondeu "Não": nada é cancelado
