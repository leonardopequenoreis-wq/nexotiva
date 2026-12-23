# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Simulação de UX — Jornada 06 (Inc 194): Financeiro do mês.

Cobre o fluxo completo de ponta a ponta (lançamentos financeiros, vínculo de cooperado,
conciliação bancária com extrato CSV sintético, custos de produção e indicadores econômicos),
desvios realistas, permissões e todas as correções do Inc 194 (`J6-01` a `J6-06`).
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
)

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    EconomicIndicatorsDTO,
    EconomicReportSummaryDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    ProductionRecordCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    TransactionCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import (
    BuyerType,
    CostCategory,
    TransactionType,
    UserRole,
)
from coopera.presentation.dialogs.cost_dialog import CostDialog
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
from coopera.presentation.styles.palette import palette
from coopera.presentation.views.bank_reconciliation_panel import (
    BankEntryReasonDialog,
    BankReconciliationPanel,
    ReconcileMatchDialog,
)
from coopera.presentation.views.costs_view import CostsView
from coopera.presentation.views.economic_view import EconomicView
from coopera.presentation.views.finance_view import (
    FinanceView,
    LinkTransactionMemberDialog,
)
from tests.open_tabs import open_every_tab

D = Decimal


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _login(role: UserRole = UserRole.FINANCEIRO, username: str | None = None) -> None:
    SessionContext.set_current_user(
        UserDTO(
            id=str(uuid4()),
            username=username or f"ux.j6.{role.value.lower()}",
            full_name=f"Operador {role.value}",
            role=role,
        )
    )


def _setup_world():
    _qapp()
    _login(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    member = svcs.member_service.create_member(
        MemberCreateDTO(name="João Conceição", community="Comunidade Rio Claro")
    )
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Açaí (Fruto)", default_unit="kg", category="Fruto")
    )
    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(
            name="Mercado Regional do Tapajós",
            document="11.222.333/0001-81",
            buyer_type=BuyerType.MERCADO,
        )
    )
    return svcs, member, product, buyer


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


@pytest.fixture
def captured_boxes(monkeypatch):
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


