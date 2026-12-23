# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regressões automatizadas de UI/UX, acessibilidade e relatórios da auditoria Etapa 4."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDateEdit,
    QDialog,
    QDoubleSpinBox,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTextEdit,
)

from coopera.application.dtos import (
    AuditLogDTO,
    BuyerCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    ProductionCostCreateDTO,
    ProductionRecordCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    TransactionCreateDTO,
    UserDTO,
)
from coopera.domain.value_objects import (
    AllocationMethod,
    AuditAction,
    BuyerType,
    CostCategory,
    MovementType,
    PaymentMethod,
    PaymentStatus,
    TransactionType,
    UserRole,
)
from coopera.presentation.dialogs.about_dialog import AboutDialog
from coopera.presentation.dialogs.audit_details_dialog import AuditDetailsDialog
from coopera.presentation.dialogs.buyer_dialog import BuyerDialog
from coopera.presentation.dialogs.confirm_restore_dialog import ConfirmRestoreDialog
from coopera.presentation.dialogs.cooperative_settings_dialog import CooperativeSettingsDialog
from coopera.presentation.dialogs.cost_dialog import CostDialog
from coopera.presentation.dialogs.force_change_password_dialog import ForceChangePasswordDialog
from coopera.presentation.dialogs.initial_setup_dialog import InitialSetupDialog
from coopera.presentation.dialogs.inventory_dialog import InventoryDialog
from coopera.presentation.dialogs.login_dialog import LoginDialog
from coopera.presentation.dialogs.member_dialog import MemberDialog
from coopera.presentation.dialogs.product_dialog import ProductDialog
from coopera.presentation.dialogs.production_dialog import ProductionDialog
from coopera.presentation.dialogs.reset_password_dialog import ResetPasswordDialog
from coopera.presentation.dialogs.sale_dialog import SaleDialog
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
from coopera.presentation.dialogs.user_form_dialog import UserFormDialog
from coopera.presentation.main_window import MainWindow
from coopera.presentation.styles.fonts import load_nexotiva_fonts
from coopera.presentation.styles.theme import get_application_stylesheet


@pytest.fixture
def window(test_engine):
    app = QApplication.instance() or QApplication([])
    load_nexotiva_fonts()
    app.setStyleSheet(get_application_stylesheet())
    widget = MainWindow()
    widget.resize(980, 620)
    widget.show()
    QApplication.processEvents()
    yield widget
    widget.close()


def _has_green_primary_pixels(button: QPushButton) -> bool:
    """Verifica no bitmap renderizado se o botão primário tem pixels verde institucional (#075E3B)."""
    image = button.grab().toImage()
    assert image.width() > 0 and image.height() > 0
    green_hits = 0
    non_white = 0
    for y in range(0, image.height(), 2):
        for x in range(0, image.width(), 2):
            c = QColor(image.pixel(x, y))
            if (c.red(), c.green(), c.blue()) != (255, 255, 255):
                non_white += 1
            if c.green() > c.red() + 25 and c.green() > 60:
                green_hits += 1
    return non_white > 10 and green_hits > 10


def test_nex_e4_001_primary_buttons_are_visible_green_not_white_on_white(window):
    """P0 (NEX-E4-001): Botão principal visível (verde institucional) nos 4 formulários críticos."""
    m = window.member_service.create_member(MemberCreateDTO(name="Produtor Teste", internal_code="COOP-10"))
    p = window.product_service.create_product(ProductCreateDTO(name="Açaí Nativo", default_unit="kg"))
    cats = window.finance_service.list_categories()

    dialogs = [
        MemberDialog(parent=window),
        ProductDialog(parent=window),
        ProductionDialog([m], [p], parent=window),
        TransactionDialog(cats, [m], parent=window),
    ]
    for dlg in dialogs:
        try:
            dlg.show()
            QApplication.processEvents()
            assert dlg.save_btn.isVisible() and dlg.save_btn.isEnabled()
            assert _has_green_primary_pixels(dlg.save_btn), (
                f"Botão primário de {type(dlg).__name__} renderizou sem verde institucional"
            )
        finally:
            dlg.close()


