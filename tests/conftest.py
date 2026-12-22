# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Configurações e fixtures globais de teste para pytest."""

import sys

sys.audit("coopera.bootstrap.stage", "conftest_entered")

from tests.bootstrap_context import assert_bootstrap_validated_context
from tests.security_guard import assert_disposable_test_environment

# Segunda barreira fail-closed (§ 7.5): confirma contexto validado pelo bootstrap
# pré-pytest e garante isolamento antes de qualquer importação de coopera.*.
_VALIDATED_BOOTSTRAP_SESSION = assert_bootstrap_validated_context()
assert_disposable_test_environment(
    data_dir_override=_VALIDATED_BOOTSTRAP_SESSION.data_dir,
    db_path_override=_VALIDATED_BOOTSTRAP_SESSION.db_path,
    temp_root_override=_VALIDATED_BOOTSTRAP_SESSION.anchor,
)
sys.audit("coopera.bootstrap.stage", "conftest_second_barrier_ok", _VALIDATED_BOOTSTRAP_SESSION.guid)

import gc
import os
import tempfile
from collections.abc import Generator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from coopera.application.audit_service import AuditService
from coopera.application.auth_service import AuthService
from coopera.application.backup_service import BackupService
from coopera.application.buyer_service import BuyerService
from coopera.application.cost_service import CostService
from coopera.application.dashboard_service import DashboardService
from coopera.application.dtos import UserDTO
from coopera.application.economic_indicators_service import EconomicIndicatorsService
from coopera.application.finance_service import FinanceService
from coopera.application.inventory_service import InventoryService
from coopera.application.member_service import MemberService
from coopera.application.product_service import ProductService
from coopera.application.production_service import ProductionService
from coopera.application.report_service import ReportService
from coopera.application.restore_coordinator import RestoreCoordinator
from coopera.application.sale_service import SaleService
from coopera.application.session_context import SessionContext
from coopera.application.user_service import UserService
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.backup.validator import CURRENT_SCHEMA_VERSION
from coopera.infrastructure.database import models  # noqa: F401
from coopera.infrastructure.database.connection import Base, reset_engine_for_testing
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.cooperative_repo import CooperativeRepository
from coopera.infrastructure.repositories.cost_repo import ProductionCostRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository
from coopera.infrastructure.repositories.user_repo import UserRepository


def pytest_configure(config: pytest.Config) -> None:
    """Garante em nível de sessão do pytest que o contexto do bootstrap e o isolamento permanecem válidos."""
    validated = assert_bootstrap_validated_context()
    assert_disposable_test_environment(
        data_dir_override=validated.data_dir,
        db_path_override=validated.db_path,
        temp_root_override=validated.anchor,
    )


@pytest.fixture
def temp_db_path() -> Generator[Path, None, None]:
    """Cria um arquivo temporário de banco de dados SQLite para testes isolados."""
    fd, path_str = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    path = Path(path_str)
    yield path
    if path.exists():
        try:
            path.unlink()
        except PermissionError:
            pass


@pytest.fixture
def test_engine(temp_db_path: Path):
    """Cria uma engine apontando para o banco de teste temporário."""
    url = f"sqlite:///{temp_db_path.as_posix()}"
    engine = reset_engine_for_testing(url)
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY);"))
        conn.execute(text(f"INSERT OR REPLACE INTO alembic_version (version_num) VALUES ('{CURRENT_SCHEMA_VERSION}');"))
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(test_engine) -> Generator[Session, None, None]:
    """Fornece uma sessão transacional limpa para cada teste."""
    factory = sessionmaker(bind=test_engine, autocommit=False, autoflush=False)
    session = factory()
    yield session
    session.rollback()
    session.close()


@pytest.fixture(autouse=True)
def default_authenticated_admin() -> Generator[None, None, None]:
    """Autentica por padrão um Administrador ativo no SessionContext para manter os fluxos autorizados."""
    admin_dto = UserDTO(
        id="test-admin-id",
        username="administrador",
        full_name="Administrador de Testes",
        role=UserRole.ADMINISTRADOR,
        is_active=True,
        must_change_password=False,
    )
    SessionContext.set_current_user(admin_dto)
    yield
    SessionContext.clear()


