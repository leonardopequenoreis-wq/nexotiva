# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Quanto falta fixar: a tela sugere exatamente o que a gravação aceita (achados 7 e 11, 25/12/2026)."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QMessageBox,
)

from coopera.application import dtos as d
from coopera.application.bootstrap import build_application_services
from coopera.application.fixation_rules import PriceLimit
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import QualityVerdict, UserRole
from coopera.presentation.views.custody_authorizations_panel import CustodyAuthorizationsPanel

DAY = date(2026, 12, 20)


class World:
    def __init__(self):
        SessionContext.set_current_user(
            d.UserDTO(id=str(uuid4()), username="gestor", full_name="Gestor", role=UserRole.GESTOR))
        self.svcs = build_application_services()
        self.member = self.svcs.member_service.create_member(d.MemberCreateDTO("Raimunda", community="Moju"))
        self.product = self.svcs.product_service.create_product(d.ProductCreateDTO(name="Mel", default_unit="kg"))
        self.origin = self.svcs.receiving_service.create_origin(self.member.id, "Apiário")

    def deliver(self, quantity: str) -> str:
        svc = self.svcs.receiving_service
        receipt = svc.submit_proposal(ReceivingProposalDTO(
            command_id=str(uuid4()), receipt_id=str(uuid4()), member_id=self.member.id, origin_id=self.origin.id,
            product_id=self.product.id, unit="kg", measurement_mode="DIRECT", occurred_on=DAY,
            measured_quantity=Decimal(quantity)))
        svc.confirm(ReceivingDecisionDTO(receipt.id, str(uuid4()), receipt.version, Decimal(quantity)))
        return receipt.id

    def release(self, quantity: str, receipt: str | None = None):
        return self.svcs.custody_authorization_service.authorize_release(d.CustodyAuthorizationCreateDTO(
            str(uuid4()), self.member.id, self.product.id, Decimal(quantity), DAY, "Termo", receiving_id=receipt))

    def fix(self, quantity, release=None, receipt=None):
        return self.svcs.price_fixation_service.create_fixation(d.PriceFixationCreateDTO(
            command_id=str(uuid4()), member_id=self.member.id, product_id=self.product.id, fixation_date=DAY,
            fixed_quantity=Decimal(quantity), unit="kg", unit_price=Decimal(10),
            custody_authorization_id=release, receiving_id=receipt))

    def balance(self, release):
        return self.svcs.price_fixation_service.list_price_balances()[release.id]

    def panel(self) -> CustodyAuthorizationsPanel:
        panel = CustodyAuthorizationsPanel(
            self.svcs.custody_authorization_service, self.svcs.member_service, self.svcs.product_service,
            price_fixation_service=self.svcs.price_fixation_service)
        panel.refresh()
        return panel


@pytest.fixture
def w(test_engine):
    QApplication.instance() or QApplication([])
    return World()


def _new(w):
    w.deliver("50")
    return w.release("40"), "40.000"


def _partly_priced(w):
    w.deliver("50")
    release = w.release("40")
    w.fix("12.5", release.id)
    return release, "27.500"


def _priced_by_the_delivery(w):
    receipt = w.deliver("50")
    w.fix("35", receipt=receipt)
    return w.release("40"), "15.000"


def _lot_of_the_release(w):
    w.deliver("50")
    receipt = w.deliver("20")
    w.fix("8", receipt=receipt)
    return w.release("20", receipt), "12.000"


def _cancelled_title(w):
    w.deliver("50")
    release = w.release("40")
    fixation = w.fix("12.5", release.id)
    w.svcs.title_service.cancel_title(fixation.payable_title_id, reason="Preço errado")
    return release, "40.000"


CASES = [_new, _partly_priced, _priced_by_the_delivery, _lot_of_the_release, _cancelled_title]


@pytest.mark.parametrize("case", CASES)
def test_the_suggestion_is_exactly_what_saving_accepts(w, case):
    release, expected = case(w)
    left = w.balance(release).remaining
    assert left == Decimal(expected)
    before = len(w.svcs.price_fixation_service.list_fixations())
    with pytest.raises(CooperaDomainError):
        w.fix(left + Decimal("0.001"), release.id, release.receiving_id)
    assert len(w.svcs.price_fixation_service.list_fixations()) == before
    assert w.balance(release).remaining == left
    w.fix(left, release.id, release.receiving_id)
    assert w.balance(release).remaining == 0


def test_two_releases_of_the_same_member_do_not_share_the_fixed_quantity(w):
    w.deliver("50")
    first, second = w.release("20"), w.release("15")
    w.fix("20", first.id)
    balances = w.svcs.price_fixation_service.list_price_balances()
    assert (balances[first.id].fixed, balances[first.id].remaining) == (Decimal("20.000"), Decimal("0.000"))
    assert (balances[second.id].fixed, balances[second.id].remaining) == (Decimal("0.000"), Decimal("15.000"))