def test_j6_happy_path_lancamentos_conciliacao_csv_custos_e_indicadores(
    db_session, tmp_path: Path, monkeypatch, captured_boxes
):
    """Caminho feliz completo da Jornada 06 pelos diálogos reais:
    1. FINANCEIRO lança receita e despesa no FinanceView (TransactionDialog) e vincula cooperado;
    2. Importa extrato CSV sintético na Conciliação, reimporta verificando idempotência,
       concilia o crédito via ReconcileMatchDialog, ignora tarifa e desvincula via BankEntryReasonDialog;
    3. Lança custo direto e indireto na CostsView (CostDialog) e confere cards de período vs filtro;
    4. Registra produção + venda e confere indicadores econômicos na EconomicView.
    """
    svcs, member, product, buyer = _setup_world()
    today = date.today()

    # 1. FINANCEIRO lança entrada (R$ 1.500,00) e saída (R$ 240,50) pelo TransactionDialog
    _login(UserRole.FINANCEIRO)
    finance_view = FinanceView(
        svcs.finance_service,
        svcs.member_service,
        title_service=svcs.title_service,
        contribution_service=svcs.contribution_service,
        bank_reconciliation_service=svcs.bank_reconciliation_service,
    )
    finance_view.refresh()

    tx_payloads = iter([
        (True, "1.500,00", "Recebimento venda feira regional"),
        (False, "240,50", "Frete fluvial da semana"),
    ])

    def _exec_tx_dialog(dlg: QDialog):
        assert isinstance(dlg, TransactionDialog)
        is_in, amount_txt, desc_txt = next(tx_payloads)
        if is_in:
            dlg.radio_entrada.setChecked(True)
        else:
            dlg.radio_saida.setChecked(True)
        dlg.category_combo.setCurrentIndex(0)
        dlg.amount_input.setText(amount_txt)
        dlg.desc_input.setText(desc_txt)
        dlg._on_save()
        return dlg.result()

    monkeypatch.setattr(QDialog, "exec", _exec_tx_dialog)
    finance_view.open_new_transaction_dialog()
    finance_view.open_new_transaction_dialog()

    assert finance_view.table.rowCount() == 2
    assert "2 lançamentos encontrados no período." in finance_view.status_bar.text()
    assert "1.500,00" in finance_view.card_income.value_label.text()
    assert "240,50" in finance_view.card_expenses.value_label.text()
    assert "1.259,50" in finance_view.card_balance.value_label.text()

    # Vincula cooperado ao lançamento pela LinkTransactionMemberDialog
    finance_view.table.selectRow(0)
    assert finance_view.btn_link_member.isEnabled()

    def _exec_link_member(dlg: QDialog):
        assert isinstance(dlg, LinkTransactionMemberDialog)
        idx = dlg.member_combo.findData(member.id)
        assert idx >= 0
        dlg.member_combo.setCurrentIndex(idx)
        dlg._on_save()
        return dlg.result()

    monkeypatch.setattr(QDialog, "exec", _exec_link_member)
    finance_view.open_link_member_dialog()
    finance_view.link_combo.setCurrentIndex(finance_view.link_combo.findData("linked"))
    assert finance_view.table.rowCount() == 1
    assert "1 lançamento encontrado no período." in finance_view.status_bar.text()
    finance_view.link_combo.setCurrentIndex(finance_view.link_combo.findData("all"))

    # 2. Conciliação Bancária: importa extrato CSV sintético (2 lançamentos) e testa idempotência
    csv_file = tmp_path / "extrato_sintetico_mes.csv"
    csv_file.write_text(
        "Data;Historico;Valor\n"
        f"{today.strftime('%d/%m/%Y')};TED Mercado Regional;1.500,00\n"
        f"{today.strftime('%d/%m/%Y')};Tarifa manutencao conta;-35,00\n",
        encoding="utf-8",
    )
    recon_panel = finance_view.bank_reconciliation_panel
    assert recon_panel is not None

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(csv_file), "CSV"))
    recon_panel._on_import()
    assert recon_panel.table.rowCount() == 2
    assert any("Novos importados: 2" in txt for _, txt in captured_boxes["infos"])

    # Reimportação idempotente: 0 novos, 2 duplicados ignorados
    captured_boxes["infos"].clear()
    recon_panel._on_import()
    assert any("Novos importados: 0" in txt and "Duplicados ignorados: 2" in txt for _, txt in captured_boxes["infos"])

    # Concilia o crédito de R$ 1.500,00 via ReconcileMatchDialog
    credit_row = next(
        i for i in range(recon_panel.table.rowCount())
        if recon_panel.table.item(i, 1).text() == "Crédito"
    )
    recon_panel.table.selectRow(credit_row)
    assert recon_panel.btn_match.isEnabled()

    def _exec_reconcile(dlg: QDialog):
        assert isinstance(dlg, ReconcileMatchDialog)
        dlg._on_save()
        return dlg.result()

    monkeypatch.setattr(QDialog, "exec", _exec_reconcile)
    recon_panel._on_reconcile()
    assert recon_panel.table.rowCount() == 1

    # Ignora a tarifa bancária via BankEntryReasonDialog
    recon_panel.table.selectRow(0)

    def _exec_ignore(dlg: QDialog):
        assert isinstance(dlg, BankEntryReasonDialog)
        dlg.reason_input.setText("Tarifa bancária sem lançamento avulso")
        dlg._on_save()
        return dlg.result()

    monkeypatch.setattr(QDialog, "exec", _exec_ignore)
    recon_panel._on_ignore()
    assert recon_panel.table.rowCount() == 0

    # Muda filtro para "Todos" e desvincula o item conciliado via BankEntryReasonDialog
    recon_panel.status_combo.setCurrentIndex(recon_panel.status_combo.findData(None))
    assert recon_panel.table.rowCount() == 2
    matched_row = next(
        i for i in range(recon_panel.table.rowCount())
        if recon_panel.table.item(i, 4).text() == "Conciliado"
    )
    recon_panel.table.selectRow(matched_row)
    assert recon_panel.btn_unmatch.isEnabled()

    def _exec_unmatch(dlg: QDialog):
        assert isinstance(dlg, BankEntryReasonDialog)
        dlg.reason_input.setText("Revisão de lançamento do mês")
        dlg._on_save()
        return dlg.result()

    monkeypatch.setattr(QDialog, "exec", _exec_unmatch)
    recon_panel._on_unmatch()
    recon_panel.status_combo.setCurrentIndex(recon_panel.status_combo.findText("Pendentes"))
    assert recon_panel.table.rowCount() == 1

    # 3. Custos de Produção: lança custo direto (R$ 300,00) e indireto (R$ 150,00) na CostsView
    costs_view = CostsView(svcs.cost_service, svcs.product_service)
    costs_view.refresh()

    cost_payloads = iter([
        (CostCategory.PACKAGING, product.id, "Sacaria e caixas plásticas", "300,00"),
        (CostCategory.INDIRECT, None, "Energia elétrica da sede", "150,00"),
    ])

    def _exec_cost_dialog(dlg: QDialog):
        assert isinstance(dlg, CostDialog)
        cat, pid, desc, amt = next(cost_payloads)
        dlg.category_combo.setCurrentIndex(dlg.category_combo.findData(cat))
        if pid is not None:
            dlg.product_combo.setCurrentIndex(dlg.product_combo.findData(pid))
        dlg.description_input.setText(desc)
        dlg.amount_input.setText(amt)
        dlg._on_confirm()
        return dlg.result()

    monkeypatch.setattr(QDialog, "exec", _exec_cost_dialog)
    costs_view._open_new_cost_dialog()
    costs_view._open_new_cost_dialog()

    assert costs_view.table.rowCount() == 2
    assert "450,00" in costs_view.card_total.value_label.text()
    assert "300,00" in costs_view.card_direct.value_label.text()
    assert "150,00" in costs_view.card_indirect.value_label.text()
    assert costs_view.card_count.value_label.text() == "2"

    # Ao filtrar categoria = Embalagens, card LANÇAMENTOS acompanha (1) e cards de valor permanecem totais do período
    costs_view.category_filter.setCurrentIndex(costs_view.category_filter.findData(CostCategory.PACKAGING))
    assert costs_view.table.rowCount() == 1
    assert costs_view.card_count.value_label.text() == "1"
    assert "450,00" in costs_view.card_total.value_label.text()
    assert "todos os custos já lançados" in costs_view.card_total.toolTip().lower()
    assert "filtro" in costs_view.card_count.toolTip().lower()

    # 4. Produção + Venda + Indicadores Econômicos na EconomicView
    _login(UserRole.ADMINISTRADOR)
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            member_id=member.id,
            product_id=product.id,
            production_date=today,
            quantity=D("100.000"),
            unit="kg",
        )
    )
    svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=today,
            items=[
                SaleItemCreateDTO(
                    product_id=product.id,
                    quantity=D("100.000"),
                    unit="kg",
                    unit_price=D("15.00"),
                )
            ],
        ),
        allow_negative_stock=True,
    )

    _login(UserRole.FINANCEIRO)
    econ_view = EconomicView(svcs.economic_service)
    econ_view.refresh()

    assert econ_view.table.rowCount() == 1
    assert econ_view.empty_state_label.isHidden()
    assert "1.500,00" in econ_view.card_total_revenue.value_label.text()
    assert "450,00" in econ_view.card_total_cost.value_label.text()
    assert "70,00%" in econ_view.card_global_margin.value_label.text()
    assert econ_view.table.item(0, 8).text() == "Lucrativo"
    assert captured_boxes["criticals"] == []


