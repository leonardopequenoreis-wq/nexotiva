# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Prontidão para base real: histórico sem unidade, custódia e regras do recebimento."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.receiving_service import ReceivingService
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import AuditLogModel, MemberModel, ReceivingModel
from coopera.infrastructure.repositories.product_repo import ProductRepository
from tests.synthetic_products import seed_synthetic_products


def ids() -> str:
    return str(uuid4())


@pytest.fixture
def setting(db_session):
    """Dois cooperados, um produto em kg e um em litros, com uma origem para cada cooperado."""
    first = MemberModel(id=ids(), name="Ana Produtora")
    second = MemberModel(id=ids(), name="Benedito Extrativista")
    db_session.add_all([first, second])
    db_session.commit()
    products = ProductRepository(session=db_session)
    seed_synthetic_products(products)
    catalog = products.list_all()
    kg = next(p for p in catalog if p.default_unit.lower() == "kg")
    service = ReceivingService()
    return {
        "service": service,
        "members": (first.id, second.id),
        "origins": (
            service.create_origin(first.id, "Comunidade Santa Luzia").id,
            service.create_origin(second.id, "Ramal do Igarapé").id,
        ),
        "kg": kg,
        "catalog": catalog,
    }


def proposal(setting, *, member=0, product=None, quantity="100.000", **changes):
    product = product or setting["kg"]
    dto = ReceivingProposalDTO(
        command_id=ids(),
        receipt_id=ids(),
        member_id=setting["members"][member],
        origin_id=setting["origins"][member],
        product_id=product.id,
        unit=product.default_unit,
        measurement_mode="DIRECT",
        occurred_on=date(2026, 3, 10),
        measured_quantity=Decimal(quantity),
        # Data fixa antiga: desde a D-07 ("Exigir observação") precisa do motivo do atraso.
        notes="Lançamento sintético de data antiga",
    )
    return replace(dto, **changes)


def accept(service, pending, quantity=None, reason=""):
    amount = pending.net_quantity if quantity is None else Decimal(quantity)
    return service.confirm(
        ReceivingDecisionDTO(pending.id, ids(), pending.version, amount, reason)
    )


# ---------------------------------------------------------------------------
# C-01 — base atualizada da 009 com histórico: bloqueio e regularização em lote
# ---------------------------------------------------------------------------


def test_upgraded_history_blocks_exits_until_bulk_regularization(test_engine, db_session):
    from coopera.application.buyer_service import BuyerService
    from coopera.application.dtos import (
        BuyerCreateDTO,
        InventoryMovementCreateDTO,
        SaleCreateDTO,
        SaleItemCreateDTO,
    )
    from coopera.application.inventory_service import InventoryService
    from coopera.application.product_service import ProductService
    from coopera.application.sale_service import SaleService
    from coopera.domain.value_objects import BuyerType, MovementType, PaymentStatus

    seed_synthetic_products(ProductRepository(session=db_session))
    product = ProductService().list_products()[0]
    inventory = InventoryService()
    sales = SaleService()
    buyer = BuyerService().create_buyer(BuyerCreateDTO(name="Feira", buyer_type=BuyerType.MERCADO))

    def sale(quantity: str):
        return sales.create_sale(SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            payment_status=PaymentStatus.PAID,
            items=[SaleItemCreateDTO(
                product_id=product.id,
                quantity=Decimal(quantity),
                unit=product.default_unit,
                unit_price=Decimal("10.00"),
            )],
        ))

    inventory.register_movement(InventoryMovementCreateDTO(
        product_id=product.id,
        movement_type=MovementType.ENTRY_PRODUCTION,
        quantity=Decimal("20.000"),
        unit=product.default_unit,
    ))
    sale("3.000")
    assert inventory.get_product_balance(product.id).balance == Decimal("17.000")

    # Estado deixado pela migração 010 em uma base existente: colunas novas vazias.
    db_session.execute(text(
        "UPDATE inventory_movements SET unit = NULL, movement_date = NULL, responsible_user = NULL"
    ))
    db_session.execute(text("UPDATE sale_items SET unit = NULL"))
    db_session.commit()

    with pytest.raises(ValidationError, match="saídas legadas"):
        sale("1.000")
    position = inventory.get_product_balance(product.id)
    assert position.pending_unit_review

    report = inventory.legacy_unit_report()
    assert [(item.product_id, item.movement_count) for item in report] == [(product.id, 2)]
    assert report[0].accepted_units[0] == product.default_unit

    with pytest.raises(ValidationError, match="unidade do cadastro"):
        inventory.regularize_legacy_units_for_product(
            product.id, "quilo", "Livro de estoque", expected_count=2
        )
    with pytest.raises(ValidationError, match="mudou"):
        inventory.regularize_legacy_units_for_product(
            product.id, product.default_unit, "Livro de estoque", expected_count=3
        )
    assert inventory.legacy_unit_report()[0].movement_count == 2

    done = inventory.regularize_legacy_units_for_product(
        product.id, product.default_unit.upper(), "Livro de estoque 2025, folhas 1 a 4",
        expected_count=2,
    )
    assert done == 2
    assert inventory.legacy_unit_report() == []
    after = inventory.get_product_balance(product.id)
    assert after.balance == Decimal("17.000")
    assert not after.pending_unit_review
    sale("1.000")
    assert inventory.get_product_balance(product.id).balance == Decimal("16.000")

    logs = db_session.scalars(
        select(AuditLogModel).where(AuditLogModel.details_json.like("%regularization_batch%"))
    ).all()
    assert len(logs) == 2
    assert len({log.entity_id for log in logs}) == 2  # um registro por movimento, mesmo lote


