# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Corrigir ou anular colheita e lançamento de caixa, com motivo e o antes e depois (C7 e C8, 22/12/2026)."""

import json
import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from coopera.application.dtos import (
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    MemberCreateDTO,
    MemberUpdateDTO,
    ProductionCostCreateDTO,
    ProductionCostUpdateDTO,
    ProductionRecordCreateDTO,
    TransactionCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import CooperaDomainError, EntityNotFoundError, ValidationError
from coopera.domain.value_objects import (
    AllocationMethod,
    CostCategory,
    PaymentMethod,
    TitleOriginType,
    TitleType,
    TransactionType,
    UserRole,
)
from coopera.infrastructure.database.models import (
    FinancialTransactionModel,
    ProductionRecordModel,
)
from coopera.presentation.dialogs.audit_details_dialog import (
    _format_audit_value,
    format_audit_details_ptbr,
)
from coopera.presentation.dialogs.production_dialog import ProductionDialog
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
from coopera.presentation.views.finance_view import FinanceView
from coopera.presentation.views.production_view import ProductionView
from tests.integration.test_numbers_on_paper_r6 import _Coop

D = Decimal
TODAY = date.today()


@pytest.fixture
def coop(db_session):
    app = QApplication.instance() or QApplication([])
    yield _Coop()
    app.processEvents()


def _harvest_dto(coop, product, **changes):
    return replace(
        ProductionRecordCreateDTO(
            production_date=TODAY, member_id=coop.member, product_id=product, quantity=D("900"), unit="kg",
            unit_price=D("10"), notes="Sol",
        ),
        **changes,
    )


def _cash_dto(**changes):
    return replace(
        TransactionCreateDTO(
            transaction_date=TODAY, description="Conta de luz", amount=D("900.00"),
            transaction_type=TransactionType.SAIDA, payment_method=PaymentMethod.PIX,
        ),
        **changes,
    )


def _last_audit(coop, entity):
    log = next(row for row in coop.svcs.audit_service.query_logs() if row.entity_name == entity)
    return log, json.loads(log.details_json)


def _harvest_total(coop):
    return coop.svcs.production_service.get_period_summary(TODAY, TODAY).total_economic_value


def _cash_balance(coop):
    return coop.svcs.finance_service.get_period_summary(TODAY, TODAY).net_balance


# --- Colheita -------------------------------------------------------------------------------------
def test_a_wrong_harvest_is_corrected_everywhere_and_the_audit_keeps_the_old_value(coop):
    service, cocoa, acai = coop.svcs.production_service, coop.product("Cacau"), coop.product("Açaí")
    record = service.record_production(_harvest_dto(coop, cocoa))
    assert _harvest_total(coop) == D("9000.00")

    service.correct_production(
        record.id, _harvest_dto(coop, acai, quantity=D("90")), reason="Digitei 900 em vez de 90"
    )

    (after,) = service.list_records()
    assert (after.product_name, after.quantity, after.total_value) == ("Açaí", D("90.000"), D("900.00"))
    assert _harvest_total(coop) == D("900.00")
    log, details = _last_audit(coop, "ProductionRecord")
    assert log.action.value == "UPDATE"
    assert details["reason"] == "Digitei 900 em vez de 90"
    assert set(details["changes"]) == {"product", "quantity", "total_value"}
    text = format_audit_details_ptbr(log.details_json)
    assert "Produto: antes Cacau, agora Açaí" in text
    assert "Quantidade: antes 900,0, agora 90,0" in text
    assert "Valor total: antes R$ 9.000,00, agora R$ 900,00" in text


def test_an_annulled_harvest_leaves_the_totals_but_not_the_database(coop, db_session):
    service = coop.svcs.production_service
    record = service.record_production(_harvest_dto(coop, coop.product("Cacau")))
    service.annul_production(record.id, reason="Lançada duas vezes")
    assert service.list_records() == []
    assert _harvest_total(coop) == 0
    assert db_session.get(ProductionRecordModel, record.id).deleted_at is not None
    log, details = _last_audit(coop, "ProductionRecord")
    assert (log.action.value, details["reason"], details["quantity"]) == ("DELETE", "Lançada duas vezes", "900.000")
    with pytest.raises(EntityNotFoundError):
        service.annul_production(record.id, reason="De novo")


# --- Caixa ----------------------------------------------------------------------------------------
def test_a_wrong_cash_entry_is_corrected_and_annulled(coop, db_session):
    service = coop.svcs.finance_service
    tx = service.record_transaction(_cash_dto())
    assert _cash_balance(coop) == D("-900.00")
    service.correct_transaction(tx.id, _cash_dto(amount=D("90.00")), reason="Um zero a mais")
    assert _cash_balance(coop) == D("-90.00")
    log, details = _last_audit(coop, "FinancialTransaction")
    assert details["changes"] == {"amount": {"before": "900.00", "after": "90.00"}}
    assert "Valor: antes R$ 900,00, agora R$ 90,00" in format_audit_details_ptbr(log.details_json)

    service.annul_transaction(tx.id, reason="Conta de outra casa")
    assert _cash_balance(coop) == 0
    assert db_session.get(FinancialTransactionModel, tx.id).deleted_at is not None


def test_cash_born_from_another_operation_is_corrected_at_its_origin(coop):
    svcs = coop.svcs
    product = coop.product("Cacau")
    coop.deliver(product, "10")
    coop.release(product, "10")
    sale = coop.sell(product, "10", "5")
    svcs.sale_service.register_sale_payment(sale.id, payment_date=TODAY, received_amount=D("50.00"))
    title = svcs.title_service.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE, issue_date=TODAY, first_due_date=TODAY, total_amount=D("30"),
            origin_type=TitleOriginType.MANUAL, description="Frete",
        )
    )[0]
    svcs.title_service.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=title.id, command_id=str(uuid4()), settlement_date=TODAY, amount=D("30")
        )
    )
    linked = svcs.finance_service.record_transaction(_cash_dto(description="Adubo"))
    svcs.cost_service.create_cost(
        ProductionCostCreateDTO(
            cost_date=TODAY, category=CostCategory.INPUTS, amount=D("900"), description="Adubo",
            allocation_method=AllocationMethod.PROPORTIONAL, financial_transaction_id=linked.id,
        )
    )
    before = _cash_balance(coop)
    entries = svcs.finance_service.list_transactions()
    assert len(entries) == 3
    where = []
    for tx in entries:
        for change in (
            lambda tx=tx: svcs.finance_service.correct_transaction(tx.id, _cash_dto(), reason="Teste"),
            lambda tx=tx: svcs.finance_service.annul_transaction(tx.id, reason="Teste"),
        ):
            with pytest.raises(ValidationError) as refusal:
                change()
            where.append(str(refusal.value))
    assert {"Vendas" in w or "Títulos" in w or "custo" in w for w in where} == {True}
    assert len(set(where)) == 3
    assert _cash_balance(coop) == before


