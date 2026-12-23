# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 — telas (Inc 137): títulos — vendas a receber (R3) e retenção da contribuição no acerto."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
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
from coopera.domain.value_objects import (
    BuyerType,
    CommercialModality,
    ContributionAssessmentStatus,
    MovementType,
    UserRole,
)
from coopera.presentation.views.titles_panel import RetainContributionDialog, TitlesPanel
from tests.integration.goods import delivered

Q = Decimal
DAY = date.today()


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


def _world():
    _qapp()
    _login()
    svcs = build_application_services()
    for modality in ("COOP_LED", "MEDIATED_DIRECT"):
        svcs.contribution_service.create_policy(ContributionPolicyCreateDTO(
            name=f"Política {modality}", applicable_modality=modality, rate_percent=Q("7.50"),
            effective_from=date(2026, 1, 1),
        ))
    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Raimunda"))
    product = svcs.product_service.create_product(ProductCreateDTO(name=f"Cacau {uuid4().hex[:5]}"))
    fx = svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(
        command_id=str(uuid4()), member_id=member.id, product_id=product.id, fixation_date=DAY,
        fixed_quantity=Q("200.000"), unit_price=Q("10.00"), unit="kg", reference_document="Acerto A05",
        receiving_id=delivered(svcs, member.id, product.id, 200, DAY),
    ))
    payable = svcs.title_service.get_title(fx.payable_title_id)
    return svcs, member, product, payable


def _assess(svcs, member, modality=CommercialModality.COOP_LED, base="2000.00"):
    return svcs.contribution_service.assess_contribution(
        command_id=str(uuid4()), modality=modality, operation_type="SaleDelivery",
        operation_id=str(uuid4()), member_id=member.id, operation_date=DAY, base_amount=Q(base),
    )


def _panel(svcs) -> TitlesPanel:
    p = TitlesPanel(svcs.title_service, svcs.member_service, contribution_service=svcs.contribution_service)
    p.refresh()
    return p


def _select_title(panel, title_id):
    for row in range(panel.table.rowCount()):
        if panel.table.item(row, 0).data(0x0100).id == title_id:
            panel.table.selectRow(row)
            return
    raise AssertionError("título não está na tabela")


def test_retain_contribution_from_selected_settlement(db_session, warnings):
    svcs, member, _p, payable = _world()
    coop = _assess(svcs, member)
    _assess(svcs, member, modality=CommercialModality.MEDIATED_DIRECT)  # não serve: comprador paga direto
    panel = _panel(svcs)
    assert not panel.btn_retain.isEnabled()
    _select_title(panel, payable.id)
    assert panel.btn_retain.isEnabled()

    dlg = RetainContributionDialog(svcs.contribution_service, svcs.title_service.get_title(payable.id))
    assert [dlg.assessment_combo.itemData(i) for i in range(dlg.assessment_combo.count())] == [coop.id]
    text = dlg.summary_label.text()
    assert "R$ 2.000,00" in text and "R$ 150,00" in text and "R$ 1.850,00" in text
    dlg._on_save()
    assert warnings == []
    assert dlg.updated_assessment.status == ContributionAssessmentStatus.RETAINED
    t = svcs.title_service.get_title(payable.id)
    assert (t.settled_amount, t.remaining_amount) == (Q("150.00"), Q("1850.00"))

    # Já retida: não aparece mais como opção.
    again = RetainContributionDialog(svcs.contribution_service, t)
    assert again.assessment_combo.count() == 0
    assert not again.btn_save.isEnabled()
    assert "Nenhuma contribuição" in again.hint_label.text()


def test_retention_larger_than_balance_is_warned(db_session, warnings):
    svcs, member, _p, payable = _world()
    _assess(svcs, member, base="40000.00")  # contribuição R$ 3.000,00 > saldo R$ 2.000,00
    dlg = RetainContributionDialog(svcs.contribution_service, payable)
    dlg._on_save()
    assert dlg.updated_assessment is None
    assert any("menor que a contribuição" in w for w in warnings)


