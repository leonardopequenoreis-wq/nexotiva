# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Simulação UX — Jornada 04: Venda completa.

Percorre o ciclo comercial real em PySide6 offscreen com dados sintéticos:
comprador, venda com vários itens, entrega parcial, aceite do comprador,
destino de recusa, bloqueio de devolução após aceite em contrato, devolução
em venda avulsa, título a receber, pagamento parcial e total, e cancelamento.
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
)

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    BuyerUpdateDTO,
    CommercialContractCreateDTO,
    ContractItemCreateDTO,
    InventoryMovementCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import (
    PermissionDeniedError,
    ValidationError,
)
from coopera.domain.value_objects import (
    BuyerType,
    MovementType,
    PaymentStatus,
    RejectionDestination,
    SaleDeliveryType,
    SaleStatus,
    TitleStatus,
    TitleType,
    UserRole,
)
from coopera.presentation.dialogs.buyer_dialog import BuyerDialog
from coopera.presentation.dialogs.sale_deliveries_dialog import (
    DeliveryAcceptanceDialog,
    RejectionDestinationDialog,
    SaleDeliveriesDialog,
    SaleDeliveryEventDialog,
)
from coopera.presentation.dialogs.sale_dialog import SaleDialog
from coopera.presentation.views.sales_view import SalesView
from coopera.presentation.views.titles_panel import (
    SettleTitleDialog,
    TitleDialog,
    TitlesPanel,
)


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _set_role(role: UserRole, username: str) -> None:
    SessionContext.set_current_user(
        UserDTO(
            id=str(uuid4()),
            username=username,
            full_name=f"Operador {username.title()}",
            role=role,
            is_active=True,
            must_change_password=False,
        )
    )


def _capture_message_boxes(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, str, str, object]]:
    calls: list[tuple[str, str, str, object]] = []

    def _record(kind: str):
        def _handler(_parent, title, text, *args, **kwargs):
            default_btn = args[1] if len(args) > 1 else kwargs.get("defaultButton")
            calls.append((kind, str(title), str(text), default_btn))
            return QMessageBox.StandardButton.Ok

        return _handler

    monkeypatch.setattr(QMessageBox, "information", _record("info"))
    monkeypatch.setattr(QMessageBox, "warning", _record("warning"))
    monkeypatch.setattr(QMessageBox, "critical", _record("critical"))

    def _question(_parent, title, text, *args, **kwargs):
        default_btn = args[1] if len(args) > 1 else kwargs.get("defaultButton")
        calls.append(("question", str(title), str(text), default_btn))
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", _question)
    return calls


def _seed_products_with_stock(services):
    p1 = services.product_service.create_product(
        ProductCreateDTO(
            name="Açaí (Polpa)",
            category="Polpas",
            default_unit="kg",
            code="POL-01",
        )
    )
    p2 = services.product_service.create_product(
        ProductCreateDTO(
            name="Castanha-do-Brasil",
            category="Oleaginosas",
            default_unit="kg",
            code="CAS-01",
        )
    )
    for prod, qty in ((p1, Decimal("200.000")), (p2, Decimal("150.000"))):
        services.inventory_service.register_movement(
            InventoryMovementCreateDTO(
                product_id=prod.id,
                movement_type=MovementType.ENTRY_PRODUCTION,
                quantity=qty,
                unit="kg",
                movement_date=date.today(),
            )
        )
    return p1, p2