def test_j6_deviations_and_permissions(db_session, tmp_path: Path, monkeypatch, captured_boxes):
    """Desvios realistas e permissões:
    - TransactionDialog e CostDialog validam valor inválido/zero e descrição vazia com aviso;
    - Extrato CSV com valor ambíguo ('1,500') exibe warning sem quebrar;
    - BankEntryReasonDialog (Ignorar/Desvincular) valida >= 3 chars após strip e preserva texto em erro;
    - CONSULTA vê telas em modo leitura e tem escrita recusada com PermissionDeniedError;
    - TECNICO não pode criar lançamento financeiro nem custo.
    """
    svcs, _member, _product, _buyer = _setup_world()
    today = date.today()

    # 1. Validações de TransactionDialog
    _login(UserRole.FINANCEIRO)
    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    members = svcs.member_service.list_members(include_inactive=False)
    tx_dlg = TransactionDialog(categories=cats, members=members)

    tx_dlg.desc_input.setText("")
    tx_dlg.amount_input.setText("100,00")
    tx_dlg._on_save()
    assert tx_dlg.result() != QDialog.DialogCode.Accepted

    tx_dlg.desc_input.setText("Teste valor inválido")
    tx_dlg.amount_input.setText("abc")
    tx_dlg._on_save()
    assert tx_dlg.result() != QDialog.DialogCode.Accepted

    tx_dlg.amount_input.setText("0,00")
    tx_dlg._on_save()
    assert tx_dlg.result() != QDialog.DialogCode.Accepted
    assert len(captured_boxes["warnings"]) == 3

    # 2. Validações de CostDialog (inclusive produto digitado inválido)
    captured_boxes["warnings"].clear()
    cost_dlg = CostDialog(products=svcs.product_service.list_products())
    cost_dlg.description_input.setText("")
    cost_dlg.amount_input.setText("50,00")
    cost_dlg._on_confirm()
    assert cost_dlg.result() != QDialog.DialogCode.Accepted

    cost_dlg.description_input.setText("Embalagem")
    cost_dlg.amount_input.setText("xyz")
    cost_dlg._on_confirm()
    assert cost_dlg.result() != QDialog.DialogCode.Accepted

    cost_dlg.amount_input.setText("50,00")
    cost_dlg.product_combo.setCurrentText("Produto inexistente")
    cost_dlg._on_confirm()
    assert cost_dlg.result() != QDialog.DialogCode.Accepted
    assert len(captured_boxes["warnings"]) == 3

    # 3. Extrato CSV ambíguo ('1,500') -> warning; BankEntryReasonDialog em Ignorar/Desvincular preserva texto
    captured_boxes["warnings"].clear()
    recon_panel = BankReconciliationPanel(svcs.bank_reconciliation_service)
    bad_csv = tmp_path / "extrato_ambiguo.csv"
    bad_csv.write_text(f"Data;Historico;Valor\n{today.strftime('%d/%m/%Y')};Deposito;1,500\n", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(bad_csv), "CSV"))
    recon_panel._on_import()
    assert len(captured_boxes["warnings"]) == 1
    assert "ambíguo" in captured_boxes["warnings"][0][1].lower()

    good_csv = tmp_path / "extrato_ok.csv"
    good_csv.write_text(f"Data;Historico;Valor\n{today.strftime('%d/%m/%Y')};Tarifa;-10,00\n", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(good_csv), "CSV"))
    recon_panel._on_import()
    recon_panel.table.selectRow(0)
    captured_boxes["warnings"].clear()

    def _exec_short_and_error_reason(dlg: QDialog):
        assert isinstance(dlg, BankEntryReasonDialog)
        _assert_buttons_no_enter_default(dlg)
        # Curto após strip -> aviso, mantém aberto e preserva texto
        dlg.reason_input.setText("  ab  ")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.reason_input.text() == "  ab  "
        # Serviço recusa -> aviso, mantém aberto e preserva texto
        dlg.reason_input.setText("Motivo recusado pelo serviço")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.reason_input.text() == "Motivo recusado pelo serviço"
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(
        svcs.bank_reconciliation_service,
        "ignore_entry",
        lambda entry_id, reason: (_ for _ in ()).throw(ValidationError("Item bloqueado para conferência.")),
    )
    monkeypatch.setattr(QDialog, "exec", _exec_short_and_error_reason)
    recon_panel._on_ignore()
    assert len(captured_boxes["warnings"]) == 2

    # 4. Perfil CONSULTA: botões de escrita desabilitados e serviços recusam escrita
    _login(UserRole.CONSULTA)
    finance_view = FinanceView(
        svcs.finance_service,
        svcs.member_service,
        bank_reconciliation_service=svcs.bank_reconciliation_service,
    )
    finance_view.refresh()
    open_every_tab(finance_view)
    costs_view = CostsView(svcs.cost_service, svcs.product_service)
    costs_view.refresh()
    assert not finance_view.btn_new_tx.isEnabled()
    assert not finance_view.btn_link_member.isEnabled()
    assert not finance_view.bank_reconciliation_panel.btn_import.isEnabled()
    assert not costs_view.btn_new.isEnabled()
    assert not costs_view.btn_edit.isEnabled()

    in_cat = next(c for c in cats if c.category_type == TransactionType.ENTRADA)
    with pytest.raises(PermissionDeniedError):
        svcs.finance_service.record_transaction(
            TransactionCreateDTO(
                transaction_date=today,
                description="Tentativa Consulta",
                amount=D("10.00"),
                transaction_type=TransactionType.ENTRADA,
                category_id=in_cat.id,
            )
        )
    with pytest.raises(PermissionDeniedError):
        svcs.bank_reconciliation_service.import_statement(
            f"Data;Historico;Valor\n{today.strftime('%d/%m/%Y')};Teste;10,00\n",
            source_format="CSV",
            source_filename="consulta.csv",
        )

    # 5. Perfil TECNICO: também não pode gravar no Financeiro nem em Custos
    _login(UserRole.TECNICO)
    with pytest.raises(PermissionDeniedError):
        svcs.finance_service.record_transaction(
            TransactionCreateDTO(
                transaction_date=today,
                description="Tentativa Técnico",
                amount=D("10.00"),
                transaction_type=TransactionType.ENTRADA,
                category_id=in_cat.id,
            )
        )
    assert captured_boxes["criticals"] == []


