# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integridade transacional, regressão VEN-01, VEN-02 e concorrência (v0.9)."""

import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import select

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
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    BuyerType,
    MovementType,
    PaymentStatus,
    SaleStatus,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    InventoryMovementModel,
    SaleItemModel,
    SaleModel,
    SyncEntityHeadModel,
    SyncEventModel,
    SyncSequenceCounterModel,
)
from coopera.infrastructure.repositories.product_repo import ProductRepository

# As consultas abaixo usam uma conexao sqlite3 independente da fabrica de
# Sessions SQLAlchemy. Somente o banco descartavel da fixture pode ser acessado.
_SNAPSHOT_TABLES = (
    "sales",
    "sale_items",
    "inventory_movements",
    "audit_logs",
    "sync_events",
    "sync_entity_heads",
    "sync_sequence_counters",
)


def _committed_snapshot(temp_db_path):
    """Fotografia exata das tabelas relevantes vista por outra conexao fisica."""
    assert temp_db_path.is_file(), "O banco de teste deve existir previamente"
    with closing(sqlite3.connect(str(temp_db_path))) as conn:
        return {
            table: tuple(conn.execute(f"SELECT * FROM {table} ORDER BY rowid"))
            for table in _SNAPSHOT_TABLES
        }


@contextmanager
def _force_writer_contention():
    """Faz a segunda transacao tentar BEGIN IMMEDIATE enquanto a primeira o detem.

    A primeira thread somente avanca ao perceber que a segunda chegou ao lock.
    Evita um falso teste de concorrencia com operacoes inteiramente sequenciais.
    """
    original = LocalSyncMutationCoordinator.acquire_begin_immediate
    contender_arrived = threading.Event()
    order_guard = threading.Lock()
    entered = 0

    def instrumented(coordinator):
        nonlocal entered
        with order_guard:
            entered += 1
            order = entered
        if order == 2:
            contender_arrived.set()
        result = original(coordinator)
        if order == 1:
            assert contender_arrived.wait(timeout=5), (
                "A segunda operacao nao tentou obter o writer lock"
            )
        return result

    with patch.object(LocalSyncMutationCoordinator, "acquire_begin_immediate", instrumented):
        yield
    assert contender_arrived.is_set(), "Nao houve disputa real pelo writer lock"


def _sale_setup_with_product():
    buyer_service = BuyerService()
    product_service = ProductService()
    inventory_service = InventoryService()
    sale_service = SaleService(
        buyer_repo=buyer_service.buyer_repo,
        product_repo=product_service.product_repo,
        inventory_repo=inventory_service.inventory_repo,
    )
    buyer = buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Teste Transacional", buyer_type=BuyerType.MERCADO)
    )
    product = product_service.list_products()[0]
    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=product.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("20.000"),
            unit=product.default_unit,
        )
    )
    return sale_service, inventory_service, buyer, product


def _sale_request(buyer, product, qty="3.000", payment_status=PaymentStatus.PAID):
    return SaleCreateDTO(
        buyer_id=buyer.id,
        sale_date=date.today(),
        payment_status=payment_status,
        items=[
            SaleItemCreateDTO(
                product_id=product.id,
                quantity=Decimal(qty),
                unit=product.default_unit,
                unit_price=Decimal("10.00"),
            )
        ],
    )


@pytest.fixture
def clean_environment(test_engine, temp_db_path):
    """Garante produtos padrão e banco SQLite limpo no caminho temporário."""
    prod_repo = ProductRepository()
    seed_synthetic_products(prod_repo)
    return temp_db_path


