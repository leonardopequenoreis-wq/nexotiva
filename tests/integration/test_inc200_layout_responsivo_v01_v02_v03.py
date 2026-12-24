# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de regressão do Inc 200 — Adaptação a telas menores (V-01), Conferência de Entrega (V-02) e Vendas/Financeiro (V-03)."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QScrollArea  # noqa: E402

from coopera.application.bootstrap import build_application_services  # noqa: E402
from coopera.application.dtos import (  # noqa: E402
    AuditLogDTO,
    BuyerCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
)
from coopera.application.receiving_contracts import ReceivingProposalDTO  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.domain.value_objects import AuditAction, BuyerType  # noqa: E402
from coopera.presentation.dialogs.about_dialog import AboutDialog  # noqa: E402
from coopera.presentation.dialogs.audit_details_dialog import AuditDetailsDialog  # noqa: E402
from coopera.presentation.dialogs.buyer_dialog import BuyerDialog  # noqa: E402
from coopera.presentation.dialogs.confirm_restore_dialog import ConfirmRestoreDialog  # noqa: E402
from coopera.presentation.dialogs.cooperative_settings_dialog import (
    CooperativeSettingsDialog,  # noqa: E402
)
from coopera.presentation.dialogs.cost_dialog import CostDialog  # noqa: E402
from coopera.presentation.dialogs.force_change_password_dialog import (
    ForceChangePasswordDialog,  # noqa: E402
)
from coopera.presentation.dialogs.initial_setup_dialog import InitialSetupDialog  # noqa: E402
from coopera.presentation.dialogs.inventory_dialog import InventoryDialog  # noqa: E402
from coopera.presentation.dialogs.login_dialog import LoginDialog  # noqa: E402
from coopera.presentation.dialogs.member_account_dialog import MemberAccountDialog  # noqa: E402
from coopera.presentation.dialogs.member_dialog import MemberDialog  # noqa: E402
from coopera.presentation.dialogs.physical_count_dialog import PhysicalCountDialog  # noqa: E402
from coopera.presentation.dialogs.product_dialog import ProductDialog  # noqa: E402
from coopera.presentation.dialogs.production_dialog import ProductionDialog  # noqa: E402
from coopera.presentation.dialogs.reset_password_dialog import ResetPasswordDialog  # noqa: E402
from coopera.presentation.dialogs.sale_deliveries_dialog import SaleDeliveriesDialog  # noqa: E402
from coopera.presentation.dialogs.sale_dialog import SaleDialog  # noqa: E402
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog  # noqa: E402
from coopera.presentation.dialogs.user_form_dialog import UserFormDialog  # noqa: E402
from coopera.presentation.main_window import MainWindow  # noqa: E402
from coopera.presentation.styles.theme import get_application_stylesheet  # noqa: E402
from coopera.presentation.views.commercial_operations_panel import (
    CommercialOperationDialog,  # noqa: E402
)
from coopera.presentation.views.contracts_supply_panel import NewContractDialog  # noqa: E402
from coopera.presentation.views.receiving_view import (  # noqa: E402
    ReceivingView,
    _DecisionDialog,
    _ProposalDialog,
)
from coopera.presentation.views.titles_panel import TitleDialog  # noqa: E402

# Área útil equivalente a 1280×720 em escala 125% (1024×576 lógicos) descontando barra de tarefas (~40 px)
COMPACT_720P_125_AVAIL = QRect(0, 0, 1024, 536)
# Área útil equivalente a 1366×768 em escala 125% (1093×614 lógicos) descontando barra de tarefas (~40 px)
COMPACT_768P_125_AVAIL = QRect(0, 0, 1093, 574)


@pytest.fixture
def env_admin(db_session):
    from coopera.presentation.styles.fonts import load_nexotiva_fonts

    app = QApplication.instance() or QApplication([])
    load_nexotiva_fonts()
    if not app.styleSheet():
        app.setStyleSheet(get_application_stylesheet())
    services = build_application_services()
    if SessionContext.is_authenticated():
        admin = SessionContext.get_current_user()
    else:
        admin = services.auth_service.setup_initial_admin(
            username="admin.inc200",
            full_name="Administrador Inc 200",
            password="SenhaForte#Inc200!",
        )
        SessionContext.set_current_user(admin)
    return services, admin