# ---------------------------------------------------------------------------
# Verificação de correções J6-01 a J6-06 (Inc 194)
# ---------------------------------------------------------------------------


def test_j6_01_domain_errors_use_warning_and_finance_footer_singular_plural(
    db_session, monkeypatch, captured_boxes
):
    """J6-01: Erros de domínio em FinanceView e CostsView usam QMessageBox.warning
    (não critical), e o rodapé de FinanceView concorda no singular ('1 lançamento encontrado').
    """
    svcs, _member, product, _buyer = _setup_world()
    _login(UserRole.FINANCEIRO)
    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    in_cat = next(c for c in cats if c.category_type == TransactionType.ENTRADA)
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date.today(),
            description="Venda única do mês",
            amount=D("120.00"),
            transaction_type=TransactionType.ENTRADA,
            category_id=in_cat.id,
        )
    )
    finance_view = FinanceView(svcs.finance_service, svcs.member_service)
    finance_view.refresh()

    # 1. Singular no rodapé com 1 lançamento
    assert "1 lançamento encontrado" in finance_view.status_bar.text()

    # 2. Erro de domínio ao lançar transação usa warning, nunca critical
    calls = iter([True, False])
    monkeypatch.setattr(QDialog, "exec", lambda dlg: QDialog.DialogCode.Accepted if next(calls) else QDialog.DialogCode.Rejected)
    monkeypatch.setattr(
        TransactionDialog,
        "get_dto",
        lambda self: TransactionCreateDTO(
            transaction_date=date.today(),
            description="Teste domínio",
            amount=D("10.00"),
            transaction_type=TransactionType.ENTRADA,
            category_id=in_cat.id,
        ),
    )
    monkeypatch.setattr(
        svcs.finance_service,
        "record_transaction",
        lambda dto: (_ for _ in ()).throw(ValidationError("Regra de domínio violada no financeiro.")),
    )
    finance_view.open_new_transaction_dialog()
    assert len(captured_boxes["warnings"]) == 1
    assert captured_boxes["criticals"] == []

    # 3. Erro de domínio ao lançar custo em CostsView usa warning, nunca critical
    captured_boxes["warnings"].clear()
    costs_view = CostsView(svcs.cost_service, svcs.product_service)
    costs_view.refresh()
    cost_calls = iter([True, False])

    def _exec_cost(dlg: QDialog):
        if next(cost_calls):
            dlg.category_combo.setCurrentIndex(dlg.category_combo.findData(CostCategory.PACKAGING))
            dlg.product_combo.setCurrentIndex(dlg.product_combo.findData(product.id))
            dlg.description_input.setText("Embalagem teste")
            dlg.amount_input.setText("50,00")
            dlg._on_confirm()
            return dlg.result()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _exec_cost)
    monkeypatch.setattr(
        svcs.cost_service,
        "create_cost",
        lambda dto: (_ for _ in ()).throw(ValidationError("Regra de domínio violada em custos.")),
    )
    costs_view._open_new_cost_dialog()
    assert len(captured_boxes["warnings"]) == 1
    assert captured_boxes["criticals"] == []


