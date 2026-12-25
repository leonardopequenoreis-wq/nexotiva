# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ações raras que quase não tinham teste (achado Q8 da análise de QA de 25/12/2026).

São os botões que alguém aperta uma vez por ano: compensar um estorno duplicado, atestar um saldo antigo,
liberar a sincronização por declaração. Cada um é exercitado no caminho certo e na falha, porque foi numa
falha silenciosa dessas que apareceu o Q3.
"""

import os
import sqlite3
import sys
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QHelpEvent, QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QToolTip,
)
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

import coopera.main as entry
from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    ContributionPolicyCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    audit_action_label,
)
from coopera.application.report_service import ReportService
from coopera.application.session_context import SessionContext
from coopera.application.sync.management_service import SyncManagementService
from coopera.application.sync.recovery_readiness import RecoveryReleaseResultDTO
from coopera.domain.exceptions import PermissionDeniedError, SyncCausalError, ValidationError
from coopera.domain.value_objects import AuditAction, DocumentStatus, UserRole
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.migration_service import database_file_exists
from coopera.infrastructure.database.models import SalePaymentModel, SalePaymentReviewModel
from coopera.presentation.components.date_field import DateField
from coopera.presentation.components.screen_feedback import NOT_SAVED
from coopera.presentation.components.table_utils import configure_responsive_table
from coopera.presentation.dialogs import sale_payments_dialog as payments
from coopera.presentation.dialogs.reset_password_dialog import ResetPasswordDialog
from coopera.presentation.views import commercial_operations_panel as operations
from coopera.presentation.views import planning_view, receiving_view
from coopera.presentation.views.audit_view import AuditLogView
from coopera.presentation.views.backup_view import BackupView
from coopera.presentation.views.contribution_panel import ContributionPolicyPanel
from coopera.presentation.views.documents_panel import DocumentsPanel
from coopera.presentation.views.inventory_view import InventoryView
from coopera.presentation.views.management_view import ManagementView
from coopera.presentation.views.sync_view import SyncView
from coopera.utils import path_validation
from tests.integration import test_refused_commands_leave_no_trace as scenario
from tests.integration.test_duplicate_reversal_compensation_d3 import (
    _cash_balance,
    _paid_sale,
    _remote_reversal,
)
from tests.integration.test_inc210_legacy_attestation import _make_legacy
from tests.integration.test_sale_payment_settlement import _seed_pending_sale
from tests.integration.test_ux_jornada_09_sincronizacao import _make_user

w = scenario.w
YES, NO = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No
TODAY = date.today()


@pytest.fixture(autouse=True)
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def told(monkeypatch):
    """O que foi dito à pessoa. ``told.answer`` responde às perguntas."""
    said = SimpleNamespace(messages=[], answer=YES)

    def note(kind):
        def show(_parent, title="", text="", *_args, **_kwargs):
            said.messages.append((kind, title, text))
            return said.answer

        return show

    for kind in ("information", "warning", "critical", "question"):
        monkeypatch.setattr(QMessageBox, kind, note(kind))
    return said


@pytest.fixture
def sold(test_engine):
    """Venda antiga de R$ 1.225,00 a receber, lançada pelo administrador."""
    sv = build_application_services()
    return SimpleNamespace(sv=sv, sale=_seed_pending_sale(sv)[1])


@pytest.fixture
def manager():
    with SessionContext.scope_user(_make_user(UserRole.GESTOR, "gestor.sede")):
        yield


@pytest.fixture
def save_as(monkeypatch, tmp_path):
    """Escolhe o arquivo de destino das exportações; ``None`` é desistir."""

    def choose(name):
        path = str(tmp_path / name) if name else ""
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: (path, ""))
        return tmp_path / name if name else None

    return choose


def _broken(*_args, **_kwargs):
    raise OSError("disco cheio")


# --- Livro de Baixas ----------------------------------------------------------------------------------


def _reason_given(monkeypatch, reason="Conferido no caderno"):
    asked = []

    class Reason(QDialog):
        receipt = ""

        def __init__(self, title, explanation, **_kwargs):
            super().__init__()
            asked.append((title, explanation))
            self.reason = reason

        def exec(self):
            return QDialog.DialogCode.Accepted if reason else QDialog.DialogCode.Rejected

    monkeypatch.setattr(payments, "ReasonDialog", Reason)
    return asked


def _ledger(sv, sale_id):
    dialog = payments.SalePaymentsDialog(sv.sale_service, sv.sale_service.get_sale(sale_id))
    dialog.table.selectRow(0)
    return dialog


@pytest.fixture
def twice_reversed(db_session):
    """Uma baixa de R$ 400 que entrou no caixa e foi estornada na Sede e no posto."""
    sv = build_application_services()
    sale, payment = _paid_sale(sv, db_session, in_finance=True)
    with SessionContext.scope_user(_make_user(UserRole.GESTOR, "gestor.sede")):
        sv.sale_service.reverse_sale_payment(payment.id, reason="Cheque sem fundo")
        _remote_reversal(sv, db_session, sale, payment, "3b9d2f0c-6d1e-4a57-9c43-1f2e8a7b6c5d", in_finance=True)
        assert _cash_balance(db_session) == Decimal("-400.00")
        yield SimpleNamespace(sv=sv, sale=sale)


def test_compensating_a_duplicate_reversal_puts_the_money_back(twice_reversed, db_session, told, monkeypatch):
    asked = _reason_given(monkeypatch)
    dialog = _ledger(twice_reversed.sv, twice_reversed.sale.id)
    dialog._compensate_selected()
    ((title, text),) = asked
    assert title == "Compensar estorno duplicado"
    assert "R$ 400,00" in text and "2 saídas" in text and "Lançar 1 entrada" in text
    db_session.expire_all()
    assert _cash_balance(db_session) == Decimal("0.00")
    assert dialog.changed and told.messages[-1][1] == "Compensação registrada"
    dialog._compensate_selected()  # nada mais a compensar: não pergunta nem grava
    assert len(asked) == 1 and _cash_balance(db_session) == Decimal("0.00")


@pytest.mark.parametrize(
    ("failure", "kind", "title", "text"),
    [
        (OSError("disco cheio"), "critical", "Não foi gravado", NOT_SAVED),
        (ValidationError("Já compensado."), "warning", "Compensação não registrada", "Já compensado."),
    ],
)
def test_a_failed_compensation_is_told(twice_reversed, db_session, told, monkeypatch, failure, kind, title, text):
    _reason_given(monkeypatch)
    dialog = _ledger(twice_reversed.sv, twice_reversed.sale.id)

    def fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(twice_reversed.sv.sale_service, "compensate_duplicate_reversal", fail)
    dialog._compensate_selected()
    assert told.messages == [(kind, title, text)]
    assert not dialog.changed and _cash_balance(db_session) == Decimal("-400.00")


def test_giving_up_the_reason_compensates_nothing(twice_reversed, db_session, told, monkeypatch):
    _reason_given(monkeypatch, reason="")
    _ledger(twice_reversed.sv, twice_reversed.sale.id)._compensate_selected()
    assert told.messages == [] and _cash_balance(db_session) == Decimal("-400.00")


@pytest.fixture
def look_alike(sold, manager):
    """Duas baixas iguais no mesmo dia, uma de cada estação: "Possível duplicidade"."""
    for _ in range(2):
        sold.sv.sale_service.register_sale_payment(sold.sale.id, received_amount="300,00")
    with get_session_factory()() as session:
        rows = session.scalars(select(SalePaymentModel).order_by(SalePaymentModel.created_at)).all()
        rows[1].device_id = "outra-estacao"
        session.commit()
    return sold


def test_confirming_two_equal_payments_keeps_both(look_alike, told, monkeypatch):
    asked = _reason_given(monkeypatch)
    dialog = _ledger(look_alike.sv, look_alike.sale.id)
    dialog._confirm_distinct_selected()
    ((_, text),) = asked
    assert text.count("R$ 300,00") == 2 and "As duas continuam contando" in text
    ledger = look_alike.sv.sale_service.get_payment_ledger(look_alike.sale.id)
    assert ledger.received_amount == Decimal("600.00") and not any(entry.duplicate_of for entry in ledger.entries)
    with get_session_factory()() as session:
        assert session.scalars(select(SalePaymentReviewModel)).one().reason == "Conferido no caderno"
    assert dialog.changed


@pytest.mark.parametrize(
    ("failure", "title"), [(OSError("x"), "Não foi gravado"), (ValidationError("Já conferidas."), "Conferência não registrada")]
)
def test_a_failed_review_of_equal_payments_is_told(look_alike, told, monkeypatch, failure, title):
    _reason_given(monkeypatch)
    dialog = _ledger(look_alike.sv, look_alike.sale.id)

    def fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(look_alike.sv.sale_service, "confirm_distinct_payments", fail)
    dialog._confirm_distinct_selected()
    assert [message[1] for message in told.messages] == [title] and not dialog.changed


@pytest.fixture
def old_sale(sold, manager):
    with get_session_factory()() as session:
        _make_legacy(session, sold.sale.id)
    return sold


def _attest(monkeypatch, amount="500,00", reason="Dois recibos"):
    def fill(dialog):
        dialog.amount_input.setText(amount)
        dialog.reason_input.setText(reason)
        dialog._confirm()
        return dialog.result()

    monkeypatch.setattr(payments.AttestLegacyBalanceDialog, "exec", fill)


def test_attesting_an_old_balance_from_the_screen(old_sale, told, monkeypatch):
    _attest(monkeypatch)
    dialog = _ledger(old_sale.sv, old_sale.sale.id)
    dialog._attest_legacy_balance()
    assert told.messages[-1][1] == "Saldo atestado" and dialog.changed
    ledger = old_sale.sv.sale_service.get_payment_ledger(old_sale.sale.id)
    assert ledger.received_amount == Decimal("500.00") and ledger.review_flags == ()


def test_q3_a_failure_while_attesting_is_no_longer_silent(old_sale, told, monkeypatch):
    _attest(monkeypatch)
    dialog = _ledger(old_sale.sv, old_sale.sale.id)
    monkeypatch.setattr(old_sale.sv.sale_service, "attest_legacy_balance", _broken)
    dialog._attest_legacy_balance()
    assert told.messages == [("critical", "Não foi gravado", NOT_SAVED)]
    assert not dialog.changed


def test_q3_a_failure_while_reading_the_evidence_is_told_too(old_sale, told, monkeypatch):
    monkeypatch.setattr(payments.AttestLegacyBalanceDialog, "exec", lambda _dialog: pytest.fail("abriu o formulário"))
    dialog = _ledger(old_sale.sv, old_sale.sale.id)
    monkeypatch.setattr(old_sale.sv.sale_service, "get_legacy_attestation_evidence", _broken)
    dialog._attest_legacy_balance()
    assert [message[:2] for message in told.messages] == [("warning", "Não foi possível abrir")]
    assert "Nada foi gravado" in told.messages[0][2] and not dialog.changed


@pytest.mark.parametrize(
    ("amount", "reason", "title"),
    [("abc", "Recibo", "Valor inválido"), ("500,00", "  ", "Motivo obrigatório"), ("99999,00", "Recibo", "Saldo não atestado")],
)
def test_attestation_refuses_what_is_missing_or_wrong(old_sale, told, monkeypatch, amount, reason, title):
    _attest(monkeypatch, amount, reason)
    dialog = _ledger(old_sale.sv, old_sale.sale.id)
    dialog._attest_legacy_balance()
    assert [message[1] for message in told.messages] == [title]
    assert old_sale.sv.sale_service.get_payment_ledger(old_sale.sale.id).entries == []


# --- Contribuições, documentos, operações e estoque ---------------------------------------------------


def test_closing_a_contribution_policy(test_engine, manager, told, monkeypatch):
    sv = build_application_services()
    sv.contribution_service.create_policy(
        ContributionPolicyCreateDTO("Taxa 2026", "ALL", Decimal(5), TODAY - timedelta(days=9))
    )
    panel = ContributionPolicyPanel(sv.contribution_service, sv.member_service)
    panel.refresh()
    panel.policies_table.selectRow(0)
    told.answer = NO
    panel.close_selected_policy()
    assert sv.contribution_service.list_policies()[0].effective_to is None

    told.answer = YES
    monkeypatch.setattr(sv.contribution_service, "close_policy", _broken)
    panel.close_selected_policy()
    assert told.messages[-1] == ("critical", "Não foi gravado", NOT_SAVED)
    monkeypatch.undo()

    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: YES)
    panel.close_selected_policy()
    assert sv.contribution_service.list_policies()[0].effective_to == TODAY


def _fill_document(monkeypatch, *, title, member=None):
    """Preenche o formulário de documento, aperta Salvar e, se ele não fechar, desiste."""

    def fill(dialog):
        if member is not None:
            entity = next(c for c in dialog.findChildren(QComboBox) if c.accessibleName() == "Vínculo do documento")
            entity.setCurrentIndex(entity.findText("Cooperado"))
            people = next(
                c for c in dialog.findChildren(QComboBox) if c.accessibleName() == "Cooperado vinculado ao documento"
            )
            people.setCurrentIndex(max(0, people.findData(member)))
        field = next(e for e in dialog.findChildren(QLineEdit) if e.accessibleName() == "Título do documento")
        field.setText(title)
        next(b for b in dialog.findChildren(QPushButton) if b.text() == "Salvar").click()
        return dialog.result()

    monkeypatch.setattr(QDialog, "exec", fill)


def test_registering_a_document_and_changing_its_status(test_engine, manager, told, monkeypatch):
    sv = build_application_services()
    member = sv.member_service.create_member(MemberCreateDTO(name="Produtora Ana"))
    panel = DocumentsPanel(sv.document_service, sv.member_service)

    _fill_document(monkeypatch, title="   ")
    panel._on_new_document()
    _fill_document(monkeypatch, title="CAF", member="nenhum")
    panel._on_new_document()
    assert [message[1] for message in told.messages] == ["Título obrigatório", "Cooperado não selecionado"]
    assert sv.document_service.list_documents() == []

    _fill_document(monkeypatch, title="CAF 2026", member=member.id)
    panel._on_new_document()
    (document,) = sv.document_service.list_documents()
    assert (document.title, document.entity_id) == ("CAF 2026", member.id)

    panel.table.clearSelection()
    panel.table.setCurrentCell(-1, -1)
    panel._on_change_status(DocumentStatus.VALIDATED)  # sem nada escolhido, nada acontece
    assert sv.document_service.list_documents()[0].status == document.status == DocumentStatus.PENDING.value
    panel.table.selectRow(0)
    panel._on_change_status(DocumentStatus.VALIDATED)
    assert sv.document_service.list_documents()[0].status == DocumentStatus.VALIDATED.value
    panel.table.selectRow(0)
    monkeypatch.setattr(sv.document_service, "update_status", _broken)
    panel._on_change_status(DocumentStatus.PENDING)
    assert told.messages[-1] == ("critical", "Não foi gravado", NOT_SAVED)


def test_confirming_the_price_of_an_accepted_delivery(told):
    delivery = SimpleNamespace(id="e1", delivery_date=TODAY, accepted_quantity=Decimal(20), unit="kg")
    prices = []

    def confirm(_delivery_id, price):
        prices.append(price)
        if price == Decimal(1):
            raise ValidationError("Preço já confirmado.")
        if price == Decimal(2):
            raise OSError("disco cheio")
        return "atualizada"

    dialog = operations.ConfirmDeliveryPriceDialog(SimpleNamespace(confirm_operation_delivery_price=confirm), delivery)
    for typed in ("dez", "1", "2"):
        dialog.price_input.setText(typed)
        dialog.btn_save.click()
        assert dialog.result() != QDialog.DialogCode.Accepted
    assert [message[0] for message in told.messages] == ["warning", "warning", "critical"]
    dialog.price_input.setText("10,50")
    dialog.btn_save.click()
    assert dialog.result() == QDialog.DialogCode.Accepted and dialog.updated_delivery == "atualizada"
    assert prices[-1] == Decimal("10.50")


def test_giving_a_unit_to_an_old_stock_record(test_engine, manager, told, monkeypatch):
    sv = build_application_services()
    sv.product_service.create_product(ProductCreateDTO(name="Cacau"))
    view = InventoryView(sv.inventory_service, sv.product_service)
    table = view.table_kardex
    view._regularize_selected()
    assert told.messages[-1][2] == "Selecione um registro no histórico."

    table.setRowCount(2)
    for row, recorded in enumerate(("kg", None)):
        item = QTableWidgetItem("25/12/2026")
        item.setData(Qt.ItemDataRole.UserRole, (f"mov-{row}", recorded))
        table.setItem(row, 0, item)
    table.setCurrentCell(0, 0)
    view._regularize_selected()
    assert told.messages[-1][2] == "O registro selecionado já possui unidade."

    saved, answers = [], iter([("", False), ("kg", True), ("", False), ("kg", True), ("Caderno, folha 3", True)])
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: next(answers))
    monkeypatch.setattr(sv.inventory_service, "regularize_legacy_unit", lambda *args: saved.append(args))
    monkeypatch.setattr(view, "refresh", lambda: None)
    table.setCurrentCell(1, 0)
    view._regularize_selected()  # desistiu da unidade
    view._regularize_selected()  # desistiu do documento
    assert saved == []
    view._regularize_selected()
    assert saved == [("mov-1", "kg", "Caderno, folha 3")]


# --- Exportações --------------------------------------------------------------------------------------


def test_exports_write_the_file_or_say_why_not(w, told, save_as, monkeypatch):
    s = w.s
    management = ManagementView(s.management_service)
    planning = planning_view.PlanningView(s.planning_service)
    receiving = receiving_view.ReceivingView(s.receiving_service, s.member_service, s.product_service)
    management.start.setDate(date(TODAY.year, 1, 1))
    management.refresh()
    receiving.filter.setCurrentIndex(next(i for i in range(receiving.filter.count()) if not receiving.filter.itemData(i)))
    receiving.refresh()
    receiving.table.selectRow(0)
    planning._export()  # sem cenário calculado, nem pergunta o arquivo
    planning.current = ("kg", "valores", None)
    monkeypatch.setattr(s.planning_service, "export", lambda _values, path, unit: open(path, "w").close())

    screens = (
        (management._export, "analise.xlsx", s.management_service, "export"),
        (planning._export, "cenario.xlsx", s.planning_service, "export"),
        (receiving._export_position, "custodia.xlsx", s.receiving_service, "export_custody_position"),
        (receiving._export, "recibo.pdf", s.receiving_service, "export_receipt"),
    )
    for export, name, _service, _method in screens:
        save_as(None)
        export()
        target = save_as(name)
        export()
        assert target.is_file(), name
    assert [m for m in told.messages if m[0] in ("warning", "critical")] == []

    for export, name, service, method in screens:
        monkeypatch.setattr(service, method, _broken)
        before = len(told.messages)
        save_as("outro-" + name)
        export()
        assert told.messages[before:], f"{name}: a falha passou em silêncio"
        assert told.messages[-1][0] in ("warning", "critical")


def test_report_uses_the_native_pdf_engine_when_none_is_given(test_engine, manager, tmp_path, monkeypatch):
    service = ReportService()
    monkeypatch.setattr(service, "pdf_renderer", None)
    path = service.render_html_to_pdf("<p>Olá</p>", tmp_path / "teste.pdf")
    assert path.read_bytes().startswith(b"%PDF")
    monkeypatch.setitem(sys.modules, "coopera.infrastructure.reports.pyside_pdf_renderer", None)
    with pytest.raises(RuntimeError, match="Nenhum motor"):
        service.render_html_to_pdf("<p>Olá</p>", tmp_path / "outro.pdf")


def test_audit_export_failures_each_have_their_message(test_engine, told):
    with SessionContext.scope_user(_make_user(UserRole.ADMINISTRADOR, "admin.qa")):
        view = AuditLogView(build_application_services().audit_service)
        view._handle_export_error(PermissionDeniedError("x"))
        view._handle_export_error(ValidationError("Período inválido."))
        view._handle_export_error(OSError("C:/Users/fulano: negado"))
    kinds = [(kind, title) for kind, title, _ in told.messages]
    assert kinds[:2] == [("warning", "Permissão Insuficiente"), ("warning", "Exportação Não Realizada")]
    assert kinds[2][0] == "critical" and "fulano" not in told.messages[2][2]


def test_a_failed_copy_unlocks_the_screen(test_engine, told):
    with SessionContext.scope_user(_make_user(UserRole.ADMINISTRADOR, "admin.qa")):
        sv = build_application_services()
        view = BackupView(sv.backup_service, sv.restore_coordinator)
        for domain, expected in ((True, "Cópia Não Criada"), (False, "Falha no Backup")):
            view.worker = SimpleNamespace(last_error_is_domain=domain, isRunning=lambda: False)
            view._set_buttons_enabled(False)
            view.progress_bar.setVisible(True)
            view._on_backup_error("Sem espaço no pendrive.")
            assert told.messages[-1][1] == expected and "Sem espaço no pendrive." in told.messages[-1][2]
            assert view.progress_bar.isHidden()
        view.worker = None


# --- Sincronização ------------------------------------------------------------------------------------


@pytest.fixture
def sync_screen(test_engine, monkeypatch):
    with SessionContext.scope_user(_make_user(UserRole.ADMINISTRADOR, "admin.qa")):
        view = SyncView(build_application_services().sync_service)
        monkeypatch.setattr(view, "refresh", lambda: None)
        yield view


def test_releasing_the_sync_by_declaration(sync_screen, told, monkeypatch):
    calls = []
    result = RecoveryReleaseResultDTO("g", "l", "2026-12-25T10:00:00+00:00", "ACTIVE", (), (), 42, True)
    monkeypatch.setattr(
        sync_screen.sync_service, "release_recovered_generation", lambda **kwargs: calls.append(kwargs) or result
    )
    declared = {"text": None}
    monkeypatch.setattr(sync_screen, "_prompt_required_text", lambda *_a, **_k: declared["text"])
    sync_screen._release_by_declaration()
    assert calls == [] and told.messages == []

    declared["text"], told.answer = "Só este computador usou a base.", NO
    sync_screen._release_by_declaration()
    assert calls == [] and "podem se perder" in told.messages[-1][2]

    told.answer = YES
    sync_screen._release_by_declaration()
    assert calls == [{"confirmed_peer_ids": (), "no_peer_declaration": "Só este computador usou a base."}]
    assert "continua a partir de 42" in told.messages[-1][2]

    def refuse(**_kwargs):
        raise SyncCausalError("Ainda falta a cópia de segurança.")

    monkeypatch.setattr(sync_screen.sync_service, "release_recovered_generation", refuse)
    sync_screen._release_by_declaration()
    assert told.messages[-1][:2] == ("warning", "Sincronização não liberada")


def test_what_is_missing_to_release(sync_screen, told, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: shown.append((box.icon(), box.text())))
    sync_screen._on_release_readiness()
    if not shown:  # base que nunca ligou a sincronização: o serviço recusa, e a tela explica
        assert told.messages[-1][:2] == ("warning", "O que falta para liberar")
    readiness = SimpleNamespace(ready=False, recovery_pending=False)
    monkeypatch.setattr(sync_screen.sync_service, "get_recovery_readiness", lambda: readiness)
    sync_screen._on_release_readiness()
    assert shown[-1][0] == QMessageBox.Icon.Warning and "Não há recuperação pendente" in shown[-1][1]
    monkeypatch.setattr(sync_screen.sync_service, "get_recovery_readiness", _broken)
    sync_screen._on_release_readiness()
    assert told.messages[-1][:2] == ("warning", "O que falta para liberar")


def test_versions_of_the_hub_wait_for_the_next_exchange_when_the_base_is_busy():
    undone = []
    session = SimpleNamespace(rollback=lambda: undone.append(True))

    def following(error=None):
        def follow_hub(_view, peer_id):
            if error is not None:
                raise error
            return 3

        return SyncManagementService._follow_hub(session, SimpleNamespace(follow_hub=follow_hub), None, peer_id="sede")

    assert following() == 3 and undone == []
    assert following(SyncCausalError("ordem")) == 0
    busy = sqlite3.OperationalError("database is locked")
    busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
    assert following(OperationalError("x", {}, busy)) == 0
    assert len(undone) == 2
    with pytest.raises(OperationalError):
        following(OperationalError("x", {}, Exception("no such table: sales")))


# --- Teclado, dicas e senha ---------------------------------------------------------------------------


def _key(key):
    return QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)


def test_enter_in_a_date_keeps_what_was_typed_and_reaches_the_form():
    field = DateField()
    done = []
    field.editingFinished.connect(lambda: done.append(True))
    field.lineEdit().setText("05/03/2026")
    event = _key(Qt.Key.Key_Return)
    field.keyPressEvent(event)
    assert field.date().toPython() == date(2026, 3, 5) and done and not event.isAccepted()
    field.keyPressEvent(_key(Qt.Key.Key_Up))


def test_enter_in_the_receiving_form_only_presses_the_focused_button(monkeypatch):
    pressed = []
    parent = QTableWidget()
    dialog = receiving_view._ExplicitDialog("Título", "Gravar", lambda: pressed.append(True), parent)
    monkeypatch.setattr(dialog, "focusWidget", lambda: None)
    dialog.keyPressEvent(_key(Qt.Key.Key_Return))
    assert pressed == []
    button = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Gravar")
    monkeypatch.setattr(dialog, "focusWidget", lambda: button)
    dialog.keyPressEvent(_key(Qt.Key.Key_Return))
    assert pressed == [True]
    dialog.keyPressEvent(_key(Qt.Key.Key_Escape))
    assert dialog.result() == QDialog.DialogCode.Rejected


def test_a_cut_cell_shows_the_whole_text_in_the_hint(monkeypatch):
    shown = []
    monkeypatch.setattr(QToolTip, "showText", lambda _pos, text, *_a: shown.append(text))
    table = QTableWidget(1, 2)
    configure_responsive_table(table, {0: 40, 1: 300})
    table.setItem(0, 0, QTableWidgetItem("Associação dos Produtores da Gleba Sul"))
    table.setItem(0, 1, QTableWidgetItem("Ok"))
    table.setColumnWidth(0, 40)
    table.setColumnWidth(1, 300)
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(5, 5), QPoint(5, 5))
    delegate = table.itemDelegate()
    assert delegate.helpEvent(event, table, QStyleOptionViewItem(), table.model().index(0, 0)) is True
    delegate.helpEvent(event, table, QStyleOptionViewItem(), table.model().index(0, 1))
    assert shown[:1] == ["Associação dos Produtores da Gleba Sul"] and "Ok" not in shown


def test_temporary_password_is_checked_before_it_is_accepted(told):
    dialog = ResetPasswordDialog(_make_user(UserRole.CONSULTA, "consulta.qa"))
    good = "frase " * 3
    for typed, again in (("curta", "curta"), (good, good + "x")):
        dialog.input_password.setText(typed)
        dialog.input_confirm.setText(again)
        dialog._handle_submit()
        assert dialog.temporary_password is None
    assert "mínimo 10" in told.messages[0][2] and "não coincide" in told.messages[1][2]
    dialog.input_confirm.setText(good)
    dialog._handle_submit()
    assert dialog.temporary_password == good and dialog.result() == QDialog.DialogCode.Accepted


# --- Funções de apoio ---------------------------------------------------------------------------------


def test_audit_action_names():
    assert audit_action_label(AuditAction.LOGIN) == audit_action_label("LOGIN") == "Acesso ao Sistema"
    assert audit_action_label("AÇÃO_DO_FUTURO") == "AÇÃO_DO_FUTURO"


def test_first_installation_is_decided_by_the_file(tmp_path):
    db = tmp_path / "coopera.db"
    assert not database_file_exists(f"sqlite:///{db.as_posix()}")
    db.touch()
    assert database_file_exists(f"sqlite:///{db.as_posix()}")
    assert database_file_exists("sqlite:///:memory:")


def test_command_line_output_survives_without_a_console(monkeypatch):
    codings = []
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", SimpleNamespace(reconfigure=lambda **kwargs: codings.append(kwargs)))
    attached = []
    console = SimpleNamespace(kernel32=SimpleNamespace(AttachConsole=lambda pid: attached.append(pid) and 0))
    monkeypatch.setattr(entry.ctypes, "windll", console, raising=False)
    entry._prepare_cli_streams()
    assert sys.stdout is None and codings == [{"encoding": "utf-8", "errors": "replace"}]
    entry._write_stream(sys.stdout, "nada acontece")
    monkeypatch.setattr(sys, "stderr", SimpleNamespace(reconfigure=_broken))
    entry._prepare_cli_streams()  # fluxo que não aceita troca de codificação não derruba o programa


def test_the_three_sqlite_paths_are_accepted_or_refused_together():
    anchor, session = "C:\\CooperaQA\\testes", "0b8f5f0e-3c1d-4a8e-9d6e-2f0a4c5b7e11"
    db = f"{anchor}\\coopera_test_{session}\\data_{session}\\test.db"
    results = path_validation.validate_sqlite_triad_lexical(db, anchor, session)
    assert [result.purpose for result in results] == ["BANCO_TESTE", "WAL_TESTE", "SHM_TESTE"]
    with pytest.raises(path_validation.LexicalValidationError):
        path_validation.validate_sqlite_triad_lexical(db.replace("test.db", "..\\fora.db"), anchor, session)