def test_priority_collapsible_sidebar_and_e4_17_scroll_no_focus(window):
    """Adendo prioritário + E4-17: barra lateral recolhe e reabre por botão; QScrollArea sem foco de Tab."""
    assert not window.sidebar.is_collapsed
    assert window.sidebar.isVisible()
    assert not window.header.compact_logo.isVisible()
    assert "Recolher" in window.header.btn_toggle_sidebar.accessibleName()
    assert window.sidebar.nav_scroll.focusPolicy() == Qt.FocusPolicy.NoFocus

    width_open = window.stack.width()

    # Recolhe via botão no cabeçalho
    window.header.btn_toggle_sidebar.click()
    QApplication.processEvents()
    assert window.sidebar.is_collapsed
    assert not window.sidebar.isVisible()
    assert window.header.compact_logo.isVisible()
    assert window.header.compact_logo.width() >= 110
    assert "Abrir" in window.header.btn_toggle_sidebar.accessibleName()
    assert window.stack.width() > width_open + 150

    # Reabre via botão
    window.header.btn_toggle_sidebar.click()
    QApplication.processEvents()
    assert not window.sidebar.is_collapsed
    assert window.sidebar.isVisible()
    assert not window.header.compact_logo.isVisible()
    assert "Recolher" in window.header.btn_toggle_sidebar.accessibleName()


def test_e4_01_stat_card_renders_large_currency_without_silent_clipping_in_980x620(window):
    """P0 (E4-01 / NEX-E4-002): StatCard exibe 'R$ 99.999.999,99' em 980x620 sem corte silencioso."""
    window.resize(980, 620)
    big_val = "R$ 99.999.999,99"

    view_cards = [
        ("dashboard", (window.view_dashboard.card_income, window.view_dashboard.card_expense, window.view_dashboard.card_balance)),
        ("costs", (window.view_costs.card_total, window.view_costs.card_direct, window.view_costs.card_indirect)),
        ("economic", (window.view_economic.card_avg_revenue, window.view_economic.card_total_revenue, window.view_economic.card_total_cost)),
    ]
    for view_key, cards in view_cards:
        window._on_navigate(view_key)
        QApplication.processEvents()
        for card in cards:
            card.update_value(big_val)
        QApplication.processEvents()

        for card in cards:
            assert card.current_value_font_px >= 14
            assert card.value_label.toolTip() == big_val
            assert big_val in card.accessibleName()
            avail = card.value_label.contentsRect().width()
            fm = card.value_label.fontMetrics()
            displayed = card.value_label.text()
            assert fm.horizontalAdvance(displayed) <= avail + 2

    # Produção: cartões na mesma linha mantêm altura uniforme
    window._on_navigate("production")
    QApplication.processEvents()
    prod_heights = {
        window.view_production.card_count.height(),
        window.view_production.card_volume.height(),
        window.view_production.card_value.height(),
    }
    assert len(prod_heights) == 1, f"Alturas desiguais nos cards de Produção: {prod_heights}"


def test_e4_03_header_elides_cooperative_name_on_right_without_overlapping_title(window):
    """P1 (E4-03 / NEX-E4-003): Cabeçalho elide nome da cooperativa à direita com tooltip e prioriza título."""
    long_name = "Cooperativa Agroextrativista dos Produtores Familiares do Médio Rio Tapajós"
    window.resize(980, 620)
    window.header.set_cooperative_info(long_name, "Santarém/PA", can_edit=True)

    for key in ("backup", "audit", "users", "sync"):
        window._on_navigate(key)
        QApplication.processEvents()
        elided_txt = window.header.coop_label.elided_text()
        assert elided_txt.startswith("Cooperativa"), f"Nome cortado pelo início: {elided_txt!r}"
        assert elided_txt.endswith("…"), f"Nome longo deveria elidir à direita: {elided_txt!r}"
        assert window.header.coop_label.text() == f"{long_name} (Santarém/PA)"
        assert long_name in window.header.coop_label.toolTip()
        # Título não deve sobrepor o nome da cooperativa
        title_right = window.header.title_label.mapTo(window.header, window.header.title_label.rect().topRight()).x()
        coop_left = window.header.coop_label.mapTo(window.header, window.header.coop_label.rect().topLeft()).x()
        assert title_right <= coop_left


