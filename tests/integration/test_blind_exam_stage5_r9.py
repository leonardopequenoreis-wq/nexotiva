# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Etapa 5 do exame duplo-cego (24/12/2026): achados leves S-13, S-14, S-16, S-18, S-20, S-22, S-23, S-24, S-26 e S-27.

O S-21 está em ``test_late_station_r9`` e ``test_recovery_disagreement_r9``.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from PySide6.QtWidgets import QInputDialog, QMessageBox
from sqlalchemy import create_engine, inspect, update

from coopera.application.backup_encryption_service import BackupEncryptionService
from coopera.application.dtos import (
    CommercialOperationCreateDTO,
    CommercialOperationDeliveryCreateDTO,
    FinancialTitleCreateDTO,
    PriceFixationCreateDTO,
    ProductionCostCreateDTO,
    ProductionCostUpdateDTO,
    TransactionCreateDTO,
    UserCreateDTO,
    UserDTO,
    UserUpdateDTO,
)
from coopera.application.session_context import SessionContext
from coopera.application.sync.device_recovery_service import DeviceRecoveryService
from coopera.domain.exceptions import (
    CannotDemoteLastAdminError,
    EntityNotFoundError,
    PermissionDeniedError,
    SyncCausalError,
    ValidationError,
)
from coopera.domain.value_objects import (
    AllocationMethod,
    CommercialModality,
    CostCategory,
    PaymentMethod,
    TitleOriginType,
    TitleType,
    TransactionType,
    UserRole,
)
from coopera.infrastructure.database.connection import _is_write_sql_statement, get_session_factory
from coopera.infrastructure.database.migration_service import get_alembic_config
from coopera.infrastructure.database.models import Base, FinancialTransactionModel, ReceivingModel
from coopera.presentation.main_window import MainWindow
from coopera.presentation.views.backup_view import RestoreWorker
from coopera.presentation.views.titles_panel import TitlesPanel
from tests.integration import test_contribution_retention_reversal as retention
from tests.integration.goods import delivered
from tests.integration.test_bank_matching_r6 import _Bank
from tests.integration.test_stage4_sync_r7 import net  # noqa: F401

TODAY = date.today()
D = Decimal


def login(role: UserRole) -> UserDTO:
    user = UserDTO(id=str(uuid4()), username=f"u.{role.value.lower()}", full_name="Operador", role=role)
    SessionContext.set_current_user(user)
    return user


@pytest.fixture
def coop(db_session):
    return _Bank()


# --- S-13: a venda particular escondida responde como a que não existe ----------------------------------------


@pytest.fixture
def operations(coop):
    product = coop.product("Cacau")

    def operation(modality):
        return coop.svcs.commercial_operation_service.record_operation(CommercialOperationCreateDTO(
            command_id=str(uuid4()), modality=modality, operation_date=TODAY, member_id=coop.member,
            buyer_name="Comprador", product_id=product, product_name="Cacau", quantity=D(3), unit="kg",
            gross_amount=D(30),
        )).id

    return operation(CommercialModality.PRIVATE_MEMBER), operation(CommercialModality.MEDIATED_DIRECT), str(uuid4())


def refusal(action) -> tuple[type, str]:
    with pytest.raises((EntityNotFoundError, ValidationError)) as refused:
        action()
    return type(refused.value), str(refused.value)


@pytest.mark.parametrize("kind", ["entrega", "título"])
def test_hidden_private_operation_answers_like_a_missing_one(coop, operations, kind):
    private, mediated, missing = operations

    def attempt(origin):
        if kind == "entrega":
            return coop.svcs.automatic_contribution_service.register_operation_delivery(
                CommercialOperationDeliveryCreateDTO(str(uuid4()), origin, TODAY, D(1), D(1)))
        return coop.svcs.title_service.create_title(FinancialTitleCreateDTO(
            title_type=TitleType.RECEIVABLE, issue_date=TODAY, first_due_date=TODAY, total_amount=D(10),
            origin_type=TitleOriginType.SALE, origin_id=origin, description="Cobrança"))

    assert refusal(lambda: attempt(private))[0] is ValidationError  # o administrador vê o motivo verdadeiro
    login(UserRole.FINANCEIRO)
    assert refusal(lambda: attempt(private)) == refusal(lambda: attempt(missing))
    if kind == "título":
        assert "paga direto" in refusal(lambda: attempt(mediated))[1]
    else:
        assert attempt(mediated).operation_id == mediated


