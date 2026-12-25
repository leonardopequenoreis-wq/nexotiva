# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Simulação de UX — Jornada 05 (Inc 193): Contrato de fornecimento.

Cobre o fluxo completo de ponta a ponta (caminho feliz), desvios realistas, permissões
e os seis grupos de correções (J5-01 a J5-06) em `ContractsSupplyPanel` e `LogisticsPanel`.
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QLineEdit,
    QMessageBox,
    QPushButton,
)

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CollectionPointCreateDTO,
    CollectionScheduleCreateDTO,
    CommercialContractCreateDTO,
    ContractItemCreateDTO,
    CustodyAuthorizationCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleDeliveryCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError
from coopera.domain.value_objects import (
    BuyerType,
    LogisticsDirection,
    LogisticsScheduleStatus,
    SaleDeliveryType,
    UserRole,
)
from coopera.presentation.views.contracts_supply_panel import (
    ContractsSupplyPanel,
    LinkSaleItemDialog,
    ManualContractDeliveryDialog,
    NewContractDialog,
    NewMemberCommitmentDialog,
)
from coopera.presentation.views.logistics_panel import (
    CompleteScheduleDialog,
    GenerateReceivingDialog,
    LogisticsPanel,
    NewCollectionPointDialog,
    NewScheduleDialog,
)
from coopera.presentation.views.receiving_view import ReceivingView

D = Decimal


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _login(role: UserRole = UserRole.GESTOR, username: str | None = None) -> None:
    SessionContext.set_current_user(
        UserDTO(
            id=str(uuid4()),
            username=username or f"ux.j5.{role.value.lower()}",
            full_name=f"Operador {role.value}",
            role=role,
        )
    )


def _col(table, header: str) -> int:
    for idx in range(table.columnCount()):
        item = table.horizontalHeaderItem(idx)
        if item is not None and item.text() == header:
            return idx
    raise AssertionError(f"Coluna não encontrada: {header}")


def _direct_line_edits(dlg: QDialog) -> list[QLineEdit]:
    """Retorna apenas QLineEdits filhos diretos do diálogo (ignora internos de QDateEdit/QComboBox)."""
    return [ed for ed in dlg.findChildren(QLineEdit) if ed.parent() is dlg]


def _completer_matches(combo: QComboBox, query: str) -> list[str]:
    completer = combo.completer()
    assert completer is not None, "Combo pesquisável deve possuir QCompleter"
    completer.setCompletionPrefix(query)
    model = completer.completionModel()
    return [model.index(r, 0).data(Qt.ItemDataRole.DisplayRole) for r in range(model.rowCount())]


def _assert_buttons_no_enter_default(dlg: QDialog) -> None:
    buttons = dlg.findChildren(QPushButton)
    assert buttons, f"Diálogo {type(dlg).__name__} deveria ter botões"
    for btn in buttons:
        assert not btn.isDefault(), f"Botão '{btn.text()}' de {type(dlg).__name__} não deve ser default"
        assert not btn.autoDefault(), f"Botão '{btn.text()}' de {type(dlg).__name__} não deve ter autoDefault"


def _setup_world(*, with_buyer: bool = True, with_member: bool = True, with_product: bool = True):
    _qapp()
    _login(UserRole.GESTOR)
    svcs = build_application_services()
    buyer = (
        svcs.buyer_service.create_buyer(
            BuyerCreateDTO(
                name="Prefeitura Municipal de Igarapé-Miri (PNAE)",
                document="11.222.333/0001-81",
                buyer_type=BuyerType.PUBLICO,
            )
        )
        if with_buyer
        else None
    )
    member = (
        svcs.member_service.create_member(
            MemberCreateDTO(name="João Conceição", community="Comunidade Rio Claro")
        )
        if with_member
        else None
    )
    product = (
        svcs.product_service.create_product(
            ProductCreateDTO(name="Açaí (Fruto)", default_unit="kg", category="Fruto")
        )
        if with_product
        else None
    )
    return svcs, buyer, member, product


def _build_contracts_panel(svcs) -> ContractsSupplyPanel:
    panel = ContractsSupplyPanel(
        svcs.contract_supply_service,
        svcs.buyer_service,
        svcs.product_service,
        svcs.member_service,
        contract_fulfillment_service=svcs.contract_fulfillment_service,
        sale_service=svcs.sale_service,
    )
    panel.refresh()
    return panel


def _build_logistics_panel(svcs) -> LogisticsPanel:
    panel = LogisticsPanel(
        svcs.logistics_service,
        svcs.member_service,
        svcs.product_service,
    )
    panel.refresh()
    return panel


@pytest.fixture
def captured_dialogs(monkeypatch):
    warnings: list[tuple[str, str]] = []
    infos: list[tuple[str, str]] = []
    criticals: list[tuple[str, str]] = []

    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda parent, title, text, *a, **k: (warnings.append((str(title), str(text))), QMessageBox.StandardButton.Ok)[1],
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda parent, title, text, *a, **k: (infos.append((str(title), str(text))), QMessageBox.StandardButton.Ok)[1],
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda parent, title, text, *a, **k: (criticals.append((str(title), str(text))), QMessageBox.StandardButton.Ok)[1],
    )
    return {"warnings": warnings, "infos": infos, "criticals": criticals}


