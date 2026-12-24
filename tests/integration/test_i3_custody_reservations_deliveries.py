# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração do Bloco I3:
- Autorização Comercial de Custódia (§5.3 / CND02);
- Reserva de Estoque Físico (F14);
- Entregas Parciais e Devoluções de Venda (F24);
- Migração reversível 014 <-> 015 em SQLite.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CustodyAuthorizationCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleDeliveryCreateDTO,
    SaleItemCreateDTO,
    StockReservationCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    BuyerType,
    CustodyAuthorizationStatus,
    SaleDeliveryType,
    StockReservationStatus,
    UserRole,
)
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    get_current_schema_revision,
    run_database_migrations,
)


def _as_admin() -> UserDTO:
    admin = UserDTO(
        id=str(uuid4()),
        username="admin.i3",
        full_name="Administrador I3",
        role=UserRole.ADMINISTRADOR,
    )
    SessionContext.set_current_user(admin)
    return admin


def _seed_custody_stock(svcs, qty: Decimal = Decimal("100.000")):
    member = svcs.member_service.create_member(
        MemberCreateDTO(name="Produtor Carlos", community="Gleba Norte")
    )
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Cacau Seco", default_unit="kg", category="Agrofloresta")
    )
    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name="Programa PNAE Municipal", buyer_type=BuyerType.INSTITUCIONAL)
    )
    origin = svcs.receiving_service.create_origin(member.id, "Secador Gleba Norte")
    rid = str(uuid4())
    prop = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid,
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            occurred_on=date(2026, 12, 1),
            measurement_mode="DIRECT",
            measured_quantity=qty,
        )
    )
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid,
            command_id=str(uuid4()),
            expected_version=prop.version,
            accepted_quantity=qty,
            reason="",
        )
    )
    return member, product, buyer, rid


def test_custody_authorization_release_idempotency_and_revoke(db_session):
    """§5.3: Custódia bloqueia venda até autorização explícita; saldo físico total permanece invariante."""
    _as_admin()
    svcs = build_application_services()
    member, product, buyer, rid = _seed_custody_stock(svcs, Decimal("100.000"))

    # 1. Sem autorização comercial, venda sobre custódia falha fail-closed
    with pytest.raises(ValidationError, match="custódia"):
        svcs.sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=buyer.id,
                sale_date=date(2026, 12, 2),
                items=[SaleItemCreateDTO(product_id=product.id, quantity=Decimal("20.000"), unit="kg", unit_price=Decimal("15.00"))],
            )
        )

    # 1b. Tentar liberar acima do saldo em custódia (101 kg > 100 kg) falha fail-closed
    with pytest.raises(ValidationError, match="custódia insuficiente"):
        svcs.custody_authorization_service.authorize_release(
            CustodyAuthorizationCreateDTO(
                command_id=f"auth-over-{uuid4()}",
                member_id=member.id,
                product_id=product.id,
                receiving_id=rid,
                quantity=Decimal("101.000"),
                authorization_date=date(2026, 12, 2),
                document_reference="Termo excedente",
            )
        )

    # 2. Autorização explícita libera 60 kg de CUSTODY -> OWN mantendo total físico 100 kg
    cmd_auth = f"auth-{uuid4()}"
    auth = svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=cmd_auth,
            member_id=member.id,
            product_id=product.id,
            receiving_id=rid,
            quantity=Decimal("60.000"),
            authorization_date=date(2026, 12, 2),
            document_reference="Termo de Autorização nº 07/2026",
        )
    )
    assert auth.status == CustodyAuthorizationStatus.ACTIVE

    # Reenvio idempotente não duplica transferência
    auth_dup = svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=cmd_auth,
            member_id=member.id,
            product_id=product.id,
            receiving_id=rid,
            quantity=Decimal("60.000"),
            authorization_date=date(2026, 12, 2),
            document_reference="Termo de Autorização nº 07/2026",
        )
    )
    assert auth_dup.id == auth.id

    bal = svcs.inventory_service.get_product_balance(product.id)
    assert bal.custody_balance == Decimal("40.000")
    assert bal.own_balance == Decimal("60.000")
    assert bal.balance == Decimal("100.000")

    # 3. Revogação devolve 60 kg para CUSTODY quando ainda livre
    rev = svcs.custody_authorization_service.revoke_authorization(
        auth.id, reason="Cooperado optou por reter o lote"
    )
    assert rev.status == CustodyAuthorizationStatus.REVOKED
    bal_after = svcs.inventory_service.get_product_balance(product.id)
    assert bal_after.custody_balance == Decimal("100.000")
    assert bal_after.own_balance == Decimal("0.000")
    assert bal_after.balance == Decimal("100.000")