# --- S-14: a chave das cópias só sai para quem faz ou restaura cópias -----------------------------------------


@pytest.mark.parametrize("role", [r for r in UserRole if r is not UserRole.ADMINISTRADOR])
def test_the_backup_key_needs_a_backup_permission(db_session, role):
    service = BackupEncryptionService()
    login(role)
    for ask in (service.active_key, lambda: service.stored_key_for(None), lambda: service.key_for_restore(None, "x")):
        with pytest.raises(PermissionDeniedError):
            ask()


# --- S-16: estorno não paga custo, e o custo não passa para um produto inativo --------------------------------


def _cost(**changes):
    return {"category": CostCategory.INPUTS, "allocation_method": AllocationMethod.DIRECT, "description": "Adubo",
            "amount": D(20), "cost_date": TODAY, **changes}


def test_a_refund_does_not_pay_a_cost(coop):
    product, costs = coop.product("Cacau"), coop.svcs.cost_service
    settlement = coop.receive("77")
    reversal = coop.svcs.title_service.reverse_settlement(settlement.id, command_id=str(uuid4()), reason="Errado")
    paid = coop.cash("50", TransactionType.SAIDA)
    link = {"product_id": product, "financial_transaction_id": reversal.financial_transaction_id}
    with pytest.raises(ValidationError, match="estorno"):
        costs.create_cost(ProductionCostCreateDTO(**_cost(**link)))
    cost = costs.create_cost(ProductionCostCreateDTO(**_cost(product_id=product, financial_transaction_id=paid)))
    with pytest.raises(ValidationError, match="estorno"):
        costs.update_cost(ProductionCostUpdateDTO(id=cost.id, **_cost(**link)), reason="Trocar o pagamento")


def test_a_cost_moves_only_to_an_active_product(coop):
    mine, other, costs = coop.product("Cacau"), coop.product("Açaí"), coop.svcs.cost_service
    cost = costs.create_cost(ProductionCostCreateDTO(**_cost(product_id=mine)))
    for product in (mine, other):
        coop.svcs.product_service.deactivate_product(product)
    with pytest.raises(ValidationError, match=r"Açaí.*inativo"):
        costs.update_cost(ProductionCostUpdateDTO(id=cost.id, **_cost(product_id=other)), reason="Produto trocado")
    with pytest.raises(EntityNotFoundError):
        costs.update_cost(ProductionCostUpdateDTO(id=cost.id, **_cost(product_id=str(uuid4()))), reason="Produto")
    fixed = costs.update_cost(
        ProductionCostUpdateDTO(id=cost.id, **_cost(product_id=mine, amount=D(15))), reason="Valor errado")
    assert (fixed.product_id, fixed.amount) == (mine, D("15.00"))


# --- S-18: um posto não assume a identidade de outro -----------------------------------------------------------


def test_a_station_does_not_take_the_identity_of_another(net, tmp_path):  # noqa: F811
    hub, a, b = net
    a.member("De A")
    a.send(hub)
    hub.send(b)
    for station, others in ((hub, (a, b)), (b, (a, hub))):  # B só conhece A pelo que a Sede repassou
        with station.here():
            service = DeviceRecoveryService(station.session)
            for other in others:
                with pytest.raises((SyncCausalError, ValidationError)):
                    service.recover_existing_device_id(tmp_path / "device_id", other.id)
    assert not (tmp_path / "device_id").exists()


def test_the_identity_of_another_station_is_refused_by_its_own_message(db_session, tmp_path):
    from coopera.application.sync.activation_service import SyncActivationService
    from coopera.domain.value_objects import SyncOriginStreamStatus
    from coopera.infrastructure.database.models import SyncOriginStateModel, utc_now

    mine, other = str(uuid4()), str(uuid4())
    generation = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=mine)
    db_session.add(SyncOriginStateModel(
        sync_generation_id=generation, origin_device_id=other, status=SyncOriginStreamStatus.ACTIVE.value,
        baseline_frontier_sequence=0, last_applied_contiguous_sequence=0, custody_contiguous_sequence=0,
        highest_seen_sequence=0, updated_at_utc=utc_now(),
    ))
    db_session.commit()
    service, file = DeviceRecoveryService(db_session), tmp_path / "device_id"
    with pytest.raises(SyncCausalError, match="não encontrado no histórico local"):
        service.recover_existing_device_id(file, other)
    assert not file.exists()
    assert service.recover_existing_device_id(file, mine) == mine