# --- Regras comuns --------------------------------------------------------------------------------
def test_correction_needs_a_reason_a_change_valid_data_and_permission(coop):
    harvests, cash, product = coop.svcs.production_service, coop.svcs.finance_service, coop.product("Cacau")
    record = harvests.record_production(_harvest_dto(coop, product))
    tx = cash.record_transaction(_cash_dto())
    good, future = _harvest_dto(coop, product, quantity=D("9")), TODAY + timedelta(days=30)
    refused = [
        (lambda: harvests.correct_production(record.id, good, reason="  "), "motivo"),
        (lambda: harvests.annul_production(record.id, reason=""), "motivo"),
        (lambda: cash.correct_transaction(tx.id, _cash_dto(amount=D(1)), reason="x"), "motivo"),
        (lambda: cash.annul_transaction(tx.id, reason=""), "motivo"),
        (lambda: harvests.correct_production(record.id, _harvest_dto(coop, product), reason="Nada"), "Nada foi alterado"),
        (lambda: cash.correct_transaction(tx.id, _cash_dto(), reason="Nada"), "Nada foi alterado"),
        (lambda: harvests.correct_production(record.id, replace(good, production_date=future), reason="Data"), "data"),
        (lambda: cash.correct_transaction(tx.id, _cash_dto(transaction_date=future), reason="Data"), "data"),
        (lambda: cash.correct_transaction(tx.id, _cash_dto(amount=D(0)), reason="Zero"), "valor"),
    ]
    for call, message in refused:
        with pytest.raises(CooperaDomainError, match=f"(?i){message}"):
            call()
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username="so.leitura", full_name="Leitura", role=UserRole.CONSULTA)
    )
    for call in (
        lambda: harvests.correct_production(record.id, good, reason="Sem permissão"),
        lambda: harvests.annul_production(record.id, reason="Sem permissão"),
        lambda: cash.correct_transaction(tx.id, _cash_dto(amount=D(1)), reason="Sem permissão"),
        lambda: cash.annul_transaction(tx.id, reason="Sem permissão"),
    ):
        with pytest.raises(CooperaDomainError):
            call()
    assert harvests.list_records()[0].quantity == D("900.000")
    assert cash.list_transactions()[0].amount == D("900.00")