def test_j5_happy_path_contrato_coleta_recebimento_vinculo_e_saldos(
    db_session, monkeypatch, captured_dialogs
):
    """Caminho feliz completo da Jornada 05 pelos diálogos reais:
    1. GESTOR cadastra contrato e oferta prevista do cooperado;
    2. TECNICO cadastra ponto de coleta, agenda coleta, conclui com volume efetivo e gera recebimento;
    3. GESTOR confere o recebimento na ReceivingView e autoriza custódia -> estoque próprio;
    4. GESTOR cria venda com entrega futura, vincula ao contrato e registra entrega + aceite parcial;
    5. GESTOR registra entrega manual dentro do saldo disponível e agenda/cancela uma expedição.
    """
    svcs, buyer, member, product = _setup_world()
    contracts_panel = _build_contracts_panel(svcs)
    logistics_panel = _build_logistics_panel(svcs)

    # 1a. GESTOR cria contrato pela interface (_on_new_contract -> NewContractDialog)
    def _exec_new_contract(dlg: QDialog):
        assert isinstance(dlg, NewContractDialog)
        dlg.ed_title.setText("Chamada PNAE 2026 — 1º Semestre")
        dlg.ed_code.setText("PNAE-2026-01")
        dlg.ed_qty.setText("100,0")
        dlg.ed_price.setText("12,50")
        dlg._on_save()
        return dlg.result()

    monkeypatch.setattr(QDialog, "exec", _exec_new_contract)
    contracts_panel._on_new_contract()

    assert contracts_panel.table_contracts.rowCount() == 1
    assert "PNAE-2026-01" in contracts_panel.table_contracts.item(0, 0).text()
    contracts_panel.table_contracts.selectRow(0)
    contracts_panel.table_items.selectRow(0)
    assert contracts_panel.table_items.rowCount() == 1
    assert "100" in contracts_panel.table_items.item(0, _col(contracts_panel.table_items, "Contratado")).text()
    assert "100" in contracts_panel.table_items.item(0, _col(contracts_panel.table_items, "Disponível")).text()

    # 1b. GESTOR registra oferta prevista do cooperado (_on_new_commitment -> NewMemberCommitmentDialog)
    def _exec_new_commitment(dlg: QDialog):
        assert isinstance(dlg, NewMemberCommitmentDialog)
        dlg.ed_qty.setText("60,0")
        dlg._on_save()
        return dlg.result()

    monkeypatch.setattr(QDialog, "exec", _exec_new_commitment)
    contracts_panel._on_new_commitment()
    assert contracts_panel.table_balance.rowCount() == 1
    assert "60" in contracts_panel.table_balance.item(0, _col(contracts_panel.table_balance, "A Chegar (Cooperados)")).text()

    # 2a. TECNICO cria ponto de coleta comunitário (_on_new_point -> NewCollectionPointDialog)
    _login(UserRole.TECNICO)
    logistics_panel.refresh()

    def _exec_new_point(dlg: QDialog):
        assert isinstance(dlg, NewCollectionPointDialog)
        dlg.ed_name.setText("Porto Comunitário Rio Claro")
        dlg.ed_comm.setText("Comunidade Rio Claro")
        idx = dlg.combo_member.findData(member.id)
        assert idx >= 0
        dlg.combo_member.setCurrentIndex(idx)
        dlg.ed_contact.setText("(91) 98888-1122")
        dlg._on_save()
        return dlg.result()

    monkeypatch.setattr(QDialog, "exec", _exec_new_point)
    logistics_panel._on_new_point()
    assert logistics_panel.table_points.rowCount() == 1
    assert logistics_panel.btn_new_sched.isEnabled()

    # 2b. TECNICO agenda coleta de 60 kg de Açaí (_on_new_schedule -> NewScheduleDialog)
    def _exec_new_schedule(dlg: QDialog):
        assert isinstance(dlg, NewScheduleDialog)
        prod_idx = next(
            i for i in range(dlg.combo_prod.count())
            if isinstance(dlg.combo_prod.itemData(i), tuple) and dlg.combo_prod.itemData(i)[0] == product.id
        )
        dlg.combo_prod.setCurrentIndex(prod_idx)
        dlg.ed_qty.setText("60,0")
        dlg.ed_veh.setText("Barco 2t")
        dlg._on_save()
        return dlg.result()

    monkeypatch.setattr(QDialog, "exec", _exec_new_schedule)
    logistics_panel._on_new_schedule()
    assert logistics_panel.table_schedules.rowCount() == 1
    logistics_panel.table_schedules.selectRow(0)

    # 2c. TECNICO conclui a coleta com 55 kg efetivos (_on_complete -> CompleteScheduleDialog)
    def _exec_complete(dlg: QDialog):
        assert isinstance(dlg, CompleteScheduleDialog)
        dlg.ed_qty.setText("55,0")
        dlg._on_save()
        return dlg.result()

    monkeypatch.setattr(QDialog, "exec", _exec_complete)
    logistics_panel._on_complete()

    # Filtro padrão ("Agendadas") esconde a concluída e exibe aviso acionável
    assert not logistics_panel.pending_receiving_label.isHidden()
    assert "1 coleta concluída aguarda" in logistics_panel.pending_receiving_label.text()

    # 2d. TECNICO alterna para Concluídas e gera o recebimento via GenerateReceivingDialog
    logistics_panel.show_completed_waiting()
    assert logistics_panel.table_schedules.rowCount() == 1
    logistics_panel.table_schedules.selectRow(0)
    assert logistics_panel.btn_gen_receiving.isEnabled()
    assert logistics_panel.table_schedules.item(0, _col(logistics_panel.table_schedules, "Recebimento")).text() == "A gerar"

    gen_dlg = GenerateReceivingDialog(
        svcs.logistics_service,
        svcs.member_service,
        logistics_panel.selected_schedule(),
        default_member_id=logistics_panel.default_member_for(logistics_panel.selected_schedule()),
    )
    assert gen_dlg.member_combo.currentData() == member.id
    gen_dlg.notes_input.setText("Coleta de sexta-feira")
    gen_dlg._on_save()
    assert gen_dlg.updated_schedule is not None and gen_dlg.updated_schedule.receiving_id
    receiving_id = gen_dlg.updated_schedule.receiving_id

    logistics_panel.refresh()
    logistics_panel.table_schedules.selectRow(0)
    assert logistics_panel.table_schedules.item(0, _col(logistics_panel.table_schedules, "Recebimento")).text() == "Gerado"
    assert not logistics_panel.btn_gen_receiving.isEnabled()

    # 3. GESTOR confere o recebimento gerado na ReceivingView e autoriza liberação de custódia -> estoque próprio
    _login(UserRole.GESTOR)
    receiving_view = ReceivingView(
        svcs.receiving_service,
        svcs.member_service,
        svcs.product_service,
        logistics_service=svcs.logistics_service,
    )
    receiving_view.refresh()
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=receiving_id,
            expected_version=1,
            accepted_quantity=D("55.000"),
            reason="Conferido na sede",
            command_id=str(uuid4()),
        )
    )
    svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=f"ux-j5-auth-{uuid4()}",
            member_id=member.id,
            product_id=product.id,
            quantity=D("55.000"),
            authorization_date=date.today(),
            document_reference="TERMO-J5-001",
            receiving_id=receiving_id,
            unit="kg",
        )
    )

    # 4a. GESTOR cria venda com entrega agendada (40 kg) e vincula ao contrato via LinkSaleItemDialog
    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[
                SaleItemCreateDTO(
                    product_id=product.id,
                    quantity=D("40.000"),
                    unit="kg",
                    unit_price=D("12.50"),
                )
            ],
        ),
        defer_stock_exit=True,
    )
    contracts_panel.refresh()
    contracts_panel.table_contracts.selectRow(0)
    contracts_panel.table_items.selectRow(0)
    item_dto = contracts_panel.selected_contract_item()
    assert item_dto is not None

    link_dlg = LinkSaleItemDialog(
        svcs.contract_fulfillment_service,
        svcs.sale_service,
        item_dto,
        buyer.id,
    )
    assert link_dlg.sale_combo.count() == 1
    link_dlg._on_save()
    assert link_dlg.created_link is not None

    contracts_panel.refresh()
    contracts_panel.table_contracts.selectRow(0)
    bal_after_link = svcs.contract_fulfillment_service.get_item_balances(item_dto.id)
    assert bal_after_link.contracted_quantity == D("100.000")
    assert bal_after_link.fulfilled_quantity == D("0.000")
    assert bal_after_link.pending_commitment_quantity == D("40.000")
    assert bal_after_link.available_quantity == D("60.000")

    # 4b. Entrega da venda com aceite parcial (35 kg aceitos, 5 kg recusados)
    delivery = svcs.sale_delivery_service.record_event(
        SaleDeliveryCreateDTO(
            command_id=f"ux-j5-del-{uuid4()}",
            sale_id=sale.id,
            sale_item_id=sale.items[0].id,
            delivery_type=SaleDeliveryType.DELIVERY,
            delivery_date=date.today(),
            quantity=D("40.000"),
        )
    )
    svcs.sale_delivery_service.register_acceptance(delivery.id, D("35.000"))

    bal_after_acc = svcs.contract_fulfillment_service.get_item_balances(item_dto.id)
    assert bal_after_acc.fulfilled_quantity == D("35.000")
    assert bal_after_acc.pending_commitment_quantity == D("5.000")
    assert bal_after_acc.unfulfilled_quantity == D("65.000")
    assert bal_after_acc.available_quantity == D("60.000")
    assert bal_after_acc.rejected_awaiting_destination_quantity == D("5.000")

    # 5a. Entrega manual dentro do disponível (20 kg <= 60 kg) via ManualContractDeliveryDialog
    contracts_panel.refresh()
    contracts_panel.table_contracts.selectRow(0)
    contracts_panel.table_items.selectRow(0)

    def _exec_manual_delivery(dlg: QDialog):
        assert isinstance(dlg, ManualContractDeliveryDialog)
        dlg.ed_qty.setText("20,0")
        dlg._on_save()
        return dlg.result()

    monkeypatch.setattr(QDialog, "exec", _exec_manual_delivery)
    contracts_panel._on_record_delivery()

    bal_after_manual = svcs.contract_fulfillment_service.get_item_balances(item_dto.id)
    assert bal_after_manual.fulfilled_quantity == D("55.000")
    assert bal_after_manual.unfulfilled_quantity == D("45.000")
    assert bal_after_manual.available_quantity == D("40.000")
    assert contracts_panel.table_contracts.item(0, _col(contracts_panel.table_contracts, "Cumprimento")).text() == "55,00%"

    # 5b. Expedição agendada e cancelada com motivo válido
    pt = svcs.logistics_service.list_collection_points(active_only=True)[0]
    disp = svcs.logistics_service.create_schedule(
        CollectionScheduleCreateDTO(
            collection_point_id=pt.id,
            scheduled_date=date.today() + timedelta(days=2),
            planned_quantity=D("35.000"),
            unit="kg",
            direction=LogisticsDirection.DISPATCH.value,
            product_id=product.id,
        )
    )
    logistics_panel.status_combo.setCurrentIndex(
        logistics_panel.status_combo.findData(LogisticsScheduleStatus.SCHEDULED.value)
    )
    logistics_panel.refresh()
    assert logistics_panel.table_schedules.rowCount() == 1
    logistics_panel.table_schedules.selectRow(0)
    monkeypatch.setattr("coopera.presentation.views.logistics_panel.ask_reason", lambda *a, **k: "Chuva forte bloqueou o ramal")
    logistics_panel._on_cancel()

    cancelled = next(
        sc for sc in svcs.logistics_service.list_schedules()
        if sc.id == disp.id
    )
    assert cancelled.status == LogisticsScheduleStatus.CANCELLED.value
    assert captured_dialogs["criticals"] == []