def test_e4_02_and_e4_16_tables_column_widths_tooltips_and_homonyms_in_980x620(window):
    """P1/P2 (E4-02, NEX-E4-002, NEX-E4-003, E4-16): Larguras mínimas, tooltips e homônimos nas tabelas."""
    m1 = window.member_service.create_member(
        MemberCreateDTO(
            name="Maria Conceição Ferreira dos Santos",
            internal_code="COOP-001",
            community="Comunidade Ribeirinha Santa Maria",
        )
    )
    m2 = window.member_service.create_member(
        MemberCreateDTO(
            name="Maria Conceição Ferreira dos Santos",
            internal_code="COOP-002",
            community="Comunidade Igarapé Grande",
        )
    )
    prod = window.product_service.create_product(
        ProductCreateDTO(name="Castanha-do-Brasil Beneficiada", default_unit="kg")
    )
    cats = window.finance_service.list_categories()
    cat_id = cats[0].id if cats else None

    window.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date.today(),
            description="Faturamento anual consolidado de safra",
            amount=Decimal("11860628.73"),
            transaction_type=TransactionType.ENTRADA,
            category_id=cat_id,
            member_id=m1.id,
            payment_method=PaymentMethod.TRANSFERENCIA,
        )
    )
    window.production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=date.today(),
            member_id=m2.id,
            product_id=prod.id,
            quantity=Decimal("125.500"),
            unit="kg",
            lot_or_location="Talhão Norte SAF 14",
            unit_price=Decimal("20.00"),
        )
    )

    window.resize(980, 620)

    # Cooperados: coluna "Nome do Cooperado" nunca esmagada em 30 px
    window._on_navigate("members")
    QApplication.processEvents()
    assert window.view_members.table.columnWidth(1) >= 180

    # Financeiro: valor alto completo + tooltip + homônimo com [COOP-001]
    window._on_navigate("finance")
    QApplication.processEvents()
    fin_tbl = window.view_finance.table
    assert fin_tbl.rowCount() >= 1
    amt_item = fin_tbl.item(0, 5)
    mem_item = fin_tbl.item(0, 4)
    assert amt_item.text() == "R$ 11.860.628,73"
    assert amt_item.toolTip() == "R$ 11.860.628,73"
    assert fin_tbl.columnWidth(5) >= fin_tbl.fontMetrics().horizontalAdvance("R$ 11.860.628,73")
    assert "[COOP-001]" in mem_item.text()

    # Dashboard: tabela de cooperados recentes diferencia homônimos e valor completo na tabela financeira
    window._on_navigate("dashboard")
    QApplication.processEvents()
    dash_names = [
        window.view_dashboard.mem_table.item(r, 0).text()
        for r in range(window.view_dashboard.mem_table.rowCount())
    ]
    assert any("[COOP-001]" in n for n in dash_names)
    assert any("[COOP-002]" in n for n in dash_names)
    assert window.view_dashboard.tx_table.columnWidth(3) >= (
        window.view_dashboard.tx_table.fontMetrics().horizontalAdvance("R$ 11.860.628,73")
    )

    # Produção: homônimo identificado + coluna Local da entrega legível
    window._on_navigate("production")
    QApplication.processEvents()
    assert "[COOP-002]" in window.view_production.table.item(0, 1).text()
    assert window.view_production.table.columnWidth(4) >= 135

    # Auditoria: coluna "Detalhes Rápidos" nunca esmagada em 33 px
    window._on_navigate("audit")
    QApplication.processEvents()
    assert window.view_audit.table.columnWidth(5) >= 180

    # Sincronização: cabeçalho "Detectado em" não corta em 980x620
    window._on_navigate("sync")
    QApplication.processEvents()
    sync_header = window.view_sync.table_conflicts.horizontalHeaderItem(5).text()
    sync_hdr_fm = window.view_sync.table_conflicts.horizontalHeader().fontMetrics()
    assert window.view_sync.table_conflicts.columnWidth(5) >= sync_hdr_fm.horizontalAdvance(sync_header) + 8

    # ConfirmRestoreDialog: coluna "Detalhes" larga
    rst_dlg = ConfirmRestoreDialog({"app_version": "0.9.1"}, "bkp.coopera-backup", parent=window)
    try:
        rst_dlg.show()
        QApplication.processEvents()
        meta_tbl = rst_dlg.findChild(type(fin_tbl))
        assert meta_tbl is not None
        assert meta_tbl.columnWidth(1) >= 200
    finally:
        rst_dlg.close()