def test_jornada04_caminho_feliz_venda_entrega_aceite_titulo_pagamento_devolucao_e_cancelamento(
    db_session, monkeypatch
):
    """Fluxo completo da Jornada 04: comprador, venda multi-item, entrega/aceite, bloqueio em contrato, título e cancelamento."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)
    _set_role(UserRole.GESTOR, "gestor_vendas")
    p1, p2 = _seed_products_with_stock(services)

    sales_view = SalesView(
        services.sale_service,
        services.buyer_service,
        services.product_service,
        sale_delivery_service=services.sale_delivery_service,
        stock_reservation_service=services.stock_reservation_service,
    )
    sales_view.refresh()

    # 1. Cadastrar comprador via SalesView + BuyerDialog
    def _fill_buyer(dlg: BuyerDialog) -> int:
        dlg.name_input.setText("Prefeitura Municipal de Marajó")
        dlg.doc_input.setText("11.222.333/0001-81")
        dlg.phone_input.setText("91999112233")
        dlg.email_input.setText("compras@marajo.sintetico.br")
        dlg.type_combo.setCurrentIndex(dlg.type_combo.findData(BuyerType.PUBLICO))
        dlg._on_save()
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(BuyerDialog, "exec", _fill_buyer)
    sales_view._open_new_buyer()
    buyers = services.buyer_service.list_buyers()
    assert len(buyers) == 1
    buyer = buyers[0]
    assert buyer.name == "Prefeitura Municipal de Marajó"

    # 2. Venda com 2 itens (quantidades e preços com vírgula) via SaleDialog
    def _fill_sale(dlg: SaleDialog) -> int:
        dlg.buyer_combo.setCurrentIndex(0)
        idx1 = dlg.prod_combo.findText("Açaí (Polpa) (kg)")
        idx2 = dlg.prod_combo.findText("Castanha-do-Brasil (kg)")
        assert idx1 >= 0 and idx2 >= 0

        dlg.prod_combo.setCurrentIndex(idx1)
        dlg.qty_input.setText("25,500")
        dlg.price_input.setText("18,00")
        dlg._on_add_item()

        dlg.prod_combo.setCurrentIndex(idx2)
        dlg.qty_input.setText("10,000")
        dlg.price_input.setText("32,50")
        dlg._on_add_item()

        assert len(dlg.items_data) == 2
        assert dlg._compute_total() == Decimal("784.00")
        dlg._on_save()
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(SaleDialog, "exec", _fill_sale)
    sales_view._open_new_sale_dialog()
    assert len(sales_view.current_sales) == 1
    sale = sales_view.current_sales[0]
    assert sale.total_amount == Decimal("784.00")
    assert sale.payment_status == PaymentStatus.PENDING

    # 3. Pagamento parcial (R$ 300,00) e depois total (R$ 484,00) pela SalesView com lançamento no Financeiro
    tx_before = len(services.finance_service.list_transactions())
    sales_view.table.selectRow(0)
    amounts_to_pay = iter(["300,00", "484,00"])

    def _fill_payment(dlg: QDialog) -> int:
        direct_edits = [e for e in dlg.findChildren(QLineEdit) if e.parent() is dlg]
        direct_edits[0].setText(next(amounts_to_pay))
        return int(QDialog.DialogCode.Accepted)

    with patch.object(QDialog, "exec", _fill_payment):
        sales_view._open_register_payment_dialog()
    assert sales_view.current_sales[0].payment_status == PaymentStatus.PARTIALLY_PAID
    tx_after_partial = services.finance_service.list_transactions()
    assert len(tx_after_partial) == tx_before + 1
    assert tx_after_partial[0].amount == Decimal("300.00")

    sales_view.table.selectRow(0)
    with patch.object(QDialog, "exec", _fill_payment):
        sales_view._open_register_payment_dialog()
    assert sales_view.current_sales[0].payment_status == PaymentStatus.PAID
    tx_after_full = services.finance_service.list_transactions()
    assert len(tx_after_full) == tx_before + 2
    assert {tx.amount for tx in tx_after_full} >= {Decimal("300.00"), Decimal("484.00")}

    # 4. Devolução em venda avulsa (sem contrato): 5 kg voltam ao estoque próprio
    bal_before_ret = services.inventory_service.get_product_balance(p1.id).balance
    dlg_ret = SaleDeliveryEventDialog(
        services.sale_delivery_service,
        sale,
        SaleDeliveryType.RETURN,
    )
    dlg_ret.qty_input.setText("5,000")
    dlg_ret.doc_input.setText("Termo Devolução #01")
    dlg_ret._on_save()
    assert dlg_ret.result() == QDialog.DialogCode.Accepted
    assert services.inventory_service.get_product_balance(p1.id).balance == bal_before_ret + Decimal("5.000")

    # 5. Venda vinculada a contrato (defer_stock_exit=True): entrega -> aceite -> destino recusa -> bloqueio devolução
    contract = services.contract_supply_service.create_contract(
        CommercialContractCreateDTO(
            buyer_id=buyer.id,
            title="Contrato PNAE 2026",
            contract_code="PNAE-2026-01",
            start_date=date.today(),
            end_date=date.today() + timedelta(days=90),
            items=[
                ContractItemCreateDTO(
                    product_id=p1.id,
                    committed_quantity=Decimal("100.000"),
                    unit="kg",
                    agreed_unit_price=Decimal("18.00"),
                )
            ],
        )
    )
    sale_contract = services.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[
                SaleItemCreateDTO(
                    product_id=p1.id,
                    quantity=Decimal("40.000"),
                    unit="kg",
                    unit_price=Decimal("18.00"),
                )
            ],
            payment_status=PaymentStatus.PENDING,
        ),
        defer_stock_exit=True,
    )
    services.contract_fulfillment_service.link_sale_item(
        command_id=f"cmd-link-{uuid4()}",
        contract_item_id=contract.items[0].id,
        sale_item_id=sale_contract.items[0].id,
    )

    deliveries_dlg = SaleDeliveriesDialog(
        services.sale_delivery_service,
        sale_contract,
        reservation_service=services.stock_reservation_service,
    )
    # 5a. Entrega parcial (40 kg sem aceite imediato)
    dlg_del = SaleDeliveryEventDialog(
        services.sale_delivery_service,
        sale_contract,
        SaleDeliveryType.DELIVERY,
    )
    dlg_del.qty_input.setText("40,000")
    dlg_del.doc_input.setText("Romaneio #01")
    dlg_del._on_save()
    assert dlg_del.result() == QDialog.DialogCode.Accepted
    assert dlg_del.created_event is not None

    # 5b. Aceite parcial (35 kg aceitos, 5 kg recusados)
    dlg_acc = DeliveryAcceptanceDialog(services.sale_delivery_service, dlg_del.created_event)
    dlg_acc.accepted_input.setText("35,000")
    dlg_acc._on_save()
    assert dlg_acc.result() == QDialog.DialogCode.Accepted
    assert dlg_acc.updated_event is not None
    assert dlg_acc.updated_event.rejected_quantity == Decimal("5.000")

    # 5c. Destino da quantidade recusada (volta ao estoque)
    dlg_dest = RejectionDestinationDialog(services.sale_delivery_service, dlg_acc.updated_event)
    idx_stock = dlg_dest.dest_combo.findData(RejectionDestination.RETURNED_TO_STOCK)
    dlg_dest.dest_combo.setCurrentIndex(idx_stock)
    dlg_dest._on_save()
    assert dlg_dest.result() == QDialog.DialogCode.Accepted

    # 5d. Bloqueio de devolução após aceite em contrato (decisão 11/12/2026: "Manter bloqueado")
    calls.clear()
    dlg_blocked_ret = SaleDeliveryEventDialog(
        services.sale_delivery_service,
        sale_contract,
        SaleDeliveryType.RETURN,
    )
    dlg_blocked_ret.qty_input.setText("5,000")
    dlg_blocked_ret._on_save()
    assert dlg_blocked_ret.result() != QDialog.DialogCode.Accepted
    assert any(k == "warning" and "contrato" in msg.lower() for k, _, msg, _ in calls)
    deliveries_dlg.refresh()
    assert deliveries_dlg.events_table.rowCount() == 1

    # 6. Título a receber + baixa parcial e quitação total via TitlesPanel
    titles_panel = TitlesPanel(services.title_service, services.member_service)
    titles_panel.refresh()
    assert titles_panel.sales_table.rowCount() == 1  # sale_contract ainda está a receber

    dlg_title = TitleDialog(services.title_service, [])
    idx_rec = dlg_title.type_combo.findData(TitleType.RECEIVABLE)
    dlg_title.type_combo.setCurrentIndex(idx_rec)
    dlg_title.desc_input.setText("Parcela convênio comercial")
    dlg_title.amount_input.setText("500,00")
    dlg_title._on_save()
    assert dlg_title.result() == QDialog.DialogCode.Accepted
    assert len(dlg_title.created_titles) == 1
    title_dto = dlg_title.created_titles[0]

    # Baixa parcial R$ 200,00
    dlg_settle1 = SettleTitleDialog(services.title_service, title_dto)
    dlg_settle1.amount_input.setText("200,00")
    dlg_settle1._on_confirm()
    assert dlg_settle1.result() == QDialog.DialogCode.Accepted

    titles_panel.refresh()
    updated_title = titles_panel.current_titles[0]
    assert updated_title.status == TitleStatus.PARTIALLY_SETTLED
    assert updated_title.remaining_amount == Decimal("300.00")

    # Baixa final R$ 300,00
    dlg_settle2 = SettleTitleDialog(services.title_service, updated_title)
    dlg_settle2._on_confirm()
    assert dlg_settle2.result() == QDialog.DialogCode.Accepted

    titles_panel.refresh()
    assert titles_panel.current_titles[0].status == TitleStatus.SETTLED

    # 7. Cancelamento de venda estorna estoque
    bal_before_cancel_sale = services.inventory_service.get_product_balance(p2.id).balance
    sale_to_cancel = services.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[
                SaleItemCreateDTO(
                    product_id=p2.id,
                    quantity=Decimal("10.000"),
                    unit="kg",
                    unit_price=Decimal("30.00"),
                )
            ],
            payment_status=PaymentStatus.PENDING,
        )
    )
    assert services.inventory_service.get_product_balance(p2.id).balance == bal_before_cancel_sale - Decimal("10.000")
    sales_view.refresh()
    for row in range(sales_view.table.rowCount()):
        s_row = sales_view.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if s_row.id == sale_to_cancel.id:
            sales_view.table.selectRow(row)
            break
    sales_view._cancel_selected_sale()
    cancelled = services.sale_service.get_sale(sale_to_cancel.id)
    assert cancelled is not None and cancelled.status == SaleStatus.CANCELLED
    assert services.inventory_service.get_product_balance(p2.id).balance == bal_before_cancel_sale

    assert not any(k == "critical" for k, _, _, _ in calls)


def test_jornada04_desvios_realistas_e_permissoes(db_session, monkeypatch):
    """Desvios realistas: campos obrigatórios, estoque insuficiente e restrições do perfil CONSULTA."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)
    _set_role(UserRole.GESTOR, "gestor_vendas")
    p1, _ = _seed_products_with_stock(services)
    buyer = services.buyer_service.create_buyer(
        BuyerCreateDTO(name="Mercado Amazônico", buyer_type=BuyerType.MERCADO)
    )

    # Desvio 1: BuyerDialog recusa nome vazio
    dlg_b = BuyerDialog()
    dlg_b.name_input.setText("   ")
    dlg_b._on_save()
    assert dlg_b.result() != QDialog.DialogCode.Accepted
    assert any(k == "warning" and "obrigatório" in msg.lower() for k, _, msg, _ in calls)

    # Desvio 2: SaleDialog recusa sem comprador, sem itens e com quantidade/preço inválidos
    calls.clear()
    dlg_s = SaleDialog(buyers=[buyer], products=[p1])
    dlg_s._on_save()
    assert dlg_s.result() != QDialog.DialogCode.Accepted
    dlg_s.buyer_combo.setCurrentIndex(0)
    dlg_s._on_save()
    assert dlg_s.result() != QDialog.DialogCode.Accepted
    dlg_s.qty_input.setText("abc")
    dlg_s.price_input.setText("10,00")
    dlg_s._on_add_item()
    assert len(dlg_s.items_data) == 0
    dlg_s.qty_input.setText("5,000")
    dlg_s.price_input.setText("-1,00")
    dlg_s._on_add_item()
    assert len(dlg_s.items_data) == 0
    assert len([c for c in calls if c[0] == "warning"]) == 4

    # Desvio 3: Estoque insuficiente bloqueado no serviço
    with pytest.raises(ValidationError, match="Estoque insuficiente"):
        services.sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=buyer.id,
                sale_date=date.today(),
                items=[
                    SaleItemCreateDTO(
                        product_id=p1.id,
                        quantity=Decimal("999.000"),
                        unit="kg",
                        unit_price=Decimal("10.00"),
                    )
                ],
            )
        )

    # Desvio 4: Perfil CONSULTA bloqueado nas telas e nos serviços
    _set_role(UserRole.CONSULTA, "consulta_vendas")
    sv = SalesView(
        services.sale_service,
        services.buyer_service,
        services.product_service,
        sale_delivery_service=services.sale_delivery_service,
    )
    sv.refresh()
    assert not sv.btn_new_sale.isEnabled()
    assert not sv.btn_buyers.isEnabled()
    assert not sv.btn_register_payment.isEnabled()
    assert not sv.btn_cancel_sale.isEnabled()

    tp = TitlesPanel(services.title_service, services.member_service)
    tp.refresh()
    assert not tp.btn_new_title.isEnabled()

    with pytest.raises(PermissionDeniedError):
        services.buyer_service.create_buyer(
            BuyerCreateDTO(name="Outro Comprador", buyer_type=BuyerType.ATACADISTA)
        )


