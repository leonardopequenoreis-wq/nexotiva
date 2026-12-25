# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regressões dos achados da auditoria independente de engenharia (F-01 a F-07, F-10)."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import event

from coopera.application.backup_service import BackupService
from coopera.application.dtos import (
    BuyerCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    ProductionRecordCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    TransactionCreateDTO,
)
from coopera.config import config
from coopera.domain.value_objects import BuyerType, MovementType, TransactionType
from coopera.infrastructure.database.migration_service import run_database_migrations
from coopera.utils.validators import parse_decimal, parse_quantity
from tests.open_tabs import open_every_tab


def test_f02_parse_decimal_ptbr_thousands_and_parse_quantity_3_decimals():
    """F-02: milhar pt-BR não divide por 1000 e quantidades preservam 3 casas decimais."""
    assert parse_decimal("R$ 2.000") == Decimal("2000.00")
    assert parse_decimal("1.500") == Decimal("1500.00")
    assert parse_decimal("1.234") == Decimal("1234.00")
    assert parse_decimal("1.250.000") == Decimal("1250000.00")
    assert parse_decimal("1.250,50") == Decimal("1250.50")
    assert parse_decimal("10.50") == Decimal("10.50")
    assert parse_decimal("0.50") == Decimal("0.50")

    assert parse_quantity("0.125") == Decimal("0.125")
    assert parse_quantity("1,375") == Decimal("1.375")
    assert parse_quantity("2,000") == Decimal("2.000")
    assert parse_quantity("1.200") == Decimal("1200.000")
    assert parse_quantity("1.200") == parse_decimal("1.200")
    assert parse_quantity("1.500,250") == Decimal("1500.250")


def test_f01_sales_and_inventory_include_last_day_of_period(
    sale_service,
    buyer_service,
    product_service,
    member_service,
    production_service,
    inventory_repo,
):
    """F-01: vendas e movimentações no último dia do período entram no intervalo e no total mensal."""
    member = member_service.create_member(MemberCreateDTO(name="Produtor F01"))
    product = product_service.create_product(ProductCreateDTO(name="Açaí F01", default_unit="kg"))
    buyer = buyer_service.create_buyer(BuyerCreateDTO(name="Mercado F01", buyer_type=BuyerType.MERCADO))

    production_service.record_production(
        ProductionRecordCreateDTO(
            member_id=member.id,
            product_id=product.id,
            production_date=date(2026, 11, 15),
            quantity="50,000",
            unit="kg",
            unit_price="10.00",
        )
    )

    # Venda no último dia do mês com horário e quantidade com 3 casas (também valida F-02)
    sale = sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=datetime(2026, 11, 30, 18, 30, 0),
            items=[
                SaleItemCreateDTO(
                    product_id=product.id,
                    quantity="1,250",
                    unit="kg",
                    unit_price="20.00",
                )
            ],
        ),
        allow_negative_stock=True,
    )
    assert sale.items[0].quantity == Decimal("1.250")
    assert sale.total_amount == Decimal("25.00")

    in_range = sale_service.list_sales_by_date_range(date(2026, 11, 1), date(2026, 11, 30))
    assert any(s.id == sale.id for s in in_range)
    assert sale_service.get_monthly_total(2026, 11) == Decimal("25.00")

    today = date.today()
    mvs_today = inventory_repo.list_movements(
        product_id=product.id,
        movement_type=MovementType.EXIT_SALE,
        start_date=today,
        end_date=today,
    )
    assert len(mvs_today) >= 1


def test_f03_f04_f05_no_n_plus_one_queries_in_lists_dashboard_and_indicators(
    test_engine,
    member_service,
    product_service,
    buyer_service,
    production_service,
    sale_service,
    finance_service,
    dashboard_service,
    economic_indicators_service,
    inventory_service,
    tmp_path,
    monkeypatch,
):
    """F-03/F-04/F-05: contagens de SQL permanecem O(1) mesmo com múltiplos registros."""
    # Uma cópia na pasta padrão: sem ela, o Painel não consulta o registro das cópias e a conta sai menor.
    monkeypatch.setattr(type(config), "backups_dir", property(lambda _self: tmp_path / "copias"))
    BackupService().create_backup()
    member = member_service.create_member(MemberCreateDTO(name="Produtor Perf"))
    product = product_service.create_product(ProductCreateDTO(name="Castanha Perf", default_unit="kg"))
    buyer = buyer_service.create_buyer(BuyerCreateDTO(name="Comprador Perf", buyer_type=BuyerType.MERCADO))
    cat = finance_service.create_category("Venda Perf", TransactionType.ENTRADA)

    for i in range(15):
        production_service.record_production(
            ProductionRecordCreateDTO(
                member_id=member.id,
                product_id=product.id,
                production_date=date(2026, 6, 1 + i),
                quantity="10,000",
                unit="kg",
                unit_price="12.00",
            )
        )
        sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=buyer.id,
                sale_date=datetime(2026, 6, 1 + i, 10, 0, 0),
                items=[SaleItemCreateDTO(product_id=product.id, quantity="2,000", unit="kg", unit_price="15.00")],
            ),
            allow_negative_stock=True,
        )
        finance_service.record_transaction(
            TransactionCreateDTO(
                transaction_date=date(2026, 6, 1 + i),
                description=f"Receita {i}",
                amount="30.00",
                transaction_type=TransactionType.ENTRADA,
                category_id=cat.id,
                member_id=member.id,
            )
        )

    queries: list[str] = []

    def _count_sql(_conn, _cursor, statement, _params, _ctx, _many):
        queries.append(statement)

    event.listen(test_engine, "before_cursor_execute", _count_sql)
    try:
        queries.clear()
        recs = production_service.list_records()
        assert len(recs) == 15
        assert len(queries) <= 5

        queries.clear()
        mvs = inventory_service.list_movements()
        assert len(mvs) >= 15
        assert len(queries) <= 4

        queries.clear()
        txs = finance_service.list_transactions()
        assert len(txs) == 15
        assert len(queries) <= 5

        queries.clear()
        sales = sale_service.list_sales()
        assert len(sales) == 15
        assert len(queries) <= 6

        queries.clear()
        dash = dashboard_service.get_metrics(reference_date=date(2026, 6, 20))
        assert len(dash.recent_transactions) == 5
        # Inc 208: +1 consulta fixa (livro de baixas de todas as vendas em lote, não por venda).
        # Rodada 6 (22/12/2026): +1 consulta fixa, porque o Painel usa a posição de estoque da tela Estoque.
        # 23/12/2026: +2 consultas fixas (estornos à parte no resumo do mês e nos últimos lançamentos).
        # 25/12/2026: +1 consulta fixa, qualquer que seja o número de cópias (registro das cópias destes dados).
        assert len(queries) <= 20

        queries.clear()
        economic_indicators_service.get_economic_report_summary(
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 30),
        )
        assert len(queries) <= 15
    finally:
        event.remove(test_engine, "before_cursor_execute", _count_sql)


