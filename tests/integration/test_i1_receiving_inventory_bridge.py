# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração do Incremento I1 (Inc 104): banco limpo, unidade histórica, ponte Receiving↔Estoque e bloqueio de custódia."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import create_engine, text

from coopera.application.buyer_service import BuyerService
from coopera.application.dtos import (
    BuyerCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    ProductUpdateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.inventory_service import InventoryService
from coopera.application.member_service import MemberService
from coopera.application.product_service import ProductService
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.receiving_service import ReceivingService
from coopera.application.report_service import ReportService
from coopera.application.sale_service import SaleService
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import ValidationError
from coopera.domain.receiving import ReceivingStatus
from coopera.domain.value_objects import BuyerType, MovementType, PaymentStatus, UserRole
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    get_current_schema_revision,
    run_database_migrations,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository


def _as_admin() -> UserDTO:
    admin = UserDTO(
        id=str(uuid4()),
        username="admin.i1",
        full_name="Administrador I1",
        role=UserRole.ADMINISTRADOR,
        is_active=True,
    )
    SessionContext.set_current_user(admin)
    return admin


class _CaptureHtmlPdfRenderer:
    def __init__(self) -> None:
        self.last_html = ""

    def render_html_to_pdf(self, html_content: str, output_path: str | Path) -> Path:
        self.last_html = html_content
        out = Path(output_path)
        out.write_bytes(b"%PDF-1.4\n%stub\n")
        return out


def test_clean_install_does_not_auto_seed_products_and_manual_create_works(db_session):
    """D03/D04: banco novo começa vazio sem produtos amazônicos automáticos; cadastro manual funciona."""
    _as_admin()
    prod_repo = ProductRepository(session=db_session)
    audit_repo = AuditRepository(session=db_session)
    prod_svc = ProductService(product_repo=prod_repo, audit_repo=audit_repo)

    assert prod_svc.list_products() == []
    assert prod_svc.search_products("") == []

    p1 = prod_svc.create_product(ProductCreateDTO(name="Laranja Pera", category="Citros", default_unit="caixa"))
    p2 = prod_svc.create_product(ProductCreateDTO(name="Farinha de Mandioca", category="Mandioca", default_unit="saca"))

    listed = prod_svc.list_products()
    assert {p.name for p in listed} == {"Laranja Pera", "Farinha de Mandioca"}
    assert {p.id for p in listed} == {p1.id, p2.id}


def test_update_product_blocks_default_unit_change_when_history_exists_and_allows_without_history(db_session):
    """F17 / Invariante #4: unidade padrão só muda antes de haver histórico operacional."""
    _as_admin()
    prod_repo = ProductRepository(session=db_session)
    inv_repo = InventoryRepository(session=db_session)
    audit_repo = AuditRepository(session=db_session)
    prod_svc = ProductService(product_repo=prod_repo, audit_repo=audit_repo)
    inv_svc = InventoryService(
        inventory_repo=inv_repo,
        product_repo=prod_repo,
        audit_repo=audit_repo,
        session_factory=lambda: db_session,
    )

    p = prod_svc.create_product(ProductCreateDTO(name="Mel Silvestre", default_unit="kg"))
    # Sem histórico: troca de unidade é permitida
    p = prod_svc.update_product(
        ProductUpdateDTO(id=p.id, name="Mel Silvestre", category=p.category, default_unit="litro")
    )
    assert p.default_unit == "litro"

    # Cria histórico no Kardex
    inv_svc.register_movement(
        InventoryMovementCreateDTO(
            product_id=p.id,
            movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
            quantity=Decimal("10.000"),
            unit="litro",
            movement_date=date(2026, 12, 1),
        ),
        session=db_session,
    )

    # Com histórico: alterar default_unit falha de forma fechada
    with pytest.raises(ValidationError, match="unidade"):
        prod_svc.update_product(
            ProductUpdateDTO(id=p.id, name="Mel Silvestre", category=p.category, default_unit="kg")
        )

    # Mantendo a mesma unidade, editar nome/observação continua permitido
    updated = prod_svc.update_product(
        ProductUpdateDTO(
            id=p.id,
            name="Mel Silvestre Florada",
            category=p.category,
            default_unit="litro",
            notes="Lote de verão",
        )
    )
    assert updated.name == "Mel Silvestre Florada"
    assert updated.default_unit == "litro"


def test_receiving_confirm_and_reverse_bridge_to_inventory_idempotently_and_atomically(
    db_session, monkeypatch
):
    """CND02 / Invariantes #2, #5, #6, #10: ponte atômica Receiving ↔ InventoryMovement sem duplicação."""
    _as_admin()
    prod_svc = ProductService(
        product_repo=ProductRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    )
    mem_svc = MemberService(
        member_repo=MemberRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    )
    inv_repo = InventoryRepository(session=db_session)
    rec_svc = ReceivingService()

    member = mem_svc.create_member(MemberCreateDTO(name="João Produtor", community="Vila Nova"))
    product = prod_svc.create_product(ProductCreateDTO(name="Cacau Amêndoa", default_unit="kg"))
    origin = rec_svc.create_origin(member.id, "Lote SAF 01")

    # 1. Proposta PENDING não gera movimentação física
    rid = str(uuid4())
    prop = rec_svc.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid,
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            occurred_on=date(2026, 12, 5),
            measurement_mode="DIRECT",
            measured_quantity=Decimal("50.000"),
        )
    )
    assert prop.status == ReceivingStatus.PENDING
    assert inv_repo.list_movements(product_id=product.id) == []

    # 2. Falha atômica durante criação do movimento reverte Receiving para PENDING (Invariante #10)
    def _boom(*args, **kwargs):
        raise RuntimeError("falha simulada no Kardex")

    monkeypatch.setattr(InventoryRepository, "add_movement", _boom)
    with pytest.raises(RuntimeError, match="falha simulada"):
        rec_svc.confirm(
            ReceivingDecisionDTO(
                receipt_id=rid,
                command_id=str(uuid4()),
                expected_version=prop.version,
                accepted_quantity=Decimal("45.000"),
                reason="5 kg úmidos recusados",
            )
        )
    monkeypatch.undo()
    assert rec_svc.get(rid).status == ReceivingStatus.PENDING
    assert inv_repo.list_movements(product_id=product.id) == []

    # 3. Confirmação gera exatamente 1 ENTRY_RECEIVING_CUSTODY com custódia e idempotência
    dec_cmd = str(uuid4())
    confirmed = rec_svc.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid,
            command_id=dec_cmd,
            expected_version=prop.version,
            accepted_quantity=Decimal("45.000"),
            reason="5 kg úmidos recusados",
        )
    )
    assert confirmed.status == ReceivingStatus.PARTIALLY_ACCEPTED

    # Reenvio idêntico não duplica movimento
    confirmed_again = rec_svc.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid,
            command_id=dec_cmd,
            expected_version=prop.version,
            accepted_quantity=Decimal("45.000"),
            reason="5 kg úmidos recusados",
        )
    )
    assert confirmed_again.id == confirmed.id

    moves = inv_repo.list_movements(product_id=product.id)
    assert len(moves) == 1
    assert moves[0].movement_type == MovementType.ENTRY_RECEIVING_CUSTODY
    assert moves[0].custody_regime == "CUSTODY"
    assert moves[0].receiving_id == rid
    assert moves[0].quantity == Decimal("45.000")
    assert moves[0].unit == "kg"
    assert moves[0].movement_date == date(2026, 12, 5)
    assert moves[0].batch_or_lot == confirmed.lot_id

    # 4. Estorno gera exatamente 1 EXIT_RECEIVING_REVERSAL e reenvio não duplica
    rev_cmd = str(uuid4())
    reversed_rec = rec_svc.reverse(rid, rev_cmd, confirmed.version, "Devolvido ao cooperado")
    assert reversed_rec.status == ReceivingStatus.REVERSED
    rec_svc.reverse(rid, rev_cmd, confirmed.version, "Devolvido ao cooperado")

    moves_after = inv_repo.list_movements(product_id=product.id)
    assert len(moves_after) == 2
    assert {m.movement_type for m in moves_after} == {
        MovementType.ENTRY_RECEIVING_CUSTODY,
        MovementType.EXIT_RECEIVING_REVERSAL,
    }
    assert all(m.custody_regime == "CUSTODY" and m.receiving_id == rid for m in moves_after)

    # 5. Rejeição integral não gera movimentação física
    rid2 = str(uuid4())
    p2 = rec_svc.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid2,
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            occurred_on=date(2026, 12, 6),
            measurement_mode="DIRECT",
            measured_quantity=Decimal("20.000"),
        )
    )
    rec_svc.reject(rid2, str(uuid4()), p2.version, "Produto mofado")
    assert len(inv_repo.list_movements(product_id=product.id)) == 2


