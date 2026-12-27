# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Base restaurada em modo de consulta: aviso antes, faixa durante e próximo passo (25/12/2026)."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QAbstractButton, QApplication, QMessageBox

from coopera.application import dtos as d
from coopera.application.session_context import SessionContext
from coopera.application.sync import recovery_guidance as guidance
from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.recovery_guidance import next_recovery_step
from coopera.application.sync.recovery_readiness import evaluate_recovery_readiness
from coopera.config import config
from coopera.domain.exceptions import SyncRecoveryRequiredError
from coopera.domain.value_objects import (
    AllocationMethod,
    BuyerType,
    CostCategory,
    MovementType,
    RejectionDestination,
    SaleDeliveryType,
    TitleOriginType,
    TransactionType,
    UserRole,
)
from coopera.infrastructure.database.connection import get_db_session
from coopera.infrastructure.database.models import SyncGenerationModel, SyncPeerModel
from coopera.presentation.components import action_state
from coopera.presentation.dialogs.confirm_restore_dialog import (
    ConfirmRestoreDialog,
    consult_mode_text,
)
from coopera.presentation.dialogs.sale_deliveries_dialog import (
    SaleDeliveriesDialog,
    SaleItemOriginsDialog,
)
from coopera.presentation.main_window import MainWindow
from coopera.presentation.views.bank_reconciliation_panel import BankReconciliationPanel
from coopera.presentation.views.commercial_operations_panel import CommercialOperationsPanel
from coopera.presentation.views.contracts_supply_panel import ContractsSupplyPanel
from coopera.presentation.views.contribution_panel import ContributionPolicyPanel
from coopera.presentation.views.custody_authorizations_panel import CustodyAuthorizationsPanel
from coopera.presentation.views.documents_panel import DocumentsPanel
from coopera.presentation.views.logistics_panel import LogisticsPanel
from coopera.presentation.views.members_view import MembersView
from coopera.presentation.views.products_view import ProductsView
from coopera.presentation.views.quality_inspection_panel import QualityInspectionPanel
from coopera.presentation.views.stock_reservations_panel import StockReservationsPanel
from coopera.presentation.views.titles_panel import TitlesPanel
from tests.integration import test_recovery_challenge as challenge_tests
from tests.integration import test_recovery_readiness as readiness_tests
from tests.integration import test_refused_commands_leave_no_trace as scenario

w = scenario.w
stations = challenge_tests.stations
PEER = challenge_tests.PEER
DAY = scenario.DAY
NAMES = {"p": "Posto Rio", "q": "Posto Serra"}
_peer, _coverage, _evaluate = readiness_tests._peer, readiness_tests._coverage, readiness_tests._evaluate
CONFIRMED = _peer().confirmation
ALONE = _peer("nunca", ever_established=False, has_active_pairing=False, confirmation=None)


@pytest.fixture(autouse=True)
def _normal_mode(monkeypatch):
    def unexpected(_parent, title, text, *_a):
        pytest.fail(f"aviso inesperado: {title}: {text}")

    for kind in ("warning", "critical", "information"):  # um aviso aberto deixaria o teste parado
        monkeypatch.setattr(QMessageBox, kind, unexpected)
    yield
    action_state.set_consult_mode(False)


def _set_status(status: str) -> None:
    with get_db_session() as session:
        generation = session.query(SyncGenerationModel).one().generation_id
        readiness_tests._mark_restored(session, generation, datetime.now(UTC))
        session.get(SyncGenerationModel, generation).status = status
        session.commit()


STATEMENT = "Data;Descricao;Valor\n10/12/2026;Feira;10,00\n"


