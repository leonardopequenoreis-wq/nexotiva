# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Simulação UX — Jornada 03: Safra até o estoque.

Percorre o fluxo real de um técnico e um gestor desde o cadastro do produto até
produção, recebimento físico em custódia, inspeção de qualidade, estoque próprio
e reserva de estoque, usando telas PySide6 reais (offscreen) e dados sintéticos.
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QInputDialog,
    QLineEdit,
    QMessageBox,
)

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    ProductionRecordCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError
from coopera.domain.receiving import ReceivingStatus
from coopera.domain.value_objects import MovementType, QualityVerdict, UserRole
from coopera.presentation.dialogs.inventory_dialog import InventoryDialog
from coopera.presentation.dialogs.product_dialog import ProductDialog
from coopera.presentation.dialogs.production_dialog import ProductionDialog
from coopera.presentation.views.inventory_view import InventoryView
from coopera.presentation.views.production_view import ProductionView
from coopera.presentation.views.products_view import ProductsView
from coopera.presentation.views.quality_inspection_panel import (
    QualityInspectionDialog,
    QualityInspectionPanel,
)
from coopera.presentation.views.receiving_view import (
    ReceivingView,
    _DecisionDialog,
    _ProposalDialog,
)
from coopera.presentation.views.stock_reservations_panel import (
    StockReservationDialog,
    StockReservationsPanel,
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


def _capture_message_boxes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    calls: list[tuple[str, str, str]] = []

    def _record(kind: str):
        def _handler(_parent, title, text, *_args, **_kwargs):
            calls.append((kind, str(title), str(text)))
            return QMessageBox.StandardButton.Ok

        return _handler

    monkeypatch.setattr(QMessageBox, "information", _record("info"))
    monkeypatch.setattr(QMessageBox, "warning", _record("warning"))
    monkeypatch.setattr(QMessageBox, "critical", _record("critical"))
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda _p, title, text, *_a, **_kw: (
            calls.append(("question", str(title), str(text))) or QMessageBox.StandardButton.Yes
        ),
    )
    return calls


def _seed_member_and_product(services):
    member = services.member_service.create_member(
        MemberCreateDTO(
            name="João Conceição da Silva",
            community="Comunidade Igarapé Verde",
            internal_code="COOP-301",
            phone="91988112233",
        )
    )
    product = services.product_service.create_product(
        ProductCreateDTO(
            name="Açaí (Fruto)",
            category="Frutas Amazônicas",
            default_unit="kg",
            code="ACA-01",
            notes="Fruto in natura da safra",
        )
    )
    return member, product