def test_j6_02_member_search_ignores_accents_and_link_member_dialog_keeps_open_on_error(
    db_session, monkeypatch, captured_boxes
):
    """J6-02: Busca de cooperado em TransactionDialog e LinkTransactionMemberDialog ignora acentos;
    LinkTransactionMemberDialog desativa default/autoDefault e mantém aberto preservando texto em erro.
    """
    svcs, member, _product, _buyer = _setup_world()
    _login(UserRole.FINANCEIRO)
    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    members = svcs.member_service.list_members(include_inactive=False)

    # 1. TransactionDialog.member_combo localiza "João Conceição" digitando "joao"
    tx_dlg = TransactionDialog(categories=cats, members=members)
    tx_matches = _completer_matches(tx_dlg.member_combo, "joao")
    assert any(member.name in m for m in tx_matches)

    # 2. LinkTransactionMemberDialog: busca sem acento, sem default/autoDefault, mantém aberto em erro
    in_cat = next(c for c in cats if c.category_type == TransactionType.ENTRADA)
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date.today(),
            description="Lançamento sem cooperado",
            amount=D("80.00"),
            transaction_type=TransactionType.ENTRADA,
            category_id=in_cat.id,
        )
    )
    finance_view = FinanceView(svcs.finance_service, svcs.member_service)
    finance_view.refresh()
    finance_view.table.selectRow(0)

    def _inspect_link_dialog(dlg: QDialog):
        assert isinstance(dlg, LinkTransactionMemberDialog)
        _assert_buttons_no_enter_default(dlg)
        matches = _completer_matches(dlg.member_combo, "joao")
        assert any(member.name in m for m in matches)

        # Texto não cadastrado -> avisa, mantém aberto e preserva texto digitado
        dlg.member_combo.setCurrentText("Cooperado Inexistente")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.member_combo.currentText() == "Cooperado Inexistente"
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _inspect_link_dialog)
    finance_view.open_link_member_dialog()
    assert len(captured_boxes["warnings"]) == 1
    assert captured_boxes["criticals"] == []