def test_an_inactive_member_does_not_block_the_correction_of_an_old_record(coop):
    product = coop.product("Cacau")
    record = coop.svcs.production_service.record_production(_harvest_dto(coop, product))
    coop.svcs.member_service.deactivate_member(coop.member)
    fixed = coop.svcs.production_service.correct_production(
        record.id, _harvest_dto(coop, product, quantity=D("90")), reason="Quantidade"
    )
    assert fixed.quantity == D("90.000")


# --- C8: a auditoria dos cadastros ----------------------------------------------------------------
def test_edits_record_before_and_after_without_exposing_personal_data(coop):
    svcs = coop.svcs
    member = svcs.member_service.create_member(MemberCreateDTO(name="Rita", community="Vila", phone="91 99999-0000"))
    svcs.member_service.update_member(
        MemberUpdateDTO(id=member.id, name="Rita Souza", community="Ramal", phone="91 98888-1111",
                        admission_date=member.admission_date)
    )
    log, details = _last_audit(coop, "Member")
    assert details["changes"]["name"] == {"before": "Rita", "after": "Rita Souza"}
    assert details["changes"]["community"] == {"before": "Vila", "after": "Ramal"}
    assert "phone" in details["changes"]
    assert "9999" not in log.details_json
    assert "8888" not in log.details_json


def test_editing_a_cost_keeps_its_cash_link_and_shows_the_old_amount(coop):
    tx = coop.svcs.finance_service.record_transaction(_cash_dto())
    cost = coop.svcs.cost_service.create_cost(
        ProductionCostCreateDTO(
            cost_date=TODAY, category=CostCategory.INPUTS, amount=D("900"), description="Adubo",
            allocation_method=AllocationMethod.PROPORTIONAL, financial_transaction_id=tx.id,
        )
    )
    saved = coop.svcs.cost_service.update_cost(
        ProductionCostUpdateDTO(
            id=cost.id, cost_date=TODAY, category=CostCategory.INPUTS, amount=D("90"), description="Adubo",
            allocation_method=AllocationMethod.PROPORTIONAL,
        ),
        reason="Faltou a vírgula",
    )
    assert saved.financial_transaction_id == tx.id
    assert _last_audit(coop, "ProductionCost")[1]["changes"] == {"amount": {"before": "900.00", "after": "90.00"}}


@pytest.mark.parametrize(
    ("key", "stored", "shown"),
    [
        ("quantity", "500.250", "500,25"),
        ("quantity", "1500.000", "1.500,0"),
        ("amount", "1234.50", "R$ 1.234,50"),
        ("unit_price", "3.33", "R$ 3,33"),
        ("rate_percent", "7.50", "7,50%"),
        ("app_version", "0.9", "0.9"),
        ("reference", "10.20.30", "10.20.30"),
    ],
)
def test_audit_numbers_are_written_the_brazilian_way(key, stored, shown):
    assert _format_audit_value(key, stored) == shown