def test_jornada03_caminho_feliz_safra_ate_estoque(db_session, monkeypatch):
    """Fluxo completo: produto -> produção -> recebimento -> qualidade -> estoque -> reserva."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)

    member = services.member_service.create_member(
        MemberCreateDTO(
            name="Raimunda Tavares",
            community="Vila Tucumã",
            internal_code="COOP-310",
        )
    )

    # 1. TECNICO cadastra produto pela ProductsView + ProductDialog
    _set_role(UserRole.TECNICO, "tecnico_campo")
    products_view = ProductsView(services.product_service)
    products_view.refresh()

    orig_prod_exec = ProductDialog.exec

    def _fill_product(dlg: ProductDialog) -> int:
        dlg.name_input.setText("Açaí (Fruto)")
        dlg.code_input.setText("ACA-01")
        dlg.category_combo.setCurrentText("Frutas Amazônicas")
        dlg.unit_combo.setCurrentText("kg")
        dlg.notes_input.setPlainText("Coleta de várzea")
        dlg._on_save()
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(ProductDialog, "exec", _fill_product)
    products_view.open_new_product_dialog()
    monkeypatch.setattr(ProductDialog, "exec", orig_prod_exec)

    assert len(products_view.current_products) == 1
    product = products_view.current_products[0]
    assert product.name == "Açaí (Fruto)"
    assert product.default_unit == "kg"

    # 2. TECNICO registra produção na ProductionView + ProductionDialog (valor com vírgula)
    production_view = ProductionView(
        services.production_service,
        services.member_service,
        services.product_service,
    )
    production_view.refresh()

    def _fill_production(dlg: ProductionDialog) -> int:
        dlg.member_combo.setCurrentIndex(0)
        dlg.product_combo.setCurrentIndex(0)
        dlg.quantity_input.setText("120,500")
        dlg.price_input.setText("5,50")
        assert dlg.total_input.text() == "662,75"
        dlg._on_save()
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(ProductionDialog, "exec", _fill_production)
    production_view.open_new_production_dialog()
    assert len(production_view.current_records) == 1
    assert production_view.current_records[0].quantity == Decimal("120.500")
    saved = production_view.current_records[0]
    assert saved.unit_price is None and saved.total_value is None

    # 3. TECNICO registra origem e proposta de recebimento em custódia
    receiving_view = ReceivingView(
        services.receiving_service,
        services.member_service,
        services.product_service,
    )
    receiving_view.refresh()

    monkeypatch.setattr(
        QInputDialog,
        "getText",
        lambda *_a, **_kw: ("Sítio Igarapé Verde", True),
    )

    def _fill_receiving(dlg: _ProposalDialog) -> int:
        assert dlg.member.currentData() is None  # 25/12/2026: ninguém vem escolhido
        dlg.member.setCurrentIndex(1)
        dlg._new_origin()
        assert dlg.origin.count() == 1
        dlg.gross.setText("125,000")
        dlg.tare.setText("4,500")
        dlg.notes.setText("Entrega matinal")
        dlg._submit()
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(_ProposalDialog, "exec", _fill_receiving)
    receiving_view.open_new_dialog()
    assert len(receiving_view.rows) == 1
    receipt = receiving_view.rows[0]
    assert receipt.status == ReceivingStatus.PENDING
    assert receipt.net_quantity == Decimal("120.500")

    # 4. GESTOR confere e aceita o recebimento
    _set_role(UserRole.GESTOR, "gestor_safra")
    production_view.refresh()
    (authorized,) = production_view.current_records
    assert authorized.id == saved.id
    assert authorized.unit_price == Decimal("5.50")
    assert authorized.total_value == Decimal("662.75")
    receiving_view.refresh()
    receiving_view.table.selectRow(0)

    def _accept_receiving(dlg: _DecisionDialog) -> int:
        assert dlg.amount is not None
        assert dlg.amount.text() == "120,500"
        dlg._submit()
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(_DecisionDialog, "exec", _accept_receiving)
    receiving_view._decide()
    receiving_view.filter.setCurrentIndex(1)  # Todos os recebimentos
    receiving_view.refresh()
    assert receiving_view.rows[0].status == ReceivingStatus.ACCEPTED
    assert receiving_view.rows[0].accepted_quantity == Decimal("120.500")

    # 5. TECNICO registra e aprova laudo de qualidade
    _set_role(UserRole.TECNICO, "tecnico_campo")
    quality_panel = QualityInspectionPanel(
        services.quality_inspection_service,
        services.product_service,
        services.member_service,
    )
    quality_panel.refresh()

    def _fill_quality(dlg: QualityInspectionDialog) -> int:
        dlg.ed_lot.setText("LOT-2026-01")
        dlg.ed_grade.setText("Tipo A")
        dlg.ed_moist.setText("11,50")
        dlg.ed_imp.setText("0,80")
        dlg._on_save()
        return int(QDialog.DialogCode.Accepted)

    with patch.object(QualityInspectionDialog, "exec", _fill_quality):
        quality_panel._on_new()

    assert quality_panel.table.rowCount() == 1
    assert quality_panel.table.item(0, 7).text() == "Aguardando"
    quality_panel.table.selectRow(0)
    quality_panel._on_set_verdict(QualityVerdict.APPROVED)
    assert quality_panel.table.item(0, 7).text() == "Aprovado"

    # 6. GESTOR consulta estoque (custódia + próprio) e lança entrada de estoque próprio
    _set_role(UserRole.GESTOR, "gestor_safra")
    inventory_view = InventoryView(
        services.inventory_service,
        services.product_service,
        custody_authorization_service=services.custody_authorization_service,
        stock_reservation_service=services.stock_reservation_service,
        member_service=services.member_service,
        buyer_service=services.buyer_service,
    )
    inventory_view.refresh()
    assert inventory_view.table_balances.rowCount() == 1

    def _fill_inventory(dlg: InventoryDialog) -> int:
        dlg.prod_combo.setCurrentIndex(0)
        entry_idx = dlg.type_combo.findData(MovementType.ENTRY_PRODUCTION)
        assert entry_idx >= 0
        dlg.type_combo.setCurrentIndex(entry_idx)
        dlg.qty_input.setText("100,000")
        dlg.cost_input.setText("550,00")
        dlg.notes_input.setPlainText("Compra direta de lote classificado")
        dlg._on_save()
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(InventoryDialog, "exec", _fill_inventory)
    inventory_view._open_adjustment_dialog()

    pos = services.inventory_service.get_stock_position()[0]
    assert pos.own_balance == Decimal("100.000")
    assert pos.custody_balance == Decimal("120.500")
    assert pos.available_balance == Decimal("100.000")

    # 7. GESTOR cria reserva de 30 kg e depois libera
    res_panel = StockReservationsPanel(
        services.stock_reservation_service,
        services.product_service,
        services.buyer_service,
    )
    res_panel.refresh()

    def _fill_reservation(dlg: StockReservationDialog) -> int:
        dlg.product_combo.setCurrentIndex(0)
        dlg.qty_input.setText("30,000")
        dlg.notes_input.setText("Reserva para pedido escolar")
        dlg._on_save()
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(StockReservationDialog, "exec", _fill_reservation)
    res_panel.open_new_dialog()
    assert len(res_panel.current_rows) == 1
    assert res_panel.current_rows[0].quantity == Decimal("30.000")

    pos_reserved = services.inventory_service.get_stock_position()[0]
    assert pos_reserved.reserved_balance == Decimal("30.000")
    assert pos_reserved.available_balance == Decimal("70.000")

    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_kw: ("Pedido cancelado", True))
    res_panel.table.selectRow(0)
    res_panel.release_selected()
    pos_after_release = services.inventory_service.get_stock_position()[0]
    assert pos_after_release.reserved_balance == Decimal("0.000")
    assert pos_after_release.available_balance == Decimal("100.000")

    # Confirma ausência de erros críticos no caminho feliz
    assert not any(kind == "critical" for kind, _, _ in calls)
    assert member.id


def test_jornada03_desvios_realistas_e_permissoes(db_session, monkeypatch):
    """Desvios realistas: campos vazios/negativos, recusa, saldo insuficiente e RBAC."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)
    member, product = _seed_member_and_product(services)

    # Desvio 1: ProductDialog recusa nome vazio
    dlg_prod = ProductDialog()
    dlg_prod.name_input.setText("   ")
    dlg_prod._on_save()
    assert dlg_prod.result() != QDialog.DialogCode.Accepted
    assert any(k == "warning" and "obrigatório" in msg.lower() for k, _, msg in calls)

    # Desvio 2: ProductionDialog recusa quantidade vazia, zero e texto inválido
    calls.clear()
    dlg_p = ProductionDialog(members=[member], products=[product])
    dlg_p.member_combo.setCurrentIndex(0)
    dlg_p.product_combo.setCurrentIndex(0)
    for bad_qty in ("", "0", "-5", "abc"):
        dlg_p.quantity_input.setText(bad_qty)
        dlg_p._on_save()
        assert dlg_p.result() != QDialog.DialogCode.Accepted
    assert len([c for c in calls if c[0] == "warning"]) == 4

    # Desvio 3: TECNICO propõe entrega mas não pode conferir/recusar
    _set_role(UserRole.TECNICO, "tecnico_campo")
    origin = services.receiving_service.create_origin(member.id, "Comunidade Rio Novo")
    prop = services.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=str(uuid4()),
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            measurement_mode="DIRECT",
            occurred_on=date.today(),
            measured_quantity=Decimal("40.000"),
        )
    )
    rec_view = ReceivingView(
        services.receiving_service,
        services.member_service,
        services.product_service,
    )
    rec_view.refresh()
    rec_view.table.selectRow(0)
    assert not rec_view.confirm.isEnabled()
    assert not rec_view.reject.isEnabled()

    # Desvio 4: GESTOR tenta reservar acima do saldo próprio livre
    _set_role(UserRole.GESTOR, "gestor_safra")
    services.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=product.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("10.000"),
            unit="kg",
            movement_date=date.today(),
        )
    )
    calls.clear()
    dlg_res = StockReservationDialog(
        services.stock_reservation_service,
        [product],
        [],
    )
    dlg_res.qty_input.setText("25,000")
    dlg_res._on_save()
    assert dlg_res.result() != QDialog.DialogCode.Accepted
    assert any(k == "warning" and "insuficiente" in msg.lower() for k, _, msg in calls)

    # Desvio 5: CONSULTA vê telas em modo leitura e serviços bloqueiam escrita
    _set_role(UserRole.CONSULTA, "auditor_leitura")
    pv = ProductsView(services.product_service)
    pv.refresh()
    assert not pv.btn_new.isEnabled()
    assert not pv.btn_edit.isEnabled()

    prod_v = ProductionView(
        services.production_service,
        services.member_service,
        services.product_service,
    )
    prod_v.refresh()
    assert not prod_v.btn_new.isEnabled()

    inv_v = InventoryView(services.inventory_service, services.product_service)
    inv_v.refresh()
    assert not inv_v.btn_new_adjustment.isEnabled()
    assert not inv_v.btn_physical_count.isEnabled()

    qp = QualityInspectionPanel(
        services.quality_inspection_service,
        services.product_service,
        services.member_service,
    )
    qp.refresh()
    assert not qp.btn_new.isEnabled()

    rp = StockReservationsPanel(services.stock_reservation_service, services.product_service)
    rp.refresh()
    assert not rp.btn_new_res.isEnabled()

    with pytest.raises(PermissionDeniedError):
        services.product_service.create_product(
            ProductCreateDTO(name="Castanha", category="Sementes", default_unit="kg")
        )
    assert prop.id