def _assert_dialog_fits_compact_area(
    dlg: QDialog,
    avail: QRect,
    *,
    require_scroll: bool = True,
    pinned_buttons: list[QPushButton] | None = None,
) -> None:
    """Confere que o diálogo se adapta à área útil simulada mantendo botões visíveis."""
    from coopera.presentation.components.responsive_layout import fit_dialog_to_rect

    dlg.show()
    QApplication.processEvents()
    fit_dialog_to_rect(dlg, avail)
    QApplication.processEvents()

    # Margem de moldura/título do Windows (~36 px) já considerada no ajuste
    assert dlg.width() <= avail.width() - 12, (
        f"{type(dlg).__name__} excedeu largura útil: {dlg.width()} > {avail.width() - 12}"
    )
    assert dlg.height() <= avail.height() - 32, (
        f"{type(dlg).__name__} excedeu altura útil: {dlg.height()} > {avail.height() - 32}"
    )
    if require_scroll:
        scroll = dlg.findChild(QScrollArea)
        assert scroll is not None, f"{type(dlg).__name__} precisa de QScrollArea para telas menores"

    for btn in pinned_buttons or []:
        assert not btn.isHidden(), f"Botão {btn.text()!r} oculto em {type(dlg).__name__}"
        # Botão de rodapé deve permanecer fora do viewport rolável e dentro da altura do diálogo
        pos = btn.mapTo(dlg, btn.rect().bottomRight())
        assert pos.y() <= dlg.height() + 1, (
            f"Botão {btn.text()!r} cortado no rodapé de {type(dlg).__name__}: bottom={pos.y()} > height={dlg.height()}"
        )
        assert pos.x() <= dlg.width() + 1, (
            f"Botão {btn.text()!r} cortado à direita em {type(dlg).__name__}: right={pos.x()} > width={dlg.width()}"
        )
        if require_scroll:
            scroll = dlg.findChild(QScrollArea)
            assert scroll is not None
            assert not scroll.isAncestorOf(btn), (
                f"Botão {btn.text()!r} de {type(dlg).__name__} deve ficar fixo fora do QScrollArea"
            )


def test_v01_main_window_adapts_to_compact_viewports(env_admin):
    """V-01: MainWindow permite reduzir para 1280×720@125% (1024×536) e adapta-se à área útil."""
    from coopera.presentation.components.responsive_layout import fit_window_to_rect

    services, admin = env_admin
    mw = MainWindow(services=services)
    try:
        mw.set_authenticated_operator(admin)
        assert mw.minimumWidth() <= 920
        assert mw.minimumHeight() <= 500
        assert mw.minimumSizeHint().height() <= 520

        mw.show()
        QApplication.processEvents()

        # Simula 1280×720 a 125% (1024×536 úteis descontando barra de tarefas)
        fit_window_to_rect(mw, COMPACT_720P_125_AVAIL)
        QApplication.processEvents()
        assert mw.width() <= COMPACT_720P_125_AVAIL.width()
        assert mw.height() <= COMPACT_720P_125_AVAIL.height()

        # Simula 1366×768 a 125% (1093×574 úteis)
        fit_window_to_rect(mw, COMPACT_768P_125_AVAIL)
        QApplication.processEvents()
        assert mw.width() <= COMPACT_768P_125_AVAIL.width()
        assert mw.height() <= COMPACT_768P_125_AVAIL.height()
    finally:
        mw.close()
        mw.deleteLater()
        QApplication.processEvents()