@pytest.fixture
def restored(w):
    w.unsold = w.s.custody_authorization_service.authorize_release(replace(
        w.auth, command_id=scenario.cmd(), quantity=Decimal(2), document_reference="Termo 8"))
    s, member = w.s, w.member
    w.harvest = s.production_service.record_production(d.ProductionRecordCreateDTO(DAY, member.id, w.cocoa.id, "5", "kg"))
    w.cost = s.cost_service.create_cost(d.ProductionCostCreateDTO(
        next(iter(CostCategory)), next(iter(AllocationMethod)), "Frete", "10", DAY, product_id=w.cocoa.id))
    w.cash = s.finance_service.record_transaction(
        d.TransactionCreateDTO(DAY, "Venda avulsa", "10", TransactionType.ENTRADA))
    w.partly = s.sale_delivery_service.record_event(replace(
        w.delivery_dto, command_id=scenario.cmd(), quantity=Decimal(5), accepted_quantity=Decimal(2)))
    w.payable = s.title_service.create_title(replace(w.title_dto, member_id=member.id))[0]
    w.second = w.sell()
    w.origin_row = s.automatic_contribution_service.register_sale_item_origin(
        command_id=scenario.cmd(), sale_item_id=w.second.items[0].id, member_id=member.id, quantity=Decimal(1),
        custody_authorization_id=w.active_auth.id)
    w.third, w.fourth = w.sell(), w.sell()
    s.sale_delivery_service.record_event(replace(
        w.delivery_dto, sale_id=w.fourth.id, sale_item_id=w.fourth.items[0].id, command_id=scenario.cmd(), accepted_quantity=w.delivery_dto.quantity))
    w.document = s.document_service.create_document(w.document_dto)
    w.report = s.quality_inspection_service.record_inspection(w.inspection_dto)
    s.bank_reconciliation_service.import_statement(STATEMENT, source_format="CSV", source_filename="a.csv")
    (w.entry,) = s.bank_reconciliation_service.list_entries()
    with get_db_session() as session:
        SyncActivationService(session).execute_initial_hub_activation(config.sync.device_id)
        session.commit()
    _set_status("RECOVERY_INCOMPLETE")
    return w


def _become(role: UserRole) -> d.UserDTO:
    user = d.UserDTO(id=scenario.cmd(), username=f"u.{role.value.lower()}", full_name="Pessoa", role=role)
    SessionContext.set_current_user(user)
    return user


# --- Próximo passo por estado -------------------------------------------------------------------

@pytest.mark.parametrize(
    ("peers", "coverage", "waiting", "button", "station", "admin"),
    [
        ((_peer(confirmation=None),), {}, (), guidance.BTN_REQUEST, None, False),
        ((_peer(confirmation=None),), {}, ("p",), guidance.BTN_ANSWER, "«Posto Rio»", False),
        ((_peer(confirmation=replace(CONFIRMED, only_remote_own_count=2)),), {"missing_sequences": (4, 5)}, (),
         guidance.BTN_SEND_EVENTS, "«Posto Rio»", False),
        ((_peer(),), {"missing_sequences": (4, 5)}, (), guidance.BTN_ROTATE, None, True),
        ((_peer(),), {"quarantined_sequences": (4,)}, (), guidance.BTN_APPLY, None, True),
        ((_peer(),), {"damaged_quarantine_packages": 1}, (), guidance.BTN_KEEP_EVENTS, None, False),
        ((_peer(),), {"divergent_sequences": (4,)}, (), guidance.BTN_ROTATE, None, True),
        ((_peer(has_active_pairing=False, confirmation=None),), {}, (), guidance.BTN_REVOKE, None, True),
        ((_peer(),), {}, (), guidance.BTN_RELEASE, None, True),
        ((ALONE,), {}, (), guidance.BTN_RELEASE, None, True),
        ((ALONE,), {"missing_sequences": (4,)}, (), guidance.BTN_ROTATE, None, True),
        ((_peer(), _peer("q", confirmation=None)), {}, (), guidance.BTN_REQUEST, None, False),
    ],
    ids=["pedir", "esperando", "faltam", "faltam e ninguém tem", "guardados", "danificada", "divergência", "sem pareamento", "pronta",
         "sem estação", "sem estação e com falta", "duas estações"],
)
def test_next_step_names_the_button_and_the_station(peers, coverage, waiting, button, station, admin):
    readiness = replace(_evaluate(peers, _coverage(**coverage)), waiting_peers=waiting)
    step = next_recovery_step(readiness, NAMES)
    assert (step.button, step.station, step.admin_only) == (button, station, admin)
    assert f"«{button}»" in step.summary
    assert (station or "nesta estação") in step.summary
    # Na outra estação os botões da recuperação ficam recolhidos: o texto precisa dizer onde abrir.
    for text in (step.summary, step.detail):
        assert (f"«{guidance.BTN_ADVANCED}»" in text) == (station is not None or (text is step.detail and
                                                           button == guidance.BTN_REQUEST))