def test_j6_03_reconciliation_match_dialog_ptbr_buttons_wordwrap_and_accessibility(
    db_session, tmp_path: Path, monkeypatch, captured_boxes
):
    """J6-03: ReconcileMatchDialog usa botões pt-BR sem default/autoDefault, accessibleName,
    wordWrap + PlainText e mantém aberto preservando seleção se o serviço recusar;
    BankEntryReasonDialog é reutilizado em Ignorar e Desvincular preservando motivo em falha.
    """
    svcs, _member, _product, _buyer = _setup_world()
    _login(UserRole.FINANCEIRO)
    today = date.today()
    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    in_cat = next(c for c in cats if c.category_type == TransactionType.ENTRADA)
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=today,
            description="Venda feira",
            amount=D("250.00"),
            transaction_type=TransactionType.ENTRADA,
            category_id=in_cat.id,
        )
    )
    svcs.bank_reconciliation_service.import_statement(
        f"Data;Historico;Valor\n{today.strftime('%d/%m/%Y')};TED recebida cliente feira regional amazonica;250,00\n",
        source_format="CSV",
        source_filename="extrato.csv",
    )

    recon_panel = BankReconciliationPanel(svcs.bank_reconciliation_service)
    recon_panel.refresh()
    recon_panel.table.selectRow(0)

    # 1. ReconcileMatchDialog: controles, wordWrap, PlainText e preservação de seleção em erro
    monkeypatch.setattr(
        svcs.bank_reconciliation_service,
        "reconcile_entry",
        lambda *a, **k: (_ for _ in ()).throw(ValidationError("Conflito simulado na conciliação.")),
    )

    def _inspect_reconcile_dlg(dlg: QDialog):
        assert isinstance(dlg, ReconcileMatchDialog)
        assert not dlg.findChildren(QDialogButtonBox)
        _assert_buttons_no_enter_default(dlg)
        btn_texts = [b.text() for b in dlg.findChildren(QPushButton)]
        assert "Conciliar" in btn_texts and "Cancelar" in btn_texts
        lst = dlg.findChildren(QListWidget)[0]
        assert lst.accessibleName().strip() != ""
        lbl = dlg.findChildren(QLabel)[0]
        assert lbl.wordWrap() is True
        assert lbl.textFormat() == Qt.TextFormat.PlainText

        lst.setCurrentRow(0)
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert lst.currentRow() == 0
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _inspect_reconcile_dlg)
    recon_panel._on_reconcile()
    assert len(captured_boxes["warnings"]) == 1

    # 2. Desvincular também usa BankEntryReasonDialog e preserva motivo em erro
    entry_dto = svcs.bank_reconciliation_service.ignore_entry(recon_panel._entries[0].id, "Ignorado para teste")
    recon_panel.status_combo.setCurrentIndex(recon_panel.status_combo.findData(None))
    recon_panel.table.selectRow(0)
    captured_boxes["warnings"].clear()

    monkeypatch.setattr(
        svcs.bank_reconciliation_service,
        "unmatch_entry",
        lambda eid, reason: (_ for _ in ()).throw(ValidationError("Desvinculação bloqueada pelo período.")),
    )

    def _inspect_unmatch_dlg(dlg: QDialog):
        assert isinstance(dlg, BankEntryReasonDialog)
        _assert_buttons_no_enter_default(dlg)
        assert dlg.reason_input.accessibleName().strip() != ""
        dlg.reason_input.setText("  ok  ")  # 2 chars após strip
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.reason_input.text() == "  ok  "

        dlg.reason_input.setText("Motivo válido mas recusado")
        dlg._on_save()
        assert dlg.result() != QDialog.DialogCode.Accepted
        assert dlg.reason_input.text() == "Motivo válido mas recusado"
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _inspect_unmatch_dlg)
    recon_panel._on_unmatch()
    assert entry_dto is not None
    assert len(captured_boxes["warnings"]) == 2
    assert captured_boxes["criticals"] == []