def test_e4_04_layouts_fit_980x620_and_sale_dialog_height_compact(window):
    """P1 (E4-04): Todas as 13 telas cabem em 980x620 sem cortar botões nem exigir scroll horizontal em Relatórios/Sync."""
    window.resize(980, 620)
    QApplication.processEvents()

    for key in window.sidebar.buttons:
        window._on_navigate(key)
        QApplication.processEvents()
        page = window.stack.currentWidget()
        assert page is not None
        for btn in page.findChildren(QPushButton):
            if btn.isVisible() and btn.text().strip():
                min_w = btn.minimumSizeHint().width()
                assert btn.width() >= min_w - 2, (
                    f"Botão cortado em {key}: {btn.text()!r} (width={btn.width()}, min_w={min_w})"
                )

    # Relatórios: sem rolagem horizontal em 980x620
    window._on_navigate("reports")
    QApplication.processEvents()
    pages = window.view_reports.findChildren(QScrollArea)
    # A tela tem a área própria e a de cada painel embutido (pageScrollArea): nenhuma passa da largura.
    for area in pages:
        if area.isVisible():
            assert area.widget().width() <= area.viewport().width() + 2, area.objectName()
    rep_scroll = next(area for area in pages if area.objectName() != "pageScrollArea")
    assert rep_scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert rep_scroll.widget().width() <= rep_scroll.viewport().width() + 2

    # Sincronização: área de troca sem scroll horizontal e pendências visível em 980x620
    window._on_navigate("sync")
    QApplication.processEvents()
    sync_scroll = window.view_sync.findChild(QScrollArea)
    assert sync_scroll is not None
    assert sync_scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert sync_scroll.widget().width() <= sync_scroll.viewport().width() + 2
    pend_right = window.view_sync.lbl_pending.mapTo(
        sync_scroll.viewport(), window.view_sync.lbl_pending.rect().topRight()
    ).x()
    assert pend_right <= sync_scroll.viewport().width() + 2

    # SaleDialog cabe confortavelmente <= 560 px de altura
    buyer = window.buyer_service.create_buyer(BuyerCreateDTO("Feira Municipal", BuyerType.FEIRANTE))
    prod = window.product_service.create_product(ProductCreateDTO("Cupuaçu Polpa", default_unit="kg"))
    dlg = SaleDialog([buyer], [prod], parent=window)
    try:
        dlg.show()
        QApplication.processEvents()
        assert dlg.height() <= 560
    finally:
        dlg.close()


