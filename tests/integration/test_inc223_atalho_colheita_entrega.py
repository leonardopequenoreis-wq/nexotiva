# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 223 — decisão U1: a Produção continua só apontamento, com atalho para registrar a entrega.

Decidido em 20/12/2026 pelo responsável pelo produto ("Faça o recomendado"): a colheita não entra no estoque;
a única entrada física é Recebimentos. A tela de Produção passa a falar em "colheita" e oferece
"Registrar entrega", que abre Recebimentos já preenchido (sem o peso, que é medido na chegada).
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    MemberCreateDTO,
    ProductCreateDTO,
    ProductionRecordCreateDTO,
    ProductionRecordDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import Permission
from coopera.presentation.components.readable_tooltip import as_wrapped_tooltip


def _app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _modal_boxes_fail_fast(monkeypatch):
    """Uma caixa modal aqui esperaria um clique que nunca vem: o teste falha na hora, com o texto dela."""

    def _fail(*args, **_kwargs):
        texts = [str(a) for a in args if isinstance(a, str)]
        raise AssertionError(f"Caixa de mensagem inesperada: {' | '.join(texts)}")

    for name in ("warning", "critical", "information", "question"):
        monkeypatch.setattr(QMessageBox, name, staticmethod(_fail))


def _record(**overrides) -> ProductionRecordDTO:
    data = {
        "id": "rec-1",
        "production_date": date(2026, 12, 18),
        "member_id": "m-1",
        "member_name": "Raimundo Teste",
        "product_id": "p-1",
        "product_name": "Castanha Teste",
        "quantity": Decimal("130.500"),
        "unit": "kg",
        "lot_or_location": "Lote 14",
    }
    data.update(overrides)
    return ProductionRecordDTO(**data)