def test_j6_04_disabled_actions_explain_why_in_finance_reconciliation_and_costs(
    db_session, captured_boxes
):
    """J6-04: Botões desabilitados em FinanceView, BankReconciliationPanel e CostsView explicam
    o motivo via set_action_state (sem seleção, status incompatível ou falta de permissão).
    """
    svcs, _member, _product, _buyer = _setup_world()
    _login(UserRole.FINANCEIRO)

    finance_view = FinanceView(
        svcs.finance_service,
        svcs.member_service,
        bank_reconciliation_service=svcs.bank_reconciliation_service,
    )
    finance_view.refresh()
    open_every_tab(finance_view)
    recon_panel = finance_view.bank_reconciliation_panel
    costs_view = CostsView(svcs.cost_service, svcs.product_service)
    costs_view.refresh()

    # Sem seleção: botões contextuais explicam que precisa selecionar uma linha
    assert not finance_view.btn_link_member.isEnabled()
    assert "selecione" in finance_view.btn_link_member.toolTip().lower()
    for btn in (recon_panel.btn_match, recon_panel.btn_ignore, recon_panel.btn_unmatch):
        assert not btn.isEnabled()
        assert "selecione" in btn.toolTip().lower()
    assert not costs_view.btn_edit.isEnabled()
    assert "selecione" in costs_view.btn_edit.toolTip().lower()

    # Item pendente selecionado na conciliação: Desvincular explica que só vale para conciliado/ignorado
    today = date.today()
    svcs.bank_reconciliation_service.import_statement(
        f"Data;Historico;Valor\n{today.strftime('%d/%m/%Y')};TED teste;99,00\n",
        source_format="CSV",
        source_filename="estado.csv",
    )
    recon_panel.refresh()
    recon_panel.table.selectRow(0)
    assert recon_panel.btn_match.isEnabled()
    assert not recon_panel.btn_unmatch.isEnabled()
    assert "conciliad" in recon_panel.btn_unmatch.toolTip().lower()

    # Perfil CONSULTA: botões de escrita desabilitados explicam falta de permissão
    _login(UserRole.CONSULTA)
    finance_view.refresh()
    open_every_tab(finance_view)
    costs_view.refresh()
    for btn in (
        finance_view.btn_new_tx,
        finance_view.btn_link_member,
        recon_panel.btn_import,
        recon_panel.btn_match,
        costs_view.btn_new,
        costs_view.btn_edit,
    ):
        assert not btn.isEnabled()
        tip = btn.toolTip().lower()
        assert "permiss" in tip or "perfil" in tip or "somente leitura" in tip


def test_j6_05_cost_and_transaction_dialogs_enter_guard_and_product_search(
    db_session, captured_boxes
):
    """J6-05: CostDialog e TransactionDialog desativam default/autoDefault nos botões
    e CostDialog.product_combo localiza produtos ignorando acentos ('acai' -> 'Açaí (Fruto)').
    """
    svcs, _member, product, _buyer = _setup_world()
    _login(UserRole.FINANCEIRO)
    products = svcs.product_service.list_products()
    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    members = svcs.member_service.list_members(include_inactive=False)

    cost_dlg = CostDialog(products=products)
    _assert_buttons_no_enter_default(cost_dlg)
    assert cost_dlg.product_combo.isEditable()
    matches = _completer_matches(cost_dlg.product_combo, "acai")
    assert product.name in matches

    tx_dlg = TransactionDialog(categories=cats, members=members)
    assert not tx_dlg.cancel_btn.isDefault()
    assert not tx_dlg.cancel_btn.autoDefault()
    assert not tx_dlg.save_btn.autoDefault()


