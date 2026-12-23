# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 139 — textos de tela achados na conferência no app (11/12/2026), anteriores ao A05.

1. "&" em nome de aba ou botão vira atalho de teclado no Qt e some ("Contratos  Oferta"): use "&&".
2. Rodapés de lista mostram a quantidade ("1 título encontrado.", "1 operação — ...").
3. A descrição do título da fixação usa o formato brasileiro ("200,0 kg × R$ 10,00").
4. A janela de entregas da venda mostra quantidades como o resto do sistema ("200,0 kg").
"""

from __future__ import annotations

import os
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from PySide6.QtWidgets import QApplication

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CommercialOperationCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    PriceFixationCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleDeliveryCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import (
    BuyerType,
    CommercialModality,
    MovementType,
    SaleDeliveryType,
    UserRole,
)
from coopera.presentation.dialogs.sale_deliveries_dialog import SaleDeliveriesDialog
from coopera.presentation.views.commercial_operations_panel import CommercialOperationsPanel
from coopera.presentation.views.titles_panel import TitlesPanel
from tests.integration.goods import delivered

Q = Decimal
TODAY = date.today()
PRESENTATION = Path(__file__).resolve().parents[2] / "src" / "coopera" / "presentation"
# Texto literal passado a addTab/setTabText ou a botões, rótulos de caixa e ações (onde "&" vira atalho).
_MNEMONIC_CALL = re.compile(
    r"(?:addTab|insertTab|setTabText|QPushButton|QCheckBox|QRadioButton|QAction|QToolButton)\("
    r"[^\"\n]*\"([^\"\n]*)\""
)


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _login() -> None:
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username="ui.admin", full_name="Operador", role=UserRole.ADMINISTRADOR)
    )


def test_no_single_ampersand_in_tab_or_button_texts():
    offenders = []
    for path in PRESENTATION.rglob("*.py"):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for m in _MNEMONIC_CALL.finditer(line):
                text = m.group(1).replace("&&", "")
                if "&" in text:
                    offenders.append(f"{path.name}:{lineno}: {m.group(1)!r}")
    assert offenders == [], "Use '&&' para mostrar '&':\n" + "\n".join(offenders)


def _world():
    _qapp()
    _login()
    svcs = build_application_services()
    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Raimunda"))
    product = svcs.product_service.create_product(ProductCreateDTO(name="Cacau"))
    return svcs, member, product


def test_fixation_title_description_uses_brazilian_format(db_session):
    svcs, member, product = _world()
    fx = svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(
        command_id=str(uuid4()), member_id=member.id, product_id=product.id, fixation_date=TODAY,
        fixed_quantity=Q("1200.000"), unit_price=Q("10.50"), unit="kg",
        receiving_id=delivered(svcs, member.id, product.id, 1200, TODAY),
    ))
    t = svcs.title_service.get_title(fx.payable_title_id)
    assert t.description == "Fixação de preço: Cacau (1.200,0 kg × R$ 10,50)"


def test_list_footers_show_the_count(db_session):
    svcs, member, product = _world()
    svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(
        command_id=str(uuid4()), member_id=member.id, product_id=product.id, fixation_date=TODAY,
        fixed_quantity=Q("10.000"), unit_price=Q("10.00"), unit="kg",
        receiving_id=delivered(svcs, member.id, product.id, 10, TODAY),
    ))
    titles = TitlesPanel(svcs.title_service, svcs.member_service)
    titles.refresh()
    assert titles.status_bar.text() == "1 título encontrado."

    svcs.commercial_operation_service.record_operation(CommercialOperationCreateDTO(
        command_id=str(uuid4()), modality=CommercialModality.MEDIATED_DIRECT, operation_date=TODAY,
        member_id=member.id, buyer_name="Comprador Direto", product_name="Cacau",
        quantity=Q("200.000"), unit="kg", gross_amount=Q("2000.00"),
    ))
    ops = CommercialOperationsPanel(
        svcs.commercial_operation_service, svcs.member_service, svcs.product_service, svcs.buyer_service,
    )
    ops.refresh()
    assert ops.status_bar.text().startswith("1 operação — ")


def test_sale_deliveries_quantities_use_system_format(db_session):
    svcs, _m, product = _world()
    svcs.inventory_service.register_movement(InventoryMovementCreateDTO(
        product_id=product.id, movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
        quantity=Q("2000.000"), unit="kg", movement_date=TODAY - timedelta(days=1),
    ))
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Mercado", buyer_type=BuyerType.MERCADO))
    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(buyer_id=buyer.id, sale_date=TODAY, items=[
            SaleItemCreateDTO(product_id=product.id, quantity=Q("1500.000"), unit="kg", unit_price=Q("10.00")),
        ]),
        defer_stock_exit=True,
    )
    svcs.sale_delivery_service.record_event(SaleDeliveryCreateDTO(
        command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id,
        delivery_type=SaleDeliveryType.DELIVERY, quantity=Q("1200.000"), delivery_date=TODAY,
        accepted_quantity=Q("1200.000"),
    ))
    dlg = SaleDeliveriesDialog(svcs.sale_delivery_service, sale)
    assert dlg.summary_table.item(0, 1).text() == "1.500,0 kg"
    assert dlg.events_table.item(0, 3).text() == "1.200,0 kg"
