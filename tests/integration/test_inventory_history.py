# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from coopera.domain.entities import InventoryMovement
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from tests.synthetic_products import seed_synthetic_products


def test_scalar_stock_queries_reject_mixed_dimensions(db_session):
    products = ProductRepository(session=db_session)
    seed_synthetic_products(products)
    product = products.list_all()[0]
    repo = InventoryRepository(session=db_session)
    for unit in ("kg", "L"):
        repo.add_movement(InventoryMovement(product_id=product.id, quantity=Decimal("10.000"), unit=unit))
    for query in (
        lambda: repo.get_balance_by_product(product.id),
        lambda: repo.get_entries_and_exits_by_product(product.id),
        repo.get_all_balances,
    ):
        with pytest.raises(ValidationError, match="unidade"):
            query()


def test_movement_history_survives_a_new_session(db_session, test_engine):
    products = ProductRepository(session=db_session)
    seed_synthetic_products(products)
    product = products.list_all()[0]
    movement = InventoryMovement(
        product_id=product.id,
        quantity=Decimal("3.500"),
        movement_date=date(2025, 4, 5),
        unit="L",
        batch_or_lot="L-25",
        responsible_user="Conferente",
    )
    InventoryRepository(session=db_session).add_movement(movement)

    with Session(test_engine) as other:
        saved = InventoryRepository(session=other).list_movements(product_id=product.id)[0]
        assert (saved.unit, saved.movement_date, saved.batch_or_lot, saved.responsible_user) == (
            "L",
            date(2025, 4, 5),
            "L-25",
            "Conferente",
        )


def test_legacy_unit_is_explicit_and_regularization_releases_only_the_verified_dimension(
    db_session,
):
    from coopera.application.inventory_service import InventoryService

    products = ProductRepository(session=db_session)
    seed_synthetic_products(products)
    product = products.list_all()[0]
    old = InventoryMovement(
        product_id=product.id,
        quantity=Decimal("2.500"),
        unit=None,
        movement_date=None,
        responsible_user=None,
    )
    InventoryRepository(session=db_session).add_movement(old)
    service = InventoryService()
    before = service.get_product_balance(product.id)
    assert before.balance == 0
    assert before.pending_unit_review
    service.regularize_legacy_unit(old.id, product.default_unit, "Romaneio conferido")
    after = service.get_product_balance(product.id)
    assert after.balance == Decimal("2.500")
    assert not after.pending_unit_review


def test_old_inventory_projection_keeps_its_hash_when_columns_are_added():
    from coopera.application.sync.contracts import jcs_canonical_bytes
    from coopera.application.sync.projections import project_sync_payload

    before = {"id": "old", "quantity": "2.500", "movement_type": "ENTRY_PRODUCTION"}
    after = dict(before, unit=None, movement_date=None, batch_or_lot=None, responsible_user=None)
    assert jcs_canonical_bytes(
        project_sync_payload("InventoryMovement", before)
    ) == jcs_canonical_bytes(
        project_sync_payload("InventoryMovement", after),
    )


def test_history_follows_the_date_shown_on_screen(db_session):
    """Entrada lançada depois, com data antiga, fica no lugar da data dela; no mesmo dia vale o registro."""
    products = ProductRepository(session=db_session)
    seed_synthetic_products(products)
    product = products.list_all()[0]
    repo = InventoryRepository(session=db_session)
    recorded = datetime(2026, 12, 20, 12, tzinfo=UTC)
    for minute, (note, day) in enumerate(
        [("dia 15", date(2026, 12, 15)), ("sem data", None), ("dia 1", date(2026, 12, 1)), ("dia 15, depois", date(2026, 12, 15))]
    ):
        repo.add_movement(InventoryMovement(
            product_id=product.id, quantity=Decimal("1.000"), unit="kg", movement_date=day, notes=note,
            created_at=recorded + timedelta(minutes=minute),
        ))
    assert [m.notes for m in repo.list_movements(product_id=product.id)] == ["sem data", "dia 15, depois", "dia 15", "dia 1"]