def test_ven01_mainwindow_topology_sale_3_of_10_success(clean_environment):
    """VEN-01: Topologia desacoplada idêntica à MainWindow não deve causar 'database is locked'.

    Estoque inicial: 10 unidades. Venda: 3 unidades. Saldo esperado: 7 unidades.
    """
    # 1. Composição idêntica à MainWindow (repositórios criados com sessões próprias)
    product_service = ProductService(product_repo=ProductRepository())
    buyer_service = BuyerService(buyer_repo=None)
    inventory_service = InventoryService(
        inventory_repo=None,
        product_repo=product_service.product_repo,
    )
    sale_service = SaleService(
        buyer_repo=buyer_service.buyer_repo,
        product_repo=product_service.product_repo,
        inventory_repo=inventory_service.inventory_repo,
        # sale_repo omitido, exatamente como na MainWindow
    )

    buyer = buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador VEN01", buyer_type=BuyerType.MERCADO)
    )
    prod = product_service.list_products()[0]

    # Entrada de 10 unidades
    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("10.000"),
            unit=prod.default_unit,
        )
    )
    assert inventory_service.get_product_balance(prod.id).balance == Decimal("10.000")

    # Venda de 3 unidades
    sale_dto = SaleCreateDTO(
        buyer_id=buyer.id,
        sale_date=date.today(),
        payment_status=PaymentStatus.PAID,
        items=[
            SaleItemCreateDTO(
                product_id=prod.id,
                quantity=Decimal("3.000"),
                unit=prod.default_unit,
                unit_price=Decimal("15.00"),
            )
        ],
    )

    sale = sale_service.create_sale(sale_dto)

    assert sale.id is not None
    assert sale.status == SaleStatus.CONFIRMED
    assert sale.total_amount == Decimal("45.00")

    # Verificar saldo de estoque
    balance = inventory_service.get_product_balance(prod.id).balance
    assert balance == Decimal("7.000")


def test_ven02_multi_line_same_product_aggregate_exceeds_stock_rejected(clean_environment):
    """VEN-02: Venda com duas linhas de 7 unidades sobre estoque de 10 deve ser rejeitada integralmente.

    Individualmente 7 <= 10, mas o somatório consolidado 14 > 10 excede a disponibilidade física.
    """
    buyer_service = BuyerService()
    product_service = ProductService()
    inventory_service = InventoryService()
    sale_service = SaleService(
        buyer_repo=buyer_service.buyer_repo,
        product_repo=product_service.product_repo,
        inventory_repo=inventory_service.inventory_repo,
    )

    buyer = buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador VEN02", buyer_type=BuyerType.FEIRANTE)
    )
    prod = product_service.list_products()[1]

    # Entrada de 10 unidades
    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("10.000"),
            unit=prod.default_unit,
        )
    )
    assert inventory_service.get_product_balance(prod.id).balance == Decimal("10.000")

    # Venda de duas linhas com 7.000 unidades do mesmo produto
    sale_dto = SaleCreateDTO(
        buyer_id=buyer.id,
        sale_date=date.today(),
        payment_status=PaymentStatus.PENDING,
        items=[
            SaleItemCreateDTO(
                product_id=prod.id,
                quantity=Decimal("7.000"),
                unit=prod.default_unit,
                unit_price=Decimal("10.00"),
            ),
            SaleItemCreateDTO(
                product_id=prod.id,
                quantity=Decimal("7.000"),
                unit=prod.default_unit,
                unit_price=Decimal("10.00"),
            ),
        ],
    )

    with pytest.raises(ValidationError, match="Estoque insuficiente"):
        sale_service.create_sale(sale_dto)

    # O saldo deve permanecer intacto (10 unidades) e nenhuma venda gerada
    assert inventory_service.get_product_balance(prod.id).balance == Decimal("10.000")
    assert len(sale_service.list_sales()) == 0


def test_sale_persistence_verified_by_independent_sqlite_connection(clean_environment):
    """Comprova persistência física no SQLite através de uma segunda conexão independente."""
    buyer_service = BuyerService()
    product_service = ProductService()
    inventory_service = InventoryService()
    sale_service = SaleService(
        buyer_repo=buyer_service.buyer_repo,
        product_repo=product_service.product_repo,
        inventory_repo=inventory_service.inventory_repo,
    )

    buyer = buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Conexao Independente", buyer_type=BuyerType.AGROINDUSTRIA)
    )
    prod = product_service.list_products()[0]

    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("20.000"),
            unit=prod.default_unit,
        )
    )

    sale_dto = SaleCreateDTO(
        buyer_id=buyer.id,
        sale_date=date.today(),
        payment_status=PaymentStatus.PAID,
        items=[
            SaleItemCreateDTO(
                product_id=prod.id,
                quantity=Decimal("5.000"),
                unit=prod.default_unit,
                unit_price=Decimal("30.00"),
            )
        ],
    )
    sale = sale_service.create_sale(sale_dto)

    # Uma conexao sqlite3 DBAPI distinta, fora do pool SQLAlchemy, comprova o commit.
    with closing(sqlite3.connect(str(clean_environment))) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM sales WHERE id = ?", (sale.id,)
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM inventory_movements "
            "WHERE reference_id = ? AND movement_type = ?",
            (sale.id, MovementType.EXIT_SALE.value),
        ).fetchone()[0] == 1

    # Outra Session SQLAlchemy tambem deve visualizar a venda confirmada.
    factory = get_session_factory()
    with factory() as verifying_session:
        # 1. Verificar registro físico da venda
        persisted_sale = verifying_session.get(SaleModel, sale.id)
        assert persisted_sale is not None
        assert persisted_sale.status == SaleStatus.CONFIRMED.value
        assert persisted_sale.total_amount == Decimal("150.00")

        # 2. Verificar itens da venda gravados
        items = verifying_session.execute(
            select(SaleItemModel).where(SaleItemModel.sale_id == sale.id)
        ).scalars().all()
        assert len(items) == 1
        assert items[0].quantity == Decimal("5.000")

        # 3. Verificar movimentação EXIT_SALE gravada
        movements = verifying_session.execute(
            select(InventoryMovementModel).where(InventoryMovementModel.reference_id == sale.id)
        ).scalars().all()
        assert len(movements) == 1
        assert movements[0].movement_type == MovementType.EXIT_SALE.value
        assert movements[0].quantity == Decimal("5.000")

        # 4. Verificar evento protocol-v1 gerado
        events = verifying_session.execute(
            select(SyncEventModel).where(SyncEventModel.entity_id == sale.id)
        ).scalars().all()
        assert len(events) == 1