def test_j5_deviations_and_permissions(db_session, monkeypatch, captured_dialogs):
    """Desvios realistas e permissões:
    - Entrega manual acima do disponível (tentando invadir cota comprometida) é bloqueada com aviso e preserva valor;
    - Cancelamento com motivo vazio na logística exibe aviso;
    - Filtro de logística mantém exatamente Agendadas, Todas e Concluídas;
    - CONSULTA vê telas em modo leitura e tem escrita recusada nos serviços;
    - TECNICO pode criar oferta/ponto/coleta/recebimento, mas não cria contrato nem entrega manual.
    """
    svcs, buyer, member, product = _setup_world()
    contract = svcs.contract_supply_service.create_contract(
        CommercialContractCreateDTO(
            buyer_id=buyer.id,
            title="Contrato Escola Rural",
            start_date=date.today(),
            end_date=date.today() + timedelta(days=60),
            items=[ContractItemCreateDTO(product_id=product.id, committed_quantity=D("100.000"), unit="kg")],
        )
    )
    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[SaleItemCreateDTO(product_id=product.id, quantity=D("40.000"), unit="kg", unit_price=D("10.00"))],
        ),
        defer_stock_exit=True,
    )
    svcs.contract_fulfillment_service.link_sale_item(
        command_id=f"ux-j5-dev-{uuid4()}",
        contract_item_id=contract.items[0].id,
        sale_item_id=sale.items[0].id,
    )

    contracts_panel = _build_contracts_panel(svcs)
    contracts_panel.table_contracts.selectRow(0)
    contracts_panel.table_items.selectRow(0)

    # Tentar lançar 70 kg quando só 60 kg estão disponíveis (40 kg comprometidos com venda)
    def _exec_exceed_available(dlg: QDialog):
        assert isinstance(dlg, ManualContractDeliveryDialog)
        dlg.ed_qty.setText("70,0")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.ed_qty.text() == "70,0"
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _exec_exceed_available)
    contracts_panel._on_record_delivery()
    assert len(captured_dialogs["warnings"]) == 1
    assert "60" in captured_dialogs["warnings"][0][1]

    # Cancelamento com motivo vazio na logística deve avisar (controle que já funciona)
    pt = svcs.logistics_service.create_collection_point(
        CollectionPointCreateDTO(name="Porto Teste", community="Rio Claro", responsible_member_id=member.id)
    )
    svcs.logistics_service.create_schedule(
        CollectionScheduleCreateDTO(
            collection_point_id=pt.id,
            scheduled_date=date.today() + timedelta(days=1),
            planned_quantity=D("30.000"),
            unit="kg",
            direction=LogisticsDirection.COLLECTION.value,
            product_id=product.id,
        )
    )
    logistics_panel = _build_logistics_panel(svcs)
    assert [
        logistics_panel.status_combo.itemText(i)
        for i in range(logistics_panel.status_combo.count())
    ] == ["Agendadas", "Todas", "Concluídas"]
    logistics_panel.table_schedules.selectRow(0)
    captured_dialogs["warnings"].clear()
    monkeypatch.setattr("coopera.presentation.views.logistics_panel.ask_reason", lambda *a, **k: "")
    logistics_panel._on_cancel()
    assert len(captured_dialogs["warnings"]) == 1
    assert "motivo" in captured_dialogs["warnings"][0][1].lower()

    # Perfil CONSULTA: botões de escrita desabilitados e serviços recusam escrita
    _login(UserRole.CONSULTA)
    contracts_panel.refresh()
    logistics_panel.refresh()
    assert not contracts_panel.btn_new_contract.isEnabled()
    assert not contracts_panel.btn_new_offer.isEnabled()
    assert not contracts_panel.btn_link_sale.isEnabled()
    assert not contracts_panel.btn_record_del.isEnabled()
    assert not logistics_panel.btn_new_point.isEnabled()
    assert not logistics_panel.btn_new_sched.isEnabled()
    assert not logistics_panel.btn_complete.isEnabled()
    assert not logistics_panel.btn_cancel.isEnabled()
    assert not logistics_panel.btn_gen_receiving.isEnabled()

    with pytest.raises(PermissionDeniedError):
        svcs.contract_supply_service.create_contract(
            CommercialContractCreateDTO(
                buyer_id=buyer.id,
                title="Tentativa Consulta",
                start_date=date.today(),
                items=[ContractItemCreateDTO(product_id=product.id, committed_quantity=D("10.000"), unit="kg")],
            )
        )
    with pytest.raises(PermissionDeniedError):
        svcs.logistics_service.create_collection_point(
            CollectionPointCreateDTO(name="Porto Bloqueado", community="Rio Claro", responsible_name="Ana")
        )

    # Perfil TECNICO: pode ofertar e operar logística, mas não cria contrato nem registra entrega manual
    _login(UserRole.TECNICO)
    contracts_panel.refresh()
    contracts_panel.table_contracts.selectRow(0)
    contracts_panel.table_items.selectRow(0)
    assert not contracts_panel.btn_new_contract.isEnabled()
    assert not contracts_panel.btn_link_sale.isEnabled()
    assert not contracts_panel.btn_record_del.isEnabled()
    assert contracts_panel.btn_new_offer.isEnabled()

    logistics_panel.refresh()
    assert logistics_panel.btn_new_point.isEnabled()
    assert logistics_panel.btn_new_sched.isEnabled()

    with pytest.raises(PermissionDeniedError):
        svcs.contract_supply_service.record_item_delivery(contract.items[0].id, D("5.000"))
    assert captured_dialogs["criticals"] == []


