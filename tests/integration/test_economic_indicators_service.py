# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para EconomicIndicatorsService e conciliação histórica FIN-04."""

import decimal
import os
import tempfile
from collections.abc import Generator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from coopera.application.dtos import EconomicReportSummaryDTO
from coopera.application.economic_indicators_service import EconomicIndicatorsService
from coopera.domain.entities import (
    Buyer,
    Member,
    Product,
    ProductionCost,
    ProductionRecord,
    Sale,
    SaleItem,
)
from coopera.domain.value_objects import (
    AllocationMethod,
    BuyerType,
    CostCategory,
    PaymentMethod,
    PaymentStatus,
    SaleStatus,
)
from coopera.infrastructure.database.models import Base, ProductionCostModel, ProductModel
from coopera.infrastructure.repositories.cost_repo import ProductionCostRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository


def _assert_disposable_test_database(session: Session) -> None:
    r"""Proteção fail-closed (FIN04-08): garante que a base conectada é comprovadamente descartável.

    Permite exclusivamente:
        1. SQLite comprovadamente em memória (:memory:); OU
        2. SQLite cujo caminho real resolvido coincida exatamente com COOPERA_DB_PATH,
           dentro do diretório exclusivo definido por COOPERA_DATA_DIR, o qual deve ter sido
           previamente verificado como subdiretório exclusivo dentro do diretório temporário
           do sistema.

    Rejeita estritamente:
        - Outros dialetos que não SQLite;
        - Caminhos temporários genéricos (ex: SQLite arbitrário em %TEMP%);
        - Bancos permanentes e de aplicação (%LOCALAPPDATA%\Coopera, coopera.db, OneDrive);
        - Caminhos divergentes de COOPERA_DB_PATH;
        - Configurações de isolamento incompletas (COOPERA_DATA_DIR ou COOPERA_DB_PATH ausentes).
    """
    bind = session.get_bind()
    url = str(bind.url)
    dialect_name = getattr(bind.dialect, "name", "")
    database_str = str(bind.url.database or "").strip()
    url_norm = url.replace("\\", "/").lower()

    # 1. Validação estrita do dialeto: apenas SQLite é permitido (R70-02)
    if dialect_name != "sqlite":
        raise RuntimeError(
            f"FAIL-CLOSED: Dialeto não permitido para testes descartáveis ({dialect_name}): {url}"
        )

    # 2. Bloqueios expressos absolutos por assinatura conhecida
    if "onedrive" in url_norm:
        raise RuntimeError(
            f"FAIL-CLOSED: Operação destrutiva bloqueada em diretório sincronizado/OneDrive: {url}"
        )
    if database_str.lower().endswith("coopera.db") or "/coopera.db" in url_norm:
        raise RuntimeError(
            f"FAIL-CLOSED: Operação destrutiva bloqueada contra banco de produção/referência 'coopera.db': {url}"
        )
    if "localappdata/coopera" in url_norm or "appdata/local/coopera" in url_norm:
        raise RuntimeError(
            f"FAIL-CLOSED: Operação destrutiva bloqueada no banco local de aplicação: {url}"
        )

    # 3. Verificação positiva de SQLite em memória (:memory:)
    is_memory = (
        database_str in ("", ":memory:")
        or url_norm.startswith("sqlite:///:memory:")
        or url_norm == "sqlite://"
    )
    if is_memory:
        return

    # 4. Para bancos SQLite em arquivo: exigir configuração completa e restrita ao banco exclusivo
    env_data_dir = os.environ.get("COOPERA_DATA_DIR")
    env_db_path = os.environ.get("COOPERA_DB_PATH")

    if not env_data_dir or not env_db_path:
        raise RuntimeError(
            "FAIL-CLOSED: Configuração de isolamento incompleta. Operações destrutivas em arquivo "
            "exigem COOPERA_DATA_DIR e COOPERA_DB_PATH configurados no ambiente."
        )

    system_temp = Path(tempfile.gettempdir()).resolve()
    resolved_data_dir = Path(env_data_dir).resolve()
    resolved_env_db = Path(env_db_path).resolve()

    # COOPERA_DATA_DIR deve ser um subdiretório exclusivo DENTRO de temp (não a raiz genérica de %TEMP%)
    if not resolved_data_dir.is_relative_to(system_temp) or resolved_data_dir == system_temp:
        raise RuntimeError(
            f"FAIL-CLOSED: COOPERA_DATA_DIR ({resolved_data_dir}) deve ser um subdiretório exclusivo "
            f"dentro do diretório temporário do sistema ({system_temp}), e não a raiz temporária genérica."
        )

    # COOPERA_DB_PATH deve residir dentro do COOPERA_DATA_DIR exclusivo
    if not resolved_env_db.is_relative_to(resolved_data_dir):
        raise RuntimeError(
            f"FAIL-CLOSED: COOPERA_DB_PATH ({resolved_env_db}) deve estar contido em COOPERA_DATA_DIR ({resolved_data_dir})."
        )

    # Caminho real resolvido do banco conectado à sessão
    try:
        resolved_db = Path(database_str).resolve()
    except Exception as err:
        raise RuntimeError(
            f"FAIL-CLOSED: Não foi possível resolver o caminho do banco conectado ({database_str}): {err}"
        ) from err

    # O banco conectado deve coincidir estritamente com COOPERA_DB_PATH
    if resolved_db != resolved_env_db:
        raise RuntimeError(
            f"FAIL-CLOSED: Banco de dados conectado ({resolved_db}) diverge do banco exclusivo da execução ({resolved_env_db}). "
            "Bancos temporários arbitrários ou genéricos são estritamente rejeitados."
        )