def test_single_regularization_rejects_new_spellings(db_session):
    from coopera.application.inventory_service import InventoryService
    from coopera.domain.entities import InventoryMovement
    from coopera.infrastructure.repositories.inventory_repo import InventoryRepository

    products = ProductRepository(session=db_session)
    seed_synthetic_products(products)
    product = products.list_all()[0]
    old = InventoryMovement(product_id=product.id, quantity=Decimal("1.000"), unit=None)
    InventoryRepository(session=db_session).add_movement(old)
    service = InventoryService()
    with pytest.raises(ValidationError, match="unidade do cadastro"):
        service.regularize_legacy_unit(old.id, "Kg.", "Romaneio 12")
    assert service.regularize_legacy_unit(old.id, product.default_unit, "Romaneio 12").unit == (
        product.default_unit
    )


def test_only_administrator_regularizes_history(db_session):
    from coopera.application.inventory_service import InventoryService

    current = SessionContext.get_current_user()
    SessionContext.set_current_user(replace(current, role=UserRole.GESTOR))
    with pytest.raises(PermissionDeniedError):
        InventoryService().legacy_unit_report()
    with pytest.raises(PermissionDeniedError):
        InventoryService().regularize_legacy_units_for_product(ids(), "kg", "x", expected_count=1)


# ---------------------------------------------------------------------------
# Posição em custódia
# ---------------------------------------------------------------------------