def test_retain_button_only_for_open_member_settlement_payable_and_writer(db_session, warnings):
    svcs, member, _p, payable = _world()
    _assess(svcs, member)
    from coopera.application.dtos import FinancialTitleCreateDTO
    from coopera.domain.value_objects import TitleOriginType, TitleType

    manual = svcs.title_service.create_title(FinancialTitleCreateDTO(
        title_type=TitleType.PAYABLE, origin_type=TitleOriginType.MANUAL, description="Frete",
        total_amount=Q("300.00"), issue_date=DAY, first_due_date=DAY, member_id=member.id,
    ))[0]
    panel = _panel(svcs)
    _select_title(panel, manual.id)
    assert not panel.btn_retain.isEnabled()
    _select_title(panel, payable.id)
    assert panel.btn_retain.isEnabled()

    plain = TitlesPanel(svcs.title_service, svcs.member_service)
    assert plain.btn_retain.isHidden()

    _login(UserRole.CONSULTA)
    ro = _panel(svcs)
    _select_title(ro, payable.id)
    assert not ro.btn_retain.isEnabled()


def test_sale_receivables_section_lists_coop_sales(db_session, warnings):
    svcs, _m, product, _payable = _world()
    svcs.inventory_service.register_movement(InventoryMovementCreateDTO(
        product_id=product.id, movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
        quantity=Q("500.000"), unit="kg", movement_date=DAY,
    ))
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Mercado Central", buyer_type=BuyerType.MERCADO))
    svcs.sale_service.create_sale(SaleCreateDTO(buyer_id=buyer.id, sale_date=DAY, items=[
        SaleItemCreateDTO(product_id=product.id, quantity=Q("100.000"), unit="kg", unit_price=Q("12.00")),
    ]))
    panel = _panel(svcs)
    assert panel.sales_table.rowCount() == 1
    cells = [panel.sales_table.item(0, c).text() for c in range(panel.sales_table.columnCount())]
    assert cells[1] == "Mercado Central"
    assert cells[2] == "R$ 1.200,00" and cells[4] == "R$ 1.200,00"
    assert "não viram título" in panel.sales_note.text()
    # A venda não vira título a receber: a tabela de títulos não a duplica.
    assert all(
        panel.table.item(r, 2).text() != "Mercado Central" for r in range(panel.table.rowCount())
    )


def test_receivable_card_warns_it_excludes_sales(db_session, warnings):
    svcs, _m, product, _payable = _world()
    panel = _panel(svcs)
    assert panel.card_receivable.sub_label.text() == "No horizonte, sem os filtros"

    svcs.inventory_service.register_movement(InventoryMovementCreateDTO(
        product_id=product.id, movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
        quantity=Q("500.000"), unit="kg", movement_date=DAY,
    ))
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Mercado Central", buyer_type=BuyerType.MERCADO))
    svcs.sale_service.create_sale(SaleCreateDTO(buyer_id=buyer.id, sale_date=DAY, items=[
        SaleItemCreateDTO(product_id=product.id, quantity=Q("100.000"), unit="kg", unit_price=Q("12.00")),
    ]))
    panel.refresh()
    assert panel.card_receivable.sub_label.text() == "Só títulos, sem os filtros — vendas na seção abaixo"
    assert "R$ 1.200,00" in panel.card_receivable.sub_label.toolTip()
    assert panel.card_receivable.raw_value == "R$ 0,00"  # o valor do card continua só de títulos


# --- Inc 141: estorno da retenção (decisão "Criar 'Estornar retenção'", 11/12/2026) ---


def _retain_now(svcs, a, payable):
    return svcs.contribution_service.retain_in_settlement(
        command_id=str(uuid4()), assessment_id=a.id, payable_title_id=payable.id, retention_date=DAY,
    )