def test_stock_reservation_blocks_oversell_and_revocation_until_released(db_session):
    """F14: Reserva protege saldo próprio contra venda concorrente e contra revogação de custódia."""
    _as_admin()
    svcs = build_application_services()
    member, product, buyer, rid = _seed_custody_stock(svcs, Decimal("100.000"))

    auth = svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=f"auth-{uuid4()}",
            member_id=member.id,
            product_id=product.id,
            receiving_id=rid,
            quantity=Decimal("60.000"),
            authorization_date=date(2026, 12, 2),
            document_reference="Termo nº 08/2026",
        )
    )

    # Reserva 40 kg dos 60 kg próprios -> livre = 20 kg
    cmd_res = f"res-{uuid4()}"
    res = svcs.stock_reservation_service.create_reservation(
        StockReservationCreateDTO(
            command_id=cmd_res,
            product_id=product.id,
            quantity=Decimal("40.000"),
            buyer_id=buyer.id,
            reference_type="PNAE_CONTRACT",
            notes="Reserva chamada pública",
        )
    )
    assert res.status == StockReservationStatus.ACTIVE
    assert svcs.stock_reservation_service.create_reservation(
        StockReservationCreateDTO(
            command_id=cmd_res,
            product_id=product.id,
            quantity=Decimal("40.000"),
            buyer_id=buyer.id,
            reference_type="PNAE_CONTRACT",
            notes="Reserva chamada pública",
        )
    ).id == res.id

    bal = svcs.inventory_service.get_product_balance(product.id)
    assert bal.own_balance == Decimal("60.000")
    assert bal.reserved_balance == Decimal("40.000")
    assert bal.available_balance == Decimal("20.000")

    # Venda de 25 kg falha porque só há 20 kg livres
    with pytest.raises(ValidationError, match="reserva ativa"):
        svcs.sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=buyer.id,
                sale_date=date(2026, 12, 3),
                items=[SaleItemCreateDTO(product_id=product.id, quantity=Decimal("25.000"), unit="kg", unit_price=Decimal("20.00"))],
            )
        )

    # Revogação da autorização de 60 kg também falha enquanto houver reserva ativa
    with pytest.raises(ValidationError, match="reservada"):
        svcs.custody_authorization_service.revoke_authorization(auth.id, reason="Tentativa indevida")

    # Liberar reserva restaura 60 kg livres e permite venda de 25 kg
    rel = svcs.stock_reservation_service.release_reservation(res.id, reason="Contrato adiado")
    assert rel.status == StockReservationStatus.RELEASED
    bal2 = svcs.inventory_service.get_product_balance(product.id)
    assert bal2.reserved_balance == Decimal("0.000")
    assert bal2.available_balance == Decimal("60.000")

    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 12, 3),
            items=[SaleItemCreateDTO(product_id=product.id, quantity=Decimal("25.000"), unit="kg", unit_price=Decimal("20.00"))],
        )
    )
    assert sale.total_amount == Decimal("500.00")