def test_partial_then_partial_then_nothing_left_on_the_screen(w, monkeypatch):
    """Achado 7: 40 kg liberados; fixar 15 e depois o que falta, pela janela, e a ação se apaga."""
    w.deliver("50")
    w.release("40")
    panel = w.panel()
    headers = [panel.table.horizontalHeaderItem(c).text() for c in range(panel.table.columnCount())]
    assert headers[3:6] == ["Liberada", "Já fixada", "A fixar"]

    def row():
        return [panel.table.item(0, c).text() for c in range(3, 6)]

    seen, titles = [], []
    typed = iter(["15", None])

    def fill(dialog):
        seen.append(" | ".join(" ".join(label.text().split()) for label in dialog.findChildren(QLabel)))
        fields = {f.accessibleName(): f for f in dialog.findChildren(QLineEdit)}
        seen.append(fields["Quantidade a fixar"].text())
        if (quantity := next(typed)) is not None:
            fields["Quantidade a fixar"].setText(quantity)
        fields["Preço unitário fixado"].setText("10")
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
        return dialog.result()

    monkeypatch.setattr(QDialog, "exec", fill)
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, *_a: titles.append(title))
    assert row() == ["40,0 kg", "0,0 kg", "40,0 kg"]
    panel.table.selectRow(0)
    panel._fix_price_selected()
    assert row() == ["40,0 kg", "15,0 kg", "25,0 kg"]  # a lista mudou sem apertar Atualizar
    panel.table.selectRow(0)
    assert panel.btn_fix_price.isEnabled()
    panel._fix_price_selected()
    assert row() == ["40,0 kg", "40,0 kg", "0,0 kg"]
    panel.table.selectRow(0)
    assert not panel.btn_fix_price.isEnabled() and "já tem preço fixado" in panel.btn_fix_price.toolTip()
    assert seen[1] == "40,0" and seen[3] == "25,0"
    for text in (seen[0], seen[2]):
        assert "Raimunda" in text and "Mel" in text and "40,0 kg" in text
    assert "15,0 kg" in seen[2] and "25,0 kg" in seen[2]
    assert titles == ["Preço Fixado"] * 2
    assert sorted(t.original_amount for t in w.svcs.title_service.list_titles()) == [Decimal("150.00"), Decimal("250.00")]
    panel.close()


def test_the_list_explains_when_the_rest_was_priced_elsewhere(w):
    release, _left = _priced_by_the_delivery(w)
    panel = w.panel()
    assert [panel.table.item(0, c).text() for c in range(3, 6)] == ["40,0 kg", "0,0 kg", "15,0 kg"]
    assert "já tem preço por outra" in panel.table.item(0, 5).toolTip()
    w.fix("15", release.id)
    panel.refresh()
    panel.table.selectRow(0)
    assert not panel.btn_fix_price.isEnabled() and "por outra liberação ou entrega" in panel.btn_fix_price.toolTip()
    panel.close()


@pytest.mark.parametrize("linked", [True, False])
def test_a_rejected_report_after_the_release_turns_the_action_off(w, linked):
    receipt = w.deliver("50")
    release = w.release("40", receipt if linked else None)
    quality = w.svcs.quality_inspection_service
    report = quality.record_inspection(d.QualityInspectionCreateDTO(
        product_id=w.product.id, member_id=w.member.id, receiving_id=receipt, inspection_date=DAY,
        verdict=QualityVerdict.REJECTED))
    assert (w.balance(release).remaining, w.balance(release).limit) == (0, PriceLimit.REJECTED_REPORT)
    with pytest.raises(CooperaDomainError, match="reprovado"):
        w.fix("1", release.id)
    panel = w.panel()
    panel.table.selectRow(0)
    assert panel.table.item(0, 5).text() == "Reprovado"
    assert not panel.btn_fix_price.isEnabled() and "Reprovado" in panel.btn_fix_price.toolTip()
    quality.update_verdict(report.id, QualityVerdict.APPROVED, notes="Nova amostra")
    panel.refresh()
    assert panel.table.item(0, 5).text() == "40,0 kg" and panel.btn_fix_price.isEnabled()
    panel.close()


def test_a_rejected_report_of_another_delivery_does_not_block_the_linked_one(w):
    good, bad = w.deliver("50"), w.deliver("30")
    release = w.release("40", good)
    w.svcs.quality_inspection_service.record_inspection(d.QualityInspectionCreateDTO(
        product_id=w.product.id, member_id=w.member.id, receiving_id=bad, inspection_date=DAY,
        verdict=QualityVerdict.REJECTED))
    assert (w.balance(release).remaining, w.balance(release).limit) == (Decimal("40.000"), None)
    w.fix("40", release.id)