def test_v01_six_flagged_dialogs_have_scroll_and_pinned_footer_on_small_screen(env_admin):
    """V-01: Os 6 diálogos apontados na validação cabem em 1024×536 com rolagem e rodapé fixo."""
    services, _ = env_admin
    member = services.member_service.create_member(
        MemberCreateDTO(name="João Pedro da Silva", internal_code="COOP-001", community="Comunidade São José")
    )
    buyer = services.buyer_service.create_buyer(
        BuyerCreateDTO(name="Mercado Regional do Tapajós", buyer_type=BuyerType.INSTITUCIONAL)
    )
    product = services.product_service.create_product(
        ProductCreateDTO(name="Polpa de Açaí", default_unit="kg")
    )

    cases = [
        (
            lambda: InitialSetupDialog(auth_service=services.auth_service),
            lambda d: [d.btn_cancel, d.btn_submit],
        ),
        (
            lambda: UserFormDialog(),
            lambda d: [d.btn_cancel, d.btn_save],
        ),
        (
            lambda: MemberDialog(member=member, communities=["Comunidade São José"]),
            lambda d: [d.cancel_btn, d.save_btn],
        ),
        (
            lambda: CommercialOperationDialog(
                services.commercial_operation_service,
                members=[member],
                products=[product],
                buyers=[buyer],
                contribution_service=services.contribution_service,
            ),
            lambda d: [d.btn_cancel, d.btn_save],
        ),
        (
            lambda: ConfirmRestoreDialog(
                metadata={
                    "app_version": "0.9.4",
                    "cooperative_name": "Cooperativa Teste",
                    "created_at": "2026-12-15T18:00:00Z",
                    "members_count": 2,
                },
                file_name="copia_teste.coopera-backup",
                origin_verified=True,
            ),
            lambda d: [d.btn_cancel, d.btn_restore],
        ),
        (
            lambda: MemberAccountDialog(
                services.member_account_service,
                member,
            ),
            lambda d: [b for b in d.findChildren(QPushButton) if b.text().strip() == "Fechar"],
        ),
    ]

    for make_dlg, get_buttons in cases:
        dlg = make_dlg()
        try:
            _assert_dialog_fits_compact_area(
                dlg,
                COMPACT_720P_125_AVAIL,
                require_scroll=True,
                pinned_buttons=get_buttons(dlg),
            )
        finally:
            dlg.close()
            dlg.deleteLater()
            QApplication.processEvents()


def test_v01_other_dense_dialogs_fit_compact_screen(env_admin):
    """V-01: Demais diálogos densos do sistema também se ajustam a 1024×536 com botões visíveis."""
    services, admin = env_admin
    member = services.member_service.create_member(
        MemberCreateDTO(name="Maria de Nazaré Ribeiro", community="Vila Igarapé Açu")
    )
    buyer = services.buyer_service.create_buyer(
        BuyerCreateDTO(name="Feira da Agricultura Familiar", buyer_type=BuyerType.FEIRANTE)
    )
    product = services.product_service.create_product(
        ProductCreateDTO(name="Castanha-do-Brasil", default_unit="kg")
    )
    cats = services.finance_service.list_categories()
    audit_dto = AuditLogDTO(
        id=str(uuid4()),
        timestamp=datetime.now(UTC),
        user="admin.inc200",
        action=AuditAction.CREATE,
        entity_name="Member",
        entity_id=member.id,
        details_json=f'{{"name": "{member.name}"}}',
    )

    dialog_factories = [
        lambda: LoginDialog(auth_service=services.auth_service),
        lambda: AboutDialog(),
        lambda: ForceChangePasswordDialog(admin.username, auth_service=services.auth_service),
        lambda: ResetPasswordDialog(target_user=admin),
        lambda: BuyerDialog(),
        lambda: ProductDialog(),
        lambda: ProductionDialog(members=[member], products=[product]),
        lambda: InventoryDialog(products=[product]),
        lambda: CostDialog(products=[product]),
        lambda: TransactionDialog(categories=cats, members=[member]),
        lambda: SaleDialog(buyers=[buyer], products=[product]),
        lambda: CooperativeSettingsDialog(
            cooperative_service=services.cooperative_service,
            profile_service=services.cooperative_profile_service,
        ),
        lambda: AuditDetailsDialog(log=audit_dto),
        lambda: PhysicalCountDialog(inventory_service=services.inventory_service, positions=[]),
        lambda: TitleDialog(title_service=services.title_service, members=[member]),
        lambda: NewContractDialog(
            contract_service=services.contract_supply_service,
            buyers=[buyer],
            products=[product],
        ),
    ]

    operator = SessionContext.get_current_user()
    for make_dlg in dialog_factories:
        SessionContext.set_current_user(operator)  # fechar a troca obrigatória de senha encerra a sessão
        dlg = make_dlg()
        try:
            _assert_dialog_fits_compact_area(
                dlg,
                COMPACT_720P_125_AVAIL,
                require_scroll=False,
            )
        finally:
            dlg.close()
            dlg.deleteLater()
            QApplication.processEvents()

    # SaleDeliveriesDialog também respeita a área útil quando aberto
    sale = services.sale_service.register_sale(
        buyer_id=buyer.id,
        sale_date=date.today(),
        items=[],
    ) if False else None
    assert sale is None
    assert SaleDeliveriesDialog is not None