# ---------------------------------------------------------------------------
# Atritos detectados na simulação (asserções do comportamento esperado)
# ---------------------------------------------------------------------------


def test_jornada03_atrito_j3_01_busca_produto_sem_acento_e_caixa(db_session):
    """J3-01 (ERRO): busca no catálogo deve encontrar produtos ignorando acentos e caixa."""
    _qapp()
    services = build_application_services(db_session)
    for name, cat in (
        ("Açaí (Fruto)", "Frutas Amazônicas"),
        ("Cupuaçu (Polpa)", "Polpas"),
        ("Óleo de Andiroba", "Óleos Vegetais"),
    ):
        services.product_service.create_product(
            ProductCreateDTO(name=name, category=cat, default_unit="kg")
        )

    view = ProductsView(services.product_service)
    for query, expected in (
        ("acai", "Açaí (Fruto)"),
        ("cupuacu", "Cupuaçu (Polpa)"),
        ("oleo", "Óleo de Andiroba"),
        ("ÓLEO", "Óleo de Andiroba"),
    ):
        view.search_input.setText(query)
        names = [p.name for p in view.current_products]
        assert expected in names, (
            f"J3-01: busca por '{query}' não encontrou '{expected}' (retornou {names})."
        )


def test_jornada03_atrito_j3_02_novo_produto_oculta_checkbox_ativo(db_session):
    """J3-02 (ERRO): no modo Novo Produto, checkbox 'Produto Ativo' não pode ficar editável e ignorado."""
    _qapp()
    dlg = ProductDialog(product=None)
    assert dlg.active_check.isHidden(), (
        "J3-02: em 'Novo Produto', 'Produto Ativo' aparece editável mas é silenciosamente "
        "ignorado ao salvar (ProductCreateDTO não aceita is_active)."
    )