def test_the_second_station_is_the_one_asked_for_and_loss_is_explained():
    step = next_recovery_step(_evaluate((_peer(), _peer("q", confirmation=None))), NAMES)
    assert step.peer_device_id == "q" and "«Posto Serra»" in step.detail and "Posto Rio" not in step.detail
    assert "foi perdida" in step.detail and f"«{guidance.BTN_REVOKE}»" in step.detail


def test_a_station_that_does_not_answer_does_not_hold_the_others():
    both = _evaluate((_peer(confirmation=None), _peer("q", confirmation=None)))
    ask = next_recovery_step(replace(both, waiting_peers=("p",)), NAMES)
    assert (ask.button, ask.peer_device_id) == (guidance.BTN_REQUEST, "q")
    wait = next_recovery_step(replace(both, waiting_peers=("p", "q")), NAMES)
    assert (wait.button, wait.peer_device_id) == (guidance.BTN_ANSWER, "p")


def test_reloading_keeps_the_station_the_person_chose(restored, monkeypatch):
    window = _window(restored)
    try:
        window._on_navigate("sync")
        view = window.view_sync
        view.combo_peers.clear()
        for peer in ("p", "q"):
            view.combo_peers.addItem(NAMES[peer], peer)
        both = _evaluate((_peer(confirmation=None), _peer("q", confirmation=None)))
        waiting = []
        monkeypatch.setattr(
            view.sync_service, "get_recovery_readiness", lambda: replace(both, waiting_peers=tuple(waiting)))
        view._show_recovery_step()
        assert view.combo_peers.currentData() == "p"
        view.combo_peers.setCurrentIndex(1)
        view._show_recovery_step()
        assert view.combo_peers.currentData() == "q"  # o passo é o mesmo: a escolha fica
        view.combo_peers.setCurrentIndex(0)
        waiting.append("p")
        view._show_recovery_step()
        assert view.combo_peers.currentData() == "q"  # o passo mudou: agora é a vez da outra
    finally:
        window.close()


def test_double_click_obeys_the_disabled_button(restored, monkeypatch):
    opened = []
    window = _window(restored)
    try:
        # Sem poder editar, o duplo clique num cooperado abre a conta dele, que é só para ver.
        monkeypatch.setattr(MembersView, "open_member_account_dialog", lambda _self: opened.append("conta"))
        products = ProductsView(restored.s.product_service)
        products.refresh()
        for screen, name in ((window.view_members, "open_edit_member_dialog"), (products, "open_edit_product_dialog"),
                             (window.view_costs, "_edit_selected_cost")):
            screen.refresh()
            monkeypatch.setattr(type(screen), name, lambda self, *_a, _name=name: opened.append(_name))
            assert screen.table.rowCount(), name
            screen.table.selectRow(0)
            assert not screen.btn_edit.isEnabled(), name
            screen.table.doubleClicked.emit(screen.table.model().index(0, 0))
            screen.table.cellDoubleClicked.emit(0, 0)
        assert opened == ["conta"]
    finally:
        window.close()


def test_two_stations_with_the_same_name_get_a_reference(db_session, stations, tmp_path):
    """Só o nome não diria a qual das duas levar o pedido."""
    st, now = stations, datetime.now(UTC)
    readiness_tests._mark_restored(db_session, st["generation"], now)
    known = db_session.get(SyncPeerModel, PEER)
    db_session.add(SyncPeerModel(peer_id="outra-estacao", device_name=known.device_name, role=known.role,
                                 public_identity_key="k", status="REGISTERED", created_at_utc=now, updated_at_utc=now))
    db_session.commit()
    step = st["r"].get_consult_mode().step
    assert step.peer_device_id == PEER and f"«{known.device_name} · {PEER[:8]}»" in step.detail
    st["r"].export_recovery_challenge(peer_id=PEER, output_path=tmp_path / "pedido.coopera-data")
    waiting = st["r"].get_consult_mode().step
    assert waiting.station == f"«{known.device_name} · {PEER[:8]}»" and waiting.station in waiting.summary


