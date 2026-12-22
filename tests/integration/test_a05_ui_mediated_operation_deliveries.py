# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 — telas (Inc 135): entregas com aceite e confirmação de preço na operação mediada."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    CommercialOperationCreateDTO,
    ContributionPolicyCreateDTO,
    MemberCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import CommercialModality, UserRole
from coopera.presentation.views.commercial_operations_panel import (
    CommercialOperationsPanel,
    ConfirmDeliveryPriceDialog,
    OperationDeliveriesDialog,
    OperationDeliveryFormDialog,
)

Q = Decimal
DAY = date(2026, 12, 4)


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _login(role=UserRole.ADMINISTRADOR) -> None:
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username=f"ui.{role.value.lower()}", full_name="Operador", role=role)
    )


@pytest.fixture
def warnings(monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a, **k: seen.append(text))

    def _fail(parent, title, text, *a, **k):
        raise AssertionError(f"Erro inesperado: {title} — {text}")

    monkeypatch.setattr(QMessageBox, "critical", _fail)
    return seen


def _world(*, policy=True, modality=CommercialModality.MEDIATED_DIRECT):
    _qapp()
    _login()
    svcs = build_application_services()
    if policy:
        svcs.contribution_service.create_policy(ContributionPolicyCreateDTO(
            name="Política 2026", applicable_modality="MEDIATED_DIRECT",
            rate_percent=Q("7.50"), effective_from=date(2026, 1, 1),
        ))
    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Fátima"))
    op = svcs.commercial_operation_service.record_operation(CommercialOperationCreateDTO(
        command_id=str(uuid4()), modality=modality, operation_date=date(2026, 12, 2),
        member_id=member.id, buyer_name="Comprador Direto", product_name="Cacau",
        quantity=Q("200.000"), unit="kg", gross_amount=Q("2000.00"),
    ))
    return svcs, member, op


def _panel(svcs, *, include_private=False) -> CommercialOperationsPanel:
    p = CommercialOperationsPanel(
        svcs.commercial_operation_service, svcs.member_service, svcs.product_service, svcs.buyer_service,
        contribution_service=svcs.contribution_service,
        automatic_contribution_service=svcs.automatic_contribution_service,
    )
    p.include_private_check.setChecked(include_private)
    p.refresh()
    p.table.selectRow(0)
    return p


def _dialog(svcs, op) -> OperationDeliveriesDialog:
    return OperationDeliveriesDialog(svcs.automatic_contribution_service, op,
                                     contribution_service=svcs.contribution_service)


def _form(svcs, op, delivered, accepted, price=""):
    f = OperationDeliveryFormDialog(svcs.automatic_contribution_service, op)
    f.date_edit.setDate(QDate(DAY.year, DAY.month, DAY.day))
    f.delivered_input.setText(delivered)
    f.accepted_input.setText(accepted)
    f.price_input.setText(price)
    return f


def _cells(dlg, row=0):
    t = dlg.table
    return [t.item(row, c).text() for c in range(t.columnCount())]


def test_button_opens_only_for_mediated_operation(db_session, warnings):
    svcs, _m, _op = _world()
    panel = _panel(svcs)
    assert panel.btn_deliveries.isEnabled()
    svcs2, _m2, _p = _world(modality=CommercialModality.PRIVATE_MEMBER)
    panel2 = _panel(svcs2, include_private=True)
    priv_row = next(i for i, o in enumerate(panel2.current_operations)
                    if o.modality == CommercialModality.PRIVATE_MEMBER)
    panel2.table.selectRow(priv_row)
    assert not panel2.btn_deliveries.isEnabled()


def test_delivery_with_price_shows_preview_and_contribution(db_session, warnings):
    svcs, _m, op = _world()
    f = _form(svcs, op, "200,000", "180,000", "10,00")
    f._update_preview()
    assert "R$ 135,00" in f.preview_label.text() and "7,50%" in f.preview_label.text()
    f._on_save()
    assert f.created_delivery is not None

    dlg = _dialog(svcs, op)
    headers = [dlg.table.horizontalHeaderItem(c).text() for c in range(dlg.table.columnCount())]
    assert headers == ["Data", "Entregue", "Aceito", "Recusado", "Preço", "Contribuição"]
    assert _cells(dlg) == ["04/12/2026", "200,0 kg", "180,0 kg", "20,0 kg", "R$ 10,00",
                           "R$ 135,00 — Calculada"]
    assert "200,0 de 200,0 kg" in dlg.balance_label.text()
    assert warnings == []


def test_delivery_without_price_then_confirm(db_session, warnings):
    svcs, _m, op = _world()
    f = _form(svcs, op, "200,000", "200,000")
    f._update_preview()
    assert "sem preço" in f.preview_label.text().lower()
    f._on_save()

    dlg = _dialog(svcs, op)
    assert _cells(dlg)[4:] == ["A confirmar", "Pendente de preço"]
    assert not dlg.btn_confirm_price.isEnabled()
    dlg.table.selectRow(0)
    assert dlg.btn_confirm_price.isEnabled()

    c = ConfirmDeliveryPriceDialog(svcs.automatic_contribution_service, dlg.selected_delivery())
    c.price_input.setText("10,00")
    c._on_save()
    assert c.updated_delivery is not None and c.updated_delivery.unit_price == Q("10.00")

    dlg.refresh()
    dlg.table.selectRow(0)
    assert _cells(dlg)[4:] == ["R$ 10,00", "R$ 150,00 — Calculada"]
    assert not dlg.btn_confirm_price.isEnabled()


def test_no_policy_preview_and_overflow_warning(db_session, warnings):
    svcs, _m, op = _world(policy=False)
    f = _form(svcs, op, "200,000", "200,000", "10,00")
    f._update_preview()
    assert "sem política" in f.preview_label.text().lower()
    f._on_save()
    dlg = _dialog(svcs, op)
    assert _cells(dlg)[5] == "Sem política configurada"

    over = _form(svcs, op, "1,000", "1,000", "10,00")  # passa da quantidade da operação
    over._on_save()
    assert over.created_delivery is None and warnings


def test_consulta_sees_without_registering(db_session, warnings):
    svcs, _m, op = _world()
    _form(svcs, op, "100,000", "100,000")._on_save()
    _login(UserRole.CONSULTA)
    dlg = _dialog(svcs, op)
    assert dlg.table.rowCount() == 1
    assert not dlg.btn_new.isEnabled()
    dlg.table.selectRow(0)
    assert not dlg.btn_confirm_price.isEnabled()


def test_dialog_lists_only_deliveries_of_its_operation(db_session, warnings):
    svcs, member, op = _world()
    other = svcs.commercial_operation_service.record_operation(CommercialOperationCreateDTO(
        command_id=str(uuid4()), modality=CommercialModality.MEDIATED_DIRECT, operation_date=date(2026, 12, 3),
        member_id=member.id, buyer_name="Outro Comprador", product_name="Açaí",
        quantity=Q("50.000"), unit="kg", gross_amount=Q("300.00"),
    ))
    _form(svcs, op, "100,000", "100,000", "10,00")._on_save()
    assert _dialog(svcs, other).table.rowCount() == 0
    assert _dialog(svcs, op).table.rowCount() == 1