def test_f06_and_f07_migration_009_creates_performance_and_partial_cpf_indexes(tmp_path: Path):
    """F-06/F-07: migração 009 cria todos os índices de performance e o índice único parcial de CPF."""
    db_file = tmp_path / "mig009.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    _prev, new_rev = run_database_migrations(db_url=db_url)
    assert new_rev == "024_sale_ledger_sync_metadata"

    conn = sqlite3.connect(str(db_file))
    indexes = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index';").fetchall()
    }
    conn.close()

    expected_indexes = {
        "ix_sales_sale_date",
        "ix_sales_payment_status",
        "ix_audit_logs_user",
        "ix_audit_logs_action",
        "ix_audit_logs_entity_id",
        "ix_buyers_buyer_type",
        "ix_production_records_lot_or_location",
        "ix_inventory_movements_created_at",
        "ux_members_cpf_active",
    }
    assert expected_indexes.issubset(indexes)


def test_a01_dialogs_use_parse_quantity_preserving_three_decimals():
    """A-01: diálogos de venda, produção e estoque usam parse_quantity (3 casas, sem fator 1000x)."""
    from PySide6.QtWidgets import QApplication

    from coopera.application.dtos import BuyerDTO, MemberDTO, ProductDTO
    from coopera.presentation.dialogs.inventory_dialog import InventoryDialog
    from coopera.presentation.dialogs.production_dialog import ProductionDialog
    from coopera.presentation.dialogs.sale_dialog import SaleDialog

    app = QApplication.instance() or QApplication([])
    assert app is not None

    member = MemberDTO(
        id="m-1",
        name="Maria Silva",
        community="Comunidade Norte",
        is_active=True,
    )
    buyer = BuyerDTO(id="b-1", name="Feira Local", buyer_type="feira", is_active=True)
    product = ProductDTO(
        id="p-1",
        name="Açaí",
        category="fruta",
        default_unit="kg",
        is_active=True,
    )

    sale_dlg = SaleDialog([buyer], [product])
    try:
        sale_dlg.qty_input.setText("2,000")
        sale_dlg.price_input.setText("10,00")
        sale_dlg._on_add_item()
        assert len(sale_dlg.items_data) == 1
        assert sale_dlg.items_data[0].quantity == Decimal("2.000")
        assert sale_dlg.items_data[0].unit_price == Decimal("10.00")

        sale_dlg.qty_input.setText("0.125")
        sale_dlg.price_input.setText("8,00")
        sale_dlg._on_add_item()
        assert sale_dlg.items_data[1].quantity == Decimal("0.125")

        sale_dlg.qty_input.setText("1.200")
        sale_dlg.price_input.setText("1.200")
        sale_dlg._on_add_item()
        assert sale_dlg.items_data[2].quantity == Decimal("1200.000")
        assert sale_dlg.items_data[2].unit_price == Decimal("1200.00")
    finally:
        sale_dlg.close()

    prod_dlg = ProductionDialog([member], [product])
    try:
        prod_dlg.quantity_input.setText("2,000")
        prod_dlg.price_input.setText("10,00")
        assert prod_dlg.total_input.text() == "20,00"

        prod_dlg.quantity_input.setText("0.125")
        prod_dlg.price_input.setText("8,00")
        assert prod_dlg.total_input.text() == "1,00"
    finally:
        prod_dlg.close()

    inv_dlg = InventoryDialog([product])
    try:
        inv_dlg.type_combo.setCurrentIndex(1)
        inv_dlg.qty_input.setText("2,000")
        assert inv_dlg.get_create_dto().quantity == Decimal("2.000")

        inv_dlg.qty_input.setText("0.125")
        assert inv_dlg.get_create_dto().quantity == Decimal("0.125")

        inv_dlg.qty_input.setText("1,250")
        assert inv_dlg.get_create_dto().quantity == Decimal("1.250")
    finally:
        inv_dlg.close()


