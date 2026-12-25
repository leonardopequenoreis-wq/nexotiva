# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""R5-03 (rodada 5 de auditoria) e decisão D1 (21/12/2026): venda já recebida só é cancelada
depois do estorno.

O serviço recusa o cancelamento enquanto houver baixa ativa (ver test_inc219_decisoes_a1_a4). A
tela, quando já sabe o valor recebido, nem abre a confirmação: mostra o aviso de bloqueio com o
valor e quem estorna. Sem o valor, a confirmação avisa que o cancelamento pode ser recusado.
"""

import os
from decimal import Decimal

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.domain.exceptions import CooperaDomainError
from coopera.presentation.views import sales_view
from coopera.presentation.views.sales_view import (
    SalesView,
    cancel_blocked_text,
    cancel_confirmation_text,
)


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_text_without_payment_talks_only_about_stock():
    text = cancel_confirmation_text(Decimal("0.00"))
    assert "estoque" in text
    assert "caixa" not in text and "recusado" not in text


@pytest.mark.parametrize("can_reverse", [True, False])
def test_blocked_text_shows_amount_and_who_reverses(can_reverse):
    text = cancel_blocked_text(Decimal("300.00"), can_reverse=can_reverse)
    assert "R$ 300,00" in text
    assert ("peça a um Gestor ou Administrador" in text) is not can_reverse  # quem pode estornar não pede a outro
    assert '"Baixas"' in text


def test_text_when_amount_is_unknown_warns_it_may_be_refused():
    text = cancel_confirmation_text(None)
    assert "será recusado" in text


class _FakeSaleService:
    def __init__(self, progress=None, error=None):
        self.progress = progress
        self.error = error
        self.cancelled: list[str] = []

    def get_sale_payment_progress(self, sale_id):
        if self.error is not None:
            raise self.error
        return self.progress

    def recount_warnings(self, sale_id):
        return []

    def cancel_sale(self, sale_id):
        self.cancelled.append(sale_id)


class _FakeView:
    def __init__(self, service):
        self.sale_service = service


def _patch_boxes(monkeypatch):
    shown: dict[str, list[str]] = {"question": [], "information": []}

    def fake_question(parent, title, text, *args):
        shown["question"].append(text)
        return QMessageBox.StandardButton.No

    def fake_information(parent, title, text, *args):
        shown["information"].append(text)

    monkeypatch.setattr(sales_view.SessionContext, "has_permission", lambda _perm: True)
    monkeypatch.setattr(sales_view.QMessageBox, "question", fake_question)
    monkeypatch.setattr(sales_view.QMessageBox, "information", fake_information)
    return shown


def test_cancel_with_received_amount_shows_block_without_confirmation(qapp, monkeypatch):
    shown = _patch_boxes(monkeypatch)
    service = _FakeSaleService(progress=(Decimal("300.00"), Decimal("200.00"), 1))
    SalesView._cancel_sale(_FakeView(service), "venda-1")
    assert shown["question"] == []
    assert len(shown["information"]) == 1 and "R$ 300,00" in shown["information"][0]
    assert service.cancelled == []


@pytest.mark.parametrize(
    ("service", "expected"),
    [
        (_FakeSaleService(progress=(Decimal("0.00"), Decimal("500.00"), 0)), "estoque"),
        (_FakeSaleService(error=CooperaDomainError("sem acesso")), "será recusado"),
    ],
)
def test_cancel_dialog_asks_when_nothing_received_or_unknown(qapp, monkeypatch, service, expected):
    shown = _patch_boxes(monkeypatch)
    SalesView._cancel_sale(_FakeView(service), "venda-1")
    assert len(shown["question"]) == 1 and expected in shown["question"][0]
    assert service.cancelled == []  # respondeu "Não": nada é cancelado