def test_custody_position_matches_receipts_and_never_mixes_units(setting, tmp_path):
    service = setting["service"]
    liters = next((p for p in setting["catalog"] if p.default_unit.lower() in {"l", "litro"}), None)

    accept(service, service.submit_proposal(proposal(setting, quantity="100.000")), "90.000", "Umidade")
    accept(service, service.submit_proposal(proposal(setting, quantity="40.500")))
    accept(service, service.submit_proposal(proposal(setting, member=1, quantity="12.000")))
    refused = service.submit_proposal(proposal(setting, member=1, quantity="8.000"))
    service.reject(refused.id, ids(), refused.version, "Produto avariado")
    reversed_one = accept(service, service.submit_proposal(proposal(setting, quantity="5.000")))
    service.reverse(reversed_one.id, ids(), reversed_one.version, "Devolvido ao produtor")
    service.submit_proposal(proposal(setting, quantity="7.000"))  # pendente: fora da custódia
    if liters is not None:
        accept(service, service.submit_proposal(proposal(setting, product=liters, quantity="15.500")))

    positions = service.custody_position()
    by_key = {(p.member_id, p.unit.casefold()): p for p in positions}
    first = by_key[(setting["members"][0], setting["kg"].default_unit.casefold())]
    assert (first.deliveries, first.quantity) == (2, Decimal("130.500"))
    second = by_key[(setting["members"][1], setting["kg"].default_unit.casefold())]
    assert (second.deliveries, second.quantity) == (1, Decimal("12.000"))
    if liters is not None:
        assert by_key[(setting["members"][0], liters.default_unit.casefold())].quantity == (
            Decimal("15.500")
        )
    expected = sum(
        (r.custody_balance for r in service.list_receipts()), Decimal("0.000")
    )
    assert sum((p.quantity for p in positions), Decimal("0.000")) == expected

    in_march = service.custody_position(start=date(2026, 3, 1), end=date(2026, 3, 31))
    assert sum((p.quantity for p in in_march), Decimal("0.000")) == expected
    assert service.custody_position(start=date(2026, 4, 1)) == []
    with pytest.raises(ValidationError, match="data inicial"):
        service.custody_position(start=date(2026, 4, 1), end=date(2026, 3, 1))

    from openpyxl import load_workbook

    path = service.export_custody_position(tmp_path / "custodia.xlsx")
    sheets = load_workbook(path).sheetnames
    assert {"Por produto", "Por cooperado e origem", "Lotes"} <= set(sheets)


def test_technician_sees_only_own_custody_and_cannot_decide(setting):
    service = setting["service"]
    accept(service, service.submit_proposal(proposal(setting)))
    current = SessionContext.get_current_user()
    SessionContext.set_current_user(replace(current, id="tecnico-1", role=UserRole.TECNICO))
    own = service.submit_proposal(proposal(setting, member=1, quantity="3.000"))
    assert service.custody_position() == []
    with pytest.raises(PermissionDeniedError):
        accept(service, own)
    with pytest.raises(PermissionDeniedError):
        service.reject(own.id, ids(), own.version, "Sem conferência")
    with pytest.raises(PermissionDeniedError):
        service.reverse(own.id, ids(), own.version, "Sem permissão")
    with pytest.raises(PermissionDeniedError):
        service.export_custody_position("custodia.xlsx")


# ---------------------------------------------------------------------------
# Regras da proposta e da conferência
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"measurement_mode": "WEIGHED", "measured_quantity": None,
          "gross_quantity": Decimal("10.000"), "tare_quantity": Decimal("12.000")}, "tara"),
        ({"measurement_mode": "WEIGHED", "measured_quantity": None,
          "gross_quantity": Decimal("10.000"), "tare_quantity": Decimal("10.000")}, "tara"),
        ({"measured_quantity": Decimal("-1.000")}, "não negativa"),
        ({"measured_quantity": Decimal("NaN")}, "quantidade"),
        ({"measured_quantity": Decimal("1.0001")}, "três casas"),
        ({"unit": "saca"}, "unidade do produto"),
        # Função, não data: calculada na hora do teste. Calculada na coleta, a data deixava de estar
        # no futuro quando a suíte passava da meia-noite (o serviço tolera um dia de fuso).
        ({"occurred_on": lambda: date.today() + timedelta(days=2)}, "futuro"),
    ],
)
def test_invalid_proposals_name_the_field_and_store_nothing(setting, db_session, changes, message):
    changes = {field: value() if callable(value) else value for field, value in changes.items()}
    with pytest.raises(ValidationError, match=message):
        setting["service"].submit_proposal(proposal(setting, **changes))
    assert db_session.scalars(select(ReceivingModel)).all() == []


def test_date_tolerance_and_ownership_rules(setting, db_session):
    service = setting["service"]
    tomorrow = service.submit_proposal(proposal(setting, occurred_on=date.today() + timedelta(days=1)))
    assert tomorrow.status == "PENDING"
    with pytest.raises(ValidationError, match="origem cadastrada"):
        service.submit_proposal(proposal(setting, origin_id=setting["origins"][1]))
    db_session.get(MemberModel, setting["members"][1]).is_active = False
    db_session.commit()
    with pytest.raises(ValidationError, match="cooperado ativo"):
        service.submit_proposal(proposal(setting, member=1))