def test_a02_stock_position_uses_constant_sql_queries(
    test_engine,
    product_service,
    inventory_service,
):
    """A-02: get_stock_position agrega entradas e saídas em SQL constante, sem N+1 por produto."""
    from coopera.application.dtos import InventoryMovementCreateDTO, ProductCreateDTO
    from coopera.domain.value_objects import MovementType

    products = [
        product_service.create_product(
            ProductCreateDTO(name=f"Produto Estoque {i}", category="fruta", default_unit="kg")
        )
        for i in range(8)
    ]
    for idx, prod in enumerate(products, start=1):
        inventory_service.register_movement(
            InventoryMovementCreateDTO(
                product_id=prod.id,
                movement_type=MovementType.ENTRY_PRODUCTION,
                quantity=Decimal(f"{idx * 10}.500"),
                unit="kg",
            )
        )
        inventory_service.register_movement(
            InventoryMovementCreateDTO(
                product_id=prod.id,
                movement_type=MovementType.EXIT_LOSS,
                quantity=Decimal("2.250"),
                unit="kg",
            )
        )

    queries: list[str] = []

    def _count_sql(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    event.listen(test_engine, "before_cursor_execute", _count_sql)
    try:
        pos = inventory_service.get_stock_position()
    finally:
        event.remove(test_engine, "before_cursor_execute", _count_sql)

    assert len(pos) >= 8
    assert len(queries) <= 4
    by_id = {item.product_id: item for item in pos}
    first = by_id[products[0].id]
    assert first.total_entries == Decimal("10.500")
    assert first.total_exits == Decimal("2.250")
    assert first.balance == Decimal("8.250")


def test_a03_migration_009_normalizes_cpf_and_blocks_collisions_without_deleting_data(
    tmp_path: Path,
    member_service,
):
    """A-03: migração 009 normaliza CPF, bloqueia colisões sem apagar dados e impede duplicata formatada."""
    # 1) Upgrade limpo 008 -> 009 e bloqueio de duplicata entre CPF formatado e não formatado
    clean_db = tmp_path / "clean_008.db"
    clean_url = f"sqlite:///{clean_db.as_posix()}"
    run_database_migrations(target_revision="008_auth_session_protection", db_url=clean_url)

    conn = sqlite3.connect(str(clean_db))
    conn.execute(
        "INSERT INTO members (id, created_at, updated_at, version, device_id, sync_status, "
        "name, cpf, is_active) VALUES "
        "('m-clean-1', '2026-01-01 00:00:00', '2026-01-01 00:00:00', 1, 'dev', 'local_only', "
        "'Produtor A', '529.982.247-25', 1)"
    )
    conn.commit()
    conn.close()

    _prev, new_rev = run_database_migrations(db_url=clean_url)
    assert new_rev == "024_sale_ledger_sync_metadata"

    conn = sqlite3.connect(str(clean_db))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO members (id, created_at, updated_at, version, device_id, sync_status, "
            "name, cpf, is_active) VALUES "
            "('m-clean-2', '2026-01-01 00:00:00', '2026-01-01 00:00:00', 1, 'dev', 'local_only', "
            "'Produtor B', '52998224725', 1)"
        )
    conn.close()

    # 2) Upgrade 008 -> 009 com colisão pré-existente (pontuado vs sem pontuação) falha com erro claro sem apagar dados
    dirty_db = tmp_path / "dirty_008.db"
    dirty_url = f"sqlite:///{dirty_db.as_posix()}"
    run_database_migrations(target_revision="008_auth_session_protection", db_url=dirty_url)

    conn = sqlite3.connect(str(dirty_db))
    conn.execute(
        "INSERT INTO members (id, created_at, updated_at, version, device_id, sync_status, "
        "name, cpf, is_active) VALUES "
        "('m-dup-1', '2026-01-01 00:00:00', '2026-01-01 00:00:00', 1, 'dev', 'local_only', "
        "'Produtor 1', '529.982.247-25', 1)"
    )
    conn.execute(
        "INSERT INTO members (id, created_at, updated_at, version, device_id, sync_status, "
        "name, cpf, is_active) VALUES "
        "('m-dup-2', '2026-01-01 00:00:00', '2026-01-01 00:00:00', 1, 'dev', 'local_only', "
        "'Produtor 2', '52998224725', 1)"
    )
    conn.commit()
    conn.close()

    with pytest.raises(RuntimeError, match="migração 009") as exc_info:
        run_database_migrations(db_url=dirty_url)
    err_msg = str(exc_info.value)
    assert "***.***.*47-25 (2x)" in err_msg
    assert "52998224725" not in err_msg
    assert "529.982.247-25" not in err_msg

    conn = sqlite3.connect(str(dirty_db))
    remaining = conn.execute("SELECT COUNT(*) FROM members;").fetchone()[0]
    conn.close()
    assert remaining == 2

    # 3) Repositório/Serviço detecta CPF duplicado independente de pontuação
    member_service.create_member(MemberCreateDTO(name="Cooperado Pontuado", cpf="529.982.247-25"))
    found = member_service.member_repo.get_by_cpf("52998224725")
    assert found is not None
    assert found.name == "Cooperado Pontuado"


def test_n01_and_n02_dialog_to_service_to_db_preserves_3_decimals_and_typed_enums(
    member_service,
    buyer_service,
    product_service,
    production_service,
    sale_service,
    inventory_service,
    cost_service,
):
    """N-01/N-02: fluxo real diálogo -> serviço -> SQLite preserva 0.125 (3 casas) e Enums tipados."""
    from PySide6.QtWidgets import QApplication

    from coopera.domain.value_objects import (
        AllocationMethod,
        CostCategory,
        PaymentStatus,
    )
    from coopera.presentation.dialogs.buyer_dialog import BuyerDialog
    from coopera.presentation.dialogs.cost_dialog import CostDialog
    from coopera.presentation.dialogs.inventory_dialog import InventoryDialog
    from coopera.presentation.dialogs.production_dialog import ProductionDialog
    from coopera.presentation.dialogs.sale_dialog import SaleDialog

    app = QApplication.instance() or QApplication([])
    assert app is not None

    member = member_service.create_member(MemberCreateDTO(name="Produtora Real"))
    product = product_service.create_product(
        ProductCreateDTO(name="Castanha Real", category="semente", default_unit="kg")
    )

    # BuyerDialog -> BuyerService (N-02: BuyerType tipado)
    buyer_dlg = BuyerDialog()
    try:
        buyer_dlg.name_input.setText("Comprador Diálogo")
        buyer_dlg.type_combo.setCurrentIndex(1)
        b_dto = buyer_dlg.get_create_dto()
        assert isinstance(b_dto.buyer_type, BuyerType)
        buyer = buyer_service.create_buyer(b_dto)
    finally:
        buyer_dlg.close()

    # ProductionDialog -> ProductionService -> leitura do banco (N-01: 0.125 x 1000 = 125.00)
    prod_dlg = ProductionDialog([member], [product])
    try:
        prod_dlg.member_combo.setCurrentIndex(0)
        prod_dlg.quantity_input.setText("0.125")
        prod_dlg.price_input.setText("1000,00")
        p_dto = prod_dlg.get_dto()
        rec = production_service.record_production(p_dto)
        assert rec.quantity == Decimal("0.125")
        assert rec.total_value == Decimal("125.00")
        persisted_recs = [r for r in production_service.list_records() if r.id == rec.id]
        assert len(persisted_recs) == 1
        assert persisted_recs[0].quantity == Decimal("0.125")
        assert persisted_recs[0].total_value == Decimal("125.00")
    finally:
        prod_dlg.close()

    # InventoryDialog -> InventoryService -> leitura do banco (N-01: 0.125; N-02: MovementType)
    inv_dlg = InventoryDialog([product])
    try:
        entry_idx = inv_dlg.type_combo.findData(MovementType.ENTRY_PRODUCTION)
        assert entry_idx >= 0
        inv_dlg.type_combo.setCurrentIndex(entry_idx)
        inv_dlg.qty_input.setText("0.125")
        inv_dlg.cost_input.setText("1000,00")
        i_dto = inv_dlg.get_create_dto()
        assert isinstance(i_dto.movement_type, MovementType)
        assert i_dto.movement_type == MovementType.ENTRY_PRODUCTION
        mv = inventory_service.register_movement(i_dto)
        assert mv.quantity == Decimal("0.125")
        assert mv.total_cost == Decimal("125.00")
        persisted_mvs = [m for m in inventory_service.list_movements(product_id=product.id) if m.id == mv.id]
        assert len(persisted_mvs) == 1
        assert persisted_mvs[0].quantity == Decimal("0.125")
    finally:
        inv_dlg.close()

    # SaleDialog -> SaleService -> leitura do banco (N-01: 0.125 x 1000 = 125.00; N-02: PaymentStatus)
    sale_dlg = SaleDialog([buyer], [product])
    try:
        sale_dlg.buyer_combo.setCurrentIndex(0)
        sale_dlg.qty_input.setText("0.125")
        sale_dlg.price_input.setText("1000,00")
        sale_dlg._on_add_item()
        paid_idx = sale_dlg.payment_status_combo.findData(PaymentStatus.PAID)
        assert paid_idx >= 0
        sale_dlg.payment_status_combo.setCurrentIndex(paid_idx)
        s_dto = sale_dlg.get_create_dto()
        assert isinstance(s_dto.payment_status, PaymentStatus)
        assert s_dto.payment_status == PaymentStatus.PAID
        sale = sale_service.create_sale(s_dto)
        assert sale.items[0].quantity == Decimal("0.125")
        assert sale.total_amount == Decimal("125.00")
        persisted_sales = [s for s in sale_service.list_sales() if s.id == sale.id]
        assert len(persisted_sales) == 1
        assert persisted_sales[0].items[0].quantity == Decimal("0.125")
        assert persisted_sales[0].total_amount == Decimal("125.00")
        # Saldo final exato = 0.000 kg (0.125 entrada - 0.125 venda, sem sobra de arredondamento)
        assert inventory_service.get_product_balance(product.id).balance == Decimal("0.000")
    finally:
        sale_dlg.close()

    # CostDialog -> CostService (N-02: CostCategory e AllocationMethod tipados)
    cost_dlg = CostDialog(products=[product])
    try:
        cost_dlg.description_input.setText("Transporte fluvial")
        cost_dlg.amount_input.setText("85,50")
        prod_idx = cost_dlg.product_combo.findData(product.id)
        if prod_idx >= 0:
            cost_dlg.product_combo.setCurrentIndex(prod_idx)
        cost_dlg._on_confirm()
        assert cost_dlg.result_create is not None
        assert isinstance(cost_dlg.result_create.category, CostCategory)
        assert isinstance(cost_dlg.result_create.allocation_method, AllocationMethod)
        saved_cost = cost_service.create_cost(cost_dlg.result_create)
        assert saved_cost.amount == Decimal("85.50")
    finally:
        cost_dlg.close()


def test_ux01_to_ux05_reports_member_filter_accessibility_and_cli_help(
    member_service,
    report_service,
    auth_service,
):
    """UX-01..UX-05: filtro de cooperados em Relatórios, acessibilidade, QSS escopado e ajuda CLI."""
    from PySide6.QtWidgets import QApplication, QFrame, QLabel

    from coopera.main import _format_cli_help
    from coopera.presentation.components.sidebar import Sidebar
    from coopera.presentation.dialogs.initial_setup_dialog import InitialSetupDialog
    from coopera.presentation.views.reports_view import ReportsView

    app = QApplication.instance() or QApplication([])
    assert app is not None

    # UX-01 + UX-04 + UX-05: ReportsView.refresh() popula cooperados ativos e usa QSS escopado
    m1 = member_service.create_member(MemberCreateDTO(name="Ana Extrativista", community="Rio Negro"))
    m2 = member_service.create_member(MemberCreateDTO(name="Pedro Castanheiro", community="Tapajós"))
    rv = ReportsView(report_service=report_service, member_service=member_service)
    try:
        rv.refresh()
        assert rv.member_combo.count() >= 3
        member_ids = [rv.member_combo.itemData(i) for i in range(rv.member_combo.count())]
        assert None in member_ids
        assert m1.id in member_ids
        assert m2.id in member_ids

        # Seleciona m1 e garante preservação da seleção após refresh()
        idx_m1 = rv.member_combo.findData(m1.id)
        rv.member_combo.setCurrentIndex(idx_m1)
        rv.refresh()
        assert rv.member_combo.currentData() == m1.id

        # QSS escopado e vocabulário LGPD consistente (pseudonimizada)
        assert rv.findChild(QFrame, "reportsDescBox") is not None
        assert len(rv.findChildren(QFrame, "reportCard")) == 6
        label_texts = [lbl.text() for lbl in rv.findChildren(QLabel)]
        assert any("Prestação de Contas — Contribuições" in t for t in label_texts)
        assert any("Base Analítica Pseudonimizada (LGPD)" in t for t in label_texts)
    finally:
        rv.close()

    # UX-03 + UX-04: Sidebar com rodapé transparente e botões com accessibleName
    sb = Sidebar()
    try:
        footer = sb.findChild(QFrame, "sidebarFooter")
        assert footer is not None
        assert "transparent" in footer.styleSheet()
        assert sb.btn_logout.accessibleName()
        assert all(btn.accessibleName() for btn in sb.buttons.values())
    finally:
        sb.close()

    # UX-03 + UX-05: InitialSetupDialog com Cancelar, botão padrão e buddies nos rótulos
    setup_dlg = InitialSetupDialog(auth_service=auth_service)
    try:
        assert hasattr(setup_dlg, "btn_cancel")
        assert setup_dlg.btn_submit.isDefault()
        buddies = [lbl for lbl in setup_dlg.findChildren(QLabel) if lbl.buddy() is not None]
        assert len(buddies) >= 4
    finally:
        setup_dlg.close()

    # UX-02: texto de ajuda CLI documenta --init-db, --migrate e --version
    help_text = _format_cli_help()
    assert "--init-db" in help_text
    assert "--migrate" in help_text
    assert "--version" in help_text


def test_ux_ergonomics_enter_key_login_single_alert_dashboard_tecnico_and_ptbr_stock(
    tmp_path: Path,
    auth_service,
    user_service,
    cooperative_repo,
    audit_repo,
    dashboard_service,
    buyer_service,
    product_service,
    sale_service,
    finance_service,
    member_service,
):
    """Achados #1, #3, #4, #5, #7, #8: Enter salva (nunca cancela), Login sem aviso duplo, TECNICO sem R$ 0,00, pt-BR."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

    from coopera.application.cooperative_service import CooperativeService
    from coopera.application.dtos import UserCreateDTO
    from coopera.application.session_context import SessionContext
    from coopera.domain.exceptions import DatabaseSchemaCompatibilityError, ValidationError
    from coopera.domain.value_objects import UserRole
    from coopera.infrastructure.database.migration_service import (
        check_database_schema_compatibility,
    )
    from coopera.presentation.components.stat_card import StatCard
    from coopera.presentation.dialogs.buyer_dialog import BuyerDialog
    from coopera.presentation.dialogs.cooperative_settings_dialog import CooperativeSettingsDialog
    from coopera.presentation.dialogs.cost_dialog import CostDialog
    from coopera.presentation.dialogs.inventory_dialog import InventoryDialog
    from coopera.presentation.dialogs.login_dialog import LoginDialog
    from coopera.presentation.dialogs.member_dialog import MemberDialog
    from coopera.presentation.dialogs.product_dialog import ProductDialog
    from coopera.presentation.dialogs.production_dialog import ProductionDialog
    from coopera.presentation.dialogs.sale_dialog import SaleDialog
    from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
    from coopera.presentation.dialogs.user_form_dialog import UserFormDialog
    from coopera.presentation.views.dashboard_view import DashboardView

    app = QApplication.instance() or QApplication([])
    assert app is not None

    # #1: Todos os formulários têm Cancelar sem autoDefault e Salvar como botão padrão; Enter aceita MemberDialog
    cooperative_service = CooperativeService(cooperative_repo, audit_repo)
    m = member_service.create_member(MemberCreateDTO(name="Cooperado Base"))
    p = product_service.create_product(ProductCreateDTO(name="Produto Base", category="fruta", default_unit="kg"))
    b = buyer_service.create_buyer(BuyerCreateDTO(name="Comprador Base", buyer_type=BuyerType.MERCADO))
    cats = finance_service.list_categories()

    form_pairs = [
        (MemberDialog(), "cancel_btn", "save_btn"),
        (ProductDialog(), "cancel_btn", "save_btn"),
        (BuyerDialog(), "cancel_btn", "save_btn"),
        (ProductionDialog([m], [p]), "cancel_btn", "save_btn"),
        (TransactionDialog(cats, [m]), "cancel_btn", "save_btn"),
        (InventoryDialog([p]), "cancel_btn", "save_btn"),
        (UserFormDialog(), "btn_cancel", "btn_save"),
        (CooperativeSettingsDialog(cooperative_service), "btn_cancel", "btn_save"),
        (SaleDialog([b], [p]), "cancel_btn", "save_btn"),
    ]
    for dlg, cancel_attr, save_attr in form_pairs:
        try:
            c_btn = getattr(dlg, cancel_attr)
            s_btn = getattr(dlg, save_attr)
            assert not c_btn.autoDefault()
            assert not c_btn.isDefault()
            assert s_btn.isDefault()
        finally:
            dlg.close()

    cost_dlg = CostDialog(products=[p])
    try:
        assert not any(
            btn.autoDefault() or btn.isDefault()
            for btn in cost_dlg.findChildren(type(form_pairs[0][0].cancel_btn))
            if btn.text() == "Cancelar"
        )
    finally:
        cost_dlg.close()

    # Prova real de tecla Enter no MemberDialog -> Accepted (nunca Rejected!)
    md = MemberDialog()
    try:
        md.show()
        app.processEvents()
        md.name_input.setText("Produtor Enter")
        md.name_input.setFocus()
        QTest.keyClick(md.name_input, Qt.Key.Key_Return)
        app.processEvents()
        assert md.result() == QDialog.DialogCode.Accepted
    finally:
        md.close()

    # #7: LoginDialog com usuário preenchido e senha vazia dispara aviso UMA única vez no Enter
    warnings: list[str] = []
    orig_warn = QMessageBox.warning
    QMessageBox.warning = lambda _p, _t, txt, *a, **kw: (warnings.append(txt), QMessageBox.StandardButton.Ok)[1]
    login_dlg = LoginDialog(auth_service=auth_service)
    try:
        login_dlg.show()
        app.processEvents()
        login_dlg.input_username.setText("admin")
        login_dlg.input_username.setFocus()
        QTest.keyClick(login_dlg.input_username, Qt.Key.Key_Return)
        app.processEvents()
        assert len(warnings) == 1
    finally:
        QMessageBox.warning = orig_warn
        login_dlg.close()

    # #3: DashboardView oculta cartões e tabela financeira para TECNICO (sem FINANCE_READ)
    orig_user = SessionContext.get_current_user()
    tech = user_service.create_user(
        UserCreateDTO(
            username="tecnico.dash",
            full_name="Tecnico Campo",
            role=UserRole.TECNICO,
            password="Senha Tecnico 2026!",
        )
    )
    SessionContext.set_current_user(tech)
    tech = auth_service.change_own_password("Senha Tecnico 2026!", "Nova Senha Tecnico 2026!")
    SessionContext.set_current_user(tech)
    dash = DashboardView(dashboard_service)
    try:
        dash.refresh()
        assert dash.card_members.isVisibleTo(dash)
        assert not dash.card_income.isVisibleTo(dash)
        assert not dash.card_expense.isVisibleTo(dash)
        assert not dash.card_balance.isVisibleTo(dash)
        assert not dash.tx_section.isVisibleTo(dash)
    finally:
        dash.close()
        SessionContext.set_current_user(orig_user)

    # #4: StatCard mantém tooltip com valor completo
    card = StatCard(title="Saldo", value="R$ 0,00")
    try:
        card.update_value("R$ 2.660.454,71")
        assert card.value_label.toolTip() == "R$ 2.660.454,71"
    finally:
        card.close()

    # #5: Mensagem de estoque insuficiente usa formato pt-BR (99.999,0)
    with pytest.raises(ValidationError) as exc_stock:
        sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=b.id,
                sale_date=date.today(),
                items=[SaleItemCreateDTO(product_id=p.id, quantity=Decimal("99999.000"), unit="kg", unit_price=Decimal("10.00"))],
            )
        )
    assert "99.999,0" in str(exc_stock.value)
    assert "99,999.000" not in str(exc_stock.value)

    # #8: Mensagem de incompatibilidade de esquema sem crases nem jargão de dev
    old_db = tmp_path / "old_008.db"
    old_url = f"sqlite:///{old_db.as_posix()}"
    run_database_migrations(target_revision="008_auth_session_protection", db_url=old_url)
    with pytest.raises(DatabaseSchemaCompatibilityError) as exc_schema:
        check_database_schema_compatibility(db_url=old_url)
    msg = str(exc_schema.value)
    # O comando citado é o do executável distribuído (Nexotiva.exe, Nexotiva.spec).
    assert "Nexotiva.exe --migrate" in msg
    assert "COOPERA.exe" not in msg
    assert "`" not in msg
    assert "alembic upgrade head" not in msg


def test_ux_performance_optimizations_and_quick_wins(
    db_session,
    default_authenticated_admin,
    cost_service,
    product_service,
    audit_service,
    sale_service,
    buyer_service,
    inventory_service,
    production_service,
    member_service,
):
    """Regressão dos achados #1, #2, #4, #6, #9 e #12 da auditoria de performance UX."""
    from datetime import date, timedelta

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QHeaderView
    from sqlalchemy import event

    from coopera.application.dtos import (
        BuyerCreateDTO,
        InventoryMovementCreateDTO,
        MemberCreateDTO,
        ProductCreateDTO,
        ProductionCostCreateDTO,
        SaleCreateDTO,
        SaleItemCreateDTO,
    )
    from coopera.domain.value_objects import AllocationMethod, BuyerType, CostCategory, MovementType
    from coopera.presentation.dialogs.production_dialog import ProductionDialog
    from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
    from coopera.presentation.views.audit_view import AuditLogView
    from coopera.presentation.views.costs_view import CostsView
    from coopera.presentation.views.inventory_view import InventoryView
    from coopera.presentation.views.production_view import ProductionView
    from coopera.presentation.views.sales_view import SalesView

    QApplication.instance() or QApplication([])

    # Seed: 1 produto, 1 comprador, 1 cooperado, 15 custos, 1 venda, 1 entrada de estoque
    p = product_service.create_product(
        ProductCreateDTO(name="Castanha Perf", category="Fruto", default_unit="kg", code="PERF-01")
    )
    b = buyer_service.create_buyer(BuyerCreateDTO(name="Comprador Perf", buyer_type=BuyerType.ATACADISTA))
    m = member_service.create_member(MemberCreateDTO(name="Maria Castanheira", community="Lago Verde"))
    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=p.id,
            movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
            quantity=Decimal("100.000"),
            unit="kg",
            notes="Entrada inicial perf",
        )
    )
    sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=b.id,
            sale_date=date.today(),
            items=[SaleItemCreateDTO(product_id=p.id, quantity=Decimal("10.000"), unit="kg", unit_price=Decimal("20.00"))],
        )
    )
    for idx in range(15):
        cost_service.create_cost(
            ProductionCostCreateDTO(
                cost_date=date.today() - timedelta(days=idx),
                category=CostCategory.INPUTS,
                allocation_method=AllocationMethod.DIRECT,
                description=f"Custo Perf {idx}",
                amount=Decimal("50.00"),
                product_id=p.id,
            )
        )

    # #1a: CostService.list_costs() sem N+1 (<= 4 queries mesmo com 15 custos)
    sql_count = 0
    engine = db_session.get_bind()

    def _count_sql(*_args):
        nonlocal sql_count
        sql_count += 1

    event.listen(engine, "before_cursor_execute", _count_sql)
    try:
        costs = cost_service.list_costs()
    finally:
        event.remove(engine, "before_cursor_execute", _count_sql)
    assert len(costs) >= 15
    assert sql_count <= 4, f"CostService.list_costs() executou {sql_count} queries (esperado <= 4)"

    # #1b + #6: CostsView sem cellWidget por linha e ordenável
    costs_view = CostsView(cost_service=cost_service, product_service=product_service)
    try:
        costs_view.refresh()
        assert costs_view.table.rowCount() >= 15
        assert costs_view.table.columnCount() == 6
        assert costs_view.table.isSortingEnabled() is True
        assert costs_view.table.cellWidget(0, 0) is None
        assert costs_view.table.item(0, 0).data(Qt.ItemDataRole.UserRole) is not None
        assert costs_view.btn_edit is not None
    finally:
        costs_view.close()

    # #2 + #6: AuditLogView sem ResizeToContents e ordenável
    audit_view = AuditLogView(audit_service=audit_service)
    try:
        audit_view.refresh()
        header = audit_view.table.horizontalHeader()
        for col in range(5):
            assert header.sectionResizeMode(col) != QHeaderView.ResizeMode.ResizeToContents
        assert audit_view.table.isSortingEnabled() is True
        if audit_view.table.rowCount() > 0:
            assert audit_view.table.item(0, 0).data(Qt.ItemDataRole.UserRole) is not None
    finally:
        audit_view.close()

    # #4a + #6: SalesView sem cellWidget por linha, sem ResizeToContents e ordenável
    sales_view = SalesView(
        sale_service=sale_service, buyer_service=buyer_service, product_service=product_service
    )
    try:
        sales_view.refresh()
        assert sales_view.table.rowCount() >= 1
        assert sales_view.table.columnCount() == 6
        assert sales_view.table.isSortingEnabled() is True
        assert sales_view.table.item(0, 0).data(Qt.ItemDataRole.UserRole) is not None
        for col in range(6):
            assert sales_view.table.horizontalHeader().sectionResizeMode(col) != QHeaderView.ResizeMode.ResizeToContents
        assert sales_view.btn_cancel_sale is not None
    finally:
        sales_view.close()

    # #4b + #6: InventoryView sem ResizeToContents, ordenável e com filtro de período no Kardex
    inv_view = InventoryView(inventory_service=inventory_service, product_service=product_service)
    try:
        inv_view.refresh()
        open_every_tab(inv_view)
        assert inv_view.table_balances.isSortingEnabled() is True
        assert inv_view.table_kardex.isSortingEnabled() is True
        for col in range(5):
            assert inv_view.table_balances.horizontalHeader().sectionResizeMode(col) != QHeaderView.ResizeMode.ResizeToContents
            assert inv_view.table_kardex.horizontalHeader().sectionResizeMode(col) != QHeaderView.ResizeMode.ResizeToContents
        assert inv_view.kardex_period_combo.count() == 4
        assert inv_view.kardex_period_combo.currentData() == 90
        assert inv_view.table_kardex.rowCount() >= 1
    finally:
        inv_view.close()

    # #9: Combos de cooperado pesquisáveis (QCompleter MatchContains)
    prod_dlg = ProductionDialog(members=[m], products=[p])
    tx_dlg = TransactionDialog(categories=[], members=[m])
    try:
        for dlg in (prod_dlg, tx_dlg):
            assert dlg.member_combo.isEditable() is True
            completer = dlg.member_combo.completer()
            assert completer is not None
            assert completer.filterMode() == Qt.MatchFlag.MatchContains
            assert completer.caseSensitivity() == Qt.CaseSensitivity.CaseInsensitive
    finally:
        prod_dlg.close()
        tx_dlg.close()

    # #12: Seletor de ano em Produção cobre 6+ anos de histórico
    prod_view = ProductionView(
        production_service=production_service,
        product_service=product_service,
        member_service=member_service,
    )
    try:
        years = [prod_view.year_combo.itemData(i) for i in range(prod_view.year_combo.count())]
        assert (date.today().year - 6) in years
    finally:
        prod_view.close()


