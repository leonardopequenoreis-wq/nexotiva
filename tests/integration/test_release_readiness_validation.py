# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Validação sintética da prontidão. Regressões abertas devem falhar, sem xfail.

O transporte legado é o arquivo de HEAD 6c18dcc, congelado em fixtures.
Os testes de estações usam bases SQLite independentes, no mesmo processo.
"""

import hashlib
import importlib.util
import json
import sqlite3
import types
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from coopera.application import receiving_service as receiving_module
from coopera.application.dtos import (
    BuyerCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    ProductUpdateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
)
from coopera.application.inventory_service import InventoryService
from coopera.application.member_service import MemberService
from coopera.application.product_service import ProductService
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.receiving_service import ReceivingService
from coopera.application.session_context import SessionContext
from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.batch_export_service import SyncBatchExportService
from coopera.application.sync.inbox_service import SyncInboxService
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.reconciliation_service import SyncReconciliationService
from coopera.config import config
from coopera.domain.exceptions import SyncCausalError, ValidationError
from coopera.domain.value_objects import BuyerType, PaymentStatus
from coopera.infrastructure.database.connection import DatabaseManager, reset_engine_for_testing
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    run_database_migrations,
)
from coopera.infrastructure.database.models import (
    AuditLogModel,
    ReceivingModel,
    SyncEventModel,
    SyncOriginStateModel,
    SyncSequenceCounterModel,
)
from coopera.infrastructure.sync.package_transport import SyncPackageTransport
from tests.integration.test_sync_transport_and_recovery import _setup_paired_channel

LEGACY_REVISION = "009_performance_indexes_and_cpf_uniqueness"


def _id():
    return str(uuid4())


def _proposal(member, origin, product, *, previous=None, amount="10.000"):
    return ReceivingProposalDTO(
        command_id=_id(),
        receipt_id=_id(),
        member_id=member.id,
        origin_id=origin.id,
        product_id=product.id,
        unit=product.default_unit,
        occurred_on=date(2026, 3, 10),
        measurement_mode="DIRECT",
        measured_quantity=Decimal(amount),
        previous_receipt_id=previous,
        notes="Lançamento sintético de data antiga",  # D-07: data fixa antiga exige motivo
    )


def _accept(service, proposal):
    row = service.submit_proposal(proposal)
    return service.confirm(ReceivingDecisionDTO(row.id, _id(), row.version, row.net_quantity))


@pytest.mark.parametrize("history_field", [False, True])
def test_actual_legacy_reader_refuses_encrypted_format_3_without_writing(
    db_session, tmp_path, history_field
):
    """C-09: executa o leitor de transporte anterior, sem substituir sua decisão de versão.

    Desde o Inc 159 (S02, decisão do responsável pelo produto em 12/12/2026, "Criptografar") todo
    pacote sai no formato 3, cifrado; o leitor antigo o recusa pela versão, sem gravar nada.
    """
    from coopera.domain.value_objects import SyncOperation
    from coopera.infrastructure.repositories.sync_repo import SyncEventRepository

    path = Path(__file__).parents[1] / "fixtures" / "package_transport_6c18dcc.py.txt"
    raw = path.read_bytes()
    assert (
        hashlib.sha256(raw).hexdigest()
        == "a6e4b49e7bb07768b16b1ec322e90bea7bf6b03bedb3914352f9adebd044678b"
    )
    legacy = types.ModuleType("legacy_package_transport_6c18dcc")
    exec(compile(raw.decode("utf-8-sig"), str(path), "exec"), legacy.__dict__)
    device = config.sync.device_id
    generation = SyncActivationService(db_session).execute_initial_hub_activation(device)
    sender_keys, receiver_keys = FakeSecureChannelKeyStore(), FakeSecureChannelKeyStore()
    peer = "legacy-reader"
    pairing = _setup_paired_channel(db_session, generation, peer, sender_keys, b"A" * 32, b"B" * 32)
    receiver_keys.store_channel_keys(pairing.channel_key_ref, b"B" * 32, b"A" * 32)
    entity_id = _id()
    payload = {"id": entity_id, "quantity": "2.000", "movement_type": "ENTRY_PRODUCTION"}
    if history_field:
        payload["unit"] = "kg"
    SyncEventRepository(db_session).record_event(
        entity_type="InventoryMovement",
        entity_id=entity_id,
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        raw_payload=payload,
        source_device_id=device,
        sync_generation_id=generation,
    )
    db_session.commit()
    batch = SyncBatchExportService(db_session).export_batch_from_sequence()
    package = tmp_path / "compat.coopera-data"
    SyncPackageTransport(db_session, sender_keys).export_batch_package(
        batch=batch,
        peer_id=peer,
        output_path=package,
    )
    with zipfile.ZipFile(package) as archive:
        assert json.loads(archive.read("manifest.json"))["format_version"] == 3
    before = db_session.connection().connection.driver_connection.total_changes
    reader = legacy.SyncPackageTransport(db_session, receiver_keys)
    with pytest.raises(ValidationError, match="format_version não suportado: 3"):
        reader.import_batch_package(package_path=package, peer_id=peer)
    assert db_session.connection().connection.driver_connection.total_changes == before
    assert (
        SyncPackageTransport(db_session, receiver_keys).import_batch_package(
            package_path=package,
            peer_id=peer,
        )
        == batch
    )


def test_real_009_upgrade_500_movements_regularization_and_sale(temp_db_path):
    """Cria fisicamente 009 via Alembic; não simula a migração apagando colunas novas."""
    from coopera.application.buyer_service import BuyerService
    from coopera.application.sale_service import SaleService

    url = f"sqlite:///{temp_db_path.as_posix()}"
    command.upgrade(get_alembic_config(url), LEGACY_REVISION)
    product_id = _id()
    with sqlite3.connect(temp_db_path) as conn:
        assert "unit" not in {
            row[1] for row in conn.execute("PRAGMA table_info(inventory_movements)")
        }
        conn.execute(
            "INSERT INTO products(id,name,default_unit,created_at,updated_at) VALUES(?,?,?,'2025-01-01','2025-01-01')",
            (product_id, "Produto histórico sintético", "kg"),
        )
        conn.executemany(
            "INSERT INTO inventory_movements(id,product_id,movement_type,quantity,version,sync_status) VALUES(?,?,?,1,1,'LOCAL_ONLY')",
            [(_id(), product_id, "ENTRY_PRODUCTION") for _ in range(499)]
            + [(_id(), product_id, "EXIT_LOSS")],
        )
        original = conn.execute(
            "SELECT id, quantity FROM inventory_movements ORDER BY id"
        ).fetchall()
    assert run_database_migrations(db_url=url) == (LEGACY_REVISION, "024_sale_ledger_sync_metadata")
    engine = reset_engine_for_testing(url)
    try:
        with sqlite3.connect(temp_db_path) as conn:
            assert (
                conn.execute("SELECT id,quantity FROM inventory_movements ORDER BY id").fetchall()
                == original
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM inventory_movements WHERE unit IS NULL"
                ).fetchone()[0]
                == 500
            )
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        inventory = InventoryService()
        buyer = BuyerService().create_buyer(
            BuyerCreateDTO(name="Comprador sintético", buyer_type=BuyerType.MERCADO)
        )
        sale = SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            payment_status=PaymentStatus.PAID,
            items=[
                SaleItemCreateDTO(
                    product_id=product_id,
                    quantity=Decimal("1.000"),
                    unit="kg",
                    unit_price=Decimal("10.00"),
                )
            ],
        )
        with pytest.raises(ValidationError, match="unidade"):
            SaleService().create_sale(sale)
        assert (
            inventory.regularize_legacy_units_for_product(
                product_id, "kg", "Livro sintético 2025", expected_count=500
            )
            == 500
        )
        assert inventory.get_product_balance(product_id).balance == Decimal("498.000")
        sold = SaleService().create_sale(sale)
        assert sold.id
        assert inventory.get_product_balance(product_id).balance == Decimal("497.000")
        with Session(engine) as session:
            logs = session.scalars(
                select(AuditLogModel).where(
                    AuditLogModel.details_json.like("%regularization_batch%")
                )
            ).all()
            assert len(logs) == 500
            assert len({json.loads(log.details_json)["regularization_batch"] for log in logs}) == 1
    finally:
        DatabaseManager.disconnect()


def test_custody_export_keeps_distinct_product_ids_after_name_reuse(test_engine, tmp_path):
    from openpyxl import load_workbook

    member = MemberService().create_member(MemberCreateDTO(name="Cooperada sintética"))
    products = ProductService()
    first = products.create_product(ProductCreateDTO(name="Castanha original", default_unit="kg"))
    service = ReceivingService()
    origin = service.create_origin(member.id, "Origem sintética")
    _accept(service, _proposal(member, origin, first))
    products.update_product(
        ProductUpdateDTO(id=first.id, name="Castanha selecionada", default_unit="kg")
    )
    second = products.create_product(ProductCreateDTO(name="Castanha original", default_unit="kg"))
    _accept(service, _proposal(member, origin, second, amount="20.000"))
    positions = service.custody_position()
    assert {p.product_id: p.quantity for p in positions} == {
        first.id: Decimal("10.000"),
        second.id: Decimal("20.000"),
    }
    output = service.export_custody_position(tmp_path / "identidade.xlsx")
    workbook = load_workbook(output)
    try:
        rows = list(workbook["Por produto"].iter_rows(min_row=3, values_only=True))
        quantities = sorted(Decimal(str(row[3])) for row in rows)
        assert quantities == [Decimal("10.000"), Decimal("20.000")], (
            f"Produtos distintos fundidos no XLSX: {rows!r}"
        )
    finally:
        workbook.close()


@pytest.mark.parametrize("accept_before_sync", [True, False])
def test_two_independent_stations_cannot_double_custody_for_same_correction(
    db_session, temp_db_path, tmp_path, monkeypatch, accept_before_sync
):
    """A/B produzem eventos pelo serviço real em bases distintas; C concilia ambos."""
    member = MemberService().create_member(MemberCreateDTO(name="Cooperada sintética"))
    product = ProductService().create_product(
        ProductCreateDTO(name="Produção sintética", default_unit="kg")
    )
    service = ReceivingService()
    origin = service.create_origin(member.id, "Origem sintética")
    pending = service.submit_proposal(_proposal(member, origin, product))
    refused = service.reject(pending.id, _id(), pending.version, "Refazer medição")
    generation = SyncActivationService(db_session).execute_initial_hub_activation(
        config.sync.device_id
    )
    engines = []
    batches = []
    try:
        for name in ("A", "B"):
            path = tmp_path / f"station_{name}.sqlite"
            with sqlite3.connect(temp_db_path) as source, sqlite3.connect(path) as target:
                source.backup(target)
            source.close()
            target.close()
            engine = create_engine(f"sqlite:///{path.as_posix()}")
            engines.append(engine)
            device = _id()
            now = datetime.now(UTC)
            with Session(engine) as session:
                session.add(
                    SyncSequenceCounterModel(
                        sync_generation_id=generation,
                        origin_device_id=device,
                        last_sequence=0,
                        updated_at_utc=now,
                    )
                )
                session.add(
                    SyncOriginStateModel(
                        sync_generation_id=generation,
                        origin_device_id=device,
                        status="ACTIVE",
                        baseline_frontier_sequence=0,
                        last_applied_contiguous_sequence=0,
                        custody_contiguous_sequence=0,
                        highest_seen_sequence=0,
                        updated_at_utc=now,
                    )
                )
                session.commit()
            with monkeypatch.context() as patch:
                patch.setattr(
                    receiving_module,
                    "get_session_factory",
                    lambda engine=engine: sessionmaker(engine),
                )
                patch.setenv("COOPERA_DEVICE_ID", device)
                assert config.sync.device_id == device
                proposal = _proposal(member, origin, product, previous=refused.id)
                if accept_before_sync:
                    _accept(ReceivingService(), proposal)
                else:
                    ReceivingService().submit_proposal(proposal)
                with Session(engine) as session:
                    batch = SyncBatchExportService(session).export_batch_from_sequence(
                        origin_device_id=device
                    )
                    assert len(batch.events) == (3 if accept_before_sync else 1)
                    assert [event.sequence for event in batch.events] == (
                        [1, 2, 3] if accept_before_sync else [1]
                    )
                    assert {event.origin_device_id for event in batch.events} == {device}
                    assert {
                        event.payload["previous_receipt_id"]
                        for event in batch.events
                        if event.entity_type == "Receiving"
                    } == {refused.id}
                    batches.append(batch)
        assert batches[0].origin_device_id != batches[1].origin_device_id
        assert batches[0].events[0].entity_id != batches[1].events[0].entity_id
        assert (
            batches[0].events[0].payload["proposal_command_id"]
            != batches[1].events[0].payload["proposal_command_id"]
        )

        def apply_batch(batch):
            SyncInboxService(db_session).ingest_batch(batch)
            summary = SyncReconciliationService(db_session).reconcile_origin_stream(
                batch.origin_device_id
            )
            assert summary.rejected_count == 0
            assert summary.applied_count + summary.conflict_count == len(batch.events)

        apply_batch(batches[0])
        from coopera.infrastructure.repositories.receiving_repo import ReceivingRepository

        original_conflicts = ReceivingRepository.correction_conflicts

        def commit_between_reads(repo):
            conflicts = original_conflicts(repo)
            apply_batch(batches[1])
            return conflicts

        with monkeypatch.context() as patch:
            patch.setattr(ReceivingRepository, "correction_conflicts", commit_between_reads)
            snapshot = service.custody_position()
        assert sum((p.quantity for p in snapshot), Decimal("0.000")) == (
            Decimal("10.000") if accept_before_sync else Decimal("0.000")
        ), (
            "A posição deve representar a fotografia anterior ao commit remoto, sem misturar flags antigos e lotes novos"
        )
        db_session.expire_all()
        corrections = db_session.scalars(
            select(ReceivingModel).where(ReceivingModel.previous_receipt_id == refused.id)
        ).all()
        assert corrections
        quantity = sum((p.quantity for p in service.custody_position()), Decimal("0.000"))
        if quantity == 0 and accept_before_sync:
            assert any(p.conflicts for p in service.custody_position()), (
                "Exclusão do saldo exige conciliação identificável"
            )
        assert quantity == Decimal("0.000"), (
            f"Correção duplicada: {len(corrections)} recebimentos somam {quantity} kg"
        )
        first = service.get(batches[0].events[0].entity_id)
        second = service.get(batches[1].events[0].entity_id)
        assert first.has_correction_conflict and second.has_correction_conflict
        if accept_before_sync:
            recorded = [e for e in batches[0].events if e.entity_type == "Receiving"][-1].payload
            repeated = service.confirm(
                ReceivingDecisionDTO(
                    first.id,
                    recorded["decision_command_id"],
                    recorded["decision_base_version"],
                    first.accepted_quantity,
                    recorded["decision_reason"] or "",
                )
            )
            assert repeated.requires_review and repeated.custody_balance == 0
        from coopera.application.receiving_contracts import serialize_receiving_decision

        assert serialize_receiving_decision(first)["requires_review"]
        with pytest.raises(ValidationError, match="correções concorrentes"):
            service.export_receipt(first.id, tmp_path / "ambiguous.pdf")
        if not accept_before_sync:
            with pytest.raises(ValidationError, match="correções concorrentes"):
                service.confirm(
                    ReceivingDecisionDTO(first.id, _id(), first.version, first.net_quantity)
                )
            service.reject(second.id, _id(), second.version, "Duplicata de apontamento offline")
            accepted = service.confirm(
                ReceivingDecisionDTO(first.id, _id(), first.version, first.net_quantity)
            )
            assert accepted.custody_balance == Decimal("10.000")
            assert not service.get(first.id).requires_review
            return
        device_b = batches[1].origin_device_id
        with monkeypatch.context() as patch:
            patch.setattr(receiving_module, "get_session_factory", lambda: sessionmaker(engines[1]))
            patch.setenv("COOPERA_DEVICE_ID", device_b)
            remote_service = ReceivingService()
            original_b = remote_service.get(second.id)
            remote_service.reverse(
                original_b.id, _id(), original_b.version, "Refazer medição offline"
            )
            with Session(engines[1]) as remote_session:
                compensation = SyncBatchExportService(remote_session).export_batch_from_sequence(
                    since_sequence=3,
                    origin_device_id=device_b,
                )
        SyncInboxService(db_session).ingest_batch(compensation)
        assert (
            SyncReconciliationService(db_session).reconcile_origin_stream(device_b).applied_count
            == 2
        )
        assert service.get(first.id).custody_balance == Decimal("10.000")
        assert not service.get(first.id).requires_review
        with pytest.raises(ValidationError, match="linhagem"):
            service.submit_proposal(_proposal(member, origin, product, previous=second.id))
        # B ainda não conhece A e cria outro ramo; C precisa detectar a mesma raiz.
        with monkeypatch.context() as patch:
            patch.setattr(receiving_module, "get_session_factory", lambda: sessionmaker(engines[1]))
            patch.setenv("COOPERA_DEVICE_ID", device_b)
            descendant = _accept(
                ReceivingService(), _proposal(member, origin, product, previous=second.id)
            )
            with Session(engines[1]) as remote_session:
                branch = SyncBatchExportService(remote_session).export_batch_from_sequence(
                    since_sequence=5,
                    origin_device_id=device_b,
                )
        SyncInboxService(db_session).ingest_batch(branch)
        assert (
            SyncReconciliationService(db_session).reconcile_origin_stream(device_b).applied_count
            == 3
        )
        assert service.get(first.id).custody_balance == 0
        assert service.get(descendant.id).has_correction_conflict
        service.reverse(
            descendant.id, _id(), descendant.version, "Ramo duplicado após coleta offline"
        )
        assert service.get(first.id).custody_balance == Decimal("10.000")
    finally:
        for engine in engines:
            engine.dispose()


def test_restore_active_sync_must_not_reuse_an_already_emitted_causal_slot(
    db_session, backup_service, restore_coordinator, tmp_path
):
    """Uma restauração antiga não pode emitir outro evento com mesma geração/origem/sequence."""
    from coopera.application.auth_service import AuthService

    auth = AuthService()
    auth.bootstrap_first_admin(
        username="qa.restore", full_name="Operadora sintética", password="Senha-Sintetica!2026"
    )
    SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    MemberService().create_member(MemberCreateDTO(name="Antes do backup"))
    backup = backup_service.create_backup(destination_dir=tmp_path)
    receiver_path = tmp_path / "receiver.sqlite"
    with (
        sqlite3.connect(DatabaseManager.get_active_db_path()) as source,
        sqlite3.connect(receiver_path) as target,
    ):
        source.backup(target)
    source.close()
    target.close()
    after_backup = MemberService().create_member(MemberCreateDTO(name="Já enviado ao par"))
    db_session.expire_all()
    emitted = db_session.scalar(
        select(SyncEventModel).where(SyncEventModel.entity_id == after_backup.id)
    )
    original_slot = (emitted.sync_generation_id, emitted.origin_device_id, emitted.sequence)
    original_id = emitted.event_id
    original_batch = SyncBatchExportService(db_session).export_batch_from_sequence(
        since_sequence=emitted.sequence - 1
    )
    receiver = create_engine(f"sqlite:///{receiver_path.as_posix()}")
    try:
        with Session(receiver) as session:
            ack = SyncInboxService(session).ingest_batch(original_batch)
            assert original_id in ack.accepted_event_ids
            summary = SyncReconciliationService(session).reconcile_origin_stream(
                original_batch.origin_device_id
            )
            assert summary.applied_count == 1
    finally:
        receiver.dispose()
    db_session.close()
    auth.user_repo.session.close()
    assert restore_coordinator.restore_backup(backup.file_path).success
    assert not SessionContext.is_authenticated()
    AuthService().login("qa.restore", "Senha-Sintetica!2026")
    assert len(MemberService().list_members()) == 1
    with pytest.raises(SyncCausalError, match="SYNC_RESTORE_RECOVERY_REQUIRED"):
        MemberService().create_member(MemberCreateDTO(name="Depois da restauração"))
    with Session(DatabaseManager.get_engine()) as session:
        events = session.scalars(
            select(SyncEventModel).where(SyncEventModel.protocol_version == 1)
        ).all()
        assert len(events) == 1
        assert all(
            (e.sync_generation_id, e.origin_device_id, e.sequence) != original_slot for e in events
        )
        assert session.scalar(select(ReceivingModel.id)) is None
        with pytest.raises(SyncCausalError, match="SYNC_RESTORE_RECOVERY_REQUIRED"):
            SyncBatchExportService(session).export_batch_from_sequence()
    from coopera.application.backup_service import BackupService

    assert Path(
        BackupService().create_backup(destination_dir=tmp_path / "recovery").file_path
    ).is_file()


def test_runner_digest_detects_changes_in_untracked_file_content(tmp_path, monkeypatch):
    """Reproduz a lacuna de proveniência sem executar Git nem criar repositório."""
    path = Path(__file__).parents[2] / "scripts" / "run_synthetic_tests.py"
    spec = importlib.util.spec_from_file_location("readiness_runner", path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    responses = {
        ("rev-parse", "HEAD"): "a" * 40,
        ("status", "--porcelain", "--untracked-files=all"): "?? feature.py\n",
        ("diff", "HEAD", "--binary"): "",
    }
    monkeypatch.setattr(runner, "_git", lambda repo, *args: responses.get(args, "feature.py\0"))
    feature = tmp_path / "feature.py"
    feature.write_text("value = 1\n", encoding="utf-8")
    before = runner._revision_line(tmp_path, "all")
    feature.write_text("value = 2\n", encoding="utf-8")
    after = runner._revision_line(tmp_path, "all")
    assert before != after, "Hash idêntico para conteúdos diferentes de arquivo novo"


PREVIOUS_REVISIONS_SINCE_007 = [
    "007_sync_v09_foundation",
    "008_auth_session_protection",
    LEGACY_REVISION,
    "010_inventory_history",
    "011_receiving",
    "012_receiving_inventory_bridge",
    "013_financial_titles",
    "014_contributions_and_commercial_modalities",
    "015_custody_auth_reservations_deliveries",
    "016_documents_and_bank_reconciliation",
    "017_contracts_supply_and_collection_points",
    "018_price_fixation_quality_and_profiles",
    "019_contract_links_acceptance_and_origins",
    "020_cooperative_state_and_pairing_method",
    "021_sale_payment_progress",
    "022_sale_payment_ledger",
    "023_sale_payment_reversals",
]


def test_every_revision_since_007_before_head_is_restorable():
    """A03 (Inc 117): cópia feita em qualquer versão desde a 007 pode voltar na versão atual."""
    from alembic.script import ScriptDirectory

    from coopera.infrastructure.backup.validator import RESTORABLE_PREVIOUS_SCHEMAS

    script = ScriptDirectory.from_config(get_alembic_config("sqlite:///:memory:"))
    chain = []
    for rev in script.walk_revisions("base", script.get_current_head()):
        chain.append(rev.revision)
        if rev.revision == "007_sync_v09_foundation":
            break
    previous = set(chain) - {config.schema_version}
    assert previous == set(PREVIOUS_REVISIONS_SINCE_007)
    assert set(RESTORABLE_PREVIOUS_SCHEMAS) == previous


def _real_admin_for_unverified_restore() -> str:
    """S03 (Inc 155): cópia sem assinatura local exige a senha de um operador gravado na base."""
    from coopera.application.dtos import UserCreateDTO
    from coopera.application.session_context import SessionContext
    from coopera.application.user_service import UserService
    from coopera.domain.value_objects import UserRole

    password = "senha-da-restauracao-12345"
    with SessionContext.system_scope():
        user = UserService().create_user(
            UserCreateDTO(
                username="admin.restauracao", full_name="Administrador da restauração",
                password=password, role=UserRole.ADMINISTRADOR, must_change_password=False,
            )
        )
    SessionContext.set_current_user(user)
    return password


@pytest.mark.parametrize("revision", PREVIOUS_REVISIONS_SINCE_007[2:])
def test_restore_previous_schema_keeps_active_generation_and_pending_events(
    db_session,
    backup_service,
    restore_coordinator,
    tmp_path,
    revision,
):
    """Restaura arquivo físico 009–017, migrando só a cópia privada e preservando a origem."""
    from coopera.infrastructure.backup.archive import BackupArchive
    from coopera.infrastructure.backup.validator import BackupValidator

    generation = SyncActivationService(db_session).execute_initial_hub_activation(
        config.sync.device_id
    )
    member = MemberService().create_member(MemberCreateDTO(name="Cooperada no backup legado"))
    event = db_session.scalar(select(SyncEventModel).where(SyncEventModel.entity_id == member.id))
    expected_event = (event.event_id, event.sequence, event.event_fingerprint, event.payload_json)
    backup = backup_service.create_backup(destination_dir=tmp_path)
    metadata, database = BackupArchive.extract_package(backup.file_path, tmp_path / "previous")
    command.downgrade(get_alembic_config(f"sqlite:///{database.as_posix()}"), revision)
    metadata["schema_version"] = revision
    metadata["database"]["sha256"] = BackupValidator.calculate_sha256(database)
    metadata.pop("integrity", None)  # Fixture sintética exige autorização explícita de procedência.
    package = BackupArchive.create_package(database, metadata, tmp_path / "previous.coopera-backup")
    original_hash = BackupValidator.calculate_sha256(package)
    MemberService().create_member(MemberCreateDTO(name="Registro posterior ao backup"))
    operator_password = _real_admin_for_unverified_restore()
    db_session.close()
    inspected, archive_hash = restore_coordinator.inspect_backup_with_digest(package)
    result = restore_coordinator.restore_backup(
        package,
        allow_unverified_origin=True,
        operator_password=operator_password,
        expected_archive_sha256=archive_hash,
        expected_db_sha256=inspected["database"]["sha256"],
    )
    assert result.success
    assert Path(result.safety_snapshot_path).is_file()
    assert not SessionContext.is_authenticated()
    assert BackupValidator.calculate_sha256(package) == original_hash
    with sqlite3.connect(DatabaseManager.get_active_db_path()) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "024_sale_ledger_sync_metadata",
        )
        assert conn.execute("SELECT id FROM members").fetchall() == [(member.id,)]
        assert conn.execute(
            "SELECT current_generation_id FROM sync_dataset_metadata"
        ).fetchone() == (generation,)
        assert conn.execute(
            "SELECT event_id,sequence,event_fingerprint,payload_json FROM sync_events WHERE protocol_version=1"
        ).fetchall() == [expected_event]
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