# --- Telas ----------------------------------------------------------------------------------------
@pytest.fixture
def boxes(monkeypatch):
    seen = []
    for kind in ("warning", "critical", "information"):
        monkeypatch.setattr(QMessageBox, kind, lambda *a, **k: seen.append(a[2]))
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **k: seen.append(a[2]) or QMessageBox.StandardButton.No
    )
    return seen


def _answer_annul(monkeypatch, reason):
    def answer(dialog):
        assert (dialog.okButtonText(), dialog.cancelButtonText()) == ("Anular", "Voltar")
        assert re.search(r"90,0 kg|R\$ 90,00", dialog.labelText())
        dialog.setTextValue(reason or "")
        return reason is not None

    monkeypatch.setattr(QInputDialog, "exec", answer)


def test_harvest_screen_corrects_and_annuls(coop, boxes, monkeypatch):
    svcs, product = coop.svcs, coop.product("Cacau")
    svcs.production_service.record_production(_harvest_dto(coop, product))
    view = ProductionView(svcs.production_service, svcs.member_service, svcs.product_service)
    view.refresh()
    assert not view.btn_correct.isEnabled()
    view.table.selectRow(0)
    assert view.btn_correct.isEnabled()
    assert view.btn_annul.isEnabled()

    def fill(dialog):
        assert (dialog.quantity_input.text(), dialog.price_input.text(), dialog.total_input.text()) == (
            "900,0", "10,00", "9.000,00",
        )
        dialog.quantity_input.setText("90")
        dialog.save_btn.click()
        assert dialog.result() == 0
        assert boxes.pop() == "Escreva o motivo da correção. Use pelo menos 3 letras."
        dialog.reason_input.setText("Um zero a mais")
        dialog.save_btn.click()
        return dialog.result()

    monkeypatch.setattr(ProductionDialog, "exec", fill)
    view.correct_selected()  # direto: exceção dentro de um clique some no Qt
    assert boxes == []
    assert _harvest_total(coop) == D("900.00")

    view.table.selectRow(0)
    _answer_annul(monkeypatch, None)
    view.btn_annul.click()
    assert _harvest_total(coop) == D("900.00")
    _answer_annul(monkeypatch, "Não existiu")
    view.btn_annul.click()
    assert _harvest_total(coop) == 0


def test_cash_screen_corrects_annuls_and_points_to_the_origin(coop, boxes, monkeypatch):
    svcs = coop.svcs
    svcs.finance_service.ensure_default_categories()
    category = next(c for c in svcs.finance_service.list_categories() if c.category_type == TransactionType.SAIDA)
    svcs.finance_service.record_transaction(_cash_dto(category_id=category.id, member_id=coop.member, notes="Nota"))
    view = FinanceView(svcs.finance_service, svcs.member_service)
    view.refresh()
    view.table.selectRow(0)

    def fill(dialog):
        dto = dialog.get_dto()
        assert (dialog.radio_saida.isChecked(), dialog.radio_entrada.isChecked()) == (True, False)
        assert (dto.category_id, dto.member_id, dto.payment_method, dto.notes) == (
            category.id, coop.member, PaymentMethod.PIX, "Nota",
        )
        dialog.amount_input.setText("90,00")
        dialog.reason_input.setText("Um zero a mais")
        dialog.save_btn.click()
        return dialog.result()

    monkeypatch.setattr(TransactionDialog, "exec", fill)
    view.correct_selected()  # direto: exceção dentro de um clique some no Qt
    assert boxes == []
    assert _cash_balance(coop) == D("-90.00")
    view.table.selectRow(0)
    _answer_annul(monkeypatch, "Não existiu")
    view.btn_annul.click()
    assert _cash_balance(coop) == 0


