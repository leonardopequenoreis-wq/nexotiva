# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Script para povoamento opcional com dados sintéticos de demonstração do COOPERA."""

import random
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

# Adiciona src ao sys.path
root_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root_dir / "src"))
sys.path.insert(0, str(root_dir))  # catálogo sintético em tests/ (A10)

from coopera.domain.entities import (
    Buyer,
    FinancialTransaction,
    InventoryMovement,
    Member,
    ProductionRecord,
)
from coopera.domain.value_objects import (
    BuyerType,
    MovementType,
    PaymentMethod,
    TransactionType,
)
from coopera.infrastructure.database.connection import init_db
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.cooperative_repo import CooperativeRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from tests.synthetic_products import seed_synthetic_products

DEMO_COMMUNITIES = [
    "Comunidade Norte",
    "Comunidade Sul",
    "Comunidade Leste",
    "Comunidade Oeste",
    "Comunidade Vale Verde",
]

DEMO_MEMBER_COUNT = 15


def seed_database() -> None:
    """Executa o povoamento com dados 100% sintéticos para demonstração e avaliação local."""
    print("Inicializando banco de dados...")
    init_db()

    coop_repo = CooperativeRepository()
    coop = coop_repo.get_current()
    print(f"Cooperativa ativa: {coop.trade_name} ({coop.legal_name})")

    member_repo = MemberRepository()
    current_count = member_repo.count_total()
    if current_count >= DEMO_MEMBER_COUNT:
        print(f"Banco já possui {current_count} cooperados cadastrados. Ignorando povoamento de demonstração.")
    else:
        print(f"Povoando {DEMO_MEMBER_COUNT} cooperados sintéticos de demonstração...")
        random.seed(42)
        base_date = date(2024, 1, 15)

        for i in range(1, DEMO_MEMBER_COUNT + 1):
            codigo = f"DEMO-{i:03d}"
            comunidade = DEMO_COMMUNITIES[i % len(DEMO_COMMUNITIES)]
            adm_date = base_date + timedelta(days=(i * 15))
            is_active = i <= (DEMO_MEMBER_COUNT - 2)
            cpf = f"{i:03d}.{random.randint(100, 999):03d}.{random.randint(100, 999):03d}-00"  # noqa: S311 - dados fictícios de demonstração

            member = Member(
                internal_code=codigo,
                name=f"Cooperado Exemplo {i:02d}",
                cpf=cpf,
                phone=f"(00) 90000-{i:04d}",
                community=comunidade,
                address=f"Lote Rural {i:02d}, {comunidade}",
                admission_date=adm_date,
                is_active=is_active,
                notes="Registro sintético de demonstração.",
            )
            member_repo.add(member)

        print(
            f"Sucesso: {member_repo.count_active()} cooperados ativos de um total de "
            f"{member_repo.count_total()} cadastrados."
        )

    fin_repo = FinanceRepository()
    fin_repo.ensure_default_categories()
    categories = fin_repo.list_categories()
    members = member_repo.list_all(include_inactive=False)

    today = date.today()
    existing_txs = fin_repo.list_transactions(start_date=date(today.year, today.month, 1))
    if len(existing_txs) == 0 and members:
        print("Registrando movimentações financeiras de exemplo para o mês corrente...")
        cat_venda = next((c for c in categories if "Venda" in c.name), categories[0])
        cat_insumos = next((c for c in categories if "Insumos" in c.name), categories[1])
        cat_transporte = next((c for c in categories if "Transporte" in c.name), categories[2])

        fin_repo.add_transaction(
            FinancialTransaction(
                transaction_date=today - timedelta(days=2),
                description="Comercialização coletiva de lote agroextrativista (demo)",
                amount=Decimal("7200.00"),
                transaction_type=TransactionType.ENTRADA,
                category_id=cat_venda.id,
                member_id=members[0].id,
                payment_method=PaymentMethod.PIX,
                notes="Lançamento sintético de demonstração.",
            )
        )
        fin_repo.add_transaction(
            FinancialTransaction(
                transaction_date=today - timedelta(days=4),
                description="Frete e transporte de produção até o entreposto (demo)",
                amount=Decimal("1850.00"),
                transaction_type=TransactionType.SAIDA,
                category_id=cat_transporte.id,
                payment_method=PaymentMethod.PIX,
            )
        )
        fin_repo.add_transaction(
            FinancialTransaction(
                transaction_date=today - timedelta(days=1),
                description="Aquisição conjunta de embalagens e insumos (demo)",
                amount=Decimal("2340.50"),
                transaction_type=TransactionType.SAIDA,
                category_id=cat_insumos.id,
                payment_method=PaymentMethod.BOLETO,
            )
        )

    prod_repo = ProductRepository(session=member_repo.session)
    seed_synthetic_products(prod_repo)
    products = prod_repo.list_all(include_inactive=False)

    production_repo = ProductionRepository(session=member_repo.session)
    existing_prods = production_repo.list_records(start_date=date(today.year, today.month, 1))
    if members and products and len(existing_prods) == 0:
        for i, prod in enumerate(products[:4]):
            qty = Decimal("50.000") + Decimal(i * 15)
            price = Decimal("25.00") + Decimal(i * 5)
            rec = ProductionRecord(
                production_date=today - timedelta(days=i + 1),
                member_id=members[i % len(members)].id,
                product_id=prod.id,
                quantity=qty,
                unit=prod.default_unit,
                lot_or_location=f"DEMO-{today.year}-{i + 1:03d}",
                unit_price=price,
                total_value=(qty * price).quantize(Decimal("0.01")),
                notes="Entrega sintética de demonstração.",
            )
            production_repo.add(rec)

            inv_repo = InventoryRepository(session=member_repo.session)
            inv_repo.add_movement(
                InventoryMovement(
                    product_id=prod.id,
                    movement_type=MovementType.ENTRY_PRODUCTION,
                    quantity=qty,
                    unit=prod.default_unit,
                    unit_cost=price,
                    total_cost=(qty * price).quantize(Decimal("0.01")),
                    reference_type="ProductionRecord",
                    reference_id=rec.id,
                    notes="Entrada automática de demonstração.",
                )
            )

    buyer_repo = BuyerRepository(session=member_repo.session)
    if len(buyer_repo.list_all(include_inactive=True)) == 0:
        buyer_repo.add(
            Buyer(
                name="Comprador Institucional Exemplo",
                buyer_type=BuyerType.INSTITUCIONAL,
                document="00.000.000/0001-00",
                notes="Comprador sintético de demonstração.",
            )
        )
        buyer_repo.add(
            Buyer(
                name="Mercado Regional Exemplo",
                buyer_type=BuyerType.MERCADO,
                document="11.111.111/0001-11",
                notes="Comprador sintético de demonstração.",
            )
        )

    print("Povoamento sintético de demonstração concluído.")


if __name__ == "__main__":
    seed_database()