def test_usability_audit_feedback_and_debounce_regressions(
    default_authenticated_admin,
    report_service,
    member_service,
    product_service,
    monkeypatch,
):
    """Regressão dos 3 achados da auditoria integrada de usabilidade no commit 2a84fea."""
    from PySide6.QtCore import QDate
    from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

    from coopera.application.dtos import MemberCreateDTO, ProductCreateDTO
    from coopera.presentation.dialogs.production_dialog import ProductionDialog
    from coopera.presentation.views.members_view import MembersView
    from coopera.presentation.views.reports_view import ReportsView

    QApplication.instance() or QApplication([])

    # 1. Alta: Relatório bloqueia período invertido ANTES de pedir o destino
    reports_view = ReportsView(report_service=report_service, member_service=member_service)
    try:
        reports_view.radio_custom.setChecked(True)
        reports_view.date_start.setDate(QDate(2026, 12, 20))
        reports_view.date_end.setDate(QDate(2026, 12, 1))

        warnings: list[str] = []
        file_dialog_called = False

        def _fake_warning(_parent, title, text):
            warnings.append(f"{title}: {text}")
            return QMessageBox.StandardButton.Ok

        def _fake_save_file(*_args, **_kwargs):
            nonlocal file_dialog_called
            file_dialog_called = True
            return ("should_not_be_used.xlsx", "")

        monkeypatch.setattr(QMessageBox, "warning", _fake_warning)
        monkeypatch.setattr(QFileDialog, "getSaveFileName", _fake_save_file)

        reports_view._export_financial_xlsx()
        assert len(warnings) == 1
        assert "Período inválido" in warnings[0]
        assert file_dialog_called is False
        assert reports_view.date_start.date() == QDate(2026, 12, 20)
        assert reports_view.date_end.date() == QDate(2026, 12, 1)
    finally:
        reports_view.close()

    # 2. Média: ProductionDialog limpa total quando quantidade é negativa, inválida ou vazia
    p = product_service.create_product(
        ProductCreateDTO(name="Cacau Prévia", category="Fruto", default_unit="kg", code="PREV-01")
    )
    m1 = member_service.create_member(MemberCreateDTO(name="Ana Prévia", community="Vila Nova"))
    m2 = member_service.create_member(MemberCreateDTO(name="Bruno Seleção", community="Igarapé"))

    dlg = ProductionDialog(members=[m1, m2], products=[p])
    try:
        dlg.price_input.setText("1000")
        dlg.quantity_input.setText("0,125")
        assert dlg.total_input.text() == "125,00"

        for bad in ("-1", "0", "abc", "NaN", "Inf", ""):
            dlg.quantity_input.setText(bad)
            assert dlg.total_input.text() == "", f"Total não foi limpo para entrada inválida {bad!r}"

        dlg.quantity_input.setText("0,250")
        assert dlg.total_input.text() == "250,00"
    finally:
        dlg.close()

    # 3. Média: MembersView usa debounce na digitação e preserva seleção por ID após refresh
    members_view = MembersView(member_service=member_service)
    try:
        members_view.refresh()
        # Selecionar m2 explicitamente
        target_row = -1
        for row in range(members_view.table.rowCount()):
            if members_view.table.item(row, 1).text() == "Bruno Seleção":
                target_row = row
                break
        assert target_row >= 0
        members_view.table.selectRow(target_row)
        assert members_view._get_selected_member() is not None
        assert members_view._get_selected_member().id == m2.id

        # Refresh deve preservar a seleção do mesmo cooperado
        members_view.refresh()
        selected_after = members_view._get_selected_member()
        assert selected_after is not None
        assert selected_after.id == m2.id

        # 9 teclas rápidas não devem disparar 9 consultas síncronas
        search_calls = 0
        orig_search = member_service.search_members

        def _counting_search(query: str, active_only: bool = False):
            nonlocal search_calls
            search_calls += 1
            return orig_search(query, active_only=active_only)

        monkeypatch.setattr(member_service, "search_members", _counting_search)
        for ch in ("B", "Br", "Bru", "Brun", "Bruno", "Bruno ", "Bruno S", "Bruno Se", "Bruno Sel"):
            members_view.search_input.setText(ch)
        assert search_calls == 0
        assert members_view._search_timer.isActive() is True

        # Ao pressionar Enter / disparar busca imediata, executa exatamente 1 consulta
        members_view._execute_search_now()
        assert search_calls == 1
        assert members_view._search_timer.isActive() is False
    finally:
        members_view.close()