def test_custody_stock_is_separated_from_own_stock_and_blocked_from_sale(db_session):
    """§5.3 / Invariante #6: saldo em custódia fica separado do saldo próprio e bloqueado para venda."""
    _as_admin()
    prod_repo = ProductRepository(session=db_session)
    inv_repo = InventoryRepository(session=db_session)
    audit_repo = AuditRepository(session=db_session)
    prod_svc = ProductService(product_repo=prod_repo, audit_repo=audit_repo)
    mem_svc = MemberService(member_repo=MemberRepository(session=db_session), audit_repo=audit_repo)
    buyer_svc = BuyerService(buyer_repo=BuyerRepository(session=db_session), audit_repo=audit_repo)
    inv_svc = InventoryService(inventory_repo=inv_repo, product_repo=prod_repo, audit_repo=audit_repo)
    sale_svc = SaleService(
        sale_repo=SaleRepository(session=db_session),
        buyer_repo=BuyerRepository(session=db_session),
        product_repo=prod_repo,
        inventory_repo=inv_repo,
        audit_repo=audit_repo,
        finance_repo=FinanceRepository(session=db_session),
    )
    rec_svc = ReceivingService()

    member = mem_svc.create_member(MemberCreateDTO(name="Ana Extrativista"))
    product = prod_svc.create_product(ProductCreateDTO(name="Óleo de Andiroba", default_unit="litro"))
    buyer = buyer_svc.create_buyer(BuyerCreateDTO(name="Mercado Central", buyer_type=BuyerType.MERCADO))
    origin = rec_svc.create_origin(member.id, "Coleta Rio")

    rid = str(uuid4())
    prop = rec_svc.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid,
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="litro",
            occurred_on=date(2026, 12, 5),
            measurement_mode="DIRECT",
            measured_quantity=Decimal("40.000"),
        )
    )
    rec_svc.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid,
            command_id=str(uuid4()),
            expected_version=prop.version,
            accepted_quantity=Decimal("40.000"),
            reason="",
        )
    )

    pos = inv_svc.get_product_balance(product.id)
    assert pos.own_balance == Decimal("0.000")
    assert pos.custody_balance == Decimal("40.000")
    assert pos.balance == Decimal("40.000")

    # Venda rejeitada: saldo é apenas em custódia (bloqueado para venda)
    with pytest.raises(ValidationError, match=r"custódia|Estoque insuficiente"):
        sale_svc.create_sale(
            SaleCreateDTO(
                buyer_id=buyer.id,
                sale_date=date(2026, 12, 6),
                payment_status=PaymentStatus.PENDING,
                items=[
                    SaleItemCreateDTO(
                        product_id=product.id,
                        quantity=Decimal("10.000"),
                        unit="litro",
                        unit_price=Decimal("50.00"),
                    )
                ],
            ),
            allow_negative_stock=False,
        )

    # Entrada de estoque próprio permite vender apenas até o saldo próprio
    inv_svc.register_movement(
        InventoryMovementCreateDTO(
            product_id=product.id,
            movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
            quantity=Decimal("15.000"),
            unit="litro",
            movement_date=date(2026, 12, 6),
        )
    )
    sale_svc.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 12, 6),
            payment_status=PaymentStatus.PENDING,
            items=[
                SaleItemCreateDTO(
                    product_id=product.id,
                    quantity=Decimal("10.000"),
                    unit="litro",
                    unit_price=Decimal("50.00"),
                )
            ],
        ),
        allow_negative_stock=False,
    )

    pos_after = inv_svc.get_product_balance(product.id)
    assert pos_after.own_balance == Decimal("5.000")
    assert pos_after.custody_balance == Decimal("40.000")
    assert pos_after.balance == Decimal("45.000")