# ---------------------------------------------------------------------------
# Verificação de correções dos atritos J5-01 a J5-06 (Inc 193)
# ---------------------------------------------------------------------------


def test_j5_01_new_contract_validation_preserves_form_ptbr_buttons_and_missing_prereq(
    db_session, monkeypatch, captured_dialogs
):
    """J5-01: Novo Contrato aponta se falta comprador, produto ou ambos; valida antes de fechar
    sem ValueError, preserva campos ao errar, usa botões pt-BR e define accessibleName.
    """
    # Parte A1: sem comprador e sem produto -> cita ambos
    svcs_empty, _, _, _ = _setup_world(with_buyer=False, with_member=True, with_product=False)
    panel_empty = _build_contracts_panel(svcs_empty)
    panel_empty._on_new_contract()
    assert len(captured_dialogs["warnings"]) == 1
    msg_both = captured_dialogs["warnings"][0][1].lower()
    assert "comprador" in msg_both and "produto" in msg_both

    # Parte A2: com produto ativo, mas sem comprador -> cita apenas comprador
    captured_dialogs["warnings"].clear()
    svcs_empty.product_service.create_product(ProductCreateDTO(name="Açaí (Fruto)", default_unit="kg"))
    panel_empty._on_new_contract()
    assert len(captured_dialogs["warnings"]) == 1
    msg_buyer = captured_dialogs["warnings"][0][1].lower()
    assert "comprador" in msg_buyer and "produto" not in msg_buyer

    # Parte A3: com comprador ativo, mas sem produto -> cita apenas produto
    captured_dialogs["warnings"].clear()
    svcs_no_prod, _, _, _ = _setup_world(with_buyer=True, with_member=True, with_product=False)
    # Remove produto criado anteriormente na mesma sessão do teste:
    for p in svcs_no_prod.product_service.list_products(include_inactive=False):
        svcs_no_prod.product_service.deactivate_product(p.id)
    panel_no_prod = _build_contracts_panel(svcs_no_prod)
    panel_no_prod._on_new_contract()
    assert len(captured_dialogs["warnings"]) == 1
    msg_prod = captured_dialogs["warnings"][0][1].lower()
    assert "produto" in msg_prod and "comprador" not in msg_prod

    # Parte B: com comprador e produto, validações mantêm diálogo aberto e preservam campos
    captured_dialogs["warnings"].clear()
    svcs_no_prod.product_service.create_product(ProductCreateDTO(name="Castanha-do-Brasil", default_unit="kg"))
    inspected: dict[str, object] = {}

    def _test_invalid_attempts(dlg: QDialog):
        assert isinstance(dlg, NewContractDialog)
        edits = _direct_line_edits(dlg)
        inspected["has_button_box"] = bool(dlg.findChildren(QDialogButtonBox))
        inspected["button_texts"] = [b.text() for b in dlg.findChildren(QPushButton)]
        inspected["missing_acc"] = [i for i, e in enumerate(edits) if not e.accessibleName().strip()]
        _assert_buttons_no_enter_default(dlg)

        # 1) Meta inválida ("abc") -> aviso, mantém aberto e preserva dados
        dlg.ed_title.setText("Contrato Teste")
        dlg.ed_code.setText("CT-01")
        dlg.ed_qty.setText("abc")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.ed_title.text() == "Contrato Teste"
        assert dlg.ed_qty.text() == "abc"

        # 2) Preço inválido ("xyz") -> aviso, mantém aberto e preserva dados
        dlg.ed_qty.setText("100,0")
        dlg.ed_price.setText("xyz")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.ed_price.text() == "xyz"

        # 3) Erro de domínio (título vazio) -> aviso, mantém aberto e preserva campos
        dlg.ed_price.setText("15,00")
        dlg.ed_title.setText("")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.ed_code.text() == "CT-01"
        assert dlg.ed_qty.text() == "100,0"
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _test_invalid_attempts)
    panel_no_prod._on_new_contract()

    assert len(captured_dialogs["warnings"]) == 3
    assert captured_dialogs["criticals"] == []
    assert not inspected["has_button_box"]
    assert "Salvar" in inspected["button_texts"] and "Cancelar" in inspected["button_texts"]
    assert inspected["missing_acc"] == []