def test_ux_4frentes_p0_p1_p2_regressions(
    default_authenticated_admin,
    member_service,
    product_service,
    buyer_service,
    report_service,
    monkeypatch,
):
    """Regressão dos achados P0-1, P0-2, P0-3, P1-1, P1-4 e P2 da auditoria em 4 frentes."""
    from PySide6.QtWidgets import QApplication, QMessageBox

    from coopera.application.dtos import BuyerCreateDTO, MemberCreateDTO, ProductCreateDTO
    from coopera.domain.value_objects import BuyerType
    from coopera.presentation.components.stat_card import StatCard
    from coopera.presentation.dialogs.inventory_dialog import InventoryDialog
    from coopera.presentation.dialogs.production_dialog import ProductionDialog
    from coopera.presentation.dialogs.sale_dialog import SaleDialog
    from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
    from coopera.presentation.views.reports_view import ReportsView

    QApplication.instance() or QApplication([])

    # P0-1: Cooperados homônimos (mesmo nome e mesma comunidade)
    hom1 = member_service.create_member(
        MemberCreateDTO(name="Benedita Almeida Oliveira", community="Abaetetuba")
    )
    hom2 = member_service.create_member(
        MemberCreateDTO(name="Benedita Almeida Oliveira", community="Abaetetuba")
    )
    assert hom1.id != hom2.id

    prod = product_service.create_product(
        ProductCreateDTO(name="Açaí P0", category="Fruto", default_unit="kg", code="P0-01")
    )
    buyer1 = buyer_service.create_buyer(BuyerCreateDTO(name="Cliente Alfa", buyer_type=BuyerType.ATACADISTA))
    buyer2 = buyer_service.create_buyer(BuyerCreateDTO(name="Cliente Beta", buyer_type=BuyerType.MERCADO))

    # P0-1 + P0-2 + P1-1 em ProductionDialog
    prod_dlg = ProductionDialog(members=[hom1, hom2], products=[prod])
    try:
        # P0-2: abre sem cooperado pré-selecionado (impede Enter acidental no 1º)
        assert prod_dlg.member_combo.currentIndex() == -1
        assert prod_dlg._resolve_selected_member() is None
        warnings: list[str] = []
        monkeypatch.setattr(QMessageBox, "warning", lambda _p, t, m: warnings.append(f"{t}: {m}"))
        prod_dlg.quantity_input.setText("3")
        prod_dlg._on_save()
        assert len(warnings) == 1

        # P0-1: selecionar a 2ª homônima grava exatamente o ID da 2ª
        prod_dlg.member_combo.setCurrentIndex(1)
        resolved = prod_dlg._resolve_selected_member()
        assert resolved is not None
        assert resolved.id == hom2.id
        assert prod_dlg.get_dto().member_id == hom2.id

        # P1-1: Tab muda o foco no QTextEdit de observações
        assert prod_dlg.notes_input.tabChangesFocus() is True
    finally:
        prod_dlg.close()

    # P0-1 + P1-1 + P2 em TransactionDialog
    tx_dlg = TransactionDialog(categories=[], members=[hom1, hom2])
    try:
        # Índice 0 = Nenhum, 1 = hom1, 2 = hom2
        tx_dlg.member_combo.setCurrentIndex(2)
        valid, resolved_id = tx_dlg._resolve_selected_member()
        assert valid is True
        assert resolved_id == hom2.id
        assert tx_dlg.notes_input.tabChangesFocus() is True

        # P2: Forma de pagamento com rótulos pt-BR acentuados
        pay_labels = [tx_dlg.payment_combo.itemText(i) for i in range(tx_dlg.payment_combo.count())]
        assert "Dinheiro" in pay_labels
        assert "Transferência" in pay_labels
        assert "DINHEIRO" not in pay_labels
    finally:
        tx_dlg.close()

    # P0-2 + P1-1 + P2 em SaleDialog
    sale_dlg = SaleDialog(buyers=[buyer1, buyer2], products=[prod])
    try:
        assert sale_dlg.buyer_combo.currentIndex() == -1
        assert sale_dlg.table.tabKeyNavigation() is False
        assert sale_dlg.notes_input.tabChangesFocus() is True

        # P2: Quantidade na tabela de itens em formato pt-BR
        sale_dlg.qty_input.setText("1234,5")
        sale_dlg.price_input.setText("10,00")
        sale_dlg._on_add_item()
        assert sale_dlg.table.item(0, 1).text() == "1.234,5 kg"
    finally:
        sale_dlg.close()

    # P0-3: ReportsView abre no período padrão "Mês Atual"
    rep_view = ReportsView(report_service=report_service, member_service=member_service)
    try:
        assert rep_view.radio_current_month.isChecked() is True
        assert rep_view.radio_all.isChecked() is False
    finally:
        rep_view.close()

    # P1-4: StatCard atualiza accessibleName com título e valor
    card = StatCard(title="Saldo", value="R$ 0,00")
    try:
        assert "R$ 0,00" in card.accessibleName()
        card.update_value("R$ 1.500,00")
        assert "R$ 1.500,00" in card.accessibleName()
    finally:
        card.close()

    # P2: InventoryDialog usa placeholder pt-BR com vírgula e Tab muda foco no QTextEdit
    inv_dlg = InventoryDialog(products=[prod])
    try:
        assert "12,00" in inv_dlg.cost_input.placeholderText()
        assert inv_dlg.notes_input.tabChangesFocus() is True
    finally:
        inv_dlg.close()