def test_sale_rollback_on_persistence_failure(clean_environment):
    """Falha durante a persistência da venda ou itens deve reverter atomicamente toda a UoW."""
    buyer_service = BuyerService()
    product_service = ProductService()
    inventory_service = InventoryService()
    sale_service = SaleService(
        buyer_repo=buyer_service.buyer_repo,
        product_repo=product_service.product_repo,
        inventory_repo=inventory_service.inventory_repo,
    )

    buyer = buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Rollback", buyer_type=BuyerType.DISTRIBUIDOR)
    )
    prod = product_service.list_products()[0]

    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("15.000"),
            unit=prod.default_unit,
        )
    )

    sale_dto = SaleCreateDTO(
        buyer_id=buyer.id,
        sale_date=date.today(),
        payment_status=PaymentStatus.PAID,
        items=[
            SaleItemCreateDTO(
                product_id=prod.id,
                quantity=Decimal("5.000"),
                unit=prod.default_unit,
                unit_price=Decimal("20.00"),
            )
        ],
    )

    # Simular falha durante a gravação das movimentações de estoque
    with patch.object(
        inventory_service.inventory_repo,
        "add_movement",
        side_effect=RuntimeError("Falha simulada de I/O na movimentação de estoque"),
    ), pytest.raises(RuntimeError, match="Falha simulada"):
        sale_service.create_sale(sale_dto)

    # Verificar que o rollback foi completo através de nova sessão
    factory = get_session_factory()
    with factory() as verifying_session:
        sales_count = len(verifying_session.execute(select(SaleModel)).scalars().all())
        assert sales_count == 0

        # Movimentações de saída devem ser zero
        exit_movs = verifying_session.execute(
            select(InventoryMovementModel).where(
                InventoryMovementModel.movement_type == MovementType.EXIT_SALE.value
            )
        ).scalars().all()
        assert len(exit_movs) == 0

    # Saldo deve permanecer inalterado (15 unidades)
    assert inventory_service.get_product_balance(prod.id).balance == Decimal("15.000")