def test_jornada03_atrito_j3_03_laudo_qualidade_trata_decimal_invalido_e_botoes_ptbr(
    db_session, monkeypatch
):
    """J3-03 (ERRO/CONFUSÃO): laudo valida decimais, preserva dados no erro, usa botões pt-BR e nomes acessíveis."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)
    _, product = _seed_member_and_product(services)

    dlg = QualityInspectionDialog(services.quality_inspection_service, [product])
    assert not dlg.findChildren(QDialogButtonBox)
    assert dlg.btn_save.text() == "Salvar"
    assert dlg.btn_cancel.text() == "Cancelar"

    direct_inputs = [
        dlg.combo_p,
        dlg.dt_insp,
        dlg.ed_lot,
        dlg.ed_grade,
        dlg.ed_moist,
        dlg.ed_imp,
        dlg.combo_v,
    ]
    assert all(w.accessibleName().strip() for w in direct_inputs), (
        "J3-03: todos os campos do diálogo de laudo devem ter accessibleName."
    )

    # Entrada inválida preserva o que foi digitado e mantém diálogo aberto com aviso
    dlg.ed_lot.setText("LOT-99")
    dlg.ed_grade.setText("Tipo A")
    dlg.ed_moist.setText("abc")
    dlg._on_save()
    assert dlg.result() != QDialog.DialogCode.Accepted
    assert dlg.ed_lot.text() == "LOT-99"
    assert dlg.ed_grade.text() == "Tipo A"
    assert dlg.ed_moist.text() == "abc"
    assert any(k == "warning" for k, _, _ in calls)
    assert not any(k == "critical" for k, _, _ in calls)

    # Umidade fora da faixa (0..100) também avisa e preserva os campos
    calls.clear()
    dlg.ed_moist.setText("150")
    dlg._on_save()
    assert dlg.result() != QDialog.DialogCode.Accepted
    assert dlg.ed_lot.text() == "LOT-99"
    assert any(k == "warning" for k, _, _ in calls)

    # Erro de domínio no serviço mantém o diálogo aberto e preserva o que foi digitado
    calls.clear()
    dlg.ed_moist.setText("12,50")
    dlg.ed_imp.setText("1,20")
    _set_role(UserRole.CONSULTA, "consulta_sem_permissao")
    dlg._on_save()
    assert dlg.result() != QDialog.DialogCode.Accepted
    assert dlg.ed_lot.text() == "LOT-99"
    assert dlg.ed_moist.text() == "12,50"
    assert any(k == "warning" for k, _, _ in calls)
    assert not any(k == "critical" for k, _, _ in calls)


def test_jornada03_atrito_j3_04_estoque_e_reserva_validam_antes_de_erro_critico(
    db_session, monkeypatch
):
    """J3-04 (ERRO/CONFUSÃO): custo inválido, estoque sem produtos e reserva vazia devem usar warning."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)

    # (a) InventoryView sem produtos ativos deve avisar em vez de abrir diálogo vazio
    inv_view = InventoryView(services.inventory_service, services.product_service)
    opened = {"count": 0}
    monkeypatch.setattr(
        InventoryDialog,
        "exec",
        lambda _self: (opened.__setitem__("count", opened["count"] + 1) or int(QDialog.DialogCode.Rejected)),
    )
    inv_view._open_adjustment_dialog()
    assert opened["count"] == 0, (
        "J3-04: InventoryView abriu diálogo de movimentação vazio sem produtos ativos."
    )
    assert any(k == "warning" for k, _, _ in calls)

    # (b) InventoryDialog com custo inválido ("abc") deve avisar no _on_save e não aceitar
    _, product = _seed_member_and_product(services)
    calls.clear()
    dlg_inv = InventoryDialog(products=[product])
    dlg_inv.type_combo.setCurrentIndex(1)
    dlg_inv.qty_input.setText("10,000")
    dlg_inv.cost_input.setText("abc")
    dlg_inv._on_save()
    assert dlg_inv.result() != QDialog.DialogCode.Accepted, (
        "J3-04: InventoryDialog aceitou 'abc' em Custo Estimado (R$), gerando Erro Inesperado depois."
    )
    assert any(k == "warning" for k, _, _ in calls)

    # (c) StockReservationDialog com quantidade vazia/inválida deve usar warning e não confirmar com Enter
    calls.clear()
    dlg_res = StockReservationDialog(services.stock_reservation_service, [product], [])
    assert not dlg_res.btn_save.isDefault()
    assert not dlg_res.btn_save.autoDefault()
    assert not dlg_res.btn_cancel.isDefault()
    assert not dlg_res.btn_cancel.autoDefault()
    dlg_res.qty_input.setText("")
    dlg_res._on_save()
    assert not any(k == "critical" for k, _, _ in calls), (
        f"J3-04: StockReservationDialog exibiu QMessageBox.critical para quantidade vazia: {calls}"
    )
    assert any(k == "warning" for k, _, _ in calls)

    calls.clear()
    dlg_res.qty_input.setText("abc")
    dlg_res._on_save()
    assert not any(k == "critical" for k, _, _ in calls)
    assert any(k == "warning" for k, _, _ in calls)