def test_confirmation_from_before_the_apply_asks_for_a_new_round():
    readiness = evaluate_recovery_readiness(
        generation_id="g", generation_status="RECOVERY_INCOMPLETE", restored_at_utc=readiness_tests.RESTORED,
        peers=(_peer(),), coverage=_coverage(), unreadable_records=0,
        applied_at_utc=readiness_tests.RESTORED + timedelta(hours=1),
    )
    step = next_recovery_step(readiness, NAMES)
    assert step.button == guidance.BTN_REQUEST and "nova rodada" in step.detail


def test_unreadable_records_never_suggest_releasing():
    step = next_recovery_step(_evaluate((), unreadable=1), NAMES)
    assert step.button == guidance.BTN_READINESS and "responsável técnico" in step.detail


def test_no_step_without_recovery():
    assert next_recovery_step(_evaluate((), status="ACTIVE")) is None


def test_the_step_follows_the_real_exchange_between_two_stations(db_session, stations, tmp_path, monkeypatch):
    """Pedir → responder → comparar → liberar, lendo o estado gravado de verdade."""
    st = stations
    readiness_tests._mark_restored(db_session, st["generation"], datetime.now(UTC))

    def step():
        return st["r"].get_consult_mode().step

    assert (step().button, step().peer_device_id) == (guidance.BTN_REQUEST, PEER)
    request = tmp_path / "pedido.coopera-data"
    st["r"].export_recovery_challenge(peer_id=PEER, output_path=request)
    assert step().button == guidance.BTN_ANSWER and step().station is not None
    answer = challenge_tests._respond(st, monkeypatch, request, tmp_path / "resposta.coopera-data")
    st["r"].compare_recovery_package(peer_id=PEER, package_path=answer)
    assert st["r"].get_recovery_readiness().waiting_peers == ()
    assert step().button in {guidance.BTN_RELEASE, guidance.BTN_SEND_EVENTS}


# --- O que a base recusa é o que a tela desliga -------------------------------------------------