def test_e4_07_sale_and_transaction_enter_protection_and_sale_confirmation(window, monkeypatch):
    """P1 (E4-07): Enter nos campos do item adiciona item sem fechar venda; salvar exibe resumo explícito."""
    buyer = window.buyer_service.create_buyer(BuyerCreateDTO("PNAE Estadual", BuyerType.INSTITUCIONAL))
    prod = window.product_service.create_product(ProductCreateDTO("Farinha d'água", default_unit="kg"))
    m = window.member_service.create_member(MemberCreateDTO(name="Produtor Venda"))
    cats = window.finance_service.list_categories()

    # 1. SaleDialog: com 1 item adicionado, Enter no preço do 2º item adiciona item e NÃO aceita o diálogo
    sale_dlg = SaleDialog([buyer], [prod], parent=window)
    try:
        sale_dlg.show()
        QApplication.processEvents()
        sale_dlg.buyer_combo.setCurrentIndex(0)
        sale_dlg.qty_input.setText("2")
        sale_dlg.price_input.setText("10,00")
        sale_dlg.add_item_btn.click()
        assert len(sale_dlg.items_data) == 1

        sale_dlg.qty_input.setText("3")
        sale_dlg.price_input.setText("15,00")
        sale_dlg.price_input.setFocus()
        QTest.keyClick(sale_dlg.price_input, Qt.Key.Key_Return)
        QApplication.processEvents()

        assert sale_dlg.result() == 0
        assert len(sale_dlg.items_data) == 2

        # Confirmação explícita com resumo (quantidade de itens e total R$ 65,00)
        captured: list[str] = []

        def reject_confirm(_parent, _title, text, *_args):
            captured.append(text)
            return QMessageBox.StandardButton.No

        monkeypatch.setattr(QMessageBox, "question", reject_confirm)
        sale_dlg.save_btn.click()
        assert sale_dlg.result() == 0
        assert len(captured) == 1
        assert "2 itens" in captured[0]
        assert "R$ 65,00" in captured[0]

        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
        sale_dlg.save_btn.click()
        assert sale_dlg.result() == QDialog.DialogCode.Accepted
    finally:
        sale_dlg.close()

    # SaleDialog: Enter no botão Cancelar rejeita o diálogo
    sale_cancel_dlg = SaleDialog([buyer], [prod], parent=window)
    try:
        sale_cancel_dlg.show()
        QApplication.processEvents()
        sale_cancel_dlg.cancel_btn.setFocus()
        QTest.keyClick(sale_cancel_dlg.cancel_btn, Qt.Key.Key_Return)
        QApplication.processEvents()
        assert sale_cancel_dlg.result() == QDialog.DialogCode.Rejected
    finally:
        sale_cancel_dlg.close()

    # 2. TransactionDialog: Enter no campo de valor não submete; Enter em Cancelar rejeita
    tx_dlg = TransactionDialog(cats, [m], parent=window)
    try:
        tx_dlg.show()
        QApplication.processEvents()
        tx_dlg.amount_input.setText("100,00")
        tx_dlg.desc_input.setText("Venda direta")
        tx_dlg.amount_input.setFocus()
        QTest.keyClick(tx_dlg.amount_input, Qt.Key.Key_Return)
        QApplication.processEvents()
        assert tx_dlg.result() == 0

        tx_dlg.cancel_btn.setFocus()
        QTest.keyClick(tx_dlg.cancel_btn, Qt.Key.Key_Return)
        QApplication.processEvents()
        assert tx_dlg.result() == QDialog.DialogCode.Rejected
    finally:
        tx_dlg.close()


def _assert_all_inputs_named(root_widget, context_name: str) -> None:
    input_types = (QLineEdit, QComboBox, QDateEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox)
    missing: list[str] = []
    seen_ids: set[int] = set()
    for cls in input_types:
        for widget in root_widget.findChildren(cls):
            if id(widget) in seen_ids:
                continue
            seen_ids.add(id(widget))
            # Ignora QLineEdit interno de QDateEdit/QSpinBox (cujo pai já expõe o nome acessível)
            if isinstance(widget, QLineEdit) and isinstance(widget.parent(), (QDateEdit, QSpinBox, QDoubleSpinBox)):
                continue
            acc_name = widget.accessibleName().strip()
            if not acc_name:
                iface = QAccessible.queryAccessibleInterface(widget)
                if iface is not None:
                    acc_name = (iface.text(QAccessible.Text.Name) or "").strip()
            if not acc_name:
                missing.append(f"{context_name}: {type(widget).__name__} (objectName={widget.objectName()!r})")
    assert missing == [], "Campos sem nome acessível:\n" + "\n".join(missing)