@pytest.fixture
def db_session() -> Generator[Session, None, None]:
    """Fornece uma sessão transacional comprovadamente em memória (:memory:) para cada teste de FIN-04."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY);"
            )
        )
        conn.execute(text("INSERT OR REPLACE INTO alembic_version (version_num) VALUES ('007');"))
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = factory()
    yield session
    session.rollback()
    session.close()
    engine.dispose()


def _create_sale(
    sale_repo: SaleRepository,
    buyer_id: str,
    sale_date: date,
    items_data: list[tuple[str, Decimal, Decimal]],  # (product_id, qty, unit_price)
    status: SaleStatus = SaleStatus.CONFIRMED,
) -> Sale:
    """Helper para criar venda com itens em centavos exatos e status customizável."""
    items = []
    total = Decimal("0.00")
    for p_id, qty, unit_price in items_data:
        subtotal = (qty * unit_price).quantize(Decimal("0.01"))
        total += subtotal
        items.append(
            SaleItem(
                product_id=p_id,
                quantity=qty,
                unit="kg",
                unit_price=unit_price,
                subtotal=subtotal,
            )
        )
    sale = Sale(
        buyer_id=buyer_id,
        sale_date=sale_date,
        status=status,
        payment_status=PaymentStatus.PAID,
        payment_method=PaymentMethod.PIX,
        total_amount=total,
    )
    return sale_repo.add_with_items(sale, items)


def _create_buyer(db_session: Session) -> str:
    """Helper para criar comprador de teste."""
    from coopera.infrastructure.repositories.buyer_repo import BuyerRepository

    repo = BuyerRepository(session=db_session)
    buyer = Buyer(name="Comprador Teste", buyer_type=BuyerType.MERCADO)
    saved = repo.add(buyer)
    return saved.id


class TestEconomicIndicatorsServiceFIN04:
    """Bateria de testes de conciliação histórica e invariantes de FIN-04."""

    def test_fin04_a_produto_ativo_e_inativo_com_vendas(self, db_session: Session):
        """FIN04-A: Produto ativo e inativo com vendas no período -> ambos na grade; inativo rotulado."""
        prod_repo = ProductRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        p_act = prod_repo.add(Product(name="Açaí Ativo", is_active=True))
        p_inact = prod_repo.add(Product(name="Cacau Inativo", is_active=False))

        b_id = _create_buyer(db_session)
        _create_sale(sale_repo, b_id, date(2025, 5, 10), [(p_act.id, Decimal("30.000"), Decimal("10.00"))])   # 300.00
        _create_sale(sale_repo, b_id, date(2025, 5, 15), [(p_inact.id, Decimal("20.000"), Decimal("10.00"))]) # 200.00

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        assert len(summary.indicators) == 2
        p_act_dto = next(i for i in summary.indicators if i.product_id == p_act.id)
        p_inact_dto = next(i for i in summary.indicators if i.product_id == p_inact.id)

        assert p_act_dto.is_active is True
        assert p_act_dto.revenue == Decimal("300.00")
        assert p_inact_dto.is_active is False
        assert p_inact_dto.revenue == Decimal("200.00")

        assert summary.represented_revenue == Decimal("500.00")
        assert summary.total_revenue == Decimal("500.00")
        assert summary.soft_deleted_revenue == Decimal("0.00")
        assert summary.orphan_revenue == Decimal("0.00")

    def test_fin04_b_inativo_com_custo_direto_sem_receita(self, db_session: Session):
        """FIN04-B: Inativo com custo direto e sem receita -> presente na grade com is_active=False."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        p_inact = prod_repo.add(Product(name="Madeira Inativa", is_active=False))

        # Custo direto sem vendas
        cost_repo.add(
            ProductionCost(
                cost_date=date(2025, 5, 10),
                category=CostCategory.INPUTS,
                amount=Decimal("80.00"),
                allocation_method=AllocationMethod.DIRECT,
                description="Mudas para produto inativo",
                product_id=p_inact.id,
            )
        )

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        assert len(summary.indicators) == 1
        ind = summary.indicators[0]
        assert ind.product_id == p_inact.id
        assert ind.is_active is False
        assert ind.revenue == Decimal("0.00")
        assert ind.direct_cost == Decimal("80.00")
        # Nada foi vendido: o custo fica à parte, não vira prejuízo (decisão de 23/12/2026).
        assert (ind.gross_margin, ind.unsold_cost) == (Decimal("0.00"), Decimal("80.00"))

        assert summary.total_direct_costs == Decimal("80.00")
        assert (summary.global_margin, summary.unsold_cost) == (Decimal("0.00"), Decimal("80.00"))

    def test_fin04_c_custo_indireto_sem_receita_no_periodo(self, db_session: Session):
        """FIN04-C: Custo indireto sem receita no período -> unallocated_indirect explícito; margem = -custo."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        prod_repo.add(Product(name="Castanha Ativa", is_active=True))

        cost_repo.add(
            ProductionCost(
                cost_date=date(2025, 5, 10),
                category=CostCategory.INDIRECT,
                amount=Decimal("150.00"),
                allocation_method=AllocationMethod.PROPORTIONAL,
                description="Energia elétrica do galpão",
                product_id=None,
            )
        )

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        assert summary.total_revenue == Decimal("0.00")
        assert summary.unallocated_indirect == Decimal("150.00")
        assert summary.represented_allocated_indirect == Decimal("0.00")
        assert summary.total_economic_costs == Decimal("150.00")
        assert summary.global_margin == Decimal("-150.00")
        assert any("não alocado" in note for note in summary.reconciliation_notes)
        assert any(
            "Nota Metodológica: Custo indireto de R$ 150,00 mantido como não alocado devido à ausência de receitas elegíveis no período." in note
            for note in summary.reconciliation_notes
        )
        assert not any("R$ R$" in note for note in summary.reconciliation_notes)

    def test_fin04_d_produto_soft_deleted_com_historico(self, db_session: Session):
        """FIN04-D: Produto soft-deleted com histórico -> valores em soft_deleted_*; não aparece na grade."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        p_act = prod_repo.add(Product(name="Mel Ativo", is_active=True))
        p_del = prod_repo.add(Product(name="Produto Excluído", is_active=True))

        # Soft delete p_del
        p_del.deleted_at = datetime.now(UTC)
        prod_repo.update(p_del)

        b_id = _create_buyer(db_session)
        _create_sale(sale_repo, b_id, date(2025, 5, 10), [(p_act.id, Decimal("75.000"), Decimal("10.00"))])   # 750.00
        _create_sale(sale_repo, b_id, date(2025, 5, 12), [(p_del.id, Decimal("25.000"), Decimal("10.00"))])   # 250.00

        cost_repo.add(
            ProductionCost(
                cost_date=date(2025, 5, 10),
                category=CostCategory.INPUTS,
                amount=Decimal("100.00"),
                allocation_method=AllocationMethod.DIRECT,
                description="Custo P_ACT",
                product_id=p_act.id,
            )
        )
        cost_repo.add(
            ProductionCost(
                cost_date=date(2025, 5, 11),
                category=CostCategory.INPUTS,
                amount=Decimal("50.00"),
                allocation_method=AllocationMethod.DIRECT,
                description="Custo P_DEL",
                product_id=p_del.id,
            )
        )

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        # p_del não deve estar nos indicators
        assert len(summary.indicators) == 1
        assert summary.indicators[0].product_id == p_act.id

        # Segregação de receitas
        assert summary.represented_revenue == Decimal("750.00")
        assert summary.soft_deleted_revenue == Decimal("250.00")
        assert summary.total_revenue == Decimal("1000.00")

        # Segregação de custos diretos
        assert summary.represented_direct_costs == Decimal("100.00")
        assert summary.soft_deleted_direct_costs == Decimal("50.00")
        assert summary.total_direct_costs == Decimal("150.00")
        assert any(
            "Conciliação Histórica: Foram identificados R$ 250,00 em receitas, R$ 50,00 em custos diretos e R$ 0,00 em custos indiretos alocados a produtos excluídos (soft-deleted), segregados sem reativação de catálogo." in note
            for note in summary.reconciliation_notes
        )
        assert not any("R$ R$" in note for note in summary.reconciliation_notes)

    def test_fin04_e_coerencia_inter_apis(self, db_session: Session):
        """FIN04-E: P1 com valores idênticos centavo a centavo em todos os métodos."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        p1 = prod_repo.add(Product(name="P1 Ativo", is_active=True))
        b_id = _create_buyer(db_session)
        _create_sale(sale_repo, b_id, date(2025, 5, 10), [(p1.id, Decimal("10.000"), Decimal("20.00"))]) # 200.00

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))
        all_ind = service.get_all_products_indicators(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))
        p1_ind = service.get_indicators_by_product(p1.id, start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))
        top_ind = service.get_top_products_by_margin(n=1, start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        assert summary.indicators == all_ind
        assert top_ind[0] == all_ind[0]
        assert p1_ind is not None
        assert p1_ind == summary.indicators[0]
        assert p1_ind.revenue == Decimal("200.00")

    def test_fin04_f_soft_deleted_com_rateio_indireto(self, db_session: Session):
        """FIN04-F: Soft-deleted com rateio indireto -> conservação exata em centavos."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        p_act = prod_repo.add(Product(name="P_ACT", is_active=True))
        p_del = prod_repo.add(Product(name="P_DEL", is_active=True))
        p_del.deleted_at = datetime.now(UTC)
        prod_repo.update(p_del)

        b_id = _create_buyer(db_session)
        # Receitas: 600 e 400 (total 1000)
        _create_sale(sale_repo, b_id, date(2025, 5, 10), [(p_act.id, Decimal("60.000"), Decimal("10.00"))])
        _create_sale(sale_repo, b_id, date(2025, 5, 10), [(p_del.id, Decimal("40.000"), Decimal("10.00"))])

        # Custo indireto total 100.00
        cost_repo.add(
            ProductionCost(
                cost_date=date(2025, 5, 10),
                category=CostCategory.INDIRECT,
                amount=Decimal("100.00"),
                allocation_method=AllocationMethod.PROPORTIONAL,
                description="Indireto Geral",
                product_id=None,
            )
        )

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        # 60% para P_ACT, 40% para P_DEL
        assert summary.represented_allocated_indirect == Decimal("60.00")
        assert summary.soft_deleted_allocated_indirect == Decimal("40.00")
        assert summary.unallocated_indirect == Decimal("0.00")
        assert summary.total_allocated_indirect == Decimal("100.00")
        assert (
            summary.represented_allocated_indirect
            + summary.soft_deleted_allocated_indirect
            + summary.unallocated_indirect
            == summary.total_indirect
            == Decimal("100.00")
        )

    def test_fin04_g_catalogo_vazio_read_only_a05(self, db_session: Session):
        """FIN04-G (A05): Catálogo vazio e consulta read-only -> Zero produtos inseridos; zero commits."""
        # Proteção fail-closed antes da operação de limpeza (FIN04-08)
        _assert_disposable_test_database(db_session)
        # Limpa qualquer produto pré-existente
        db_session.query(ProductModel).delete()
        db_session.commit()

        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        assert summary.indicators == []
        assert summary.total_revenue == Decimal("0.00")
        assert summary.total_economic_costs == Decimal("0.00")

        # Verifica que o banco permaneceu rigorosamente com 0 produtos
        count = db_session.execute(select(func.count(ProductModel.id))).scalar_one()
        assert count == 0

    def test_fin04_h_referencia_orfa_e_avisos(self, db_session: Session):
        """FIN04-H: Referência órfã de produto -> segregada em orphan_* com nota de integridade."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        prod_repo.add(Product(name="P_VALIDO", is_active=True))

        p_orph = prod_repo.add(Product(name="P_ORFAO", is_active=True))
        orphan_id = p_orph.id

        b_id = _create_buyer(db_session)
        # Venda para produto que posteriormente tem seu registro removido fisicamente
        _create_sale(sale_repo, b_id, date(2025, 5, 10), [(orphan_id, Decimal("10.000"), Decimal("15.00"))])  # 150.00

        # Custo direto para produto órfão
        cost_repo.add(
            ProductionCost(
                cost_date=date(2025, 5, 10),
                category=CostCategory.INPUTS,
                amount=Decimal("45.00"),
                allocation_method=AllocationMethod.DIRECT,
                description="Custo órfão",
                product_id=orphan_id,
            )
        )
        db_session.commit()

        # FIN04-08: Proteção fail-closed antes de qualquer operação destrutiva
        _assert_disposable_test_database(db_session)
        # Simula orfandade referencial via exclusão física externa
        raw = db_session.get_bind().raw_connection()
        try:
            cur = raw.cursor()
            cur.execute("PRAGMA foreign_keys = OFF;")
            cur.execute("DELETE FROM products WHERE id = ?", (orphan_id,))
            raw.commit()
        finally:
            raw.close()
        db_session.expire_all()

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        assert summary.orphan_revenue == Decimal("150.00")
        assert summary.orphan_direct_costs == Decimal("45.00")
        assert summary.total_revenue == Decimal("150.00")
        assert summary.total_direct_costs == Decimal("45.00")
        assert any("Integridade Referencial" in n for n in summary.reconciliation_notes)
        assert any(
            f"Alerta de Integridade Referencial: Detectados R$ 150,00 em receitas e R$ 45,00 em custos diretos vinculados a referências órfãs de produtos ({orphan_id})." == n
            for n in summary.reconciliation_notes
        )
        assert not any("R$ R$" in n for n in summary.reconciliation_notes)

    def test_fin04_i_invariantes_contabeis_absolutas_centavos(self, db_session: Session):
        """FIN04-I: Todas as 5 invariantes contábeis absolutas são satisfeitas exatamente em centavos."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        # 1. Ativo
        p1 = prod_repo.add(Product(name="P1", is_active=True))
        # 2. Inativo
        p2 = prod_repo.add(Product(name="P2", is_active=False))
        # 3. Soft-deleted
        p3 = prod_repo.add(Product(name="P3", is_active=True))
        p3.deleted_at = datetime.now(UTC)
        prod_repo.update(p3)
        # 4. Órfão
        p_orph = prod_repo.add(Product(name="P_ORPHAN", is_active=True))
        orphan_id = p_orph.id

        b_id = _create_buyer(db_session)
        # Vendas
        _create_sale(sale_repo, b_id, date(2025, 5, 1), [(p1.id, Decimal("10.000"), Decimal("10.00"))])   # 100.00
        _create_sale(sale_repo, b_id, date(2025, 5, 1), [(p2.id, Decimal("5.000"), Decimal("10.00"))])    # 50.00
        _create_sale(sale_repo, b_id, date(2025, 5, 1), [(p3.id, Decimal("8.000"), Decimal("10.00"))])    # 80.00
        _create_sale(sale_repo, b_id, date(2025, 5, 1), [(orphan_id, Decimal("2.000"), Decimal("10.00"))]) # 20.00

        # Custos Diretos
        cost_repo.add(ProductionCost(cost_date=date(2025, 5, 2), category=CostCategory.INPUTS, amount=Decimal("30.00"), allocation_method=AllocationMethod.DIRECT, description="c1", product_id=p1.id))
        cost_repo.add(ProductionCost(cost_date=date(2025, 5, 2), category=CostCategory.INPUTS, amount=Decimal("15.00"), allocation_method=AllocationMethod.DIRECT, description="c2", product_id=p2.id))
        cost_repo.add(ProductionCost(cost_date=date(2025, 5, 2), category=CostCategory.INPUTS, amount=Decimal("25.00"), allocation_method=AllocationMethod.DIRECT, description="c3", product_id=p3.id))
        cost_repo.add(ProductionCost(cost_date=date(2025, 5, 2), category=CostCategory.INPUTS, amount=Decimal("10.00"), allocation_method=AllocationMethod.DIRECT, description="c4", product_id=orphan_id))

        # Custos Indiretos
        cost_repo.add(ProductionCost(cost_date=date(2025, 5, 3), category=CostCategory.INDIRECT, amount=Decimal("60.00"), allocation_method=AllocationMethod.PROPORTIONAL, description="ind", product_id=None))
        db_session.commit()

        # FIN04-08: Proteção fail-closed antes de qualquer operação destrutiva
        _assert_disposable_test_database(db_session)
        # Simula exclusão física do órfão no banco
        raw = db_session.get_bind().raw_connection()
        try:
            cur = raw.cursor()
            cur.execute("PRAGMA foreign_keys = OFF;")
            cur.execute("DELETE FROM products WHERE id = ?", (orphan_id,))
            raw.commit()
        finally:
            raw.close()
        db_session.expire_all()

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        # Invariante 1: Receita global
        assert summary.total_revenue == summary.represented_revenue + summary.soft_deleted_revenue + summary.orphan_revenue
        assert summary.total_revenue == Decimal("250.00")

        # Invariante 2: Custos diretos globais
        assert summary.total_direct_costs == summary.represented_direct_costs + summary.soft_deleted_direct_costs + summary.orphan_direct_costs
        assert summary.total_direct_costs == Decimal("80.00")

        # Invariante 3: Custos indiretos globais
        assert summary.total_indirect == summary.represented_allocated_indirect + summary.soft_deleted_allocated_indirect + summary.unallocated_indirect
        assert summary.total_indirect == Decimal("60.00")

        # Invariante 4: Custo econômico global
        assert summary.total_economic_costs == summary.total_direct_costs + summary.total_indirect
        assert summary.total_economic_costs == Decimal("140.00")

        # Invariante 5: Margem global
        assert summary.global_margin == summary.total_revenue - summary.total_economic_costs
        assert summary.global_margin == Decimal("110.00")

    def test_fin04_j_custo_direto_subcentavos_detectado_a03(self, db_session: Session):
        """FIN04-J (A03): Custo direto com frações de centavo rejeitado com ValueError."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        p = prod_repo.add(Product(name="P_FRAC", is_active=True))

        cost_subcent = ProductionCost(
            cost_date=date(2025, 5, 10),
            category=CostCategory.INPUTS,
            amount=Decimal("100.555"),  # subcentavo!
            allocation_method=AllocationMethod.DIRECT,
            description="Custo com subcentavos",
            product_id=p.id,
        )

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        # Simula registro com subcentavos recuperado pelo repositório
        cost_repo.list_all = lambda **kwargs: [cost_subcent]

        with pytest.raises(ValueError, match="frações de centavo"):
            service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

    def test_fin04_k_receita_negativa_p01(self, db_session: Session):
        """FIN04-K (P01): Receita líquida negativa permanece no global mas não absorve custo indireto."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        p_pos = prod_repo.add(Product(name="P_POS", is_active=True))
        p_neg = prod_repo.add(Product(name="P_NEG", is_active=True))

        b_id = _create_buyer(db_session)
        _create_sale(sale_repo, b_id, date(2025, 5, 10), [(p_pos.id, Decimal("20.000"), Decimal("10.00"))]) # 200.00
        _create_sale(sale_repo, b_id, date(2025, 5, 10), [(p_neg.id, Decimal("5.000"), Decimal("-10.00"))]) # -50.00

        cost_repo.add(
            ProductionCost(
                cost_date=date(2025, 5, 10),
                category=CostCategory.INDIRECT,
                amount=Decimal("100.00"),
                allocation_method=AllocationMethod.PROPORTIONAL,
                description="Indireto",
                product_id=None,
            )
        )

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        # Receita global = 200 - 50 = 150.00
        assert summary.total_revenue == Decimal("150.00")
        assert summary.represented_revenue == Decimal("150.00")

        # P_POS absorve 100% do indireto (100.00), P_NEG absorve 0.00
        pos_dto = next(i for i in summary.indicators if i.product_id == p_pos.id)
        neg_dto = next(i for i in summary.indicators if i.product_id == p_neg.id)

        assert pos_dto.allocated_indirect_cost == Decimal("100.00")
        assert neg_dto.allocated_indirect_cost == Decimal("0.00")
        assert any("P01" in n for n in summary.reconciliation_notes)

    def test_fin04_l_product_repo_get_by_id_compatibilidade_a04(self, db_session: Session):
        """FIN04-L (A04): ProductRepository.get_by_id preserva compatibilidade posicional."""
        repo = ProductRepository(session=db_session)
        p = repo.add(Product(name="Produto Teste A04", is_active=True))

        p_del = repo.add(Product(name="Produto Excluído A04", is_active=True))
        p_del.deleted_at = datetime.now(UTC)
        repo.update(p_del)

        # 1. Chamada posicional única: get_by_id(product_id)
        res1 = repo.get_by_id(p.id)
        assert res1 is not None
        assert res1.id == p.id

        # 2. Chamada posicional dupla: get_by_id(product_id, session)
        res2 = repo.get_by_id(p.id, db_session)
        assert res2 is not None
        assert res2.id == p.id

        # 3. Soft-deleted com include_deleted=False (padrão)
        assert repo.get_by_id(p_del.id) is None
        assert repo.get_by_id(p_del.id, db_session) is None

        # 4. Soft-deleted com include_deleted=True
        res3 = repo.get_by_id(p_del.id, session=db_session, include_deleted=True)
        assert res3 is not None
        assert res3.id == p_del.id

        res4 = repo.get_by_id(p_del.id, include_deleted=True)
        assert res4 is not None
        assert res4.id == p_del.id

    def test_fin04_01_sem_autoflush_com_alteracoes_pendentes(self, db_session: Session):
        """FIN04-01: Apuração econômica não aciona autoflush mesmo com alterações dirty/new pendentes."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        # 1. Cria produto base confirmado
        p = prod_repo.add(Product(name="Produto Base", is_active=True))

        # 2. Deixa alteração pendente (dirty) sem flush
        p.name = "Nome Alterado Mas Nao Flushed"
        db_session.expire_all()

        # Recarrega o model e altera na sessão sem flush
        model_p = db_session.get(ProductModel, p.id)
        assert model_p is not None
        model_p.name = "Nome Pendente Dirty"

        # 3. Adiciona novo model pendente (new) sem flush
        new_unflushed = ProductModel(
            id="prod-unflushed-id",
            name="Produto Nao Flushed",
            default_unit="kg",
            is_active=True,
            version=1,
            sync_status="LOCAL_ONLY",
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        db_session.add(new_unflushed)

        # Monitor de flush
        flush_calls = []

        def on_before_flush(session, flush_context, instances):
            flush_calls.append(True)

        event.listen(db_session, "before_flush", on_before_flush)
        try:
            service = EconomicIndicatorsService(
                cost_repo=cost_repo,
                product_repo=prod_repo,
                production_repo=prod_rec_repo,
                sale_repo=sale_repo,
                member_repo=member_repo,
            )
            # Executa apuração econômica
            summary = service.get_economic_report_summary()
            assert summary is not None

            # Consulta por produto
            ind = service.get_indicators_by_product(p.id)
            assert ind is not None

            # Comprova que NENHUM flush ocorreu durante as consultas
            assert len(flush_calls) == 0, "Ocorreu flush indevido durante apuração econômica!"
            assert new_unflushed in db_session.new, "Objeto pending new foi flushed indevidamente!"
            assert model_p in db_session.dirty, "Objeto pending dirty foi flushed indevidamente!"
        finally:
            event.remove(db_session, "before_flush", on_before_flush)
            db_session.rollback()

    def test_fin04_02_precisao_subcentavos_sqlite_mascaramento_orm(self, tmp_path):
        """FIN04-02: Demonstra mascaramento ORM de subcentavos no SQLite e validação P03-A.

        Testa obrigatoriamente representações físicas REAL e TEXT:
        100.55, 100.550, 100.555, 0.005, 0.00009, 0.00005 e 100.00005.
        """
        # Cria banco SQLite descartável em diretório temporário
        db_file = tmp_path / "subcent_test.db"
        engine = create_engine(f"sqlite:///{db_file}")
        Base.metadata.create_all(engine)

        # 1. Demonstração de mascaramento ORM: inserção direta de subcentavos (100.555)
        with engine.connect() as conn:
            conn.exec_driver_sql(
                "INSERT INTO production_costs (id, cost_date, category, description, amount, allocation_method, version, sync_status, created_at, updated_at) "
                "VALUES ('c_sub', '2026-10-01', 'INPUTS', 'Adubo subcentavo', 100.555, 'DIRECT', 1, 'LOCAL_ONLY', '2026-10-01', '2026-10-01')"
            )
            conn.commit()

        # Leitura bruta via SQL revela valor real 100.555
        with engine.connect() as conn:
            raw_val = conn.exec_driver_sql(
                "SELECT amount, typeof(amount) FROM production_costs WHERE id='c_sub'"
            ).first()
            assert raw_val[0] == 100.555
            assert raw_val[1] == "real"

        # Leitura via SQLAlchemy ORM Numeric(12, 2) mascararia para Decimal('100.56')
        with Session(engine) as session:
            cost_model = session.scalars(
                select(ProductionCostModel).where(ProductionCostModel.id == "c_sub")
            ).first()
            assert cost_model is not None
            assert cost_model.amount == Decimal("100.56")

            # Mas a verificação de precisão física integrada à apuração detecta e rejeita!
            cost_repo = ProductionCostRepository(session=session)
            service = EconomicIndicatorsService(
                cost_repo=cost_repo,
                product_repo=ProductRepository(session=session),
                production_repo=ProductionRepository(session=session),
                sale_repo=SaleRepository(session=session),
                member_repo=MemberRepository(session=session),
            )
            with pytest.raises(ValueError, match=r"Violação de P03-A.*frações de centavo"):
                service.get_economic_report_summary()

        # 2. Bateria adversarial abrangente exigida pela auditoria:
        # Valores: 100.55, 100.550, 100.555, 0.005, 0.00009, 0.00005, 100.00005
        # Em representação REAL e TEXT quando aplicável.
        adversarial_cases = [
            ("r_100.55", 100.55, False, True),
            ("r_100.550", 100.550, False, True),
            ("r_100.555", 100.555, False, False),
            ("r_0.005", 0.005, False, False),
            ("r_0.00009", 0.00009, False, False),
            ("r_0.00005", 0.00005, False, False),
            ("r_100.00005", 100.00005, False, False),
            ("t_100.55", "100.55", True, True),
            ("t_100.550", "100.550", True, True),
            ("t_100.555", "100.555", True, False),
            ("t_0.005", "0.005", True, False),
            ("t_0.00009", "0.00009", True, False),
            ("t_0.00005", "0.00005", True, False),
            ("t_100.00005", "100.00005", True, False),
        ]

        for cid, val, is_text, should_pass in adversarial_cases:
            with engine.connect() as conn:
                conn.exec_driver_sql("DELETE FROM production_costs")
                if is_text:
                    conn.exec_driver_sql(
                        "INSERT INTO production_costs (id, cost_date, category, description, amount, allocation_method, version, sync_status, created_at, updated_at) "
                        f"VALUES ('{cid}', '2026-10-01', 'INPUTS', 'Teste {cid}', '{val}', 'DIRECT', 1, 'LOCAL_ONLY', '2026-10-01', '2026-10-01')"
                    )
                else:
                    conn.exec_driver_sql(
                        "INSERT INTO production_costs (id, cost_date, category, description, amount, allocation_method, version, sync_status, created_at, updated_at) "
                        f"VALUES ('{cid}', '2026-10-01', 'INPUTS', 'Teste {cid}', {val}, 'DIRECT', 1, 'LOCAL_ONLY', '2026-10-01', '2026-10-01')"
                    )
                conn.commit()

            with Session(engine) as session:
                cost_repo = ProductionCostRepository(session=session)
                service = EconomicIndicatorsService(
                    cost_repo=cost_repo,
                    product_repo=ProductRepository(session=session),
                    production_repo=ProductionRepository(session=session),
                    sale_repo=SaleRepository(session=session),
                    member_repo=MemberRepository(session=session),
                )
                if should_pass:
                    summary = service.get_economic_report_summary()
                    assert summary is not None
                else:
                    with pytest.raises(ValueError, match=r"Violação de P03-A.*frações de centavo"):
                        service.get_economic_report_summary()

    def test_fin04_03_reconciliation_notes_na_interface_economic_view(self, db_session: Session):
        """FIN04-03: Exibição visível de reconciliation_notes na EconomicView em modo headless."""
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication

        from coopera.presentation.views.economic_view import EconomicView

        _app = QApplication.instance() or QApplication([])

        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        # Cenário 1: Gera notas (custo indireto sem receita -> unallocated_indirect)
        cost_repo.add(
            ProductionCost(
                cost_date=date(2025, 5, 10),
                category=CostCategory.INDIRECT,
                amount=Decimal("120.00"),
                allocation_method=AllocationMethod.PROPORTIONAL,
                description="Indireto sem receita",
                product_id=None,
            )
        )
        db_session.commit()

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        view = EconomicView(indicators_service=service)
        view.show()
        view.refresh()

        # O banner de notas deve estar visível e preenchido
        assert not view.notes_frame.isHidden()
        assert "Nota Metodológica" in view.notes_content.text()
        assert "R$ 120,00" in view.notes_content.text()
        assert "R$ R$" not in view.notes_content.text()

        # Cenário 2: Adiciona receita elegível -> unallocated vira 0.00 -> sem notas
        p = prod_repo.add(Product(name="P_ATIVO", is_active=True))
        b_id = _create_buyer(db_session)
        _create_sale(sale_repo, b_id, date(2025, 5, 15), [(p.id, Decimal("10.000"), Decimal("50.00"))])
        db_session.commit()

        view.refresh()
        assert view.notes_frame.isHidden()
        assert view.notes_content.text() == ""

    def test_fin04_04_total_indirect_exato_superior_precisao_padrao(self):
        """FIN04-04: total_indirect calcula em centavos inteiros imune ao contexto Decimal."""
        # Valores com 30 dígitos decimais (superando os 28 dígitos da precisão padrão do Python)
        rep = Decimal("1000000000000000000000000000.50")
        soft = Decimal("2000000000000000000000000000.25")
        unalloc = Decimal("3000000000000000000000000000.25")

        summary = EconomicReportSummaryDTO(
            indicators=[],
            total_revenue=Decimal("0.00"),
            represented_revenue=Decimal("0.00"),
            soft_deleted_revenue=Decimal("0.00"),
            orphan_revenue=Decimal("0.00"),
            total_direct_costs=Decimal("0.00"),
            represented_direct_costs=Decimal("0.00"),
            soft_deleted_direct_costs=Decimal("0.00"),
            orphan_direct_costs=Decimal("0.00"),
            total_allocated_indirect=Decimal("0.00"),
            represented_allocated_indirect=rep,
            soft_deleted_allocated_indirect=soft,
            unallocated_indirect=unalloc,
            total_economic_costs=Decimal("0.00"),
            global_margin=Decimal("0.00"),
            global_margin_pct=Decimal("0.00"),
            average_revenue_per_member=Decimal("0.00"),
            reconciliation_notes=[],
        )

        expected = Decimal("6000000000000000000000000001.00")
        assert summary.total_indirect == expected

        # Demonstra imunidade mesmo com precisão do contexto rebaixada (ex: prec = 5)
        with decimal.localcontext() as ctx:
            ctx.prec = 5
            assert summary.total_indirect == expected

    def test_fin04_05_produto_inativo_apenas_producao_fisica_excluido(self, db_session: Session):
        """FIN04-05 (DN-01): Produto inativo com apenas produção física (sem receita/custo) NÃO entra na grade."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        # Membro cooperado
        member = member_repo.add(Member(name="Cooperado Produtor", is_active=True))
        # Produto inativo
        p_inact = prod_repo.add(Product(name="Inativo Apenas Produção", is_active=False))
        # Produto ativo
        p_act = prod_repo.add(Product(name="Ativo Normal", is_active=True))

        # Produção física lançada para o produto inativo no período
        prod_rec_repo.add(
            ProductionRecord(
                member_id=member.id,
                product_id=p_inact.id,
                quantity=Decimal("500.000"),
                production_date=date(2025, 5, 10),
            )
        )

        # Venda para o produto ativo
        b_id = _create_buyer(db_session)
        _create_sale(sale_repo, b_id, date(2025, 5, 10), [(p_act.id, Decimal("10.000"), Decimal("10.00"))])
        db_session.commit()

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        # O produto inativo com apenas produção física não pode constar na grade
        p_ids = [ind.product_id for ind in summary.indicators]
        assert p_inact.id not in p_ids
        assert p_act.id in p_ids

    def test_fin04_06_p01_avisos_receitas_negativas_soft_deleted_e_orfaos(self, db_session: Session):
        """FIN04-06 (P01): Receitas negativas em soft-deleted e órfãos geram notas e não recebem indiretos."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        # 1. Produto ativo com receita positiva
        p_act = prod_repo.add(Product(name="P_ATIVO", is_active=True))

        # 2. Produto soft-deleted com receita negativa
        p_soft = prod_repo.add(Product(name="P_SOFT", is_active=True))
        p_soft.deleted_at = datetime.now(UTC)
        prod_repo.update(p_soft)

        # 3. Produto órfão com receita negativa
        p_orph = prod_repo.add(Product(name="P_ORPH", is_active=True))
        orphan_id = p_orph.id

        b_id = _create_buyer(db_session)
        _create_sale(sale_repo, b_id, date(2025, 5, 10), [(p_act.id, Decimal("20.000"), Decimal("10.00"))])  # +200.00
        _create_sale(sale_repo, b_id, date(2025, 5, 10), [(p_soft.id, Decimal("5.000"), Decimal("-10.00"))])  # -50.00
        _create_sale(sale_repo, b_id, date(2025, 5, 10), [(orphan_id, Decimal("3.000"), Decimal("-10.00"))])  # -30.00

        # Custo indireto a ser rateado
        cost_repo.add(
            ProductionCost(
                cost_date=date(2025, 5, 10),
                category=CostCategory.INDIRECT,
                amount=Decimal("100.00"),
                allocation_method=AllocationMethod.PROPORTIONAL,
                description="Indireto Global",
                product_id=None,
            )
        )
        db_session.commit()

        # Simula orfandade do produto orphan_id
        _assert_disposable_test_database(db_session)
        raw = db_session.get_bind().raw_connection()
        try:
            cur = raw.cursor()
            cur.execute("PRAGMA foreign_keys = OFF;")
            cur.execute("DELETE FROM products WHERE id = ?", (orphan_id,))
            raw.commit()
        finally:
            raw.close()
        db_session.expire_all()

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        # Receita global reconciliada = 200 - 50 - 30 = 120.00
        assert summary.total_revenue == Decimal("120.00")
        assert summary.represented_revenue == Decimal("200.00")
        assert summary.soft_deleted_revenue == Decimal("-50.00")
        assert summary.orphan_revenue == Decimal("-30.00")

        # P_ATIVO absorve 100% dos indiretos (100.00), soft-deleted não absorve nada (0.00)
        assert summary.represented_allocated_indirect == Decimal("100.00")
        assert summary.soft_deleted_allocated_indirect == Decimal("0.00")

        # Verifica notas metodológicas emitidas para soft-deleted e órfãos negativos
        assert any("P01" in n and "soft-deleted" in n for n in summary.reconciliation_notes)
        assert any("P01" in n and "órfãs" in n for n in summary.reconciliation_notes)

    def test_fin04_07_vendas_rascunho_confirmada_cancelada(self, db_session: Session):
        """FIN04-07: Apenas vendas com status CONFIRMED entram na apuração econômica."""
        prod_repo = ProductRepository(session=db_session)
        cost_repo = ProductionCostRepository(session=db_session)
        sale_repo = SaleRepository(session=db_session)
        prod_rec_repo = ProductionRepository(session=db_session)
        member_repo = MemberRepository(session=db_session)

        p = prod_repo.add(Product(name="P Vendas Filtradas", is_active=True))
        b_id = _create_buyer(db_session)

        # Venda 1: RASCUNHO (DRAFT) -> 100.00
        _create_sale(
            sale_repo,
            b_id,
            date(2025, 5, 10),
            [(p.id, Decimal("10.000"), Decimal("10.00"))],
            status=SaleStatus.DRAFT,
        )
        # Venda 2: CONFIRMADA (CONFIRMED) -> 250.00
        _create_sale(
            sale_repo,
            b_id,
            date(2025, 5, 11),
            [(p.id, Decimal("25.000"), Decimal("10.00"))],
            status=SaleStatus.CONFIRMED,
        )
        # Venda 3: CANCELADA (CANCELLED) -> 400.00
        _create_sale(
            sale_repo,
            b_id,
            date(2025, 5, 12),
            [(p.id, Decimal("40.000"), Decimal("10.00"))],
            status=SaleStatus.CANCELLED,
        )
        db_session.commit()

        service = EconomicIndicatorsService(
            cost_repo=cost_repo,
            product_repo=prod_repo,
            production_repo=prod_rec_repo,
            sale_repo=sale_repo,
            member_repo=member_repo,
        )

        summary = service.get_economic_report_summary(start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))

        # Apenas os 250.00 da venda confirmada devem entrar
        assert summary.total_revenue == Decimal("250.00")
        assert summary.represented_revenue == Decimal("250.00")

        ind = next(i for i in summary.indicators if i.product_id == p.id)
        assert ind.revenue == Decimal("250.00")

        # Verifica auxiliares internos
        rev_map = service._build_revenues_by_product(date(2025, 5, 1), date(2025, 5, 31))
        assert rev_map[p.id] == Decimal("250.00")

        qty_sold = service._calc_quantity_sold(p.id, date(2025, 5, 1), date(2025, 5, 31))
        assert qty_sold == Decimal("25.000")

    def test_fin04_08_seguranca_fail_closed_testes_destrutivos(self, monkeypatch):
        """FIN04-08: _assert_disposable_test_database bloqueia estritamente bancos não descartáveis."""
        from unittest.mock import MagicMock

        # 1. Simula URL dentro do OneDrive -> deve explodir RuntimeError
        mock_sess_onedrive = MagicMock()
        mock_sess_onedrive.get_bind.return_value.dialect.name = "sqlite"
        mock_sess_onedrive.get_bind.return_value.url = MagicMock(
            database=r"C:\Users\PerfilSintetico\OneDrive\Documentos\WorkspaceSintetico\test.db",
            __str__=lambda self: r"sqlite:///C:\Users\PerfilSintetico\OneDrive\Documentos\WorkspaceSintetico\test.db",
        )
        with pytest.raises(RuntimeError, match=r"FAIL-CLOSED.*OneDrive"):
            _assert_disposable_test_database(mock_sess_onedrive)

        # 2. Simula URL em %LOCALAPPDATA% / AppData -> deve explodir RuntimeError
        mock_sess_appdata = MagicMock()
        mock_sess_appdata.get_bind.return_value.dialect.name = "sqlite"
        mock_sess_appdata.get_bind.return_value.url = MagicMock(
            database=r"C:\Users\PerfilSintetico\AppData\Local\Coopera\test.db",
            __str__=lambda self: r"sqlite:///C:\Users\PerfilSintetico\AppData\Local\Coopera\test.db",
        )
        with pytest.raises(RuntimeError, match=r"FAIL-CLOSED.*banco local"):
            _assert_disposable_test_database(mock_sess_appdata)

        # 3. Simula banco nomeado coopera.db -> deve explodir RuntimeError
        mock_sess_prod = MagicMock()
        mock_sess_prod.get_bind.return_value.dialect.name = "sqlite"
        mock_sess_prod.get_bind.return_value.url = MagicMock(
            database=r"D:\SafeDir\coopera.db",
            __str__=lambda self: r"sqlite:///D:\SafeDir\coopera.db",
        )
        with pytest.raises(RuntimeError, match=r"FAIL-CLOSED.*coopera.db"):
            _assert_disposable_test_database(mock_sess_prod)

        # 4. Exigência da auditoria: Caminho arbitrário com substring 'temp' no nome
        # (C:\Dados\temp_financeiro\producao.sqlite) -> obrigatoriamente deve ser rejeitado!
        mock_sess_temp_sub = MagicMock()
        mock_sess_temp_sub.get_bind.return_value.dialect.name = "sqlite"
        mock_sess_temp_sub.get_bind.return_value.url = MagicMock(
            database=r"C:\Dados\temp_financeiro\producao.sqlite",
            __str__=lambda self: r"sqlite:///C:\Dados\temp_financeiro\producao.sqlite",
        )
        with pytest.raises(RuntimeError):
            _assert_disposable_test_database(mock_sess_temp_sub)

        # 5. Exigência da auditoria: SQLite arbitrário dentro de %TEMP% que não coincide
        # com o banco exclusivo da execução -> obrigatoriamente deve ser rejeitado!
        system_temp = Path(tempfile.gettempdir()).resolve()
        exclusive_dir = system_temp / "coopera_test_run_guid123"
        exclusive_db = exclusive_dir / "isolated_test.db"
        monkeypatch.setenv("COOPERA_DATA_DIR", str(exclusive_dir))
        monkeypatch.setenv("COOPERA_DB_PATH", str(exclusive_db))

        arbitrary_temp_db = system_temp / "arbitrario_em_temp.sqlite"
        mock_sess_arbitrary = MagicMock()
        mock_sess_arbitrary.get_bind.return_value.dialect.name = "sqlite"
        mock_sess_arbitrary.get_bind.return_value.url = MagicMock(
            database=str(arbitrary_temp_db),
            __str__=lambda self: f"sqlite:///{arbitrary_temp_db}",
        )
        with pytest.raises(RuntimeError, match=r"FAIL-CLOSED.*diverge do banco exclusivo"):
            _assert_disposable_test_database(mock_sess_arbitrary)

        # 6. Dialeto não-SQLite (ex: PostgreSQL) -> deve explodir RuntimeError
        mock_sess_pg = MagicMock()
        mock_sess_pg.get_bind.return_value.dialect.name = "postgresql"
        mock_sess_pg.get_bind.return_value.url = MagicMock(
            database="testdb",
            __str__=lambda self: "postgresql://user:pass@localhost/testdb",
        )
        with pytest.raises(RuntimeError, match=r"FAIL-CLOSED.*Dialeto não permitido"):
            _assert_disposable_test_database(mock_sess_pg)

        # 6b. Exigência R70-02: Rejeição de dialeto divergente inclusive com URL aparentemente SQLite
        mock_sess_fake_sqlite = MagicMock()
        mock_sess_fake_sqlite.get_bind.return_value.dialect.name = "oracle"
        mock_sess_fake_sqlite.get_bind.return_value.url = MagicMock(
            database="fake.db",
            __str__=lambda self: "sqlite:///fake.db",
        )
        with pytest.raises(RuntimeError, match=r"FAIL-CLOSED.*Dialeto não permitido"):
            _assert_disposable_test_database(mock_sess_fake_sqlite)

        # 7. Banco seguro em :memory: -> não deve lançar exceção
        mock_sess_memory = MagicMock()
        mock_sess_memory.get_bind.return_value.dialect.name = "sqlite"
        mock_sess_memory.get_bind.return_value.url = MagicMock(
            database="",
            __str__=lambda self: "sqlite:///:memory:",
        )
        _assert_disposable_test_database(mock_sess_memory)

        # 8. Banco seguro coincidente com COOPERA_DB_PATH em diretório temporário exclusivo -> sucesso
        mock_sess_exclusive = MagicMock()
        mock_sess_exclusive.get_bind.return_value.dialect.name = "sqlite"
        mock_sess_exclusive.get_bind.return_value.url = MagicMock(
            database=str(exclusive_db),
            __str__=lambda self: f"sqlite:///{exclusive_db}",
        )
        _assert_disposable_test_database(mock_sess_exclusive)

    def test_fin04_02_fail_closed_sessao_ausente_ou_invalida(self):
        """FIN04-02: _verify_raw_cost_precision falha fechado com ValueError se sessão for ausente ou inválida."""
        from unittest.mock import MagicMock

        service = EconomicIndicatorsService(
            cost_repo=MagicMock(session=None),
            product_repo=MagicMock(),
            production_repo=MagicMock(),
            sale_repo=MagicMock(),
            member_repo=MagicMock(),
        )
        with pytest.raises(ValueError, match="Falha de integridade: Sessão de banco de dados ausente ou inválida"):
            service._verify_raw_cost_precision(None)

        with pytest.raises(ValueError, match="Falha de integridade: Sessão de banco de dados ausente ou inválida"):
            service._verify_raw_cost_precision(object())