def test_j5_02_contract_delivery_and_commitment_invalid_or_blank_inputs(
    db_session, monkeypatch, captured_dialogs
):
    """J5-02: Entrega Manual usa diálogo compacto informando saldo disponível (60 kg vs 100 kg faltantes),
    avisa e preserva texto em entrada vazia ou inválida; Oferta Prevista diferencia falta de cooperado/produto
    e valida mantendo o diálogo aberto.
    """
    svcs, buyer, member, product = _setup_world()
    contract = svcs.contract_supply_service.create_contract(
        CommercialContractCreateDTO(
            buyer_id=buyer.id,
            title="Contrato Merenda",
            start_date=date.today(),
            items=[ContractItemCreateDTO(product_id=product.id, committed_quantity=D("100.000"), unit="kg")],
        )
    )
    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[SaleItemCreateDTO(product_id=product.id, quantity=D("40.000"), unit="kg", unit_price=D("11.00"))],
        ),
        defer_stock_exit=True,
    )
    svcs.contract_fulfillment_service.link_sale_item(
        command_id=f"ux-j5-02-{uuid4()}",
        contract_item_id=contract.items[0].id,
        sale_item_id=sale.items[0].id,
    )
    panel = _build_contracts_panel(svcs)
    panel.table_contracts.selectRow(0)
    panel.table_items.selectRow(0)

    # 1. Entrega manual: diálogo compacto mostra disponível (60 kg) e faltante (100 kg),
    # avisa em "abc" e em "   ", mantendo diálogo aberto e preservando valor digitado
    def _test_manual_delivery_dialog(dlg: QDialog):
        assert isinstance(dlg, ManualContractDeliveryDialog)
        assert not dlg.findChildren(QDialogButtonBox)
        _assert_buttons_no_enter_default(dlg)
        assert dlg.ed_qty.accessibleName().strip() != ""
        info = dlg.info_label.text().lower()
        assert "disponível" in info and "60" in info and "100" in info, (
            f"Diálogo deve informar 60 kg disponíveis e 100 kg faltantes; obtido: {dlg.info_label.text()}"
        )

        # Texto inválido
        dlg.ed_qty.setText("abc")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.ed_qty.text() == "abc"

        # Texto em branco
        dlg.ed_qty.setText("   ")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.ed_qty.text() == "   "
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _test_manual_delivery_dialog)
    panel._on_record_delivery()
    assert len(captured_dialogs["warnings"]) == 2

    # 2. Oferta Prevista: valida "abc" e "" mantendo diálogo aberto e preservando campos
    captured_dialogs["warnings"].clear()

    def _test_bad_commitment(dlg: QDialog):
        assert isinstance(dlg, NewMemberCommitmentDialog)
        assert not dlg.findChildren(QDialogButtonBox)
        _assert_buttons_no_enter_default(dlg)
        assert dlg.ed_qty.accessibleName().strip() != ""

        dlg.ed_qty.setText("abc")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.ed_qty.text() == "abc"

        dlg.ed_qty.setText("")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _test_bad_commitment)
    panel._on_new_commitment()
    assert len(captured_dialogs["warnings"]) == 2

    # 3. Oferta Prevista: pré-requisitos específicos (falta cooperado vs produto vs ambos)
    captured_dialogs["warnings"].clear()
    svcs.member_service.deactivate_member(member.id)
    panel._on_new_commitment()
    assert len(captured_dialogs["warnings"]) == 1
    msg_no_member = captured_dialogs["warnings"][0][1].lower()
    assert "cooperado" in msg_no_member and "produto" not in msg_no_member

    captured_dialogs["warnings"].clear()
    svcs.product_service.deactivate_product(product.id)
    panel._on_new_commitment()
    assert len(captured_dialogs["warnings"]) == 1
    msg_none = captured_dialogs["warnings"][0][1].lower()
    assert "cooperado" in msg_none and "produto" in msg_none
    assert captured_dialogs["criticals"] == []