# ---------------------------------------------------------------------------
# Atritos detectados na simulação da Jornada 04 (asserções do comportamento esperado)
# ---------------------------------------------------------------------------


def test_jornada04_atrito_j4_01_bloqueio_pagamento_venda_na_tela_com_financeiro(
    db_session, monkeypatch
):
    """J4-01 (BLOQUEIO): dar baixa de pagamento pela SalesView com lançamento no Financeiro não pode quebrar."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)
    _set_role(UserRole.GESTOR, "gestor_vendas")
    p1, _ = _seed_products_with_stock(services)
    buyer = services.buyer_service.create_buyer(
        BuyerCreateDTO(name="Prefeitura Municipal de Marajó", buyer_type=BuyerType.PUBLICO)
    )
    services.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[
                SaleItemCreateDTO(
                    product_id=p1.id,
                    quantity=Decimal("10.000"),
                    unit="kg",
                    unit_price=Decimal("20.00"),
                )
            ],
            payment_status=PaymentStatus.PENDING,
        )
    )

    sales_view = SalesView(services.sale_service, services.buyer_service, services.product_service)
    sales_view.refresh()
    sales_view.table.selectRow(0)

    # Primeiro tenta valor inválido ("abc") -> avisa, preserva formulário e botões não confirmam por Enter;
    # depois confirma parcela R$ 80,00 e em seguida quitação R$ 120,00 (cada uma gerando 1 entrada no Financeiro).
    tx_before = len(services.finance_service.list_transactions())
    step = {"n": 0}

    def _fill_partial_with_invalid_first(dlg: QDialog) -> int:
        step["n"] += 1
        for btn in dlg.findChildren(QPushButton):
            assert not btn.isDefault() and not btn.autoDefault(), (
                f"J4-01: botão '{btn.text()}' no diálogo de pagamento permite confirmação por Enter."
            )
        direct_edits = [e for e in dlg.findChildren(QLineEdit) if e.parent() is dlg]
        if step["n"] == 1:
            direct_edits[0].setText("abc")
            direct_edits[1].setText("Obs preservada")
            return int(QDialog.DialogCode.Accepted)
        assert direct_edits[1].text() == "Obs preservada"
        direct_edits[0].setText("80,00")
        return int(QDialog.DialogCode.Accepted)

    with patch.object(QDialog, "exec", _fill_partial_with_invalid_first):
        sales_view._open_register_payment_dialog()

    assert step["n"] == 2
    assert any(k == "warning" for k, _, _, _ in calls)
    assert not any(k == "critical" for k, _, _, _ in calls)
    assert sales_view.current_sales[0].payment_status == PaymentStatus.PARTIALLY_PAID
    assert len(services.finance_service.list_transactions()) == tx_before + 1

    # Quitação restante (R$ 120,00) -> 1 nova entrada no Financeiro
    sales_view.table.selectRow(0)

    def _fill_remaining(dlg: QDialog) -> int:
        direct_edits = [e for e in dlg.findChildren(QLineEdit) if e.parent() is dlg]
        assert direct_edits[0].text() == "120,00"
        return int(QDialog.DialogCode.Accepted)

    with patch.object(QDialog, "exec", _fill_remaining):
        sales_view._open_register_payment_dialog()

    assert sales_view.current_sales[0].payment_status == PaymentStatus.PAID
    assert len(services.finance_service.list_transactions()) == tx_before + 2
    assert not any(k == "critical" for k, _, _, _ in calls)


def test_jornada04_atrito_j4_02_busca_comprador_sem_acento_e_cnpj_duplicado_mascara(db_session):
    """J4-02 (ERRO): busca de compradores ignora acentos/caixa e CPF/CNPJ duplicado trata máscara equivalente."""
    _qapp()
    services = build_application_services(db_session)
    b1 = services.buyer_service.create_buyer(
        BuyerCreateDTO(
            name="Órgão Público Municipal",
            buyer_type=BuyerType.PUBLICO,
            document="11.222.333/0001-81",
        )
    )
    b2 = services.buyer_service.create_buyer(
        BuyerCreateDTO(
            name="Comércio Açaí & Polpas",
            buyer_type=BuyerType.DISTRIBUIDOR,
        )
    )

    for query, expected in (
        ("orgao", "Órgão Público Municipal"),
        ("ÓRGÃO", "Órgão Público Municipal"),
        ("acai", "Comércio Açaí & Polpas"),
        ("comercio", "Comércio Açaí & Polpas"),
    ):
        found = [b.name for b in services.buyer_service.search_buyers(query)]
        assert expected in found, (
            f"J4-01: busca por '{query}' não encontrou '{expected}' (retornou {found})."
        )

    # Mesmo CNPJ com máscara deve ser recusado como duplicado na criação
    with pytest.raises(ValidationError):
        services.buyer_service.create_buyer(
            BuyerCreateDTO(
                name="Outro Órgão",
                buyer_type=BuyerType.PUBLICO,
                document="11.222.333/0001-81",
            )
        )

    # Na edição, o próprio comprador mantém seu CNPJ com máscara sem conflito consigo mesmo
    updated = services.buyer_service.update_buyer(
        BuyerUpdateDTO(
            id=b1.id,
            name="Órgão Público Municipal",
            buyer_type=BuyerType.PUBLICO,
            document="11.222.333/0001-81",
            is_active=True,
        )
    )
    assert updated.id == b1.id

    # Mas editar outro comprador para usar o mesmo CNPJ (com ou sem máscara) deve ser bloqueado
    with pytest.raises(ValidationError):
        services.buyer_service.update_buyer(
            BuyerUpdateDTO(
                id=b2.id,
                name="Comércio Açaí & Polpas",
                buyer_type=BuyerType.DISTRIBUIDOR,
                document="11.222.333/0001-81",
                is_active=True,
            )
        )


def test_jornada04_atrito_j4_03_venda_sem_produtos_e_comprador_preserva_dados_em_erro(
    db_session, monkeypatch
):
    """J4-03 (ERRO/CONFUSÃO): sem produtos ativos avisa antes de abrir SaleDialog; BuyerDialog preserva dados em erro."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)
    services.buyer_service.create_buyer(
        BuyerCreateDTO(
            name="Feira Central",
            buyer_type=BuyerType.FEIRANTE,
            document="11.444.777/0001-61",
        )
    )

    sales_view = SalesView(services.sale_service, services.buyer_service, services.product_service)
    opened = {"count": 0}
    monkeypatch.setattr(
        SaleDialog,
        "exec",
        lambda _self: (
            opened.__setitem__("count", opened["count"] + 1) or int(QDialog.DialogCode.Rejected)
        ),
    )
    sales_view._open_new_sale_dialog()
    assert opened["count"] == 0, (
        "J4-02: SalesView abriu SaleDialog vazio quando não há produtos ativos no catálogo."
    )
    assert any(k == "warning" and "produto" in msg.lower() for k, _, msg, _ in calls)

    # Decisão de produto: "Observações" oculto no BuyerDialog (sem coluna notes em buyers)
    assert BuyerDialog().notes_input.isHidden()

    # Novo comprador com documento duplicado deve manter o diálogo em loop (preservando dados)
    calls.clear()
    exec_calls = {"n": 0}

    def _dup_buyer(dlg: BuyerDialog) -> int:
        exec_calls["n"] += 1
        if exec_calls["n"] == 1:
            dlg.name_input.setText("Feira Duplicada")
            dlg.doc_input.setText("11444777000161")
            return int(QDialog.DialogCode.Accepted)
        assert dlg.name_input.text() == "Feira Duplicada"
        return int(QDialog.DialogCode.Rejected)

    monkeypatch.setattr(BuyerDialog, "exec", _dup_buyer)
    sales_view._open_new_buyer()
    assert exec_calls["n"] == 2, (
        "J4-02: _open_new_buyer fechou o BuyerDialog no 1º erro de domínio em vez de preservar os dados."
    )