def _refused_operations(w):
    s = w.s
    member = w.member
    return {
        "cooperado": lambda: s.member_service.create_member(d.MemberCreateDTO(name="Novo")),
        "editar cooperado": lambda: s.member_service.update_member(d.MemberUpdateDTO(member.id, name="Outro Nome")),
        "inativar cooperado": lambda: s.member_service.deactivate_member(w.other.id),
        "anular colheita": lambda: s.production_service.annul_production(w.harvest.id, reason="Errada"),
        "anular custo": lambda: s.cost_service.delete_cost(w.cost.id, reason="Errado"),
        "vincular cooperado": lambda: s.finance_service.update_transaction_member(w.cash.id, member.id),
        "anular lançamento": lambda: s.finance_service.annul_transaction(w.cash.id, reason="Errado"),
        "cancelar venda": lambda: s.sale_service.cancel_sale(w.third.id),
        "devolução": lambda: s.sale_delivery_service.record_event(replace(
            w.delivery_dto, sale_id=w.fourth.id, sale_item_id=w.fourth.items[0].id, command_id=scenario.cmd(), quantity=Decimal(1),
            delivery_type=SaleDeliveryType.RETURN)),
        "aceite do comprador": lambda: s.sale_delivery_service.register_acceptance(w.delivery.id, Decimal(20)),
        "perda da recusa": lambda: s.sale_delivery_service.register_rejection_destination(
            command_id=scenario.cmd(), delivery_id=w.partly.id, destination=RejectionDestination.LOSS_OR_DISCARD,
            quantity=Decimal(1), destination_date=DAY),
        "origem da venda": lambda: s.automatic_contribution_service.register_sale_item_origin(
            command_id=scenario.cmd(), sale_item_id=w.second.items[0].id, member_id=member.id, quantity=Decimal(1),
            custody_authorization_id=w.active_auth.id),
        "preço": lambda: s.price_fixation_service.create_fixation(replace(w.fixation_dto, command_id=scenario.cmd())),
        "reserva": lambda: s.stock_reservation_service.create_reservation(
            replace(w.reservation_dto, command_id=scenario.cmd())),
        "política de contribuição": lambda: s.contribution_service.create_policy(
            replace(w.policy_dto, applicable_modality="MEDIATED_DIRECT")),
        "contrato": lambda: s.contract_supply_service.create_contract(w.contract_dto),
        "oferta": lambda: s.contract_supply_service.create_member_commitment(
            d.MemberSupplyCommitmentCreateDTO(member.id, w.cocoa.id, DAY, Decimal(1))),
        "venda no contrato": lambda: s.contract_fulfillment_service.link_sale_item(
            command_id=scenario.cmd(), contract_item_id=w.contract.items[0].id, sale_item_id=w.second.items[0].id),
        "operação mediada": lambda: s.commercial_operation_service.record_operation(
            replace(w.mediated, command_id=scenario.cmd())),
        "entrega da operação": lambda: s.automatic_contribution_service.register_operation_delivery(
            d.CommercialOperationDeliveryCreateDTO(scenario.cmd(), w.operation.id, DAY, Decimal(1), Decimal(1))),
        "ponto de coleta": lambda: s.logistics_service.create_collection_point(
            d.CollectionPointCreateDTO("Porto 2", "Gleba")),
        "agendar coleta": lambda: s.logistics_service.create_schedule(w.schedule_dto),
        "documento": lambda: s.document_service.create_document(w.document_dto),
        "laudo": lambda: s.quality_inspection_service.record_inspection(w.inspection_dto),
        "extrato": lambda: s.bank_reconciliation_service.import_statement(
            STATEMENT.replace("Feira", "Outra"), source_format="CSV", source_filename="b.csv"),
        "módulos da cooperativa": lambda: s.cooperative_profile_service.save_profile(
            s.cooperative_profile_service.get_profile()),
        "modelo de catálogo": lambda: s.cooperative_profile_service.apply_catalog_template(
            s.cooperative_profile_service.list_catalog_templates()[0][0]),
        "recusado que volta ao estoque": lambda: s.sale_delivery_service.register_rejection_destination(
            command_id=scenario.cmd(), delivery_id=w.partly.id, destination=RejectionDestination.RETURNED_TO_STOCK,
            quantity=Decimal(1), destination_date=DAY),
        "produto": lambda: s.product_service.create_product(d.ProductCreateDTO(name="Novo")),
        "comprador": lambda: s.buyer_service.create_buyer(d.BuyerCreateDTO("Novo", BuyerType.INSTITUCIONAL)),
        "colheita": lambda: s.production_service.record_production(
            d.ProductionRecordCreateDTO(DAY, member.id, w.cocoa.id, "5", "kg")),
        "custo": lambda: s.cost_service.create_cost(d.ProductionCostCreateDTO(
            next(iter(CostCategory)), next(iter(AllocationMethod)), "Frete", "10", DAY, product_id=w.cocoa.id)),
        "lançamento": lambda: s.finance_service.record_transaction(
            d.TransactionCreateDTO(DAY, "Venda avulsa", "10", TransactionType.ENTRADA)),
        "venda": lambda: s.sale_service.create_sale(d.SaleCreateDTO(
            w.buyer.id, DAY, [d.SaleItemCreateDTO(w.cocoa.id, "1", "kg", "10")]), defer_stock_exit=True),
        "pagamento da venda": lambda: s.sale_service.register_sale_payment(w.sale.id, received_amount="10"),
        "estoque": lambda: s.inventory_service.register_movement(
            d.InventoryMovementCreateDTO(w.cocoa.id, MovementType.EXIT_LOSS, "1", "kg", notes="Perda")),
        "origem": lambda: s.receiving_service.create_origin(member.id, "Novo secador"),
        "liberação": lambda: s.custody_authorization_service.authorize_release(replace(
            w.auth, command_id=scenario.cmd(), quantity="1", document_reference="Termo 9")),
        "revogar liberação": lambda: s.custody_authorization_service.revoke_authorization(
            w.unsold.id, reason="Termo errado"),
        "baixa de título": lambda: s.title_service.settle_title(replace(w.settle_dto, command_id=scenario.cmd())),
        "estorno de baixa": lambda: s.title_service.reverse_settlement(
            w.settlement.id, command_id=scenario.cmd(), reason="Valor errado"),
        "entrega da venda": lambda: s.sale_delivery_service.record_event(replace(
            w.delivery_dto, command_id=scenario.cmd(), quantity="1")),
    }