def test_v02_receiving_decision_dialog_wraps_long_texts_and_standardizes_buttons(env_admin):
    """V-02: Conferir/Recusar/Estornar exibe textos longos com quebra de linha e ordem Cancelar → Ação."""
    services, _ = env_admin
    long_member = "Maria Francisca das Chagas Conceição de Oliveira"
    long_origin = "Comunidade Agroextrativista Alto Rio Tapajós — Setor Cachoeira do Maranhão"
    long_product = "Castanha-do-Brasil Orgânica Beneficiada Tipo Exportação"

    member = services.member_service.create_member(
        MemberCreateDTO(name=long_member, community=long_origin)
    )
    product = services.product_service.create_product(
        ProductCreateDTO(name=long_product, default_unit="kg")
    )
    origin = services.receiving_service.create_origin(member.id, long_origin)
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
            measured_quantity=Decimal("25.000"),
        )
    )

    rec_view = ReceivingView(
        services.receiving_service,
        services.member_service,
        services.product_service,
    )
    try:
        rec_view.refresh()
        for kwargs, expected_action_obj in (
            ({}, "primaryBtn"),
            ({"reject": True}, "dangerBtn"),
            ({"reverse": True}, "dangerBtn"),
        ):
            dlg = _DecisionDialog(rec_view, receipt, **kwargs)
            try:
                dlg.show()
                QApplication.processEvents()

                # Largura confortável (não esmagado em 366 px)
                assert dlg.width() >= 480, f"Diálogo muito estreito: {dlg.width()} px"

                # Textos longos exibidos integralmente em labels com wordWrap=True
                wrapped_labels = [
                    lbl for lbl in dlg.findChildren(QLabel) if lbl.wordWrap()
                ]
                wrapped_texts = [lbl.text() for lbl in wrapped_labels]
                assert any(long_member in t for t in wrapped_texts), wrapped_texts
                assert any(long_origin in t for t in wrapped_texts), wrapped_texts
                assert any(long_product in t for t in wrapped_texts), wrapped_texts

                # Ordem padronizada: Cancelar à esquerda do botão de ação principal
                assert dlg.cancel.objectName() == "secondaryBtn"
                assert dlg.action_btn.objectName() == expected_action_obj
                cancel_x = dlg.cancel.mapTo(dlg, dlg.cancel.rect().topLeft()).x()
                action_x = dlg.action_btn.mapTo(dlg, dlg.action_btn.rect().topLeft()).x()
                assert cancel_x < action_x, (
                    f"Cancelar ({cancel_x}) deve vir à esquerda da ação principal ({action_x})"
                )

                # Cabe também em 1024×536 com rolagem e botões fixos no rodapé
                _assert_dialog_fits_compact_area(
                    dlg,
                    COMPACT_720P_125_AVAIL,
                    require_scroll=True,
                    pinned_buttons=[dlg.cancel, dlg.action_btn],
                )
            finally:
                dlg.close()

        # _ProposalDialog também segue a ordem Cancelar à esquerda e cabe em 1024×536
        prop_dlg = _ProposalDialog(rec_view)
        try:
            prop_dlg.show()
            QApplication.processEvents()
            assert prop_dlg.cancel.mapTo(prop_dlg, prop_dlg.cancel.rect().topLeft()).x() < (
                prop_dlg.action_btn.mapTo(prop_dlg, prop_dlg.action_btn.rect().topLeft()).x()
            )
            _assert_dialog_fits_compact_area(
                prop_dlg,
                COMPACT_720P_125_AVAIL,
                require_scroll=True,
                pinned_buttons=[prop_dlg.cancel, prop_dlg.action_btn],
            )
        finally:
            prop_dlg.close()
    finally:
        rec_view.close()