def test_j5_03_logistics_schedule_and_complete_invalid_or_blank_inputs(
    db_session, monkeypatch, captured_dialogs
):
    """J5-03: Agendar Coleta/Expedição e Concluir Coleta usam diálogos com validação antes de fechar,
    preservam dados em erro/vazio e não lançam ValueError.
    """
    svcs, _buyer, member, product = _setup_world()
    pt = svcs.logistics_service.create_collection_point(
        CollectionPointCreateDTO(name="Porto Solimões", community="Rio Claro", responsible_member_id=member.id)
    )
    svcs.logistics_service.create_schedule(
        CollectionScheduleCreateDTO(
            collection_point_id=pt.id,
            scheduled_date=date.today() + timedelta(days=1),
            planned_quantity=D("80.000"),
            unit="kg",
            direction=LogisticsDirection.COLLECTION.value,
            product_id=product.id,
        )
    )
    panel = _build_logistics_panel(svcs)
    panel.table_schedules.selectRow(0)

    # 1. Agendar com volume inválido ("abc") e vazio ("") -> avisa, mantém aberto e preserva transporte
    def _test_bad_schedule(dlg: QDialog):
        assert isinstance(dlg, NewScheduleDialog)
        assert not dlg.findChildren(QDialogButtonBox)
        _assert_buttons_no_enter_default(dlg)
        for ed in _direct_line_edits(dlg):
            assert ed.accessibleName().strip() != ""

        dlg.ed_veh.setText("Rabeta 500kg")
        dlg.ed_qty.setText("abc")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.ed_veh.text() == "Rabeta 500kg"
        assert dlg.ed_qty.text() == "abc"

        dlg.ed_qty.setText("   ")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.ed_veh.text() == "Rabeta 500kg"
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _test_bad_schedule)
    panel._on_new_schedule()
    assert len(captured_dialogs["warnings"]) == 2

    # 2. Concluir Coleta com diálogo compacto: "abc" e "   " avisam, mantêm aberto e preservam valor
    captured_dialogs["warnings"].clear()

    def _test_bad_complete(dlg: QDialog):
        assert isinstance(dlg, CompleteScheduleDialog)
        assert not dlg.findChildren(QDialogButtonBox)
        _assert_buttons_no_enter_default(dlg)
        assert dlg.ed_qty.accessibleName().strip() != ""

        dlg.ed_qty.setText("abc")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.ed_qty.text() == "abc"

        dlg.ed_qty.setText("   ")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.ed_qty.text() == "   "
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _test_bad_complete)
    panel._on_complete()
    assert len(captured_dialogs["warnings"]) == 2
    assert captured_dialogs["criticals"] == []