def test_jornada03_atrito_j3_05_avisos_dominio_plural_e_dicas_botoes(db_session, monkeypatch):
    """J3-05 (CONFUSÃO/ACESSIBILIDADE): warning em erro de domínio, plural no rodapé e tooltips."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)
    member, product = _seed_member_and_product(services)

    # (a) ProductsView deve usar warning (não critical) ao tentar criar produto duplicado
    p_view = ProductsView(services.product_service)
    p_view.refresh()

    attempts = {"n": 0}

    def _dup_product(dlg: ProductDialog) -> int:
        attempts["n"] += 1
        if attempts["n"] > 1:
            return int(QDialog.DialogCode.Rejected)
        dlg.name_input.setText(product.name)
        dlg.category_combo.setCurrentText(product.category)
        dlg.unit_combo.setCurrentText(product.default_unit)
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(ProductDialog, "exec", _dup_product)
    p_view.open_new_product_dialog()
    assert not any(k == "critical" for k, _, _ in calls), (
        f"J3-05: ProductsView usou QMessageBox.critical para erro de domínio: {calls}"
    )
    assert any(k == "warning" for k, _, _ in calls)

    # (b) ProductionView com 1 registro deve usar singular no rodapé
    prod_view = ProductionView(
        services.production_service,
        services.member_service,
        services.product_service,
    )
    services.production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=date.today(),
            member_id=member.id,
            product_id=product.id,
            quantity="10,000",
            unit="kg",
        )
    )
    prod_view.refresh()
    assert "1 colheita registrada" in prod_view.status_bar.text().lower(), (
        f"J3-05: rodapé de Produção com erro de concordância: '{prod_view.status_bar.text()}'"
    )

    # (c) Botões desabilitados sem seleção devem explicar o motivo no tooltip (set_action_state)
    p_view.table.clearSelection()
    p_view._update_buttons_state()
    assert p_view.btn_edit.toolTip().strip(), "J3-05: ProductsView.btn_edit sem tooltip ao ficar desabilitado."

    q_panel = QualityInspectionPanel(
        services.quality_inspection_service,
        services.product_service,
        services.member_service,
    )
    q_panel.refresh()
    assert q_panel.btn_approve.toolTip().strip(), "J3-05: btn_approve sem tooltip ao ficar desabilitado."

    r_panel = StockReservationsPanel(services.stock_reservation_service, services.product_service)
    r_panel.refresh()
    assert r_panel.btn_release.toolTip().strip(), "J3-05: btn_release sem tooltip ao ficar desabilitado."


def test_jornada03_atrito_j3_06_producao_valida_preco_e_busca_cooperado_sem_acento(
    db_session, monkeypatch
):
    """J3-06 (ERRO/ATRITO): preço inválido não pode travar o diálogo e busca de cooperado ignora acento."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)
    member, product = _seed_member_and_product(services)

    # (a) ProductionDialog._on_save deve validar price_input e total_input inválidos antes de aceitar
    dlg = ProductionDialog(members=[member], products=[product])
    dlg.member_combo.setCurrentIndex(0)
    dlg.product_combo.setCurrentIndex(0)
    dlg.quantity_input.setText("10,000")
    dlg.price_input.setText("abc")
    dlg._on_save()
    assert dlg.result() != QDialog.DialogCode.Accepted, (
        "J3-06: ProductionDialog aceitou preço inválido 'abc', causando ValueError não tratado na ProductionView."
    )
    assert dlg.quantity_input.text() == "10,000"
    assert any(k == "warning" for k, _, _ in calls)

    calls.clear()
    dlg.price_input.setText("")
    dlg.total_input.setText("xyz")
    dlg._on_save()
    assert dlg.result() != QDialog.DialogCode.Accepted
    assert any(k == "warning" for k, _, _ in calls)

    # Campos opcionais vazios continuam aceitos
    dlg.total_input.setText("")
    dlg._on_save()
    assert dlg.result() == QDialog.DialogCode.Accepted

    # (b) Busca de cooperado no combo deve aceitar 'joao' para 'João Conceição da Silva' sem alterar grafia
    dlg2 = ProductionDialog(members=[member], products=[product])
    completer = dlg2.member_combo.completer()
    assert completer is not None
    completer.setCompletionPrefix("joao")
    matches = [
        completer.completionModel().index(i, 0).data(Qt.ItemDataRole.DisplayRole)
        for i in range(completer.completionCount())
    ]
    assert any("João Conceição da Silva" in str(m) for m in matches), (
        f"J3-06: digitar 'joao' no combo de Produção não sugeriu 'João Conceição da Silva' ({matches})."
    )