def test_atomic_cancellation_and_duplicate_reversal_prevention(clean_environment):
    """Cancelamento atômico estorna estoque e rejeita cancelamentos repetidos."""
    buyer_service = BuyerService()
    product_service = ProductService()
    inventory_service = InventoryService()
    sale_service = SaleService(
        buyer_repo=buyer_service.buyer_repo,
        product_repo=product_service.product_repo,
        inventory_repo=inventory_service.inventory_repo,
    )

    buyer = buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Estorno", buyer_type=BuyerType.MERCADO)
    )
    prod = product_service.list_products()[0]

    # Entrada de 10 unidades
    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("10.000"),
            unit=prod.default_unit,
        )
    )

    # Venda de 4 unidades -> saldo 6. A prazo: pela decisão D1 (21/12/2026), a venda paga só é
    # cancelada depois do estorno da baixa (coberto em test_inc219_decisoes_a1_a4).
    sale_dto = SaleCreateDTO(
        buyer_id=buyer.id,
        sale_date=date.today(),
        payment_status=PaymentStatus.PENDING,
        items=[
            SaleItemCreateDTO(
                product_id=prod.id,
                quantity=Decimal("4.000"),
                unit=prod.default_unit,
                unit_price=Decimal("25.00"),
            )
        ],
    )
    sale = sale_service.create_sale(sale_dto)
    assert inventory_service.get_product_balance(prod.id).balance == Decimal("6.000")

    # Cancelamento da venda -> saldo volta para 10
    cancelled_dto = sale_service.cancel_sale(sale.id)
    assert cancelled_dto.status == SaleStatus.CANCELLED
    assert inventory_service.get_product_balance(prod.id).balance == Decimal("10.000")

    # Segunda tentativa de cancelamento deve falhar
    with pytest.raises(ValidationError, match="já se encontra cancelada"):
        sale_service.cancel_sale(sale.id)

    # Saldo não deve sofrer estorno duplicado
    assert inventory_service.get_product_balance(prod.id).balance == Decimal("10.000")


def test_sync_v09_causal_integrity_n_items(clean_environment):
    """Verifica contagem exata (2N+1) de entidades, outbox, cabeçotes CAS e contadores para venda com N itens."""
    buyer_service = BuyerService()
    product_service = ProductService()
    inventory_service = InventoryService()
    sale_service = SaleService(
        buyer_repo=buyer_service.buyer_repo,
        product_repo=product_service.product_repo,
        inventory_repo=inventory_service.inventory_repo,
    )

    from coopera.application.sync.activation_service import SyncActivationService

    factory = get_session_factory()
    with factory() as s:
        activator = SyncActivationService(session=s)
        activator.execute_initial_hub_activation(local_device_id="dev-test-hub-01")

    buyer = buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Causal v09", buyer_type=BuyerType.PUBLICO)
    )
    products = product_service.list_products()[:3]
    assert len(products) == 3

    # Dar entrada de 50 unidades para cada produto
    for p in products:
        inventory_service.register_movement(
            InventoryMovementCreateDTO(
                product_id=p.id,
                movement_type=MovementType.ENTRY_PRODUCTION,
                quantity=Decimal("50.000"),
                unit=p.default_unit,
            )
        )

    # Venda com N=3 itens
    items_dto = [
        SaleItemCreateDTO(
            product_id=p.id,
            quantity=Decimal("2.000"),
            unit=p.default_unit,
            unit_price=Decimal("10.00"),
        )
        for p in products
    ]
    sale_dto = SaleCreateDTO(
        buyer_id=buyer.id,
        sale_date=date.today(),
        payment_status=PaymentStatus.PAID,
        items=items_dto,
    )

    sale = sale_service.create_sale(sale_dto)

    # N = 3 -> 2N + 1 = 7 entidades de negócio, eventos e cabeçotes, mais a baixa do total: a venda
    # é criada paga e, desde o Inc 219 (decisão A1), grava a baixa na mesma transação -> 8.
    factory = get_session_factory()
    with factory() as verifying_session:
        # Eventos no outbox para a venda e seus itens
        sale_events = verifying_session.execute(
            select(SyncEventModel).where(
                SyncEventModel.entity_type.in_(["Sale", "SaleItem", "InventoryMovement", "SalePayment"]),
                SyncEventModel.operation == "CREATE",
            )
        ).scalars().all()

        # Filtrar os eventos gerados especificamente nesta venda:
        # 1 Sale, 3 SaleItem com sale_id == sale.id, 3 InventoryMovement com reference_id == sale.id,
        # 1 SalePayment com sale_id == sale.id
        v_events = [
            ev for ev in sale_events
            if ev.entity_id == sale.id or (ev.payload_json and sale.id in ev.payload_json)
        ]
        assert len(v_events) == 8
        assert sum(ev.entity_type == "SalePayment" for ev in v_events) == 1

        # Cabeçotes CAS
        heads = verifying_session.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.entity_type.in_(["Sale", "SaleItem", "InventoryMovement", "SalePayment"])
            )
        ).scalars().all()
        sale_heads = [
            h for h in heads
            if h.entity_id == sale.id or any(ev.entity_id == h.entity_id for ev in v_events)
        ]
        assert len(sale_heads) == 8

        # Sequências contíguas monotônicas
        counters = verifying_session.execute(select(SyncSequenceCounterModel)).scalars().all()
        assert len(counters) >= 1
        for c in counters:
            assert c.last_sequence > 0
        sequences = sorted(event.sequence for event in v_events)
        assert sequences == list(range(sequences[0], sequences[0] + 8)), (
            "Os oito eventos da venda (com a baixa) precisam ocupar sequencias contiguas"
        )
        assert len({(ev.origin_device_id, ev.sync_generation_id) for ev in v_events}) == 1