def test_stale_decision_and_single_correction(setting):
    service = setting["service"]
    pending = service.submit_proposal(proposal(setting))
    accept(service, pending)
    with pytest.raises(ValidationError, match="já foi conferida"):
        service.reject(pending.id, ids(), pending.version, "Decisão concorrente")

    refused = service.submit_proposal(proposal(setting, quantity="9.000"))
    refused = service.reject(refused.id, ids(), refused.version, "Impureza")
    correction = service.submit_proposal(proposal(setting, previous_receipt_id=refused.id))
    assert correction.previous_receipt_id == refused.id
    with pytest.raises(ValidationError, match="já foi corrigida"):
        service.submit_proposal(proposal(setting, previous_receipt_id=refused.id))


def test_decision_rolls_back_when_sync_mutation_fails(setting, db_session, monkeypatch):
    from coopera.infrastructure.repositories.receiving_repo import ReceivingRepository

    service = setting["service"]
    pending = service.submit_proposal(proposal(setting))
    decision = ReceivingDecisionDTO(pending.id, ids(), pending.version, pending.net_quantity)
    audits_before = db_session.scalar(text("SELECT COUNT(*) FROM audit_logs"))

    def fail(*args, **kwargs):
        raise RuntimeError("falha sintética no outbox")

    with monkeypatch.context() as patch:
        patch.setattr(ReceivingRepository, "complete_sync_mutation", fail)
        with pytest.raises(RuntimeError, match="outbox"):
            service.confirm(decision)
    assert service.get(pending.id).status == "PENDING"
    assert db_session.scalar(text("SELECT COUNT(*) FROM audit_logs")) == audits_before
    accepted = service.confirm(decision)
    assert accepted.status == "ACCEPTED"

    audits_before = db_session.scalar(text("SELECT COUNT(*) FROM audit_logs"))
    reversal = (accepted.id, ids(), accepted.version, "Devolução integral")
    with monkeypatch.context() as patch:
        patch.setattr(ReceivingRepository, "complete_sync_mutation", fail)
        with pytest.raises(RuntimeError, match="outbox"):
            service.reverse(*reversal)
    assert service.get(accepted.id).custody_balance == pending.net_quantity
    assert db_session.scalar(text("SELECT COUNT(*) FROM audit_logs")) == audits_before
    assert service.reverse(*reversal).status == "REVERSED"


# ---------------------------------------------------------------------------
# C-13 — comprovante
# ---------------------------------------------------------------------------


class _CapturingRenderer:
    def __init__(self):
        self.pages: list[str] = []

    def render_html_to_pdf(self, html_content, output_path):
        self.pages.append(html_content)
        return output_path


def test_receipt_shows_dates_signatures_and_non_fiscal_notice(setting, db_session, tmp_path):
    renderer = _CapturingRenderer()
    service = ReceivingService(pdf_renderer=renderer)
    pending = service.submit_proposal(proposal(setting, notes="Sacas úmidas"))
    service.export_receipt(pending.id, tmp_path / "provisorio.pdf")
    accepted = accept(service, pending, "80.000", "Umidade acima do limite")
    rows_before = db_session.scalar(text("SELECT COUNT(*) FROM receivings"))
    audits_before = db_session.scalar(text("SELECT COUNT(*) FROM audit_logs"))
    service.export_receipt(accepted.id, tmp_path / "definitivo.pdf")
    service.export_receipt(accepted.id, tmp_path / "segunda-via.pdf")

    provisional, final, copy = renderer.pages
    assert "Provisório" in provisional and "Conferido em" not in provisional
    for label in (
        "Comprovante", accepted.id[:8].upper(), "Registrado em", "Conferido em",
        "Conferente", "Umidade acima do limite", "Sacas úmidas", "Cooperado(a) titular",
        "Não substitui nota fiscal", "80,0 kg", "20,0 kg",
    ):
        assert label in final
    assert copy.split("Emitido em")[0] == final.split("Emitido em")[0]
    assert db_session.scalar(text("SELECT COUNT(*) FROM receivings")) == rows_before
    assert db_session.scalar(text("SELECT COUNT(*) FROM audit_logs")) == audits_before