def test_j5_04_new_collection_point_dialog_preserves_data_and_ptbr_accessibility(
    db_session, monkeypatch, captured_dialogs
):
    """J5-04: Novo Ponto de Coleta usa botões pt-BR sem default/autoDefault, define accessibleName
    e mantém o diálogo aberto preservando comunidade e contato quando o nome está em branco.
    """
    svcs, _buyer, _member, _product = _setup_world()
    panel = _build_logistics_panel(svcs)
    inspected: dict[str, object] = {}

    def _inspect_and_submit_invalid(dlg: QDialog):
        assert isinstance(dlg, NewCollectionPointDialog)
        edits = _direct_line_edits(dlg)
        inspected["has_button_box"] = bool(dlg.findChildren(QDialogButtonBox))
        inspected["button_texts"] = [b.text() for b in dlg.findChildren(QPushButton)]
        inspected["missing_acc"] = [i for i, e in enumerate(edits) if not e.accessibleName().strip()]
        _assert_buttons_no_enter_default(dlg)

        dlg.ed_name.setText("")
        dlg.ed_comm.setText("Comunidade Rio Claro")
        dlg.ed_contact.setText("(91) 99999-0000")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.ed_comm.text() == "Comunidade Rio Claro"
        assert dlg.ed_contact.text() == "(91) 99999-0000"
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _inspect_and_submit_invalid)
    panel._on_new_point()

    assert not inspected["has_button_box"]
    assert "Salvar" in inspected["button_texts"] and "Cancelar" in inspected["button_texts"]
    assert inspected["missing_acc"] == []
    assert len(captured_dialogs["warnings"]) == 1
    assert captured_dialogs["criticals"] == []