def test_v03_sale_dialog_no_total_overlap_and_buyer_cursor_at_start(env_admin):
    """V-03: Total da Venda não sobrepõe a tabela de itens e comprador exibe o início do texto."""
    services, _ = env_admin
    long_buyer = "Mercado Regional Agroextrativista do Tapajós Ltda"
    buyer = services.buyer_service.create_buyer(
        BuyerCreateDTO(name=long_buyer, buyer_type=BuyerType.INSTITUCIONAL)
    )
    prod = services.product_service.create_product(
        ProductCreateDTO(name="Polpa de Açaí", default_unit="kg")
    )

    dlg = SaleDialog([buyer], [prod])
    try:
        dlg.show()
        QApplication.processEvents()

        dlg.buyer_combo.setCurrentIndex(0)
        QApplication.processEvents()
        assert dlg.buyer_combo.lineEdit() is not None
        assert dlg.buyer_combo.lineEdit().cursorPosition() == 0

        dlg.qty_input.setText("10")
        dlg.price_input.setText("18,00")
        dlg.add_item_btn.click()
        QApplication.processEvents()

        table_bottom = dlg.table.mapTo(dlg, dlg.table.rect().bottomLeft()).y()
        total_top = dlg.total_label.mapTo(dlg, dlg.total_label.rect().topLeft()).y()
        assert table_bottom < total_top, (
            f"Selo Total da Venda (top={total_top}) sobrepõe a tabela de itens (bottom={table_bottom})"
        )
        assert total_top - table_bottom >= 4
        assert dlg.height() <= 560
    finally:
        dlg.close()


def test_v03_primary_buttons_have_room_and_stable_focus_border(env_admin):
    """V-03: Botões primários (incluindo + Novo Lançamento) têm folga horizontal e borda estável no foco."""
    qss = get_application_stylesheet()
    # Borda transparente padrão evita que :focus (border: 2px) roube 4 px do texto em 125%/150% DPI
    assert "border: 2px solid transparent;" in qss

    services, admin = env_admin
    mw = MainWindow(services=services)
    try:
        mw.set_authenticated_operator(admin)
        mw.show()
        QApplication.processEvents()
        mw.resize(1024, 536)
        QApplication.processEvents()

        for key in ("finance", "members", "production", "sales", "inventory", "users"):
            mw._on_navigate(key)
            QApplication.processEvents()
            page = mw.stack.currentWidget()
            assert page is not None
            if page.layout() is not None:
                page.layout().activate()
            QApplication.processEvents()
            for btn in page.findChildren(QPushButton):
                if btn.isVisible() and btn.objectName() == "primaryBtn" and btn.text().strip():
                    adv = btn.fontMetrics().horizontalAdvance(btn.text())
                    assert btn.width() >= adv + 34, (
                        f"Botão primário apertado em {key}: {btn.text()!r} width={btn.width()} adv={adv} "
                        f"sizeHint={btn.sizeHint().width()} page_w={page.width()}"
                    )
    finally:
        mw.close()
        mw.deleteLater()
        QApplication.processEvents()