def test_partial_deliveries_reservation_consumption_and_returns(db_session):
    """F24 + F14: Contrato com entrega fracionada, consumo progressivo de reserva e devolução parcial."""
    _as_admin()
    svcs = build_application_services()
    member, product, buyer, rid = _seed_custody_stock(svcs, Decimal("100.000"))

    svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=f"auth-{uuid4()}",
            member_id=member.id,
            product_id=product.id,
            receiving_id=rid,
            quantity=Decimal("80.000"),
            authorization_date=date(2026, 12, 2),
            document_reference="Termo nº 09/2026",
        )
    )

    # Cria contrato de 50 kg com entrega fracionada (defer_stock_exit=True) + reserva de 50 kg
    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 12, 3),
            items=[SaleItemCreateDTO(product_id=product.id, quantity=Decimal("50.000"), unit="kg", unit_price=Decimal("18.00"))],
        ),
        defer_stock_exit=True,
    )
    item = sale.items[0]
    assert svcs.inventory_service.get_product_balance(product.id).own_balance == Decimal("80.000")

    res = svcs.stock_reservation_service.create_reservation(
        StockReservationCreateDTO(
            command_id=f"res-{uuid4()}",
            product_id=product.id,
            quantity=Decimal("50.000"),
            reference_type="SALE",
            reference_id=sale.id,
            buyer_id=buyer.id,
        )
    )

    # Entrega parcial 1: 30 kg consumindo reserva
    cmd_d1 = f"del1-{uuid4()}"
    d1 = svcs.sale_delivery_service.record_event(
        SaleDeliveryCreateDTO(
            command_id=cmd_d1,
            sale_id=sale.id,
            sale_item_id=item.id,
            delivery_type=SaleDeliveryType.DELIVERY,
            quantity=Decimal("30.000"),
            delivery_date=date(2026, 12, 4),
            document_reference="Romaneio #01",
            reservation_id=res.id,
        )
    )
    # Idempotência
    assert svcs.sale_delivery_service.record_event(
        SaleDeliveryCreateDTO(
            command_id=cmd_d1,
            sale_id=sale.id,
            sale_item_id=item.id,
            delivery_type=SaleDeliveryType.DELIVERY,
            quantity=Decimal("30.000"),
            delivery_date=date(2026, 12, 4),
            reservation_id=res.id,
        )
    ).id == d1.id

    bal1 = svcs.inventory_service.get_product_balance(product.id)
    assert bal1.own_balance == Decimal("50.000")
    assert bal1.reserved_balance == Decimal("20.000")
    assert bal1.available_balance == Decimal("30.000")

    # Entrega parcial 2: 20 kg consome o restante da reserva
    d2 = svcs.sale_delivery_service.record_event(
        SaleDeliveryCreateDTO(
            command_id=f"del2-{uuid4()}",
            sale_id=sale.id,
            sale_item_id=item.id,
            delivery_type=SaleDeliveryType.DELIVERY,
            quantity=Decimal("20.000"),
            delivery_date=date(2026, 12, 5),
            document_reference="Romaneio #02",
            reservation_id=res.id,
        )
    )
    res_list = svcs.stock_reservation_service.list_reservations(reference_id=sale.id)
    assert res_list[0].status == StockReservationStatus.CONSUMED

    # Exceder quantidade contratada falha
    with pytest.raises(ValidationError, match="excede o saldo pendente"):
        svcs.sale_delivery_service.record_event(
            SaleDeliveryCreateDTO(
                command_id=f"del3-{uuid4()}",
                sale_id=sale.id,
                sale_item_id=item.id,
                delivery_type=SaleDeliveryType.DELIVERY,
                quantity=Decimal("1.000"),
                delivery_date=date(2026, 12, 6),
            )
        )

    # Devolução parcial de 10 kg, depois do aceite, retorna ao estoque OWN
    for delivery in (d1, d2):
        svcs.sale_delivery_service.register_acceptance(delivery.id, delivery.quantity)
    svcs.sale_delivery_service.record_event(
        SaleDeliveryCreateDTO(
            command_id=f"ret1-{uuid4()}",
            sale_id=sale.id,
            sale_item_id=item.id,
            delivery_type=SaleDeliveryType.RETURN,
            quantity=Decimal("10.000"),
            delivery_date=date(2026, 12, 6),
            document_reference="Termo de Devolução #01",
        )
    )
    summary = svcs.sale_delivery_service.get_delivery_summary(sale.id)[0]
    assert summary.ordered_quantity == Decimal("50.000")
    assert summary.delivered_quantity == Decimal("50.000")
    assert summary.returned_quantity == Decimal("10.000")
    assert summary.net_delivered_quantity == Decimal("40.000")
    assert summary.pending_quantity == Decimal("10.000")
    assert svcs.inventory_service.get_product_balance(product.id).own_balance == Decimal("40.000")

    # Devolver acima do líquido entregue (40 kg) falha
    with pytest.raises(ValidationError, match="excede o total líquido entregue"):
        svcs.sale_delivery_service.record_event(
            SaleDeliveryCreateDTO(
                command_id=f"ret2-{uuid4()}",
                sale_id=sale.id,
                sale_item_id=item.id,
                delivery_type=SaleDeliveryType.RETURN,
                quantity=Decimal("41.000"),
                delivery_date=date(2026, 12, 7),
            )
        )


def test_migration_015_upgrade_and_downgrade_sqlite(tmp_path: Path):
    """Migração 014 -> 015 -> 014 limpa e reversível em SQLite."""
    db_file = tmp_path / "mig015.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    old_rev, new_rev = run_database_migrations(db_url=db_url)
    assert old_rev is None
    assert new_rev == "024_sale_ledger_sync_metadata"

    cfg = get_alembic_config(db_url)
    command.downgrade(cfg, "014_contributions_and_commercial_modalities")
    assert get_current_schema_revision(db_url=db_url) == "014_contributions_and_commercial_modalities"
    command.upgrade(cfg, "head")
    assert get_current_schema_revision(db_url=db_url) == "024_sale_ledger_sync_metadata"