def test_jornada04_atrito_j4_04_entregas_trata_quantidade_invalida_com_warning_e_enter_seguro(
    db_session, monkeypatch
):
    """J4-04 (ERRO/CONFUSÃO): quantidade inválida em entrega/devolução usa warning (não critical) e Enter não confirma."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)
    p1, _ = _seed_products_with_stock(services)
    buyer = services.buyer_service.create_buyer(
        BuyerCreateDTO(name="Escola Estadual", buyer_type=BuyerType.INSTITUCIONAL)
    )
    sale = services.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[
                SaleItemCreateDTO(
                    product_id=p1.id,
                    quantity=Decimal("20.000"),
                    unit="kg",
                    unit_price=Decimal("15.00"),
                )
            ],
        ),
        defer_stock_exit=True,
    )

    dlg = SaleDeliveryEventDialog(services.sale_delivery_service, sale, SaleDeliveryType.DELIVERY)
    assert not dlg.btn_save.isDefault() and not dlg.btn_save.autoDefault(), (
        "J4-03: SaleDeliveryEventDialog.btn_save permite confirmação acidental com Enter."
    )
    assert not dlg.btn_cancel.isDefault() and not dlg.btn_cancel.autoDefault()

    dlg.qty_input.setText("abc")
    dlg._on_save()
    assert not any(k == "critical" for k, _, _, _ in calls), (
        f"J4-03: SaleDeliveryEventDialog exibiu QMessageBox.critical para quantidade inválida: {calls}"
    )
    assert any(k == "warning" for k, _, _, _ in calls)


def test_jornada04_atrito_j4_05_titulos_e_baixa_tratam_valor_invalido_com_warning_e_enter_seguro(
    db_session, monkeypatch
):
    """J4-05 (ERRO/CONFUSÃO): valor inválido em Título e Baixa usa warning (não critical) e Enter não confirma."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)

    dlg_t = TitleDialog(services.title_service, [])
    assert not dlg_t.btn_save.isDefault() and not dlg_t.btn_save.autoDefault(), (
        "J4-04: TitleDialog.btn_save permite emissão acidental com Enter."
    )
    dlg_t.desc_input.setText("Teste título")
    dlg_t.amount_input.setText("abc")
    dlg_t._on_save()
    assert not any(k == "critical" for k, _, _, _ in calls), (
        f"J4-04: TitleDialog exibiu QMessageBox.critical para valor inválido: {calls}"
    )
    assert any(k == "warning" for k, _, _, _ in calls)

    # Criar título válido para testar SettleTitleDialog
    dlg_t.amount_input.setText("100,00")
    dlg_t._on_save()
    assert len(dlg_t.created_titles) == 1

    calls.clear()
    dlg_s = SettleTitleDialog(services.title_service, dlg_t.created_titles[0])
    assert not dlg_s.btn_confirm.isDefault() and not dlg_s.btn_confirm.autoDefault(), (
        "J4-04: SettleTitleDialog.btn_confirm permite baixa financeira acidental com Enter."
    )
    dlg_s.amount_input.setText("abc")
    dlg_s._on_confirm()
    assert not any(k == "critical" for k, _, _, _ in calls), (
        f"J4-04: SettleTitleDialog exibiu QMessageBox.critical para valor inválido: {calls}"
    )
    assert any(k == "warning" for k, _, _, _ in calls)