def test_typed_harvest_total_is_kept_and_a_contradiction_is_asked(coop, boxes):
    svcs, _ = coop.svcs, coop.product("Cacau")
    dialog = ProductionDialog(svcs.member_service.list_members(), svcs.product_service.list_products())
    dialog.member_combo.setCurrentIndex(0)
    dialog.product_combo.setCurrentIndex(0)
    dialog.total_input.setText("500,00")
    dialog._on_total_edited("500,00")
    dialog.quantity_input.setText("100")
    assert dialog.total_input.text() == "500,00"
    dialog.price_input.setText("10")
    assert dialog.total_input.text() == "1.000,00"
    dialog.total_input.setText("500,00")
    dialog.save_btn.click()
    assert dialog.result() == 0
    assert "R$ 1.000,00" in boxes[-1]
    assert "R$ 500,00" in boxes[-1]


def test_closing_a_filled_cash_form_asks_first(coop, boxes):
    dialog = TransactionDialog(coop.svcs.finance_service.list_categories(), [])
    dialog.show()
    dialog.reject()
    assert boxes == []
    assert not dialog.isVisible()
    dialog.show()
    dialog.desc_input.setText("Frete")
    dialog.reject()
    assert dialog.isVisible()
    assert "ainda não foi gravado" in boxes[-1]
    dialog.desc_input.clear()
    dialog.reject()


# --- Outra estação --------------------------------------------------------------------------------
def test_an_annulment_reaches_the_other_station(coop, db_session):
    """A anulação feita em outra estação também sai dos totais daqui, e a daqui vai no próximo envio."""
    from sqlalchemy import select

    from coopera.application.sync.activation_service import SyncActivationService
    from coopera.application.sync.reconciliation_service import SyncReconciliationService
    from coopera.config import config
    from coopera.domain.value_objects import SyncOperation
    from coopera.infrastructure.database.models import (
        SyncEntityHeadModel,
        SyncEventModel,
        SyncInboxEventModel,
    )
    from tests.integration.test_sync_three_stations import _event, _ingest

    generation = SyncActivationService(db_session).execute_initial_hub_activation(
        local_device_id=config.sync.device_id
    )
    service, product = coop.svcs.production_service, coop.product("Cacau")
    harvests = [service.record_production(_harvest_dto(coop, product)) for _ in range(2)]
    entry = coop.svcs.finance_service.record_transaction(_cash_dto())
    assert (_harvest_total(coop), _cash_balance(coop)) == (D("18000.00"), D("-900.00"))

    db_session.expire_all()
    remote, now = [], datetime.now(UTC)
    for kind, model, record in (
        ("ProductionRecord", ProductionRecordModel, harvests[0]),
        ("FinancialTransaction", FinancialTransactionModel, entry),
    ):
        row = db_session.get(model, record.id)
        raw = {column.name: getattr(row, column.name) for column in model.__table__.columns}
        head = db_session.scalar(select(SyncEntityHeadModel).where(SyncEntityHeadModel.entity_id == record.id))
        remote.append(
            _event(
                gen_id=generation, origin="estacao-b", sequence=len(remote) + 1, entity_type=kind,
                raw=raw | {"deleted_at": now, "updated_at": now, "version": row.version + 1},
                operation=SyncOperation.DELETE, base_version=row.version, base_state_hash=head.state_hash,
            )
        )
    _ingest(db_session, generation, "estacao-b", remote)
    summary = SyncReconciliationService(db_session).reconcile_origin_stream("estacao-b")
    refusals = db_session.scalars(select(SyncInboxEventModel.rejection_reason)).all()
    assert (summary.applied_count, summary.conflict_count) == (2, 0), refusals
    assert (_harvest_total(coop), _cash_balance(coop)) == (D("9000.00"), 0)

    service.annul_production(harvests[1].id, reason="Lançada duas vezes")
    sent = db_session.scalars(select(SyncEventModel).where(SyncEventModel.entity_id == harvests[1].id)).all()
    assert [event.operation for event in sent] == ["CREATE", "DELETE"]