def test_every_disabled_action_is_one_the_base_refuses_and_nothing_changes(restored):
    before = scenario._counts()
    answers = {}
    for name, operation in _refused_operations(restored).items():
        try:
            operation()
            answers[name] = "gravou"
        except SyncRecoveryRequiredError as refusal:
            answers[name] = str(refusal)
        except Exception as other:
            answers[name] = f"outra recusa: {type(other).__name__}: {other}"
        if scenario._counts() != before:
            answers[name] += " (mudou a base)"
    wrong = {
        name: text for name, text in answers.items()
        if not (text.startswith("Nada foi gravado") and "modo de consulta" in text) or "mudou a base" in text
    }
    assert wrong == {}


def test_what_the_base_still_accepts_stays_available(restored):
    """Medido em 25/12/2026: mudar a situação do que já existe, e emitir ou cancelar título, continuam valendo."""
    w, s = restored, restored.s
    ids = {"assessment_id": w.assessment.id, "command_id": scenario.cmd()}
    settlement = next(t for t in s.title_service.list_titles() if t.origin_type == TitleOriginType.MEMBER_SETTLEMENT)
    s.title_service.create_title(w.title_dto)
    s.contribution_service.retain_in_settlement(**ids, payable_title_id=settlement.id, retention_date=DAY)
    s.contribution_service.reverse_retention(
        assessment_id=w.assessment.id, command_id=scenario.cmd(), reason="Acerto errado", reversal_date=DAY)
    s.title_service.cancel_title(w.payable.id, reason="Duplicado")
    s.contribution_service.close_policy(w.policy.id, effective_to=date(2026, 12, 31))
    s.contract_supply_service.record_item_delivery(w.contract.items[0].id, Decimal(1))
    s.stock_reservation_service.release_reservation(w.reservation.id)
    s.automatic_contribution_service.withdraw_sale_item_origin(w.origin_row.id, reason="Errada")
    s.logistics_service.complete_schedule(w.schedule.id, Decimal(40))
    s.document_service.update_status(w.document.id, "VALIDATED")
    s.quality_inspection_service.update_verdict(w.report.id, "APPROVED")
    s.bank_reconciliation_service.ignore_entry(w.entry.id, "Sem uso")


def _marked(owner) -> set[str]:
    return {
        name for name, value in vars(owner).items()
        if isinstance(value, QAbstractButton) and value.property(action_state._SYNCED_WRITE)
    }