def test_aud5_h1_and_h2_regressions(
    default_authenticated_admin,
    member_service,
    product_service,
    buyer_service,
    production_service,
    finance_service,
    sale_service,
    inventory_service,
    cost_service,
    user_service,
):
    """Regressão dos achados BUG-COOP-001, 002, 003, 004, 006, 008 e 009 da auditoria E2E."""
    from datetime import date

    from coopera.application.dtos import (
        BuyerCreateDTO,
        InventoryMovementCreateDTO,
        MemberCreateDTO,
        ProductCreateDTO,
        ProductionCostCreateDTO,
        ProductionRecordCreateDTO,
        SaleCreateDTO,
        SaleItemCreateDTO,
        TransactionCreateDTO,
        UserCreateDTO,
    )
    from coopera.application.session_context import SessionContext
    from coopera.domain.exceptions import PermissionDeniedError, ValidationError
    from coopera.domain.value_objects import (
        AllocationMethod,
        BuyerType,
        CostCategory,
        MovementType,
        PaymentMethod,
        TransactionType,
        UserRole,
    )
    from coopera.utils.validators import parse_decimal, parse_quantity

    # BUG-COOP-001 (S0): Entidades inativadas não podem receber novas transações
    m_inact = member_service.create_member(MemberCreateDTO(name="Cooperado Inativo S0"))
    p_inact = product_service.create_product(
        ProductCreateDTO(name="Produto Inativo S0", category="Fruto", default_unit="kg", code="INACT-01")
    )
    p_act = product_service.create_product(
        ProductCreateDTO(name="Produto Ativo S0", category="Fruto", default_unit="kg", code="ACT-01")
    )
    b_inact = buyer_service.create_buyer(BuyerCreateDTO(name="Comprador Inativo S0", buyer_type=BuyerType.MERCADO))
    b_act = buyer_service.create_buyer(BuyerCreateDTO(name="Comprador Ativo S0", buyer_type=BuyerType.MERCADO))

    member_service.deactivate_member(m_inact.id)
    product_service.deactivate_product(p_inact.id)
    buyer_service.deactivate_buyer(b_inact.id)

    with pytest.raises(ValidationError, match="inativo"):
        production_service.record_production(
            ProductionRecordCreateDTO(
                production_date=date.today(),
                member_id=m_inact.id,
                product_id=p_act.id,
                quantity="5",
                unit="kg",
            )
        )
    m_act = member_service.create_member(MemberCreateDTO(name="Cooperado Ativo S0"))
    with pytest.raises(ValidationError, match="inativo"):
        production_service.record_production(
            ProductionRecordCreateDTO(
                production_date=date.today(),
                member_id=m_act.id,
                product_id=p_inact.id,
                quantity="5",
                unit="kg",
            )
        )
    with pytest.raises(ValidationError, match="inativo"):
        finance_service.record_transaction(
            TransactionCreateDTO(
                transaction_date=date.today(),
                description="Pgto inativo",
                amount="100,00",
                transaction_type=TransactionType.SAIDA,
                member_id=m_inact.id,
                payment_method=PaymentMethod.DINHEIRO,
            )
        )
    with pytest.raises(ValidationError, match="inativo"):
        sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=b_inact.id,
                sale_date=date.today(),
                items=[SaleItemCreateDTO(product_id=p_act.id, quantity="1", unit="kg", unit_price="10,00")],
            ),
            allow_negative_stock=True,
        )
    with pytest.raises(ValidationError, match="inativo"):
        sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=b_act.id,
                sale_date=date.today(),
                items=[SaleItemCreateDTO(product_id=p_inact.id, quantity="1", unit="kg", unit_price="10,00")],
            ),
            allow_negative_stock=True,
        )
    with pytest.raises(ValidationError, match="inativo"):
        inventory_service.register_movement(
            InventoryMovementCreateDTO(
                product_id=p_inact.id,
                movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
                quantity="10",
                unit="kg",
            )
        )
    with pytest.raises(ValidationError, match="inativo"):
        cost_service.create_cost(
            ProductionCostCreateDTO(
                cost_date=date.today(),
                category=CostCategory.INPUTS,
                allocation_method=AllocationMethod.DIRECT,
                description="Custo produto inativo",
                amount="50,00",
                product_id=p_inact.id,
            )
        )

    # BUG-COOP-009 (S3): Unidade divergente na venda é rejeitada
    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=p_act.id,
            movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
            quantity="10",
            unit="kg",
        )
    )
    with pytest.raises(ValidationError, match="unidade"):
        sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=b_act.id,
                sale_date=date.today(),
                items=[SaleItemCreateDTO(product_id=p_act.id, quantity="1", unit="saca", unit_price="10,00")],
            )
        )

    # BUG-COOP-004 (S2): InventoryMovementDTO expõe created_at e formatted_date
    mvs = inventory_service.list_movements(product_id=p_act.id, start_date=date.today(), end_date=date.today())
    assert len(mvs) >= 1
    assert mvs[0].created_at is not None
    assert "/" in mvs[0].formatted_date

    # BUG-COOP-003 (S1): Regra numérica única pt-BR entre quantidade e preço
    assert parse_quantity("1.200") == Decimal("1200.000")
    assert parse_decimal("1.200") == Decimal("1200.00")

    # BUG-COOP-008 (S2): Teto de Numeric(12, 2) rejeita 10000000000.00
    with pytest.raises(ValueError, match="limite"):
        parse_decimal("10000000000.00")
    assert parse_decimal("9999999999.99") == Decimal("9999999999.99")

    # BUG-COOP-006 (S2): allow_negative_stock=True exige perfil privilegiado (bloqueado para FINANCEIRO)
    fin_user = user_service.create_user(
        UserCreateDTO(
            username="fin_neg_test",
            full_name="Financeiro Teste",
            password="Str0ng#Password1",
            role=UserRole.FINANCEIRO,
            must_change_password=False,
        )
    )
    prev_user = SessionContext.get_current_user()
    SessionContext.set_current_user(fin_user)
    try:
        with pytest.raises(PermissionDeniedError):
            sale_service.create_sale(
                SaleCreateDTO(
                    buyer_id=b_act.id,
                    sale_date=date.today(),
                    items=[SaleItemCreateDTO(product_id=p_act.id, quantity="999", unit="kg", unit_price="10,00")],
                ),
                allow_negative_stock=True,
            )
    finally:
        SessionContext.set_current_user(prev_user)