def test_e4_09_zero_unnamed_inputs_or_filters_in_all_views_and_dialogs(window):
    """P1 (E4-09 / NEX-E4-004): Todos os campos e filtros nas 13 telas e 17 diálogos têm nome acessível."""
    for key in window.sidebar.buttons:
        window._on_navigate(key)
        QApplication.processEvents()
        _assert_all_inputs_named(window.stack.currentWidget(), f"View[{key}]")

    m = window.member_service.create_member(MemberCreateDTO(name="Cooperado A11y"))
    p = window.product_service.create_product(ProductCreateDTO(name="Produto A11y"))
    b = window.buyer_service.create_buyer(BuyerCreateDTO("Comprador A11y", BuyerType.MERCADO))
    cats = window.finance_service.list_categories()
    user_dto = UserDTO(id="u1", username="op1", full_name="Operador Um", role=UserRole.GESTOR)
    log_dto = AuditLogDTO(
        id="l1",
        timestamp=datetime.now(UTC),
        user="admin",
        user_id="u0",
        action=AuditAction.CREATE,
        entity_name="Member",
        entity_id="m1",
        details_json='{"ok": true}',
    )

    dialogs = [
        ("LoginDialog", LoginDialog(window.auth_service, parent=window)),
        ("InitialSetupDialog", InitialSetupDialog(window.auth_service, parent=window)),
        ("AboutDialog", AboutDialog(parent=window)),
        ("MemberDialog", MemberDialog(parent=window)),
        ("ProductDialog", ProductDialog(parent=window)),
        ("ProductionDialog", ProductionDialog([m], [p], parent=window)),
        ("BuyerDialog", BuyerDialog(parent=window)),
        ("SaleDialog", SaleDialog([b], [p], parent=window)),
        ("InventoryDialog", InventoryDialog([p], parent=window)),
        ("TransactionDialog", TransactionDialog(cats, [m], parent=window)),
        ("CostDialog", CostDialog([p], parent=window)),
        ("UserFormDialog", UserFormDialog(parent=window)),
        ("CooperativeSettingsDialog", CooperativeSettingsDialog(window.cooperative_service, parent=window)),
        ("ForceChangePasswordDialog", ForceChangePasswordDialog("op1", window.auth_service, parent=window)),
        ("ResetPasswordDialog", ResetPasswordDialog(user_dto, parent=window)),
        ("ConfirmRestoreDialog", ConfirmRestoreDialog({}, "bkp.coopera-backup", parent=window)),
        ("AuditDetailsDialog", AuditDetailsDialog(log_dto, parent=window)),
    ]
    for name, dlg in dialogs:
        try:
            _assert_all_inputs_named(dlg, name)
            for btn in dlg.findChildren(QPushButton):
                local_qss = (btn.styleSheet() or "").strip()
                if local_qss:
                    assert ":focus" in local_qss, (
                        f"E4-06: botão em {name} ({btn.text()!r}) tem stylesheet local sem regra :focus"
                    )
        finally:
            dlg.close()


def test_e4_11_login_and_about_signature_logo_meets_240px_minimum(window):
    """P2 (E4-11): Logotipo com assinatura em Login e Sobre tem largura >= 240 px (§8 e §15.6)."""
    login = LoginDialog(window.auth_service, parent=window)
    about = AboutDialog(parent=window)
    try:
        assert login.brand_logo.width() >= 240
        assert about.brand_logo.width() >= 240
    finally:
        login.close()
        about.close()