def test_member_statement_pdf_includes_accepted_custody_receivings_separately(db_session, tmp_path):
    """F07: extrato individual do cooperado inclui entregas físicas em custódia separadas da produção informativa."""
    _as_admin()
    prod_svc = ProductService(
        product_repo=ProductRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    )
    mem_svc = MemberService(
        member_repo=MemberRepository(session=db_session),
        audit_repo=AuditRepository(session=db_session),
    )
    rec_svc = ReceivingService()

    member = mem_svc.create_member(MemberCreateDTO(name="Clara Costa", community="Igarapé"))
    product = prod_svc.create_product(ProductCreateDTO(name="Polpa de Cupuaçu", default_unit="kg"))
    origin = rec_svc.create_origin(member.id, "Pomar Sul")

    rid = str(uuid4())
    prop = rec_svc.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid,
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            occurred_on=date(2026, 12, 4),
            measurement_mode="DIRECT",
            measured_quantity=Decimal("32.500"),
        )
    )
    rec_svc.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid,
            command_id=str(uuid4()),
            expected_version=prop.version,
            accepted_quantity=Decimal("32.500"),
            reason="",
        )
    )

    renderer = _CaptureHtmlPdfRenderer()
    report_svc = ReportService(pdf_renderer=renderer)
    out = tmp_path / "extrato_i1.pdf"
    report_svc.generate_member_statement_pdf(member.id, date(2026, 12, 1), date(2026, 12, 31), out)

    assert out.is_file()
    assert "Entregas à Cooperativa e Saldo em Custódia" in renderer.last_html
    assert "Polpa de Cupuaçu" in renderer.last_html
    assert "Pomar Sul" in renderer.last_html
    assert "32,50 kg" in renderer.last_html or "32,500 kg" in renderer.last_html