def test_manual_inventory_exit_concurrency_and_lock_acquisition(clean_environment):
    """Saída manual adquire lock imediato e valida saldo sob protocolo v1 sem erros de transação."""
    inventory_service = InventoryService()
    product_service = ProductService()

    prod = product_service.list_products()[0]

    # Entrada de 10 unidades
    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("10.000"),
            unit=prod.default_unit,
        )
    )

    # Saída manual de 4 unidades por perda
    exit_dto = InventoryMovementCreateDTO(
        product_id=prod.id,
        movement_type=MovementType.EXIT_LOSS,
        quantity=Decimal("4.000"),
        unit=prod.default_unit,
    )
    result = inventory_service.register_movement(exit_dto)
    assert result.quantity == Decimal("4.000")
    assert inventory_service.get_product_balance(prod.id).balance == Decimal("6.000")

    # Tentativa de saída que excede saldo (7 > 6)
    excess_exit = InventoryMovementCreateDTO(
        product_id=prod.id,
        movement_type=MovementType.EXIT_LOSS,
        quantity=Decimal("7.000"),
        unit=prod.default_unit,
    )
    with pytest.raises(ValidationError, match="Estoque insuficiente"):
        inventory_service.register_movement(excess_exit)

    # Saldo permanece 6
    assert inventory_service.get_product_balance(prod.id).balance == Decimal("6.000")


def test_allow_negative_stock_flag_respected(clean_environment):
    """Quando allow_negative_stock=True é explicitamente solicitado, a operação não é bloqueada."""
    buyer_service = BuyerService()
    product_service = ProductService()
    inventory_service = InventoryService()
    sale_service = SaleService(
        buyer_repo=buyer_service.buyer_repo,
        product_repo=product_service.product_repo,
        inventory_repo=inventory_service.inventory_repo,
    )

    buyer = buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Saldo Negativo", buyer_type=BuyerType.MERCADO)
    )
    prod = product_service.list_products()[0]

    # Estoque zero
    assert inventory_service.get_product_balance(prod.id).balance == Decimal("0.000")

    # Venda de 5 com allow_negative_stock=True
    sale_dto = SaleCreateDTO(
        buyer_id=buyer.id,
        sale_date=date.today(),
        items=[
            SaleItemCreateDTO(
                product_id=prod.id,
                quantity=Decimal("5.000"),
                unit=prod.default_unit,
                unit_price=Decimal("10.00"),
            )
        ],
    )
    sale = sale_service.create_sale(sale_dto, allow_negative_stock=True)
    assert sale.status == SaleStatus.CONFIRMED

    # Saldo deve ser -5
    assert inventory_service.get_product_balance(prod.id).balance == Decimal("-5.000")