def test_jornada03_atrito_j3_07_recebimento_sem_cadastros_e_uuid_tecnico(db_session, monkeypatch):
    """J3-07 (CONFUSÃO/ATRITO): recebimento avisa cadastro ausente, UUID fica em Detalhes e sufixo só em homônimo."""
    _qapp()
    calls = _capture_message_boxes(monkeypatch)
    services = build_application_services(db_session)

    # (a) Sem cooperados ativos -> avisa especificamente que falta cooperado
    rec_view = ReceivingView(
        services.receiving_service,
        services.member_service,
        services.product_service,
    )
    opened = {"count": 0}
    monkeypatch.setattr(
        _ProposalDialog,
        "exec",
        lambda _self: (opened.__setitem__("count", opened["count"] + 1) or int(QDialog.DialogCode.Rejected)),
    )
    rec_view.open_new_dialog()
    assert opened["count"] == 0
    assert any(k == "warning" and "cooperado" in msg.lower() for k, _, msg in calls)

    # Com cooperado ativo, mas sem produto ativo -> avisa especificamente que falta produto
    calls.clear()
    member = services.member_service.create_member(
        MemberCreateDTO(name="João Conceição da Silva", community="Comunidade Igarapé Verde")
    )
    rec_view.open_new_dialog()
    assert opened["count"] == 0
    assert any(k == "warning" and "produto" in msg.lower() for k, _, msg in calls)

    # (b) Conferir / Recusar / Estornar: UUID oculto na exibição principal, copiável em "Detalhes"
    product = services.product_service.create_product(
        ProductCreateDTO(name="Açaí (Fruto)", category="Frutas Amazônicas", default_unit="kg")
    )
    origin = services.receiving_service.create_origin(member.id, "Sítio Água Clara")
    receipt = services.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=str(uuid4()),
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            measurement_mode="DIRECT",
            occurred_on=date.today(),
            measured_quantity=Decimal("15.000"),
        )
    )
    rec_view.refresh()

    for kwargs in ({}, {"reject": True}, {"reverse": True}):
        dlg_dec = _DecisionDialog(rec_view, receipt, **kwargs)
        # Inc 200 (V-02): campos de resumo usam QLabel com wordWrap para não cortar nomes longos.
        visible_readonly = [lbl.text() for lbl in dlg_dec.summary_fields.values()]
        assert receipt.id not in visible_readonly
        assert all(
            w.text() != receipt.id
            for w in dlg_dec.findChildren(QLineEdit)
            if w is not dlg_dec.receipt_id_field
        )
        assert dlg_dec.details_widget.isHidden()
        assert member.name in visible_readonly
        assert f"{member.name} · {member.id[:8]}" not in visible_readonly

        dlg_dec.btn_details.setChecked(True)
        assert not dlg_dec.details_widget.isHidden()
        assert dlg_dec.receipt_id_field.text() == receipt.id
        dlg_dec.btn_copy_id.click()
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            assert clipboard.text() == receipt.id

    # Com homônimo, a comunidade separa os dois
    services.member_service.create_member(
        MemberCreateDTO(name="João Conceição da Silva", community="Vila Nova")
    )
    dlg_homonym = _DecisionDialog(rec_view, receipt)
    readonly_homonym = [lbl.text() for lbl in dlg_homonym.summary_fields.values()]
    assert f"{member.name} (Comunidade Igarapé Verde)" in readonly_homonym
