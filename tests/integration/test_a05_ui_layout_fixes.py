# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 — Inc 138: ajustes de layout achados na conferência no app (11/12/2026).

1. Entregas da venda: botões inteiros (sem texto cortado), colunas visíveis sem rolar e janela maximizável.
2. Textos explicativos sem quebra fixa no meio da frase.
3. Coleta: concluídas aguardando recebimento são avisadas mesmo com o filtro "Agendadas".
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CollectionPointCreateDTO,
    CollectionScheduleCreateDTO,
    ContributionPolicyCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    PriceFixationCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import BuyerType, MovementType, UserRole
from coopera.presentation.dialogs.sale_deliveries_dialog import (
    SaleDeliveriesDialog,
    SaleItemOriginsDialog,
)
from coopera.presentation.views.logistics_panel import LogisticsPanel
from coopera.presentation.views.titles_panel import RetainContributionDialog

Q = Decimal
TODAY = date.today()


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _login() -> None:
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username="ui.admin", full_name="Operador", role=UserRole.ADMINISTRADOR)
    )


def _sale_world():
    _qapp()
    _login()
    svcs = build_application_services()
    product = svcs.product_service.create_product(ProductCreateDTO(name=f"Cacau {uuid4().hex[:5]}"))
    svcs.inventory_service.register_movement(InventoryMovementCreateDTO(
        product_id=product.id, movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
        quantity=Q("500.000"), unit="kg", movement_date=TODAY - timedelta(days=2),
    ))
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Mercado Central", buyer_type=BuyerType.MERCADO))
    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(buyer_id=buyer.id, sale_date=TODAY, items=[
            SaleItemCreateDTO(product_id=product.id, quantity=Q("200.000"), unit="kg", unit_price=Q("12.00")),
        ]),
        defer_stock_exit=True,
    )
    return svcs, product, sale


def _shown(widget):
    widget.show()
    QApplication.processEvents()
    return widget


def test_sale_deliveries_buttons_fit_and_columns_visible(db_session):
    svcs, _p, sale = _sale_world()
    dlg = _shown(SaleDeliveriesDialog(
        svcs.sale_delivery_service, sale,
        automatic_contribution_service=svcs.automatic_contribution_service,
        member_service=svcs.member_service,
        custody_service=svcs.custody_authorization_service,
        price_fixation_service=svcs.price_fixation_service,
    ))
    try:
        buttons = [dlg.btn_delivery, dlg.btn_return, dlg.btn_acceptance, dlg.btn_destination,
                   dlg.btn_origins, dlg.btn_refresh]
        for b in buttons:
            assert not b.isHidden()
            assert b.width() >= b.sizeHint().width(), f"botão cortado: {b.text()!r}"
        assert dlg.windowFlags() & Qt.WindowType.WindowMaximizeButtonHint
        for table in (dlg.summary_table, dlg.events_table):
            assert table.horizontalHeader().length() <= table.viewport().width() + 1, "colunas fora da tela"
    finally:
        dlg.close()


def test_intro_texts_have_no_forced_mid_sentence_break(db_session):
    svcs, product, sale = _sale_world()
    origins = SaleItemOriginsDialog(
        svcs.automatic_contribution_service, svcs.sale_delivery_service, sale,
        member_service=svcs.member_service,
    )
    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Raimunda"))
    svcs.contribution_service.create_policy(ContributionPolicyCreateDTO(
        name="Política", applicable_modality="COOP_LED", rate_percent=Q("7.50"), effective_from=date(2026, 1, 1),
    ))
    fx = svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(
        command_id=str(uuid4()), member_id=member.id, product_id=product.id, fixation_date=TODAY,
        fixed_quantity=Q("10.000"), unit_price=Q("10.00"), unit="kg",
    ))
    retain = RetainContributionDialog(svcs.contribution_service, svcs.title_service.get_title(fx.payable_title_id))
    for dlg in (origins, retain):
        intro = dlg.intro_label.text()
        assert dlg.intro_label.wordWrap()
        assert "\n" not in intro, f"quebra fixa em: {intro!r}"


def test_completed_collections_waiting_receiving_are_announced(db_session):
    _qapp()
    _login()
    svcs = build_application_services()
    celia = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Célia"))
    product = svcs.product_service.create_product(ProductCreateDTO(name="Castanha", default_unit="kg"))
    point = svcs.logistics_service.create_collection_point(CollectionPointCreateDTO(
        name="Barracão", community="Ramal 3", responsible_member_id=celia.id,
    ))

    def sched():
        return svcs.logistics_service.create_schedule(CollectionScheduleCreateDTO(
            collection_point_id=point.id, scheduled_date=TODAY - timedelta(days=1),
            planned_quantity=Q("100.000"), unit="kg", direction="COLLECTION", product_id=product.id,
        ))

    panel = LogisticsPanel(svcs.logistics_service, svcs.member_service, svcs.product_service)
    panel.refresh()
    assert panel.pending_receiving_label.isHidden()

    a, b = sched(), sched()
    svcs.logistics_service.complete_schedule(a.id, Q("90.000"))
    svcs.logistics_service.complete_schedule(b.id, Q("80.000"))
    panel.refresh()  # filtro padrão "Agendadas" não mostra as concluídas
    assert panel.status_combo.currentText() == "Agendadas"
    assert not panel.pending_receiving_label.isHidden()
    assert "2 coletas concluídas aguardam" in panel.pending_receiving_label.text()
    assert "Concluídas" in panel.pending_receiving_label.text()

    # Ao clicar no aviso, o filtro vai para "Concluídas" e elas aparecem; o aviso some (já estão à vista).
    panel.show_completed_waiting()
    assert panel.status_combo.currentText() == "Concluídas"
    assert panel.table_schedules.rowCount() == 2
    assert panel.pending_receiving_label.isHidden()
    panel.status_combo.setCurrentIndex(panel.status_combo.findText("Todas"))
    assert panel.pending_receiving_label.isHidden()
    panel.status_combo.setCurrentIndex(panel.status_combo.findText("Agendadas"))
    assert not panel.pending_receiving_label.isHidden()

    # Quem não pode gerar o recebimento (Consulta) não recebe o aviso.
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username="ui.consulta", full_name="Consulta", role=UserRole.CONSULTA)
    )
    ro = LogisticsPanel(svcs.logistics_service, svcs.member_service, svcs.product_service)
    ro.refresh()
    assert ro.status_combo.currentText() == "Agendadas"
    assert ro.pending_receiving_label.isHidden()
    _login()

    # Gerado o recebimento de uma, o aviso conta só a outra; gerado o da outra, some.
    svcs.logistics_service.create_receiving_from_collection(a.id, member_id=celia.id)
    panel.refresh()
    assert "1 coleta concluída aguarda" in panel.pending_receiving_label.text()
    svcs.logistics_service.create_receiving_from_collection(b.id, member_id=celia.id)
    panel.refresh()
    assert panel.pending_receiving_label.isHidden()