def test_no_confirmation_of_uncommitted_changes_from_other_sessions(clean_environment):
    """Garante que a transação de SaleService não confirma alterações pendentes de outra sessão."""
    factory = get_session_factory()
    session_a = factory()
    try:
        from datetime import UTC, datetime

        from coopera.domain.value_objects import SyncStatus
        from coopera.infrastructure.database.models import BuyerModel

        uncommitted_buyer = BuyerModel(
            id="buyer-uncommitted-01",
            name="Comprador Nao Comitado",
            buyer_type=BuyerType.MERCADO.value,
            is_active=True,
            version=1,
            device_id="dev-test",
            sync_status=SyncStatus.LOCAL_ONLY.value,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        session_a.add(uncommitted_buyer)
        assert uncommitted_buyer in session_a.new

        # SaleService executa uma venda autônoma (em sua própria sessão dedicada)
        product_service = ProductService()
        buyer_service = BuyerService()
        inventory_service = InventoryService()
        sale_service = SaleService(
            buyer_repo=buyer_service.buyer_repo,
            product_repo=product_service.product_repo,
            inventory_repo=inventory_service.inventory_repo,
        )

        buyer_valid = buyer_service.create_buyer(
            BuyerCreateDTO(name="Comprador Valido", buyer_type=BuyerType.MERCADO)
        )
        prod = product_service.list_products()[0]
        inventory_service.register_movement(
            InventoryMovementCreateDTO(
                product_id=prod.id,
                movement_type=MovementType.ENTRY_PRODUCTION,
                quantity=Decimal("10.000"),
                unit=prod.default_unit,
            )
        )

        sale_dto = SaleCreateDTO(
            buyer_id=buyer_valid.id,
            sale_date=date.today(),
            items=[
                SaleItemCreateDTO(
                    product_id=prod.id,
                    quantity=Decimal("2.000"),
                    unit=prod.default_unit,
                    unit_price=Decimal("10.00"),
                )
            ],
        )
        sale = sale_service.create_sale(sale_dto)
        assert sale.status == SaleStatus.CONFIRMED

        # 1. Verificar via uma terceira sessão independente se o uncommitted_buyer da sessão A NÃO foi comitado
        with factory() as session_c:
            assert session_c.get(BuyerModel, "buyer-uncommitted-01") is None
            # A venda autônoma, porém, foi devidamente confirmada
            assert session_c.get(SaleModel, sale.id) is not None

        # 2. O objeto continua pendente na sessão A
        assert uncommitted_buyer in session_a.new

        # 3. Teste com sessão injetada: quando injetada explicitamente, SaleService NÃO executa commit prematuro
        sale_dto_injected = SaleCreateDTO(
            buyer_id=buyer_valid.id,
            sale_date=date.today(),
            items=[
                SaleItemCreateDTO(
                    product_id=prod.id,
                    quantity=Decimal("1.000"),
                    unit=prod.default_unit,
                    unit_price=Decimal("10.00"),
                )
            ],
        )
        injected_sale = sale_service.create_sale(sale_dto_injected, session=session_a)

        # Na sessão C independente, a venda injetada AINDA NÃO está visível (pois session_a não fez commit)
        with factory() as session_c:
            assert session_c.get(SaleModel, injected_sale.id) is None

        # Agora confirmamos session_a explicitamente pelo proprietário externo
        session_a.commit()

        # Agora ambos estão visíveis na sessão C
        with factory() as session_c:
            assert session_c.get(BuyerModel, "buyer-uncommitted-01") is not None
            assert session_c.get(SaleModel, injected_sale.id) is not None
    finally:
        session_a.rollback()
        session_a.close()


def test_concurrent_sales_balance_integrity(clean_environment):
    """Vendas concorrentes que juntas excedem o estoque: serialização e proteção contra saldo negativo."""
    from coopera.application.session_context import SessionContext

    buyer_service = BuyerService()
    product_service = ProductService()
    inventory_service = InventoryService()
    sale_service = SaleService(
        buyer_repo=buyer_service.buyer_repo,
        product_repo=product_service.product_repo,
        inventory_repo=inventory_service.inventory_repo,
    )

    buyer = buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Concorrente", buyer_type=BuyerType.MERCADO)
    )
    prod = product_service.list_products()[0]

    # Estoque inicial: 10 unidades
    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("10.000"),
            unit=prod.default_unit,
        )
    )

    results = []
    errors = []
    current_user = SessionContext.get_current_user()

    def try_sell(qty_str):
        SessionContext.set_current_user(current_user)
        try:
            sale_dto = SaleCreateDTO(
                buyer_id=buyer.id,
                sale_date=date.today(),
                items=[
                    SaleItemCreateDTO(
                        product_id=prod.id,
                        quantity=Decimal(qty_str),
                        unit=prod.default_unit,
                        unit_price=Decimal("10.00"),
                    )
                ],
            )
            sale = sale_service.create_sale(sale_dto)
            results.append(sale)
        except Exception as e:
            errors.append(e)

    # Duas vendas de 6 unidades (total 12 > 10)
    t1 = threading.Thread(target=try_sell, args=("6.000",))
    t2 = threading.Thread(target=try_sell, args=("6.000",))

    with _force_writer_contention():
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)
    assert not t1.is_alive() and not t2.is_alive(), "Threads ainda bloqueadas"

    # Exatamente uma teve sucesso e a outra foi rejeitada
    assert len(results) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ValidationError)

    # Saldo final deve ser exatamente 4.000 (jamais negativo)
    balance = inventory_service.get_product_balance(prod.id).balance
    assert balance == Decimal("4.000")