def test_reverse_retention_from_selected_settlement(db_session, warnings):
    from coopera.presentation.views.titles_panel import ReverseRetentionDialog

    svcs, member, _p, payable = _world()
    a = _assess(svcs, member)
    from coopera.application.dtos import FinancialTitleSettlementCreateDTO

    svcs.title_service.settle_title(FinancialTitleSettlementCreateDTO(  # baixa comum, sem retenção
        title_id=payable.id, command_id=str(uuid4()), settlement_date=DAY, amount=Q("100.00"),
    ))
    panel = _panel(svcs)
    _select_title(panel, payable.id)
    assert not panel.btn_reverse_retention.isEnabled()  # nada retido ainda

    _retain_now(svcs, a, payable)
    panel.refresh()
    _select_title(panel, payable.id)
    assert panel.btn_reverse_retention.isEnabled()

    t = svcs.title_service.get_title(payable.id)
    dlg = ReverseRetentionDialog(svcs.contribution_service, t)
    assert [dlg.assessment_combo.itemData(i) for i in range(dlg.assessment_combo.count())] == [a.id]
    text = dlg.summary_label.text()
    assert "R$ 150,00" in text and "R$ 1.750,00" in text and "R$ 1.900,00" in text
    assert not dlg.btn_save.isEnabled()  # sem motivo
    dlg.reason_input.setText("Retido no acerto errado")
    assert dlg.btn_save.isEnabled()
    dlg._on_save()
    assert warnings == []
    assert dlg.reversed_assessment.status == ContributionAssessmentStatus.CALCULATED
    assert svcs.title_service.get_title(payable.id).remaining_amount == Q("1900.00")

    again = ReverseRetentionDialog(svcs.contribution_service, svcs.title_service.get_title(payable.id))
    assert again.assessment_combo.count() == 0
    assert not again.btn_save.isEnabled()
    assert "Nenhuma retenção" in again.hint_label.text()


def test_reverse_retention_button_hidden_without_service_and_disabled_for_reader(db_session, warnings):
    svcs, member, _p, payable = _world()
    _retain_now(svcs, _assess(svcs, member), payable)
    plain = TitlesPanel(svcs.title_service, svcs.member_service)
    assert plain.btn_reverse_retention.isHidden()

    _login(UserRole.CONSULTA)
    ro = _panel(svcs)
    _select_title(ro, payable.id)
    assert not ro.btn_reverse_retention.isEnabled()


# --- Inc 142: a aba Contribuição acompanha a retenção e o estorno feitos em Títulos ---


def _status_cell(view, assessment_id):
    view.tabs.setCurrentWidget(view.contribution_panel)
    table = view.contribution_panel.assessments_table
    rows = [r for r in range(table.rowCount())
            if any(table.item(r, c) is not None and table.item(r, c).text() == "R$ 150,00"
                   for c in range(table.columnCount()))]
    assert len(rows) == 1, "apuração não está na aba Contribuição"
    return table.item(rows[0], table.columnCount() - 1).text()


def test_contribution_tab_follows_retention_and_reversal_from_titles(db_session, warnings, monkeypatch):
    from coopera.presentation.views import titles_panel as tp
    from coopera.presentation.views.finance_view import FinanceView

    svcs, member, _p, payable = _world()
    a = _assess(svcs, member)
    view = FinanceView(svcs.finance_service, svcs.member_service, title_service=svcs.title_service,
                       contribution_service=svcs.contribution_service)
    view.refresh()
    assert _status_cell(view, a.id) == "Calculada"

    monkeypatch.setattr(tp.RetainContributionDialog, "exec", lambda self: (self._on_save(), self.result())[1])
    view.tabs.setCurrentWidget(view.titles_panel)
    _select_title(view.titles_panel, payable.id)
    view.titles_panel.open_retain_dialog()
    assert _status_cell(view, a.id) == "Retida"  # sem clicar em Atualizar

    def _reverse_exec(self):
        self.reason_input.setText("Retido por engano")
        self._on_save()
        return self.result()

    monkeypatch.setattr(tp.ReverseRetentionDialog, "exec", _reverse_exec)
    view.tabs.setCurrentWidget(view.titles_panel)
    _select_title(view.titles_panel, payable.id)
    view.titles_panel.open_reverse_retention_dialog()
    assert _status_cell(view, a.id) == "Calculada"
    assert warnings == []
