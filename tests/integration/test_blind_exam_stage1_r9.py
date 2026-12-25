# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Etapa 1 do exame duplo-cego (24/12/2026): S-01, S-02, S-03, S-04, S-17 e L-01.

O posto não desfaz o que outra estação liberou ou entregou; a estação nova entra com entrega corrigida; a
Sede restaurada volta a gravar; cópia danificada não conta como em dia; envio que falhou não foi enviado.
"""

from __future__ import annotations

import json
import os
import sqlite3
import zipfile
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QMessageBox
from sqlalchemy import create_engine, delete, event, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from coopera.application import (
    backup_encryption_service,
    backup_service,
    custody_authorization_service,
)
from coopera.application.backup_encryption_service import BackupEncryptionService
from coopera.application.backup_service import BackupService
from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CustodyAuthorizationCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleDeliveryCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.member_service import MemberService
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.management_service import SyncManagementService
from coopera.application.sync.snapshot_links import check_links_at_the_end, require_complete_links
from coopera.config import config
from coopera.domain.exceptions import (
    DeliveredElsewhereError,
    PermissionDeniedError,
    ValidationError,
)
from coopera.domain.value_objects import (
    BuyerType,
    MovementType,
    RejectionDestination,
    SaleDeliveryType,
    SaleStatus,
    UserRole,
)
from coopera.infrastructure.backup import encrypted_file
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.models import (
    AuditLogModel,
    MemberModel,
    ReceivingModel,
    SyncEventModel,
    SyncOriginStateModel,
    SyncPeerStreamCheckpointModel,
)
from coopera.presentation.views import sales_view
from coopera.presentation.views.sales_view import SalesView
from tests.integration import test_spoke_rejoin as rejoin_tests
from tests.integration.test_recovery_no_peers import DECLARATION, _mark_restored
from tests.integration.test_stage4_sync_r7 import Station, net  # noqa: F401 (fixture)

stations = rejoin_tests.stations
quarantine_dir = rejoin_tests.quarantine_dir
PHRASE = "castanha rio canoa farinha açaí terreiro"
TODAY = date.today()


@contextmanager
def _at(station: Station):
    """Os serviços do programa gravando na base desta estação."""
    factory = sessionmaker(bind=station.session.get_bind(), autoflush=False, autocommit=False, expire_on_commit=False)
    station.session.rollback()
    with station.here(), pytest.MonkeyPatch.context() as patch:
        patch.setattr(DatabaseManager, "_session_factory", factory)
        yield build_application_services()
    station.session.expire_all()


# ------------------------------------------------------------------ S-01: liberação de outra estação
def _received(svcs, member_id: str, product_id: str, quantity: int) -> str:
    service = svcs.receiving_service
    origin = service.create_origin(member_id, f"Sítio {uuid4().hex[:6]}").id
    pending = service.submit_proposal(ReceivingProposalDTO(
        str(uuid4()), str(uuid4()), member_id, origin, product_id, "kg", "DIRECT", TODAY,
        measured_quantity=Decimal(quantity),
    ))
    service.confirm(ReceivingDecisionDTO(pending.id, str(uuid4()), pending.version, Decimal(quantity), ""))
    return pending.id


def _release(svcs, member_id: str, product_id: str, quantity: int) -> str:
    return svcs.custody_authorization_service.authorize_release(CustodyAuthorizationCreateDTO(
        command_id=str(uuid4()), member_id=member_id, product_id=product_id, quantity=Decimal(quantity),
        authorization_date=TODAY, document_reference="Termo — teste",
    )).id


def _undo(svcs, receipt: str) -> None:
    service = svcs.receiving_service
    service.reverse(receipt, str(uuid4()), service.get(receipt).version, "erro de lançamento")


@pytest.fixture
def only_the_name(monkeypatch):
    """Liberação como o programa gravava até 25/12/2026: com o nome do cooperado e sem o id."""
    monkeypatch.setattr(
        custody_authorization_service, "release_note",
        lambda document, owner, _owner_id: f"Liberação comercial de custódia ({document}) — {owner}")


@pytest.fixture
def custody(net):  # noqa: F811
    """Maria (40 kg) e João (100 kg) entregam no posto; a Sede libera os 40 kg de Maria."""
    hub, post, _other = net
    with _at(hub) as svcs:
        product = svcs.product_service.create_product(ProductCreateDTO(name="Cacau", default_unit="kg")).id
        joao = svcs.member_service.create_member(MemberCreateDTO(name="João", community="Vila")).id
    hub.send(post)
    with _at(post) as svcs:
        receipt = _received(svcs, hub.shared, product, 40)
        other_receipt = _received(svcs, joao, product, 100)
    post.send(hub)
    with _at(hub) as svcs:
        release = _release(svcs, hub.shared, product, 40)
    hub.send(post)
    return hub, post, product, joao, receipt, other_receipt, release


def _confuse_names(post, maria: str, joao: str, *, both: bool) -> None:
    """``both``: João passa a se chamar Maria. Senão, o nome de Maria que está na liberação não é de ninguém."""
    who, name = (joao, "Maria") if both else (maria, "Outra")
    post.session.execute(update(MemberModel).where(MemberModel.id == who).values(name=name))
    post.session.execute(update(ReceivingModel).where(ReceivingModel.member_id == who).values(member_name=name))
    post.session.commit()


def test_the_post_does_not_undo_a_delivery_released_at_the_hub(custody):
    hub, post, product, joao, receipt, other_receipt, release = custody
    with _at(post) as svcs:
        with pytest.raises(ValidationError, match="revogue a liberação na estação que a registrou"):
            _undo(svcs, receipt)
        # O produto dos outros cooperados continua livre, e a posição mostra a liberação feita na Sede.
        position = {p.member_id: p.quantity for p in svcs.receiving_service.custody_position()}
        assert position.get(joao) == 100 and not position.get(hub.shared)
        assert svcs.receiving_service.custody_differences() == []
        with pytest.raises(ValidationError, match="Saldo em custódia insuficiente"):
            _release(svcs, hub.shared, product, 40)  # os 100 kg em custódia são de João
        _undo(svcs, other_receipt)
    with _at(hub) as svcs:
        svcs.custody_authorization_service.revoke_authorization(release, reason="liberação errada")
    hub.send(post)
    with _at(post) as svcs:
        _undo(svcs, receipt)
        assert svcs.receiving_service.custody_position() == [] or all(
            p.quantity == 0 for p in svcs.receiving_service.custody_position())
        assert svcs.receiving_service.custody_differences() == []


def test_the_release_is_recognized_after_the_member_is_renamed(custody):
    hub, post, _product, _joao, receipt, _other, _release_id = custody
    post.session.execute(update(MemberModel).where(MemberModel.id == hub.shared).values(name="Maria do Rio"))
    post.session.commit()
    with _at(post) as svcs, pytest.raises(ValidationError, match="revogue a liberação na estação"):
        _undo(svcs, receipt)


@pytest.mark.parametrize("both", [True, False])
def test_the_id_in_the_release_tells_whose_it_is(custody, both):
    """O mesmo caso do teste seguinte, com o id: o nome repetido ou desconhecido não deixa mais dúvida."""
    hub, post, product, joao, receipt, _other_receipt, _release_id = custody
    _confuse_names(post, hub.shared, joao, both=both)
    with _at(post) as svcs:
        assert svcs.receiving_service.custody_differences() == []
        with pytest.raises(ValidationError, match="revogue a liberação na estação"):
            _undo(svcs, receipt)
        with pytest.raises(ValidationError, match="Saldo em custódia insuficiente"):
            _release(svcs, hub.shared, product, 1)
        _release(svcs, joao, product, 100)  # os 100 kg são todos de João: nada fica preso pela dúvida
        assert svcs.receiving_service.custody_differences() == []


@pytest.mark.usefixtures("only_the_name")
@pytest.mark.parametrize("both", [True, False])
def test_a_release_without_a_known_owner_stops_whoever_it_may_belong_to(custody, both):
    """Dois cooperados com o mesmo nome, ou nenhum: vale o pior caso, e a diferença continua à vista."""
    hub, post, product, joao, receipt, other_receipt, _release_id = custody
    _confuse_names(post, hub.shared, joao, both=both)
    with _at(post) as svcs:
        for one in (receipt, other_receipt):
            with pytest.raises(ValidationError, match="não pode ser estornada"):
                _undo(svcs, one)
        assert len(svcs.receiving_service.custody_differences()) == 1
        # João tem 100 kg, mas os 40 kg liberados lá podem ser dele: aqui só saem 60 kg.
        with pytest.raises(ValidationError, match="não identifica um só cooperado"):
            _release(svcs, joao, product, 61)
        _release(svcs, joao, product, 60)


# ------------------------------------------------------------------ S-01: entrega de outra estação
@pytest.fixture
def delivered(net):  # noqa: F811
    """Venda em partes de 100 kg do posto; a Sede entrega 60 kg."""
    hub, post, _other = net
    with _at(hub) as svcs:
        product = svcs.product_service.create_product(ProductCreateDTO(name="Cacau", default_unit="kg")).id
        buyer = svcs.buyer_service.create_buyer(
            BuyerCreateDTO(name="Feira", buyer_type=BuyerType.FEIRANTE)).id
        svcs.inventory_service.register_movement(InventoryMovementCreateDTO(
            product_id=product, movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT, quantity=Decimal(300),
            unit="kg", notes="saldo inicial"))
    hub.send(post)
    with _at(post) as svcs:
        sale = svcs.sale_service.create_sale(SaleCreateDTO(buyer_id=buyer, sale_date=TODAY, items=[
            SaleItemCreateDTO(product_id=product, quantity=Decimal(100), unit="kg", unit_price=Decimal(30)),
        ]), defer_stock_exit=True)
    post.send(hub)
    return hub, post, product, sale


def _event(svcs, sale, kind: SaleDeliveryType, quantity: int, accepted: int | None = None):
    return svcs.sale_delivery_service.record_event(SaleDeliveryCreateDTO(
        command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id, delivery_type=kind,
        delivery_date=TODAY, quantity=Decimal(quantity),
        accepted_quantity=None if accepted is None else Decimal(accepted),
    ))


def _own(svcs, product: str) -> Decimal:
    return svcs.inventory_service.inventory_repo.get_balance_by_product(product, unit="kg", custody_regime="OWN")


def test_the_post_does_not_cancel_a_sale_the_hub_delivered(delivered):
    hub, post, product, sale = delivered
    with _at(hub) as svcs:
        _event(svcs, sale, SaleDeliveryType.DELIVERY, 60, 60)
    hub.send(post)
    with _at(post) as svcs:
        with pytest.raises(ValidationError, match="outra estação entregou 60"):
            svcs.sale_service.cancel_sale(sale.id)
        assert svcs.sale_service.get_sale(sale.id).status == SaleStatus.CONFIRMED
        assert _own(svcs, product) == 240
    # A saída: a Sede registra a devolução, e então o posto cancela sem o produto voltar duas vezes.
    with _at(hub) as svcs:
        _event(svcs, sale, SaleDeliveryType.RETURN, 60)
    hub.send(post)
    with _at(post) as svcs:
        assert svcs.sale_service.cancel_sale(sale.id).status == SaleStatus.CANCELLED
        assert _own(svcs, product) == 300
    post.send(hub)
    with _at(hub) as svcs:
        assert _own(svcs, product) == 300


def test_what_the_buyer_refused_at_the_hub_is_not_missing(delivered):
    hub, post, product, sale = delivered
    with _at(hub) as svcs:
        row = _event(svcs, sale, SaleDeliveryType.DELIVERY, 60, 0)
        svcs.sale_delivery_service.register_rejection_destination(
            command_id=str(uuid4()), delivery_id=row.id, destination=RejectionDestination.RETURNED_TO_STOCK,
            quantity=Decimal(60), destination_date=TODAY)
    hub.send(post)
    with _at(post) as svcs:
        svcs.sale_service.cancel_sale(sale.id)
        assert _own(svcs, product) == 300


def _lost_at_the_hub(hub, sale) -> None:
    """A Sede entrega 60 kg, 20 são recusados e descartados, e os 40 aceitos são devolvidos."""
    with _at(hub) as svcs:
        row = _event(svcs, sale, SaleDeliveryType.DELIVERY, 60, 40)
        svcs.sale_delivery_service.register_rejection_destination(
            command_id=str(uuid4()), delivery_id=row.id, destination=RejectionDestination.LOSS_OR_DISCARD,
            quantity=Decimal(20), destination_date=TODAY)
        _event(svcs, sale, SaleDeliveryType.RETURN, 40)


def test_a_loss_at_the_hub_leaves_a_way_to_cancel(delivered):
    """O descarte não chega ao posto: o Gestor cancela com motivo, e só o que voltou está no estoque."""
    hub, post, product, sale = delivered
    _lost_at_the_hub(hub, sale)
    hub.send(post)
    with _at(post) as svcs:
        with pytest.raises(DeliveredElsewhereError, match="outra estação entregou 20"):
            svcs.sale_service.cancel_sale(sale.id)
        with pytest.raises(ValidationError, match="Informe o motivo"):
            svcs.sale_service.cancel_sale(sale.id, not_returned_reason="  ")
        clerk = UserDTO(id="u-financeiro", username="financeiro", full_name="Financeiro", role=UserRole.FINANCEIRO)
        with SessionContext.scope_user(clerk), pytest.raises(PermissionDeniedError):
            svcs.sale_service.cancel_sale(sale.id, not_returned_reason="descartado na Sede")
        assert svcs.sale_service.get_sale(sale.id).status == SaleStatus.CONFIRMED
        svcs.sale_service.cancel_sale(sale.id, not_returned_reason="descartado na Sede")
        assert _own(svcs, product) == 280
    details = json.loads(post.session.scalars(select(AuditLogModel).where(
        AuditLogModel.entity_id == sale.id, AuditLogModel.details_json.contains("CANCEL_SALE"))).one().details_json)
    assert (details["reason"], details["not_returned"]) == ("descartado na Sede", {product: "20.000"})


@pytest.mark.parametrize("answer", ["descartado na Sede", None])
def test_the_screen_asks_the_manager_why(delivered, monkeypatch, answer):
    hub, post, _product, sale = delivered
    _lost_at_the_hub(hub, sale)
    hub.send(post)
    said = []
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    for kind in ("information", "warning"):
        monkeypatch.setattr(QMessageBox, kind, lambda *args, **_k: said.append(args[1]))
    monkeypatch.setattr(sales_view, "ask_reason", lambda *_a, **_k: answer)
    with _at(post) as svcs:
        view = SimpleNamespace(sale_service=svcs.sale_service, refresh=lambda: None)
        monkeypatch.setattr(sales_view, "refresh_after_save", lambda *_a: None)
        SalesView._cancel_sale(view, sale.id)
        cancelled = svcs.sale_service.get_sale(sale.id).status == SaleStatus.CANCELLED
    assert cancelled is (answer is not None) and said == (["Venda Cancelada"] if answer else ["Aviso"])


def test_a_package_with_a_missing_record_says_what_is_missing(db_session):
    member = MemberService().create_member(MemberCreateDTO(name="Ana")).id
    build_application_services().receiving_service.create_origin(member, "Sítio")
    check_links_at_the_end(db_session)
    db_session.execute(delete(MemberModel).where(MemberModel.id == member))
    with pytest.raises(ValidationError, match=r"não vieram \(origens\)"):
        require_complete_links(db_session)
    db_session.rollback()
    require_complete_links(db_session)
    assert db_session.get(MemberModel, member) is not None


# ------------------------------------------------------------------ S-02: adesão com entrega corrigida
@pytest.mark.parametrize("correction_first", [True, False])
def test_a_new_station_joins_when_a_delivery_was_corrected(db_session, tmp_path, monkeypatch, correction_first):
    hub = Station(config.sync.device_id, db_session, monkeypatch, tmp_path)
    path = tmp_path / "novo.sqlite"
    source, target = sqlite3.connect(DatabaseManager.get_active_db_path()), sqlite3.connect(path)
    source.backup(target)
    source.close()
    target.close()
    hub.sync.activate_local_generation()
    with _at(hub) as svcs:
        maria = svcs.member_service.create_member(MemberCreateDTO(name="Maria", community="Vila")).id
        product = svcs.product_service.create_product(ProductCreateDTO(name="Cacau", default_unit="kg")).id
        wrong, right = sorted((str(uuid4()), str(uuid4())), reverse=correction_first)
        service = svcs.receiving_service
        origin = service.create_origin(maria, "Sítio").id

        def propose(receipt: str, previous: str | None = None):
            return service.submit_proposal(ReceivingProposalDTO(
                str(uuid4()), receipt, maria, origin, product, "kg", "DIRECT", TODAY,
                measured_quantity=Decimal(50), previous_receipt_id=previous,
            ))

        pending = propose(wrong)
        service.confirm(ReceivingDecisionDTO(wrong, str(uuid4()), pending.version, Decimal(50), ""))
        _undo(svcs, wrong)
        propose(right, wrong)
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    event.listen(engine, "connect", lambda connection, _record: connection.execute("PRAGMA foreign_keys = ON"))
    post = Station("estacao-posto-novo-0001", Session(engine), monkeypatch, tmp_path)
    try:
        issued = hub.sync.export_join_package(
            spoke_device_id=post.id, spoke_device_name="Posto novo", hub_device_name="Sede",
            output_path=tmp_path / "novo.coopera-join",
        )
        with post.here():
            post.sync.import_join_package(package_path=issued.package_path, join_code=issued.join_code)
        assert post.session.get(ReceivingModel, right).previous_receipt_id == wrong
        assert post.session.execute(text("PRAGMA foreign_keys")).scalar() == 1
    finally:
        post.session.close()
        engine.dispose()


# ------------------------------------------------------------------ S-03: Sede com lançamentos antigos
@pytest.mark.parametrize("after", [0, 2])
def test_a_restored_hub_used_before_the_sync_works_again(db_session, after):
    for name in ("Ana", "Bia", "Caio"):
        MemberService().create_member(MemberCreateDTO(name=name))
    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    baseline = db_session.scalar(select(SyncOriginStateModel.baseline_frontier_sequence))
    assert baseline == 3
    for index in range(after):
        MemberService().create_member(MemberCreateDTO(name=f"Depois {index}"))
    _mark_restored(db_session, generation, datetime.now(UTC))
    sync = SyncManagementService(db_session, FakeSecureChannelKeyStore())
    assert sync.get_recovery_coverage().missing_sequences == ()
    result = sync.release_recovered_generation(confirmed_peer_ids=(), no_peer_declaration=DECLARATION)
    assert result.generation_status == "ACTIVE" and result.local_counter == baseline + after
    MemberService().create_member(MemberCreateDTO(name="Volta ao trabalho"))
    db_session.expire_all()
    assert max(db_session.scalars(select(SyncEventModel.sequence).where(
        SyncEventModel.protocol_version == 1))) == baseline + after + 1


def test_a_real_gap_after_the_start_is_still_reported(db_session):
    MemberService().create_member(MemberCreateDTO(name="Ana"))
    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    for index in range(3):
        MemberService().create_member(MemberCreateDTO(name=f"Depois {index}"))
    db_session.execute(text("DELETE FROM sync_events WHERE protocol_version = 1 AND sequence = 3"))
    db_session.commit()
    _mark_restored(db_session, generation, datetime.now(UTC))
    sync = SyncManagementService(db_session, FakeSecureChannelKeyStore())
    assert sync.get_recovery_coverage().missing_sequences == (3,)


# ------------------------------------------------------------------ S-04 e L-01: cópias
@pytest.fixture
def protected(monkeypatch, audit_repo):
    store = FakeSecureChannelKeyStore()
    for module in (backup_encryption_service, backup_service):
        monkeypatch.setattr(module, "get_default_channel_keystore", lambda: store)
    BackupEncryptionService(audit_repo=audit_repo).enable(PHRASE, PHRASE)


def test_a_station_with_protected_copies_rejoins(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch, protected
):
    rejoin_tests._rotated(db_session, stations, monkeypatch, tmp_path)
    issued = rejoin_tests._issue(stations, tmp_path)
    rejoin_tests._rejoin(stations, monkeypatch, issued, tmp_path)
    copy, = (tmp_path / "backups").glob("*.coopera-backup")
    assert not zipfile.is_zipfile(copy)


def _damage(path: Path) -> None:
    """Troca um byte no meio do conteúdo: o resumo continua legível, o banco não."""
    content = bytearray(path.read_bytes())
    content[len(content) // 2] ^= 0xFF
    path.write_bytes(content)


def _damage_checks(tmp_path) -> None:
    service, folder = BackupService(), tmp_path / "copias"
    old = Path(service.create_backup(destination_dir=folder, custom_filename="velha.coopera-backup").file_path)
    ten_days_ago = (datetime.now(UTC) - timedelta(days=10)).timestamp()
    os.utime(old, (ten_days_ago, ten_days_ago))
    new = Path(service.create_backup(destination_dir=folder, custom_filename="nova.coopera-backup").file_path)
    healthy = service.get_backup_health(backup_dir=folder)
    assert (healthy.is_stale, healthy.backups_count, healthy.invalid_backups_count) == (False, 2, 0)
    _damage(new)
    damaged = service.get_backup_health(backup_dir=folder)
    assert (damaged.is_stale, damaged.backups_count, damaged.invalid_backups_count) == (True, 1, 1)
    assert service.create_auto_backup_if_stale(destination_dir=folder) is not None
    assert service.get_backup_health(backup_dir=folder).is_stale is False


def test_a_damaged_copy_is_not_up_to_date(db_session, tmp_path):
    _damage_checks(tmp_path)


def test_a_damaged_protected_copy_is_not_up_to_date(db_session, tmp_path, monkeypatch, protected):
    monkeypatch.setattr(encrypted_file, "CHUNK_BYTES", 8192)  # como a cópia grande: o resumo cabe no 1º bloco
    _damage_checks(tmp_path)


# ------------------------------------------------------------------ S-17: envio que não saiu
def test_a_failed_export_does_not_count_as_sent(net, tmp_path):  # noqa: F811
    hub, post, _other = net
    hub.member("Nova")

    def sent() -> list[int]:
        hub.session.expire_all()
        return list(hub.session.scalars(select(SyncPeerStreamCheckpointModel.last_sent_sequence).order_by(
            SyncPeerStreamCheckpointModel.peer_id, SyncPeerStreamCheckpointModel.origin_device_id)))

    before, waiting = sent(), hub.pending(post)
    blocked = tmp_path / "ocupado.coopera-data"
    blocked.mkdir()  # o arquivo não pode ser gravado por cima de uma pasta
    with hub.here(), pytest.raises((OSError, ValidationError)):
        hub.sync.export_peer_package(peer_id=post.id, output_path=blocked)
    assert sent() == before and hub.pending(post) == waiting == 1
    hub.send(post)
    assert "Nova" in post.people() and sent() != before