def test_the_marks_match_the_measured_refusals(restored):
    """Desligar a mais tiraria do operador uma ação que a base aceita; a menos, deixaria uma recusa por descobrir."""
    w, s = restored, restored.s
    contribution, sales = s.contribution_service, s.sale_service
    _app = QApplication.instance() or QApplication([])
    owners = [
        (TitlesPanel(s.title_service, s.member_service, contribution_service=contribution), {"btn_settle", "btn_reverse"}),
        (SaleDeliveriesDialog(s.sale_delivery_service, w.sale), {
            "btn_delivery", "btn_return", "btn_acceptance", "btn_destination"}),
        (SaleItemOriginsDialog(s.automatic_contribution_service, s.sale_delivery_service, w.sale,
                               member_service=s.member_service), {"btn_register"}),
        (CustodyAuthorizationsPanel(s.custody_authorization_service, s.member_service, s.product_service,
                                    price_fixation_service=s.price_fixation_service),
         {"btn_new_auth", "btn_revoke", "btn_fix_price"}),
        (StockReservationsPanel(s.stock_reservation_service, s.product_service, s.buyer_service), {"btn_new_res"}),
        (ContributionPolicyPanel(contribution, s.member_service), {"btn_new_policy"}),
        (CommercialOperationsPanel(s.commercial_operation_service, s.member_service, s.product_service, s.buyer_service),
         {"btn_new_op"}),
        (ContractsSupplyPanel(s.contract_supply_service, s.buyer_service, s.product_service, s.member_service,
                              contract_fulfillment_service=s.contract_fulfillment_service, sale_service=sales),
         {"btn_new_contract", "btn_link_sale", "btn_new_offer"}),
        (DocumentsPanel(s.document_service, s.member_service), {"btn_new"}),
        (LogisticsPanel(s.logistics_service, s.member_service, s.product_service), {
            "btn_new_point", "btn_new_sched", "btn_gen_receiving"}),
        (QualityInspectionPanel(s.quality_inspection_service, s.product_service, s.member_service), {"btn_new"}),
        (BankReconciliationPanel(s.bank_reconciliation_service), {"btn_import"}),
    ]
    action_state.set_consult_mode(True)
    for owner, expected in owners:
        assert _marked(owner) == expected, type(owner).__name__
        for name in expected:
            button = getattr(owner, name)
            action_state.set_action_state(button, True)
            assert not button.isEnabled() and "modo de consulta" in button.toolTip(), name
        owner.close()


GUARDED = {
    "dashboard": ("btn_quick_member", "btn_quick_tx"),
    "members": ("btn_new", "btn_edit", "btn_toggle_active"),
    "production": ("btn_new", "btn_delivery", "btn_correct", "btn_annul"),
    "receiving": ("register", "correct", "confirm", "reject", "reverse"),
    "finance": ("btn_new_tx", "btn_link_member", "btn_correct", "btn_annul"),
    "sales": ("btn_new_sale", "btn_register_payment", "btn_cancel_sale"),
    "inventory": ("btn_physical_count", "btn_new_adjustment"),
    "costs": ("btn_new", "btn_edit", "btn_annul"),
}


def _window(w, role=UserRole.ADMINISTRADOR) -> MainWindow:
    QApplication.instance() or QApplication([])
    window = MainWindow(services=w.s)
    window._warn_storage_exposure = lambda: None
    window.set_authenticated_operator(_become(role))
    return window


def test_banner_and_buttons_follow_the_state_of_the_base(restored, monkeypatch):
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, text, *a: told.append((title, text)))
    window = _window(restored)
    try:
        banner = window.consult_banner
        assert not banner.isHidden()
        assert "Modo de consulta" in banner.lbl_state.text() and "cópia de segurança restaurada" in banner.lbl_state.text()
        assert f"«{guidance.BTN_RELEASE}»" in banner.lbl_step.text()  # sem outra estação: declaração
        for key, names in GUARDED.items():
            window._on_navigate(key)
            assert not banner.isHidden(), key
            screen = window.stack.currentWidget()
            for name in names:
                button = getattr(screen, name)
                assert not button.isEnabled(), (key, name)
                assert "modo de consulta" in button.toolTip(), (key, name)
        # Recuperar, consultar e copiar continuam disponíveis.
        window._on_navigate("backup")
        assert window.view_backup.btn_create_local.isEnabled()
        window._on_navigate("sync")
        assert window.view_sync.btn_release_generation.isEnabled()
        assert guidance.BTN_RELEASE in window.view_sync.lbl_recovery_step.text()
        # Ctrl+N não passa pelo botão.
        window._on_navigate("members")
        window._trigger_new_in_active_view()
        window._quick_new_transaction()
        assert [title for title, _text in told] == ["Modo de consulta"] * 2

        _set_status("ACTIVE")
        window._on_navigate("members")
        assert banner.isHidden() and window.view_members.btn_new.isEnabled()
        window._on_navigate("receiving")
        assert window.view_receiving.register.isEnabled() and not window.view_receiving.confirm.isEnabled()
    finally:
        window.close()