def test_jornada04_atrito_j4_06_dicas_botoes_desabilitados_vendas_e_entregas(db_session):
    """J4-06 (CONFUSÃO/ACESSIBILIDADE): botões desabilitados em SalesView e SaleDeliveriesDialog explicam o motivo."""
    _qapp()
    services = build_application_services(db_session)
    p1, _ = _seed_products_with_stock(services)
    buyer = services.buyer_service.create_buyer(
        BuyerCreateDTO(name="Cooperativa Parceira", buyer_type=BuyerType.ATACADISTA)
    )
    sale = services.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[
                SaleItemCreateDTO(
                    product_id=p1.id,
                    quantity=Decimal("10.000"),
                    unit="kg",
                    unit_price=Decimal("20.00"),
                )
            ],
        )
    )

    _set_role(UserRole.CONSULTA, "consulta_vendas")
    sv = SalesView(
        services.sale_service,
        services.buyer_service,
        services.product_service,
        sale_delivery_service=services.sale_delivery_service,
    )
    sv.refresh()
    assert "perfil" in sv.btn_new_sale.toolTip().lower(), (
        f"J4-05: SalesView.btn_new_sale desabilitado para CONSULTA sem explicação: '{sv.btn_new_sale.toolTip()}'"
    )
    assert "perfil" in sv.btn_cancel_sale.toolTip().lower()

    _set_role(UserRole.GESTOR, "gestor_vendas")
    deliveries_dlg = SaleDeliveriesDialog(services.sale_delivery_service, sale)
    assert deliveries_dlg.btn_acceptance.toolTip().strip(), (
        "J4-05: SaleDeliveriesDialog.btn_acceptance sem tooltip explicativo ao ficar desabilitado."
    )
    assert deliveries_dlg.btn_destination.toolTip().strip(), (
        "J4-05: SaleDeliveriesDialog.btn_destination sem tooltip explicativo ao ficar desabilitado."
    )