def test_j6_06_economic_view_header_tooltips_and_empty_state_guidance(
    db_session, monkeypatch, captured_boxes
):
    """J6-06: EconomicView explica CUP e MB% nos tooltips, exibe estado vazio sem produtos
    e classifica os 4 estados pela margem em reais antes do arredondamento do percentual:
    Sem movimento (neutro), Equilíbrio (neutro), Lucrativo (verde) e Prejuízo (vermelho).
    """
    _qapp()
    _login(UserRole.FINANCEIRO)
    svcs = build_application_services()
    econ_view = EconomicView(svcs.economic_service)
    econ_view.refresh()

    # 1. Base vazia sem produtos -> estado vazio visível + tooltips de CUP e MB%
    assert econ_view.table.rowCount() == 0
    cup_tip = econ_view.table.horizontalHeaderItem(3).toolTip()
    mb_tip = econ_view.table.horizontalHeaderItem(6).toolTip()
    assert "custo unit" in cup_tip.lower()
    assert "margem bruta" in mb_tip.lower()
    assert not econ_view.empty_state_label.isHidden()

    # 2. Quatro estados classificados pela margem em reais (incluindo +0,01 e -0,01 com MB% = 0,00%)
    def _ind(name: str, rev: str, cost: str, margin: str, pct: str) -> EconomicIndicatorsDTO:
        return EconomicIndicatorsDTO(
            product_id=str(uuid4()),
            product_name=name,
            product_unit="kg",
            revenue=D(rev),
            direct_cost=D(cost),
            allocated_indirect_cost=D("0.00"),
            total_cost=D(cost),
            produced_quantity=D("100.000"),
            unit_production_cost=D("1.0000"),
            gross_margin=D(margin),
            gross_margin_pct=D(pct),
            break_even=None,
            is_active=True,
        )

    fake_summary = EconomicReportSummaryDTO(
        indicators=[
            _ind("Andiroba (Sem Mov)", "0.00", "0.00", "0.00", "0.00"),
            _ind("Cacau (Equilíbrio)", "500.00", "500.00", "0.00", "0.00"),
            _ind("Castanha (Lucro 1c)", "100000.00", "99999.99", "0.01", "0.00"),
            _ind("Cupuaçu (Prejuízo 1c)", "100000.00", "100000.01", "-0.01", "0.00"),
        ],
        total_revenue=D("200500.00"),
        represented_revenue=D("200500.00"),
        soft_deleted_revenue=D("0.00"),
        orphan_revenue=D("0.00"),
        total_direct_costs=D("200500.00"),
        represented_direct_costs=D("200500.00"),
        soft_deleted_direct_costs=D("0.00"),
        orphan_direct_costs=D("0.00"),
        total_allocated_indirect=D("0.00"),
        represented_allocated_indirect=D("0.00"),
        soft_deleted_allocated_indirect=D("0.00"),
        unallocated_indirect=D("0.00"),
        total_economic_costs=D("200500.00"),
        global_margin=D("0.00"),
        global_margin_pct=D("0.00"),
        average_revenue_per_member=D("0.00"),
        reconciliation_notes=[],
    )
    monkeypatch.setattr(svcs.economic_service, "get_economic_report_summary", lambda *a, **k: fake_summary)
    econ_view.refresh()

    assert econ_view.empty_state_label.isHidden()
    assert econ_view.table.rowCount() == 4

    expected = [
        ("Sem movimento", QColor("#E2E8F0")),
        ("Equilíbrio", QColor("#E2E8F0")),
        ("Lucrativo", QColor(palette.income_green)),
        ("Prejuízo", QColor(palette.expense_red)),
    ]
    for row_idx, (exp_label, exp_bg) in enumerate(expected):
        cell = econ_view.table.item(row_idx, 8)
        assert cell.text() == exp_label, f"Linha {row_idx}: esperado {exp_label!r}, obtido {cell.text()!r}"
        assert cell.background().color().name().lower() == exp_bg.name().lower(), (
            f"Linha {row_idx} ({exp_label}): cor de fundo esperada {exp_bg.name()}, obtida {cell.background().color().name()}"
        )