def test_e4_13_and_e4_16_pdf_and_xlsx_brand_metadata_footer_and_homonyms(window, tmp_path: Path):
    """P2 (E4-13, E4-16, NEX-E4-006, NEX-E4-007): PDFs e XLSXs com metadados, marca Nexotiva, contraste e homônimos."""
    m1 = window.member_service.create_member(MemberCreateDTO(name="João da Silva", internal_code="COOP-101"))
    m2 = window.member_service.create_member(MemberCreateDTO(name="João da Silva", internal_code="COOP-102"))
    p = window.product_service.create_product(ProductCreateDTO(name="Açaí Orgânico", default_unit="kg"))
    b = window.buyer_service.create_buyer(BuyerCreateDTO("Cooperativa Parceira", BuyerType.DISTRIBUIDOR))
    cats = window.finance_service.list_categories()

    window.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date.today(),
            description="Recebimento safra",
            amount=Decimal("2500.00"),
            transaction_type=TransactionType.ENTRADA,
            category_id=cats[0].id if cats else None,
            member_id=m1.id,
        )
    )
    window.production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=date.today(),
            member_id=m2.id,
            product_id=p.id,
            quantity=Decimal("100.000"),
            unit="kg",
            unit_price=Decimal("10.00"),
        )
    )
    window.cost_service.create_cost(
        ProductionCostCreateDTO(
            category=CostCategory.INPUTS,
            allocation_method=AllocationMethod.DIRECT,
            description="Sacas",
            amount=Decimal("120.00"),
            cost_date=date.today(),
            product_id=p.id,
        )
    )
    window.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=p.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("100.000"),
            unit="kg",
            notes="Entrada de safra para venda",
        )
    )
    window.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=b.id,
            sale_date=date.today(),
            items=[SaleItemCreateDTO(product_id=p.id, quantity=Decimal("10.000"), unit="kg", unit_price=Decimal("25.00"))],
            payment_status=PaymentStatus.PAID,
        )
    )

    # 1. PDFs reais via PySidePdfRenderer: metadados Title/Creator e logotipo embutido
    pdf_paths = [
        window.report_service.generate_financial_statement_pdf(None, None, tmp_path / "fin.pdf"),
        window.report_service.generate_production_report_pdf(None, None, tmp_path / "prod.pdf"),
        window.report_service.generate_economic_indicators_pdf(None, None, tmp_path / "econ.pdf"),
    ]
    for pdf_path in pdf_paths:
        raw = pdf_path.read_bytes()
        assert raw.startswith(b"%PDF-")
        assert b"/Title" in raw and b"/Creator" in raw
        assert b"Nexotiva" in raw
        assert b"/Subtype /Image" in raw

    # Verifica HTML do rodapé e marcador do logotipo (sem <img> cru no HTML do ReportService)
    hdr_html = window.report_service._get_coop_header_html("Demonstrativo Teste", "Subtítulo")
    ftr_html = window.report_service._get_footer_signatures_html()
    assert "<!-- NEXOTIVA_LOGO -->" in hdr_html
    assert "<img " not in hdr_html
    assert "Nexotiva — Gestão Cooperativa Inteligente · Documento gerado offline" in ftr_html
    assert "#94A3B8" not in ftr_html
    assert "#475569" in ftr_html

    # 2. XLSXs: metadados Title/Creator + Nexotiva em célula A1 + homônimos diferenciados
    fin_xlsx = window.report_service.export_financial_xlsx(None, None, tmp_path / "fin.xlsx")
    prod_xlsx = window.report_service.export_production_xlsx(None, None, tmp_path / "prod.xlsx")
    econ_xlsx = window.report_service.export_economic_indicators_xlsx(None, None, tmp_path / "econ.xlsx")
    lgpd_xlsx = window.report_service.export_anonymized_research_dataset(tmp_path / "lgpd.xlsx", format_type="xlsx")

    for x_path in (fin_xlsx, prod_xlsx, econ_xlsx, lgpd_xlsx):
        wb = load_workbook(x_path)
        try:
            assert "Nexotiva" in (wb.properties.creator or "")
            assert "Nexotiva" in (wb.properties.title or "")
            first_ws = wb[wb.sheetnames[0]]
            assert "Nexotiva" in str(first_ws["A1"].value or "")
        finally:
            wb.close()

    wb_fin = load_workbook(fin_xlsx)
    try:
        fin_vals = [str(cell.value or "") for row in wb_fin.active.iter_rows() for cell in row]
        assert any("COOP-101" in v for v in fin_vals)
    finally:
        wb_fin.close()

    wb_prod = load_workbook(prod_xlsx)
    try:
        prod_vals = [str(cell.value or "") for row in wb_prod.active.iter_rows() for cell in row]
        assert any("COOP-102" in v for v in prod_vals)
    finally:
        wb_prod.close()