@pytest.fixture(autouse=True)
def clean_device_id_environment(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Generator[None, None, None]:
    """Garante isolamento de COOPERA_DEVICE_ID em testes de persistência de identidade de dispositivo."""
    if "COOPERA_DEVICE_ID" in os.environ and getattr(request.module, "__name__", "").endswith("test_device_identity"):
        monkeypatch.delenv("COOPERA_DEVICE_ID", raising=False)
    yield


# Uma coleta completa a cada tantos testes; nos demais, só a geração jovem (barata).
_FULL_GC_EVERY = 25
_tests_since_full_gc = 0


@pytest.fixture(scope="session", autouse=True)
def gc_only_on_main_thread() -> Generator[None, None, None]:
    """Desliga a coleta de lixo automática do Python durante a suíte (queda nativa do Qt, 13/12/2026).

    Ligada, a coleta cíclica roda em qualquer thread que aloque memória. Num teste com threads (o
    login concorrente, por exemplo), ela destruía telas de testes anteriores fora da thread da
    interface. Os timers internos dessas telas (layout adiado das tabelas) não se desregistram fora
    da thread do Qt e ficavam apontando para memória liberada: o próximo ``processEvents()`` caía
    com "access violation" quando essa memória já tinha sido reaproveitada. A coleta passa a rodar
    só na thread principal, ao fim de cada teste (``collect_garbage_after_test``).
    """
    was_enabled = gc.isenabled()
    gc.disable()
    yield
    if was_enabled:
        gc.enable()


def _destroy_leftover_windows() -> None:
    """Destrói pelo Qt, em ordem, as janelas soltas que o teste deixou (queda nativa, 20/12/2026).

    Sem isto, telas e janelas de teste só morrem na coleta cíclica do Python, que desfaz o ciclo em
    ordem arbitrária: objetos auxiliares podem morrer antes da tela que ainda os usa, e a memória
    corrompida derrubava o processo bem depois, na criação de uma tela de outro teste (o lugar mudava
    conforme o arranjo da memória). Só entram janelas do sistema (classes ``coopera.*``) e
    ``QWidget``/``QDialog``/``QMainWindow`` simples criados pelos testes; peças internas do Qt (balão
    de dica, lista do autocompletar) ficam com o dono delas.
    """
    qtwidgets = sys.modules.get("PySide6.QtWidgets")
    if qtwidgets is None or qtwidgets.QApplication.instance() is None:
        return
    from PySide6.QtCore import QEvent

    plain = (qtwidgets.QWidget, qtwidgets.QDialog, qtwidgets.QMainWindow)
    leftovers = [
        widget
        for widget in qtwidgets.QApplication.topLevelWidgets()
        if type(widget).__module__.startswith("coopera.") or type(widget) in plain
    ]
    for widget in leftovers:
        widget.hide()
        widget.deleteLater()
    if leftovers:
        qtwidgets.QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture(autouse=True)
def collect_garbage_after_test(gc_only_on_main_thread: None) -> Generator[None, None, None]:
    """Libera, na thread principal, o lixo cíclico do teste (inclusive telas do Qt) ao fim dele."""
    global _tests_since_full_gc
    yield
    _destroy_leftover_windows()
    _tests_since_full_gc += 1
    if _tests_since_full_gc >= _FULL_GC_EVERY:
        _tests_since_full_gc = 0
        gc.collect()
    else:
        gc.collect(0)


@pytest.fixture
def user_repo(db_session: Session) -> UserRepository:
    return UserRepository(session=db_session)


@pytest.fixture
def member_repo(db_session: Session) -> MemberRepository:
    return MemberRepository(session=db_session)


@pytest.fixture
def finance_repo(db_session: Session) -> FinanceRepository:
    repo = FinanceRepository(session=db_session)
    repo.ensure_default_categories()
    return repo


@pytest.fixture
def cooperative_repo(db_session: Session) -> CooperativeRepository:
    return CooperativeRepository(session=db_session)


@pytest.fixture
def audit_repo(db_session: Session) -> AuditRepository:
    return AuditRepository(session=db_session)


@pytest.fixture
def auth_service(user_repo: UserRepository, audit_repo: AuditRepository) -> AuthService:
    return AuthService(user_repo=user_repo, audit_repo=audit_repo)


@pytest.fixture
def user_service(user_repo: UserRepository, audit_repo: AuditRepository) -> UserService:
    return UserService(user_repo=user_repo, audit_repo=audit_repo)


@pytest.fixture
def audit_service(audit_repo: AuditRepository) -> AuditService:
    return AuditService(audit_repo=audit_repo)


@pytest.fixture
def member_service(member_repo: MemberRepository, audit_repo: AuditRepository) -> MemberService:
    return MemberService(member_repo=member_repo, audit_repo=audit_repo)


@pytest.fixture
def finance_service(
    finance_repo: FinanceRepository,
    member_repo: MemberRepository,
    audit_repo: AuditRepository,
) -> FinanceService:
    return FinanceService(finance_repo=finance_repo, member_repo=member_repo, audit_repo=audit_repo)


@pytest.fixture
def product_repo(db_session: Session) -> ProductRepository:
    # Import local: o bootstrap confinado copia uma lista fechada de arquivos de tests/ e só carrega
    # este conftest; a semente sintética (A10) só é lida quando a fixture é usada.
    from tests.synthetic_products import seed_synthetic_products

    repo = ProductRepository(session=db_session)
    seed_synthetic_products(repo)
    return repo


@pytest.fixture
def production_repo(db_session: Session) -> ProductionRepository:
    return ProductionRepository(session=db_session)


@pytest.fixture
def product_service(product_repo: ProductRepository, audit_repo: AuditRepository) -> ProductService:
    return ProductService(product_repo=product_repo, audit_repo=audit_repo)


@pytest.fixture
def production_service(
    production_repo: ProductionRepository,
    member_repo: MemberRepository,
    product_repo: ProductRepository,
    audit_repo: AuditRepository,
) -> ProductionService:
    return ProductionService(
        production_repo=production_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        audit_repo=audit_repo,
    )


@pytest.fixture
def dashboard_service(
    member_repo: MemberRepository,
    finance_repo: FinanceRepository,
    production_repo: ProductionRepository,
) -> DashboardService:
    return DashboardService(
        member_repo=member_repo,
        finance_repo=finance_repo,
        production_repo=production_repo,
    )


@pytest.fixture
def buyer_repo(db_session: Session) -> BuyerRepository:
    return BuyerRepository(session=db_session)


@pytest.fixture
def buyer_service(buyer_repo: BuyerRepository, audit_repo: AuditRepository) -> BuyerService:
    return BuyerService(buyer_repo=buyer_repo, audit_repo=audit_repo)


@pytest.fixture
def inventory_repo(db_session: Session) -> InventoryRepository:
    return InventoryRepository(session=db_session)


@pytest.fixture
def inventory_service(
    inventory_repo: InventoryRepository,
    product_repo: ProductRepository,
    audit_repo: AuditRepository,
) -> InventoryService:
    return InventoryService(
        inventory_repo=inventory_repo,
        product_repo=product_repo,
        audit_repo=audit_repo,
    )


@pytest.fixture
def sale_repo(db_session: Session) -> SaleRepository:
    return SaleRepository(session=db_session)


@pytest.fixture
def sale_service(
    sale_repo: SaleRepository,
    buyer_repo: BuyerRepository,
    product_repo: ProductRepository,
    inventory_repo: InventoryRepository,
    audit_repo: AuditRepository,
) -> SaleService:
    return SaleService(
        sale_repo=sale_repo,
        buyer_repo=buyer_repo,
        product_repo=product_repo,
        inventory_repo=inventory_repo,
        audit_repo=audit_repo,
    )


@pytest.fixture
def cost_repo(db_session: Session) -> ProductionCostRepository:
    return ProductionCostRepository(session=db_session)


@pytest.fixture
def cost_service(
    cost_repo: ProductionCostRepository,
    product_repo: ProductRepository,
    audit_repo: AuditRepository,
) -> CostService:
    return CostService(
        cost_repo=cost_repo,
        product_repo=product_repo,
        audit_repo=audit_repo,
    )


@pytest.fixture
def economic_indicators_service(
    cost_repo: ProductionCostRepository,
    product_repo: ProductRepository,
    production_repo: ProductionRepository,
    sale_repo: SaleRepository,
    member_repo: MemberRepository,
) -> EconomicIndicatorsService:
    return EconomicIndicatorsService(
        cost_repo=cost_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        sale_repo=sale_repo,
        member_repo=member_repo,
    )


@pytest.fixture
def report_service(
    cooperative_repo: CooperativeRepository,
    member_repo: MemberRepository,
    finance_repo: FinanceRepository,
    production_repo: ProductionRepository,
    sale_repo: SaleRepository,
    inventory_repo: InventoryRepository,
    cost_repo: ProductionCostRepository,
    product_repo: ProductRepository,
    buyer_repo: BuyerRepository,
) -> ReportService:
    return ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        finance_repo=finance_repo,
        production_repo=production_repo,
        sale_repo=sale_repo,
        inventory_repo=inventory_repo,
        cost_repo=cost_repo,
        product_repo=product_repo,
        buyer_repo=buyer_repo,
    )


@pytest.fixture
def backup_service(
    audit_repo: AuditRepository,
    cooperative_repo: CooperativeRepository,
    temp_db_path: Path,
) -> BackupService:
    return BackupService(
        audit_repo=audit_repo,
        coop_repo=cooperative_repo,
        db_path=temp_db_path,
    )


@pytest.fixture
def restore_coordinator(
    audit_repo: AuditRepository,
    temp_db_path: Path,
) -> RestoreCoordinator:
    return RestoreCoordinator(
        audit_repo=audit_repo,
        active_db_path=temp_db_path,
    )