@pytest.mark.parametrize("role", [UserRole.CONSULTA, UserRole.FINANCEIRO, UserRole.TECNICO])
def test_profiles_without_sync_are_told_whom_to_ask(restored, role):
    window = _window(restored, role)
    try:
        assert not window.consult_banner.isHidden()
        assert "Peça ao Administrador ou ao Gestor" in window.consult_banner.lbl_step.text()
        assert window.consult_banner.btn_open_sync.isHidden()
    finally:
        window.close()


def test_logout_hides_the_banner_and_a_normal_base_never_shows_it(w):
    window = _window(w)
    try:
        assert window.consult_banner.isHidden() and window.view_members.btn_new.isEnabled()
        action_state.set_consult_mode(True, window)
        assert not window.view_members.btn_new.isEnabled()
        window._clear_session_state()
        assert not action_state.consult_mode_active()
    finally:
        window.close()


# --- Aviso antes de confirmar --------------------------------------------------------------------

@pytest.mark.parametrize("synced", [False, True])
def test_the_warning_matches_what_the_restore_does(
    db_session, backup_service, restore_coordinator, member_service, tmp_path, synced
):
    if synced:
        SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
        db_session.commit()
    member_service.create_member(d.MemberCreateDTO(name="Cooperada"))
    path = backup_service.create_backup(destination_dir=tmp_path).file_path
    predicted = restore_coordinator.inspect_restore_candidate(path).consult_mode
    assert (predicted.required, predicted.stations) == (synced, ())
    result = restore_coordinator.restore_backup(path)
    assert ("modo de consulta" in result.message) is synced
    with get_db_session() as session:
        statuses = [row.status for row in session.query(SyncGenerationModel)]
    assert statuses == (["RECOVERY_INCOMPLETE"] if synced else [])


def test_the_warning_names_the_stations_paired_in_the_copy(
    db_session, stations, backup_service, restore_coordinator, tmp_path
):
    path = backup_service.create_backup(destination_dir=tmp_path).file_path
    predicted = restore_coordinator.inspect_restore_candidate(path).consult_mode
    assert predicted.required is True and len(predicted.stations) == 1
    text = consult_mode_text(predicted)
    assert "modo de consulta" in text and f"«{predicted.stations[0]}»" in text


def test_confirmation_window_shows_the_warning():
    QApplication.instance() or QApplication([])
    from coopera.application.restore_coordinator import RestoreConsultModeDTO

    shown = {}
    for required in (True, False, None):
        dialog = ConfirmRestoreDialog({}, "a.coopera-backup", consult_mode=RestoreConsultModeDTO(required, ("<b>P</b>",)))
        shown[required] = dialog.lbl_consult_mode.text()
        dialog.close()
    assert "abre em modo de consulta" in shown[True] and "&lt;b&gt;P&lt;/b&gt;" in shown[True]
    assert "volta a aceitar lançamentos" in shown[False]
    assert "não foi possível conferir" in shown[None]


def test_names_used_in_the_guidance_are_the_buttons_on_the_screen(restored):
    window = _window(restored)
    try:
        view = window.view_sync
        assert {
            guidance.BTN_REQUEST: view.btn_request_evidence, guidance.BTN_ANSWER: view.btn_answer_request,
            guidance.BTN_COMPARE: view.btn_compare_evidence, guidance.BTN_SEND_EVENTS: view.btn_send_events,
            guidance.BTN_KEEP_EVENTS: view.btn_quarantine_events, guidance.BTN_APPLY: view.btn_apply_quarantine,
            guidance.BTN_READINESS: view.btn_release_readiness, guidance.BTN_RELEASE: view.btn_release_generation,
            guidance.BTN_ROTATE: view.btn_rotate_generation, guidance.BTN_REVOKE: view.btn_revoke_peer,
            guidance.BTN_REJOIN: view.btn_rejoin, guidance.BTN_PREPARE_JOIN: view.btn_prepare_join,
        }.items() == {(b.text(), b) for b in (
            view.btn_request_evidence, view.btn_answer_request, view.btn_compare_evidence, view.btn_send_events,
            view.btn_quarantine_events, view.btn_apply_quarantine, view.btn_release_readiness,
            view.btn_release_generation, view.btn_rotate_generation, view.btn_revoke_peer,
            view.btn_rejoin, view.btn_prepare_join,
        )}
    finally:
        window.close()