def test_jornada04_atrito_j4_07_formato_data_br_e_busca_comprador_no_sale_dialog(db_session):
    """J4-07 (CONFUSÃO/ATRITO): SaleDialog usa formato dd/MM/yyyy e busca de comprador tolerante a acentos."""
    _qapp()
    services = build_application_services(db_session)
    p1, _ = _seed_products_with_stock(services)
    buyer = services.buyer_service.create_buyer(
        BuyerCreateDTO(name="Órgão Público Municipal", buyer_type=BuyerType.PUBLICO)
    )

    dlg = SaleDialog(buyers=[buyer], products=[p1])
    assert dlg.date_input.displayFormat() == "dd/MM/yyyy", (
        f"J4-06: SaleDialog.date_input usa formato '{dlg.date_input.displayFormat()}' em vez de 'dd/MM/yyyy'."
    )
    assert dlg.buyer_combo.isEditable(), (
        "J4-06: SaleDialog.buyer_combo não permite digitar para buscar comprador."
    )
    completer = dlg.buyer_combo.completer()
    assert completer is not None
    completer.setCompletionPrefix("orgao")
    matches = [
        completer.completionModel().index(i, 0).data(Qt.ItemDataRole.DisplayRole)
        for i in range(completer.completionCount())
    ]
    assert any("Órgão Público Municipal" in str(m) for m in matches)