def test_concurrent_sale_and_manual_exit_balance_integrity(clean_environment):
    """Venda e saída manual concorrentes que juntas excedem o estoque: saldo preservado."""
    from coopera.application.session_context import SessionContext

    buyer_service = BuyerService()
    product_service = ProductService()
    inventory_service = InventoryService()
    sale_service = SaleService(
        buyer_repo=buyer_service.buyer_repo,
        product_repo=product_service.product_repo,
        inventory_repo=inventory_service.inventory_repo,
    )

    buyer = buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Misto", buyer_type=BuyerType.MERCADO)
    )
    prod = product_service.list_products()[0]

    # Estoque inicial: 10 unidades
    inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("10.000"),
            unit=prod.default_unit,
        )
    )

    results = []
    errors = []
    current_user = SessionContext.get_current_user()

    def op_sale():
        SessionContext.set_current_user(current_user)
        try:
            sale_dto = SaleCreateDTO(
                buyer_id=buyer.id,
                sale_date=date.today(),
                items=[
                    SaleItemCreateDTO(
                        product_id=prod.id,
                        quantity=Decimal("7.000"),
                        unit=prod.default_unit,
                        unit_price=Decimal("10.00"),
                    )
                ],
            )
            s = sale_service.create_sale(sale_dto)
            results.append(s)
        except Exception as e:
            errors.append(e)

    def op_manual_exit():
        SessionContext.set_current_user(current_user)
        try:
            m = inventory_service.register_movement(
                InventoryMovementCreateDTO(
                    product_id=prod.id,
                    movement_type=MovementType.EXIT_LOSS,
                    quantity=Decimal("7.000"),
                    unit=prod.default_unit,
                )
            )
            results.append(m)
        except Exception as e:
            errors.append(e)

    t1 = threading.Thread(target=op_sale)
    t2 = threading.Thread(target=op_manual_exit)

    with _force_writer_contention():
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)
    assert not t1.is_alive() and not t2.is_alive(), "Threads ainda bloqueadas"

    # Exatamente uma teve sucesso e a outra foi rejeitada
    assert len(results) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ValidationError)

    # Saldo final deve ser exatamente 3.000 (jamais negativo)
    balance = inventory_service.get_product_balance(prod.id).balance
    assert balance == Decimal("3.000")



def test_ven04_create_sale_projection_failure_rolls_back(clean_environment):
    """Falha na montagem do DTO nao pode ocorrer depois de commit da venda."""
    sale_service, inventory_service, buyer, product = _sale_setup_with_product()
    before = _committed_snapshot(clean_environment)
    original_lookup = sale_service.product_repo.get_by_id
    calls = 0

    def fail_on_projection(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:  # primeira chamada valida o item; segunda monta o DTO
            raise RuntimeError("Falha simulada na projecao da venda")
        return original_lookup(*args, **kwargs)

    with patch.object(sale_service.product_repo, "get_by_id", side_effect=fail_on_projection):
        with pytest.raises(RuntimeError, match="projecao da venda"):
            sale_service.create_sale(_sale_request(buyer, product))

    assert calls == 2
    assert _committed_snapshot(clean_environment) == before
    assert inventory_service.get_product_balance(product.id).balance == Decimal("20.000")


def test_ven04_cancel_projection_failure_rolls_back(clean_environment):
    """Se o DTO do cancelamento falhar, status e estorno devem ser revertidos."""
    sale_service, inventory_service, buyer, product = _sale_setup_with_product()
    sale = sale_service.create_sale(_sale_request(buyer, product, payment_status=PaymentStatus.PENDING))
    before = _committed_snapshot(clean_environment)

    with patch.object(sale_service, "_to_dto", side_effect=RuntimeError("Falha simulada na projecao do cancelamento")):
        with pytest.raises(RuntimeError, match="projecao do cancelamento"):
            sale_service.cancel_sale(sale.id)

    assert _committed_snapshot(clean_environment) == before
    assert inventory_service.get_product_balance(product.id).balance == Decimal("17.000")
    assert sale_service.get_sale(sale.id).status == SaleStatus.CONFIRMED


def test_rollback_after_first_of_two_stock_movements(clean_environment):
    """Uma falha na segunda baixa reverte ate a primeira baixa e toda a outbox."""
    buyer_service = BuyerService()
    product_service = ProductService()
    inventory_service = InventoryService()
    sale_service = SaleService(
        buyer_repo=buyer_service.buyer_repo,
        product_repo=product_service.product_repo,
        inventory_repo=inventory_service.inventory_repo,
    )
    buyer = buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Duas Baixas", buyer_type=BuyerType.MERCADO)
    )
    products = product_service.list_products()[:2]
    assert len(products) == 2
    for product in products:
        inventory_service.register_movement(
            InventoryMovementCreateDTO(
                product_id=product.id,
                movement_type=MovementType.ENTRY_PRODUCTION,
                quantity=Decimal("10.000"),
                unit=product.default_unit,
            )
        )

    request = SaleCreateDTO(
        buyer_id=buyer.id,
        sale_date=date.today(),
        items=[
            SaleItemCreateDTO(
                product_id=p.id, quantity=Decimal("2.000"),
                unit=p.default_unit, unit_price=Decimal("10.00"),
            ) for p in products
        ],
    )
    before = _committed_snapshot(clean_environment)
    original_add = inventory_service.inventory_repo.add_movement
    calls = 0

    def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("Falha simulada na segunda baixa")
        return original_add(*args, **kwargs)

    with patch.object(inventory_service.inventory_repo, "add_movement", side_effect=fail_second):
        with pytest.raises(RuntimeError, match="segunda baixa"):
            sale_service.create_sale(request)

    assert calls == 2
    assert _committed_snapshot(clean_environment) == before
    for product in products:
        assert inventory_service.get_product_balance(product.id).balance == Decimal("10.000")