def test_migration_011_to_012_preserves_existing_rows_without_fabricating_data(tmp_path):
    """Invariante #9: migração 011_receiving -> 012 preserva dados existentes sem fabricar movimentos legados."""
    db_file = tmp_path / "legacy_011.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    cfg = get_alembic_config(db_url)
    command.upgrade(cfg, "011_receiving")
    assert get_current_schema_revision(db_url=db_url) == "011_receiving"

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            now = "2026-12-01 10:00:00"
            conn.execute(
                text(
                    "INSERT INTO products (id, created_at, updated_at, version, sync_status, name, category, default_unit, is_active) "
                    "VALUES ('p-leg', :now, :now, 1, 'LOCAL_ONLY', 'Produto Legado', 'Geral', 'kg', 1)"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO inventory_movements (id, created_at, updated_at, version, sync_status, product_id, movement_type, quantity, unit, movement_date) "
                    "VALUES ('m-leg', :now, :now, 1, 'LOCAL_ONLY', 'p-leg', 'ENTRY_INVENTORY_ADJUSTMENT', 25.000, 'kg', '2026-12-01')"
                ),
                {"now": now},
            )
    finally:
        engine.dispose()

    old_rev, new_rev = run_database_migrations(target_revision="012_receiving_inventory_bridge", db_url=db_url)
    assert old_rev == "011_receiving"
    assert new_rev == "012_receiving_inventory_bridge"

    engine2 = create_engine(db_url)
    try:
        with engine2.connect() as conn:
            row = conn.execute(
                text("SELECT custody_regime, receiving_id FROM inventory_movements WHERE id = 'm-leg'")
            ).fetchone()
            assert row is not None
            assert row[0] == "OWN"
            assert row[1] is None
            prod_count = conn.execute(text("SELECT COUNT(*) FROM products")).scalar_one()
            assert prod_count == 1
    finally:
        engine2.dispose()