def test_j5_05_dialogs_enter_guard_and_accent_insensitive_member_search(
    db_session, captured_dialogs
):
    """J5-05: Todos os diálogos da Jornada 05 desativam default/autoDefault nos botões e os
    quatro combos pesquisáveis localizam comprador/cooperado ignorando acentos e caixa.
    """
    svcs, buyer, member, product = _setup_world()
    contract = svcs.contract_supply_service.create_contract(
        CommercialContractCreateDTO(
            buyer_id=buyer.id,
            title="Contrato Açaí",
            start_date=date.today(),
            items=[ContractItemCreateDTO(product_id=product.id, committed_quantity=D("50.000"), unit="kg")],
        )
    )
    svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[SaleItemCreateDTO(product_id=product.id, quantity=D("20.000"), unit="kg", unit_price=D("10.00"))],
        ),
        defer_stock_exit=True,
    )
    pt = svcs.logistics_service.create_collection_point(
        CollectionPointCreateDTO(name="Porto Açaí", community="Rio Claro", responsible_name="Seu Pedro")
    )
    sched = svcs.logistics_service.create_schedule(
        CollectionScheduleCreateDTO(
            collection_point_id=pt.id,
            scheduled_date=date.today(),
            planned_quantity=D("40.000"),
            unit="kg",
            direction=LogisticsDirection.COLLECTION.value,
            product_id=product.id,
        )
    )
    completed = svcs.logistics_service.complete_schedule(sched.id, D("40.000"))

    link_dlg = LinkSaleItemDialog(
        svcs.contract_fulfillment_service, svcs.sale_service, contract.items[0], buyer.id
    )
    _assert_buttons_no_enter_default(link_dlg)

    # 1) Cooperado em Gerar Recebimento
    gen_dlg = GenerateReceivingDialog(svcs.logistics_service, svcs.member_service, completed)
    _assert_buttons_no_enter_default(gen_dlg)
    assert gen_dlg.member_combo.isEditable()
    assert member.label in _completer_matches(gen_dlg.member_combo, "joao")

    # 2) Comprador em Novo Contrato
    buyers = svcs.buyer_service.list_buyers(include_inactive=False)
    products = svcs.product_service.list_products(include_inactive=False)
    members = svcs.member_service.list_members(include_inactive=False)

    new_contract_dlg = NewContractDialog(svcs.contract_supply_service, buyers, products)
    _assert_buttons_no_enter_default(new_contract_dlg)
    assert new_contract_dlg.combo_buyer.isEditable()
    assert buyer.name in _completer_matches(new_contract_dlg.combo_buyer, "igarape")

    # 3) Cooperado em Nova Oferta Prevista
    new_offer_dlg = NewMemberCommitmentDialog(svcs.contract_supply_service, members, products)
    _assert_buttons_no_enter_default(new_offer_dlg)
    assert new_offer_dlg.combo_member.isEditable()
    assert member.label in _completer_matches(new_offer_dlg.combo_member, "conceicao")

    # 4) Cooperado em Novo Ponto de Coleta
    new_point_dlg = NewCollectionPointDialog(svcs.logistics_service, members)
    _assert_buttons_no_enter_default(new_point_dlg)
    assert new_point_dlg.combo_member.isEditable()
    assert member.label in _completer_matches(new_point_dlg.combo_member, "JOAO")


def test_j5_06_disabled_actions_explain_why_in_contracts_and_logistics(
    db_session, captured_dialogs
):
    """J5-06: Botões desabilitados em ContractsSupplyPanel e LogisticsPanel explicam o motivo
    via set_action_state (sem ponto de coleta, sem seleção, status concluído ou perfil sem permissão).
    """
    svcs, _buyer, _member, _product = _setup_world()

    # Sem pontos de coleta cadastrados: btn_new_sched explica que precisa cadastrar ponto
    logistics_panel = _build_logistics_panel(svcs)
    assert not logistics_panel.btn_new_sched.isEnabled()
    assert "ponto" in logistics_panel.btn_new_sched.toolTip().lower()
    assert not logistics_panel.btn_complete.isEnabled()
    assert "selecione" in logistics_panel.btn_complete.toolTip().lower()
    assert not logistics_panel.btn_cancel.isEnabled()
    assert "selecione" in logistics_panel.btn_cancel.toolTip().lower()
    assert not logistics_panel.btn_gen_receiving.isEnabled()
    assert "selecione" in logistics_panel.btn_gen_receiving.toolTip().lower()

    # Sem contrato selecionado em ContractsSupplyPanel: Vincular Venda e Entrega Manual explicam motivo
    contracts_panel = _build_contracts_panel(svcs)
    assert not contracts_panel.btn_link_sale.isEnabled()
    assert "selecione" in contracts_panel.btn_link_sale.toolTip().lower()
    assert not contracts_panel.btn_record_del.isEnabled()
    assert "selecione" in contracts_panel.btn_record_del.toolTip().lower()

    # No perfil CONSULTA, ações de criação em ambos os painéis explicam a falta de permissão
    _login(UserRole.CONSULTA)
    contracts_panel.refresh()
    logistics_panel.refresh()

    for btn in (
        contracts_panel.btn_new_contract,
        contracts_panel.btn_new_offer,
        contracts_panel.btn_link_sale,
        contracts_panel.btn_record_del,
        logistics_panel.btn_new_point,
        logistics_panel.btn_new_sched,
        logistics_panel.btn_complete,
        logistics_panel.btn_cancel,
        logistics_panel.btn_gen_receiving,
    ):
        assert not btn.isEnabled()
        tip = btn.toolTip().lower()
        assert "permiss" in tip or "perfil" in tip or "somente leitura" in tip, (
            f"Botão '{btn.text()}' desabilitado para CONSULTA sem explicação: {btn.toolTip()!r}"
        )