def _seed(svcs, *, origin="Lote 14", harvested=(("120,500", "lote 14"), ("80", None))):
    member = svcs.member_service.create_member(MemberCreateDTO(name="Raimundo Teste", community="Santa Maria"))
    other = svcs.member_service.create_member(MemberCreateDTO(name="Joana Teste", community="Boa Vista"))
    svcs.product_service.create_product(ProductCreateDTO(name="Açaí Teste", default_unit="lata", category="Agroflorestal"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Castanha Teste", default_unit="kg", category="Agroflorestal")
    )
    if origin:
        # "Açude Novo" vem antes de "Lote 14" na lista: acertar a origem exige casar o texto, não o acaso.
        svcs.receiving_service.create_origin(member.id, "Açude Novo")
        svcs.receiving_service.create_origin(member.id, origin)
    records = []
    for qty, lot in harvested:
        records.append(
            svcs.production_service.record_production(
                ProductionRecordCreateDTO(
                    production_date=date.today() - timedelta(days=1),
                    member_id=member.id,
                    product_id=product.id,
                    quantity=qty,
                    unit="kg",
                    lot_or_location=lot,
                )
            )
        )
    return member, other, product, records


# --- Montagem da sugestão -----------------------------------------------------------------------


def test_prefill_from_production_keeps_ids_date_lot_and_a_traceable_note():
    from coopera.presentation.views.receiving_view import prefill_from_production

    prefill = prefill_from_production(_record())
    assert prefill.member_id == "m-1"
    assert prefill.product_id == "p-1"
    assert prefill.occurred_on == date(2026, 12, 18)
    assert prefill.origin_hint == "Lote 14"
    assert prefill.note == "Colheita apontada em 18/12/2026: 130,5 kg (Lote 14)."


def test_prefill_without_lot_has_no_origin_hint_and_note_fits_the_field():
    from coopera.presentation.views.receiving_view import prefill_from_production

    prefill = prefill_from_production(_record(lot_or_location="   "))
    assert prefill.origin_hint is None
    assert prefill.note == "Colheita apontada em 18/12/2026: 130,5 kg."
    long = prefill_from_production(_record(lot_or_location="x" * 600))
    assert len(long.note) == 500


# --- O formulário de Recebimentos preenchido ----------------------------------------------------


def _receiving_view(svcs):
    from coopera.presentation.views.receiving_view import ReceivingView

    _app()
    view = ReceivingView(svcs.receiving_service, svcs.member_service, svcs.product_service)
    view.refresh()
    return view


def test_proposal_dialog_is_filled_from_the_harvest_but_weight_stays_blank(db_session):
    from coopera.presentation.views.receiving_view import _ProposalDialog, prefill_from_production

    svcs = build_application_services()
    member, _other, product, records = _seed(svcs)
    view = _receiving_view(svcs)
    dlg = _ProposalDialog(view, prefill=prefill_from_production(records[0]))
    try:
        assert dlg.member.currentData() == member.id  # não é o primeiro da lista por acaso
        assert dlg.product.currentData() == (product.id, "kg")
        assert dlg.occurred.date().toPython() == records[0].production_date
        assert dlg.origin.itemText(0) == "Açude Novo"  # a origem certa não é a primeira da lista
        assert dlg.origin.currentText() == "Lote 14"  # casou "lote 14" sem diferenciar maiúsculas
        assert dlg.notes.text().startswith("Colheita apontada em ")
        assert "120,5 kg" in dlg.notes.text()
        assert dlg.gross.text() == "" and dlg.measured.text() == ""
    finally:
        dlg.deleteLater()
        view.deleteLater()


def test_unknown_lot_leaves_the_origin_blank_and_a_future_date_is_not_forced(db_session):
    from coopera.presentation.views.receiving_view import _ProposalDialog, prefill_from_production

    svcs = build_application_services()
    member, _other, product, _records = _seed(svcs, harvested=())
    view = _receiving_view(svcs)
    future = date.today() + timedelta(days=30)
    record = _record(member_id=member.id, product_id=product.id, production_date=future, lot_or_location="Lote 99")
    dlg = _ProposalDialog(view, prefill=prefill_from_production(record))
    try:
        assert dlg.member.currentData() == member.id
        assert dlg.origin.count() == 2 and dlg.origin.currentIndex() == -1  # C4: nunca troca por outra origem
        assert dlg.occurred.date().toPython() <= date.today() + timedelta(days=1)
    finally:
        dlg.deleteLater()
        view.deleteLater()


def test_open_new_dialog_passes_the_prefill_and_registers_after_weighing(db_session, monkeypatch):
    from coopera.presentation.views import receiving_view as module

    svcs = build_application_services()
    member, _other, product, records = _seed(svcs)
    view = _receiving_view(svcs)

    def _weigh_and_submit(dlg) -> int:
        dlg.gross.setText("126,000")
        dlg._submit()
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(module._ProposalDialog, "exec", _weigh_and_submit)
    try:
        view.open_new_dialog(prefill=module.prefill_from_production(records[0]))
        rows = svcs.receiving_service.list_receipts()
        assert len(rows) == 1
        receipt = rows[0]
        assert receipt.member_id == member.id and receipt.product_name == product.name
        assert receipt.notes.startswith("Colheita apontada em ")
        assert "Entrega registrada" in view.feedback_label.text()
    finally:
        view.deleteLater()


# --- Tela de Produção ---------------------------------------------------------------------------


def _production_view(svcs):
    from coopera.presentation.views.production_view import ProductionView

    _app()
    view = ProductionView(svcs.production_service, svcs.member_service, svcs.product_service)
    view.refresh()
    return view


def test_production_screen_speaks_of_harvest_not_delivery(db_session):
    from coopera.presentation.dialogs.production_dialog import ProductionDialog
    from coopera.presentation.views import production_view as module

    svcs = build_application_services()
    _seed(svcs)
    view = _production_view(svcs)
    dlg = ProductionDialog(
        members=svcs.member_service.list_members(), products=svcs.product_service.list_products(), parent=view
    )
    try:
        assert view.btn_new.text() == "+ Registrar Colheita"
        assert view.card_count.title_label.text().lower() == "colheitas do período"
        assert view.table.horizontalHeaderItem(4).text() == "Local da colheita"
        assert view.status_bar.text().startswith("2 colheitas registradas")
        assert dlg.windowTitle() == "Registrar Colheita"
        assert dlg.save_btn.text() == "Registrar Colheita"
        visible = [b.text() for b in dlg.findChildren(QPushButton)]
        assert not any("Entreg" in t for t in visible)
        assert 'clique em "Registrar entrega"' in module.PRODUCTION_NOT_STOCK_HINT
    finally:
        dlg.deleteLater()
        view.deleteLater()


def test_delivery_shortcut_needs_a_selected_harvest_and_emits_that_one(db_session):
    from coopera.presentation.views.production_view import (
        DELIVERY_SHORTCUT_HELP,
        DELIVERY_SHORTCUT_LABEL,
    )

    svcs = build_application_services()
    _member, _other, _product, records = _seed(svcs)
    view = _production_view(svcs)
    try:
        assert view.btn_delivery.text() == DELIVERY_SHORTCUT_LABEL == "Registrar entrega"
        assert not view.btn_delivery.isEnabled()
        assert "Selecione uma colheita" in view.btn_delivery.toolTip()
        assert view.btn_delivery.toolTip().startswith("<qt>")  # quebra a linha: cabe na janela de 980 px
        assert DELIVERY_SHORTCUT_HELP in view.btn_delivery.toolTip()

        emitted: list = []
        view.delivery_requested.connect(emitted.append)
        wanted = records[1].id
        row = next(r for r in range(view.table.rowCount()) if view.table.item(r, 0).data(0x0100) == wanted)
        view.table.selectRow(row)
        assert view.btn_delivery.isEnabled()
        assert view.btn_delivery.toolTip() == as_wrapped_tooltip(DELIVERY_SHORTCUT_HELP)
        view.btn_delivery.click()
        assert [rec.id for rec in emitted] == [wanted]

        view.table.clearSelection()
        assert not view.btn_delivery.isEnabled()
        view.request_delivery_for_selected()
        assert len(emitted) == 1
    finally:
        view.deleteLater()


def test_delivery_shortcut_is_blocked_without_receiving_permission(db_session, monkeypatch):
    svcs = build_application_services()
    _seed(svcs)
    real = SessionContext.has_permission.__func__
    monkeypatch.setattr(
        SessionContext,
        "has_permission",
        classmethod(lambda cls, p: p != Permission.RECEIVING_SUBMIT and real(cls, p)),
    )
    view = _production_view(svcs)
    try:
        emitted: list = []
        view.delivery_requested.connect(emitted.append)
        view.table.selectRow(0)
        assert not view.btn_delivery.isEnabled()
        assert "não permite registrar entregas" in view.btn_delivery.toolTip()
        view.request_delivery_for_selected()
        assert emitted == []
    finally:
        view.deleteLater()


# --- Janela principal: o atalho leva a Recebimentos -------------------------------------------


@pytest.fixture
def window(test_engine):
    from coopera.presentation.main_window import MainWindow

    _app()
    widget = MainWindow()
    widget.set_authenticated_operator(SessionContext.get_current_user())
    widget.resize(1280, 760)
    widget.show()
    QApplication.processEvents()
    yield widget
    widget.close()


def test_main_window_opens_receiving_with_the_harvest(db_session, window, monkeypatch):
    from coopera.presentation.views import receiving_view as module

    svcs = build_application_services()
    member, _other, product, records = _seed(svcs)
    seen: list = []

    def _capture(dlg) -> int:
        seen.append((dlg.member.currentData(), dlg.product.currentData(), dlg.origin.currentText()))
        return int(QDialog.DialogCode.Rejected)

    monkeypatch.setattr(module._ProposalDialog, "exec", _capture)
    window.view_production.delivery_requested.emit(records[0])
    QApplication.processEvents()
    assert window.stack.currentWidget() is window.view_receiving
    assert window.sidebar._active_key == "receiving"
    assert window.view_receiving.tabs.currentIndex() == 0
    assert seen == [(member.id, (product.id, "kg"), "Lote 14")]


def test_main_window_ignores_the_shortcut_without_permission(db_session, window, monkeypatch):
    from coopera.presentation.views import receiving_view as module

    svcs = build_application_services()
    _member, _other, _product, records = _seed(svcs)
    opened: list = []
    monkeypatch.setattr(module._ProposalDialog, "exec", lambda dlg: opened.append(dlg) or 0)
    before = window.stack.currentWidget()
    real = SessionContext.has_permission.__func__
    monkeypatch.setattr(
        SessionContext,
        "has_permission",
        classmethod(lambda cls, p: p != Permission.RECEIVING_SUBMIT and real(cls, p)),
    )
    window.view_production.delivery_requested.emit(records[0])
    QApplication.processEvents()
    assert opened == []
    assert window.stack.currentWidget() is before