# --- S-20: fechar a janela depois de sair ----------------------------------------------------------------------


def test_closing_without_a_session_does_not_ask_nor_fail(monkeypatch):
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: asked.append(1) or QMessageBox.StandardButton.No)

    class _Window:
        confirm_close = True

        @staticmethod
        def isVisible():
            return True

    SessionContext.clear()
    assert MainWindow._close_confirmed(_Window()) is True and asked == []


# --- S-22: categoria, preço em branco e unidade ----------------------------------------------------------------


def test_the_category_exists_and_has_the_type_of_the_entry(coop):
    finance = coop.svcs.finance_service
    finance.finance_repo.ensure_default_categories()
    categories = {kind: finance.list_categories(kind)[0].id for kind in TransactionType}
    entry = TransactionCreateDTO(TODAY, "Venda", D(10), TransactionType.ENTRADA)
    for wrong in (categories[TransactionType.SAIDA], str(uuid4())):
        with pytest.raises(ValidationError, match="categoria de entrada"):
            finance.record_transaction(TransactionCreateDTO(
                TODAY, "Venda", D(10), TransactionType.ENTRADA, category_id=wrong))
    saved = finance.record_transaction(TransactionCreateDTO(
        TODAY, "Venda", D(10), TransactionType.ENTRADA, category_id=categories[TransactionType.ENTRADA]))
    with pytest.raises(ValidationError, match="categoria de saída"):
        finance.correct_transaction(saved.id, TransactionCreateDTO(
            TODAY, "Venda", D(10), TransactionType.SAIDA, category_id=categories[TransactionType.ENTRADA]),
            reason="Era saída")

    # Lançado antes da regra, com a categoria do outro tipo: o resto ainda pode ser corrigido.
    old = finance.record_transaction(entry)
    with get_session_factory()() as session:
        session.execute(update(FinancialTransactionModel).where(FinancialTransactionModel.id == old.id).values(
            category_id=categories[TransactionType.SAIDA]))
        session.commit()
    fixed = finance.correct_transaction(old.id, TransactionCreateDTO(
        TODAY, "Venda de cacau", D(12), TransactionType.ENTRADA, category_id=categories[TransactionType.SAIDA]),
        reason="Valor errado")
    assert fixed.amount == D("12.00")


def test_confirming_a_blank_price_is_refused_with_a_message(coop, operations):
    service = coop.svcs.automatic_contribution_service
    delivery = service.register_operation_delivery(
        CommercialOperationDeliveryCreateDTO(str(uuid4()), operations[1], TODAY, D(1), D(1)))
    with pytest.raises(ValidationError, match="Informe o preço"):
        service.confirm_operation_delivery_price(delivery.id, None)
    assert service.confirm_operation_delivery_price(delivery.id, "9,50").unit_price == D("9.50")


def test_the_fixed_price_keeps_the_unit_of_the_delivery(coop):
    product = coop.product("Cacau")
    receiving = delivered(coop.svcs, coop.member, product, 10, TODAY)
    with get_session_factory()() as session:
        assert session.get(ReceivingModel, receiving).unit == "kg"
    fixation = coop.svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(
        command_id=str(uuid4()), member_id=coop.member, product_id=product, fixation_date=TODAY,
        fixed_quantity=D(10), unit_price=D(8), unit="saca", receiving_id=receiving,
    ))
    assert (fixation.unit, fixation.gross_amount) == ("kg", D("80.00"))


# --- S-23: a função do administrador já inativo ----------------------------------------------------------------


def test_an_inactive_administrator_can_change_role(auth_service, user_service):
    auth_service.bootstrap_first_admin(full_name="Admin", username="admin.um", password="Sintetica#2026x")
    auth_service.login(username="admin.um", password="Sintetica#2026x")
    retired = user_service.create_user(UserCreateDTO(
        username="admin.dois", full_name="Outro", password="Sintetica#2026y", role=UserRole.ADMINISTRADOR))
    user_service.deactivate_user(retired.id)
    changed = user_service.update_user(UserUpdateDTO(retired.id, "Outro", UserRole.CONSULTA, is_active=False))
    assert changed.role is UserRole.CONSULTA
    me = SessionContext.get_current_user()
    with pytest.raises(CannotDemoteLastAdminError):
        user_service.update_user(UserUpdateDTO(me.id, me.full_name, UserRole.CONSULTA))