def test_reaud_closing_regressions(
    default_authenticated_admin,
    buyer_service,
    product_service,
    sale_service,
):
    """Regressão dos 3 achados funcionais da reauditoria de 0e528ba (volume_summary_str, teto venda e backup 008)."""
    from datetime import date

    from coopera.application.dtos import (
        BuyerCreateDTO,
        ProductCreateDTO,
        ProductionSummaryDTO,
        SaleCreateDTO,
        SaleItemCreateDTO,
    )
    from coopera.domain.backup_exceptions import IncompatibleSchemaError
    from coopera.domain.exceptions import ValidationError
    from coopera.domain.value_objects import BuyerType
    from coopera.infrastructure.backup.validator import (
        CURRENT_BACKUP_FORMAT_VERSION,
        BackupValidator,
    )

    # 1. Formatação pt-BR de volume_summary_str preserva milhar e até 3 casas decimais
    summary_int = ProductionSummaryDTO(
        start_date=date(2026, 12, 1),
        end_date=date(2026, 12, 31),
        total_records=1,
        volume_by_unit={"kg": Decimal("1200.000")},
        total_economic_value=Decimal("1200.00"),
    )
    assert summary_int.volume_summary_str == "1.200,0 kg"

    summary_frac = ProductionSummaryDTO(
        start_date=date(2026, 12, 1),
        end_date=date(2026, 12, 31),
        total_records=1,
        volume_by_unit={"kg": Decimal("0.125")},
        total_economic_value=Decimal("125.00"),
    )
    assert summary_frac.volume_summary_str == "0,125 kg"

    # 2. Teto Numeric(12, 2) no subtotal/total da venda
    buyer = buyer_service.create_buyer(BuyerCreateDTO(name="Cliente Teto", buyer_type=BuyerType.ATACADISTA))
    prod = product_service.create_product(
        ProductCreateDTO(name="Castanha Teto", category="Fruto", default_unit="kg", code="TETO-01")
    )
    with pytest.raises(ValidationError, match="limite máximo suportado"):
        sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=buyer.id,
                sale_date=date.today(),
                items=[
                    SaleItemCreateDTO(
                        product_id=prod.id,
                        quantity="1000,000",
                        unit="kg",
                        unit_price="9999999999,99",
                    )
                ],
            ),
            allow_negative_stock=True,
        )

    # 3. Backup na revisão 008 aceito apenas quando allow_previous_schema=True
    meta_008 = {
        "backup_format_version": CURRENT_BACKUP_FORMAT_VERSION,
        "schema_version": "008_auth_session_protection",
        "database": {"sha256": "0" * 64},
    }
    BackupValidator.validate_metadata(meta_008, allow_previous_schema=True)
    with pytest.raises(IncompatibleSchemaError):
        BackupValidator.validate_metadata(meta_008, allow_previous_schema=False)