def test_jornada04_atrito_j4_08_motivo_vazio_em_titulos_avisa_e_cancelar_venda_padrao_nao(
    db_session, monkeypatch
):
    """J4-08 (CONFUSÃO): motivo vazio ao cancelar título avisa o operador; cancelar venda tem 'Não' como padrão."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)
    p1, _ = _seed_products_with_stock(services)
    buyer = services.buyer_service.create_buyer(
        BuyerCreateDTO(name="Distribuidor Belém", buyer_type=BuyerType.DISTRIBUIDOR)
    )
    services.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[
                SaleItemCreateDTO(
                    product_id=p1.id,
                    quantity=Decimal("5.000"),
                    unit="kg",
                    unit_price=Decimal("20.00"),
                )
            ],
        )
    )

    # (a) Cancelar título com motivo em branco avisa e permite preencher na segunda tentativa
    dlg_t = TitleDialog(services.title_service, [])
    dlg_t.desc_input.setText("Título teste cancelamento")
    dlg_t.amount_input.setText("80,00")
    dlg_t._on_save()

    tp = TitlesPanel(services.title_service, services.member_service)
    tp.refresh()
    tp.table.selectRow(0)
    prompts = iter([("   ", True), ("Cancelado a pedido", True)])
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_kw: next(prompts))
    calls.clear()
    tp.cancel_selected_title()
    assert any(k == "warning" and "motivo" in msg.lower() for k, _, msg, _ in calls), (
        "J4-07: cancelar título com motivo em branco retornou silenciosamente sem avisar o operador."
    )
    tp.refresh()
    assert tp.current_titles[0].status == TitleStatus.CANCELLED

    # (b) Cancelar venda deve usar QMessageBox.StandardButton.No como padrão
    sv = SalesView(services.sale_service, services.buyer_service, services.product_service)
    sv.refresh()
    sv.table.selectRow(0)
    calls.clear()
    sv._cancel_selected_sale()
    q_calls = [c for c in calls if c[0] == "question"]
    assert q_calls and q_calls[0][3] == QMessageBox.StandardButton.No, (
        f"J4-07: confirmação de cancelamento de venda não define 'No' como botão padrão: {q_calls}"
    )