# --- S-24: a retenção não esconde a baixa que veio antes --------------------------------------------------------


def test_reversing_the_last_payment_skips_the_retention(db_session, monkeypatch):
    from coopera.application.dtos import FinancialTitleSettlementCreateDTO

    svcs, member, product = retention._setup()
    title = retention._payable(svcs, member, product)
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **_k: told.append(args[2]))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **_k: told.append("ERRO " + args[2]))
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("Pago errado", True))
    panel = TitlesPanel(svcs.title_service, svcs.member_service, contribution_service=svcs.contribution_service)
    monkeypatch.setattr(panel, "_get_selected_title", lambda: svcs.title_service.get_title(title.id))

    paid = svcs.title_service.settle_title(FinancialTitleSettlementCreateDTO(
        title_id=title.id, command_id=str(uuid4()), settlement_date=retention.DAY, amount=D(500),
        payment_method=PaymentMethod.PIX))
    retention._retain(svcs, retention._assess(svcs, member), title)
    panel.reverse_last_settlement()
    reversals = [s.reversed_settlement_id for s in svcs.title_service.list_settlements(title.id) if s.is_reversal]
    assert reversals == [paid.id] and told == []

    panel.reverse_last_settlement()
    assert len(told) == 1 and "Estornar Retenção" in told[0] and not told[0].startswith("ERRO")


# --- S-26: a senha e a frase não ficam na tela depois da restauração -------------------------------------------


@pytest.mark.parametrize("outcome", [None, ValidationError("cópia ruim"), RuntimeError("disco")])
def test_the_restore_task_forgets_the_secrets(outcome):
    seen = []

    class _Coordinator:
        def restore_backup(self, *_args, operator_password, recovery_phrase, **_kwargs):
            seen.append((operator_password, recovery_phrase))
            if outcome is not None:
                raise outcome

    worker = RestoreWorker(
        _Coordinator(), Path("x.coopera-backup"), user=login(UserRole.ADMINISTRADOR), operator_password="valor-um",
        recovery_phrase="valor-dois",
    )
    worker.run()
    assert seen == [("valor-um", "valor-dois")]
    assert "valor-" not in repr(vars(worker))


# --- S-27: o modelo e o banco instalado, e as instruções que escrevem -------------------------------------------


def test_the_models_require_what_the_installed_database_requires(tmp_path):
    url = "sqlite:///" + (tmp_path / "instalado.db").as_posix()
    command.upgrade(get_alembic_config(url), "head")
    engine = create_engine(url)
    installed = inspect(engine)
    differences = []
    for table in Base.metadata.sorted_tables:
        columns = {column["name"]: column for column in installed.get_columns(table.name)}
        assert set(columns) == {column.name for column in table.columns}, table.name
        differences += [
            f"{table.name}.{column.name}" for column in table.columns
            if not column.primary_key and column.nullable != columns[column.name]["nullable"]
        ]
    engine.dispose()
    assert differences == []


@pytest.mark.parametrize(("statement", "writes"), [
    ("ANALYZE", True), ("REINDEX members", True), ("DETACH DATABASE outra", True),
    ("BEGIN/**/IMMEDIATE", True), ("BEGIN -- agora\n EXCLUSIVE", True), ("BEGIN /* a */ /* b */ IMMEDIATE", True),
    ("PRAGMA/* x */user_version = 3", True), ("begin immediate", True),
    ("BEGIN", False), ("BEGIN DEFERRED", False), ("PRAGMA user_version", False), ("SELECT 'ANALYZE'", False),
    ("SELECT 1 -- REINDEX", False),
])
def test_every_statement_that_writes_waits_for_the_maintenance(statement, writes):
    assert _is_write_sql_statement(statement) is writes


def test_the_statement_check_stays_fast_on_hostile_text():
    from time import perf_counter

    start = perf_counter()
    for text in ("BEGIN" + "/**/" * 20_000 + "x", "BEGIN" + " " * 50_000 + "x", "PRAGMA" + "--\n" * 20_000 + "x"):
        assert not _is_write_sql_statement(text)
    assert perf_counter() - start < 2
