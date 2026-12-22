# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 — telas (Inc 134): "Gerar Recebimento" na coleta concluída (aba Coleta & Expedição)."""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    CollectionPointCreateDTO,
    CollectionScheduleCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import ReceivingModel
from coopera.presentation.views.logistics_panel import GenerateReceivingDialog, LogisticsPanel

Q = Decimal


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


def _world(*, with_product=True, direction="COLLECTION", responsible=True):
    _qapp()
    _login()
    svcs = build_application_services()
    bento = svcs.member_service.create_member(MemberCreateDTO(name="Produtor Bento", community="Ramal 3"))
    celia = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Célia", community="Ramal 3"))
    product = svcs.product_service.create_product(ProductCreateDTO(name="Castanha", default_unit="kg"))
    point = svcs.logistics_service.create_collection_point(CollectionPointCreateDTO(
        name="Barracão do Ramal 3", community="Ramal 3",
        responsible_member_id=celia.id if responsible else None,
        responsible_name="" if responsible else "Seu Zé",
    ))
    sched = svcs.logistics_service.create_schedule(CollectionScheduleCreateDTO(
        collection_point_id=point.id, scheduled_date=date.today() - timedelta(days=2),
        planned_quantity=Q("200.000"), unit="kg", direction=direction,
        product_id=product.id if with_product else None,
    ))
    return svcs, bento, celia, sched


def _panel(svcs) -> LogisticsPanel:
    p = LogisticsPanel(svcs.logistics_service, svcs.member_service, svcs.product_service)
    p.status_combo.setCurrentIndex(p.status_combo.findText("Todas"))
    p.refresh()
    p.table_schedules.selectRow(0)
    return p


def _col(panel, name: str) -> int:
    t = panel.table_schedules
    return next(c for c in range(t.columnCount()) if t.horizontalHeaderItem(c).text() == name)


def test_generate_receiving_from_completed_collection(db_session, warnings):
    svcs, bento, celia, sched = _world()
    panel = _panel(svcs)
    assert not panel.btn_gen_receiving.isEnabled()  # ainda agendada
    assert panel.table_schedules.item(0, _col(panel, "Recebimento")).text() == "—"

    svcs.logistics_service.complete_schedule(sched.id, Q("150.000"))
    panel.refresh()
    panel.table_schedules.selectRow(0)
    assert panel.btn_gen_receiving.isEnabled()
    assert panel.table_schedules.item(0, _col(panel, "Recebimento")).text() == "A gerar"

    assert panel.default_member_for(panel.selected_schedule()) == celia.id
    dlg = GenerateReceivingDialog(svcs.logistics_service, svcs.member_service, panel.selected_schedule(),
                                  default_member_id=panel.default_member_for(panel.selected_schedule()))
    assert dlg.member_combo.currentData() == celia.id  # sugere o responsável do ponto
    assert "150" in dlg.summary_label.text()
    dlg.member_combo.setCurrentIndex(dlg.member_combo.findData(bento.id))
    dlg.notes_input.setText("Coleta de sábado")
    dlg._on_save()
    assert dlg.updated_schedule is not None and dlg.updated_schedule.receiving_id
    db_session.expire_all()
    rec = db_session.get(ReceivingModel, dlg.updated_schedule.receiving_id)
    assert rec.member_id == bento.id and "Coleta de sábado" in (rec.notes or "")

    panel.refresh()
    panel.table_schedules.selectRow(0)
    assert panel.table_schedules.item(0, _col(panel, "Recebimento")).text() == "Gerado"
    assert not panel.btn_gen_receiving.isEnabled()  # não gera de novo
    assert warnings == []


@pytest.mark.parametrize("kwargs", [{"with_product": False}, {"direction": "DISPATCH"}])
def test_button_disabled_when_collection_cannot_generate(db_session, warnings, kwargs):
    svcs, _b, _c, sched = _world(**kwargs)
    svcs.logistics_service.complete_schedule(sched.id, Q("150.000"))
    panel = _panel(svcs)
    assert not panel.btn_gen_receiving.isEnabled()
    assert panel.table_schedules.item(0, _col(panel, "Recebimento")).text() == "—"


def test_point_without_member_responsible_has_no_default(db_session, warnings):
    svcs, _bento, _c, sched = _world(responsible=False)
    svcs.logistics_service.complete_schedule(sched.id, Q("150.000"))
    panel = _panel(svcs)
    assert panel.default_member_for(panel.selected_schedule()) is None
    dlg = GenerateReceivingDialog(svcs.logistics_service, svcs.member_service, panel.selected_schedule())
    assert dlg.member_combo.currentData() is None  # obriga a escolher
    dlg._on_save()
    assert dlg.updated_schedule is None and any("cooperado" in w for w in warnings)


def test_permissions(db_session, warnings):
    svcs, _b, _c, sched = _world()
    svcs.logistics_service.complete_schedule(sched.id, Q("150.000"))
    for role, allowed in ((UserRole.TECNICO, True), (UserRole.FINANCEIRO, False), (UserRole.CONSULTA, False)):
        _login(role)
        panel = _panel(svcs)
        assert panel.btn_gen_receiving.isEnabled() is allowed, role