def test_rollback_on_outbox_event_failure(clean_environment):
    """Falha depois de gerar um evento causal tambem deve fazer rollback total."""
    sale_service, inventory_service, buyer, product = _sale_setup_with_product()
    before = _committed_snapshot(clean_environment)
    original_complete = sale_service.sale_repo.complete_sync_mutation
    calls = 0

    def fail_after_event(*args, **kwargs):
        nonlocal calls
        result = original_complete(*args, **kwargs)
        calls += 1
        if calls == 2:
            raise RuntimeError("Falha simulada na geracao da outbox")
        return result

    with patch.object(sale_service.sale_repo, "complete_sync_mutation", side_effect=fail_after_event):
        with pytest.raises(RuntimeError, match="geracao da outbox"):
            sale_service.create_sale(_sale_request(buyer, product))

    assert calls == 2
    assert _committed_snapshot(clean_environment) == before
    assert inventory_service.get_product_balance(product.id).balance == Decimal("20.000")


def test_concurrent_cancellations_single_reversal(clean_environment):
    """Cancelamentos concorrentes disputam um unico writer lock e estornam uma vez."""
    sale_service, inventory_service, buyer, product = _sale_setup_with_product()
    sale = sale_service.create_sale(_sale_request(buyer, product, payment_status=PaymentStatus.PENDING))
    assert inventory_service.get_product_balance(product.id).balance == Decimal("17.000")
    before = _committed_snapshot(clean_environment)
    current_user = SessionContext.get_current_user()
    results = []
    errors = []

    def cancel():
        SessionContext.set_current_user(current_user)
        try:
            results.append(sale_service.cancel_sale(sale.id))
        except Exception as exc:
            errors.append(exc)
        finally:
            SessionContext.clear()

    thread_a = threading.Thread(target=cancel)
    thread_b = threading.Thread(target=cancel)
    with _force_writer_contention():
        thread_a.start()
        thread_b.start()
        thread_a.join(timeout=15)
        thread_b.join(timeout=15)
    assert not thread_a.is_alive() and not thread_b.is_alive()
    assert len(results) == 1
    assert len(errors) == 1 and isinstance(errors[0], ValidationError)
    assert inventory_service.get_product_balance(product.id).balance == Decimal("20.000")
    with closing(sqlite3.connect(str(clean_environment))) as conn:
        reversals = conn.execute(
            "SELECT COUNT(*) FROM inventory_movements "
            "WHERE reference_type = 'SALE_REVERSAL' AND reference_id = ?",
            (sale.id,),
        ).fetchone()[0]
    assert reversals == 1
    after = _committed_snapshot(clean_environment)
    assert len(after["inventory_movements"]) - len(before["inventory_movements"]) == 1

# Identidade configurada = identidade da ativacao do hub, como no produto (ver identity_helpers).
from tests.integration import identity_helpers  # noqa: E402
from tests.synthetic_products import seed_synthetic_products

configured_identity_follows_hub_activation = identity_helpers.configured_identity_follows_hub_activation
