# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Etapa 5 (O6 e O7): período já escolhido sem esconder dinheiro em aberto; esperas que não travam a janela."""

from __future__ import annotations

import threading
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
from sqlalchemy import select, update

from coopera.application.auth_service import AuthService
from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import (
    BuyerType,
    PaymentStatus,
    TitleOriginType,
    TitleType,
    UserRole,
)
from coopera.infrastructure.database.models import FinancialTitleModel, SaleModel, SalePaymentModel
from coopera.presentation.components.background_task import run_in_background
from coopera.presentation.components.period_combo import PeriodCombo
from coopera.presentation.dialogs.login_dialog import LoginDialog
from coopera.presentation.views import sales_view
from coopera.presentation.views.sales_view import SalesView
from coopera.presentation.views.titles_panel import TitlesPanel

TODAY = date.today()
NEW_YEAR = date(TODAY.year, 1, 1)
LAST_YEAR = NEW_YEAR - timedelta(days=1)


class _World:
    def __init__(self, session) -> None:
        self.session = session
        SessionContext.set_current_user(
            UserDTO(id=str(uuid4()), username="etapa.cinco", full_name="Etapa", role=UserRole.ADMINISTRADOR)
        )
        self.svcs = build_application_services()
        self.member = self.svcs.member_service.create_member(MemberCreateDTO(name="Ana Fictícia")).id
        self.product = self.svcs.product_service.create_product(ProductCreateDTO(name="Cacau")).id
        self.buyers = [
            self.svcs.buyer_service.create_buyer(BuyerCreateDTO(name=name, buyer_type=BuyerType.FEIRANTE)).id
            for name in ("Feira", "Mercado")
        ]

    def sell(self, day: date, status=PaymentStatus.PENDING, buyer=0) -> str:
        sale = self.svcs.sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=self.buyers[buyer], sale_date=TODAY,
                items=[SaleItemCreateDTO(
                    product_id=self.product, quantity=Decimal(1), unit_price=Decimal(10), unit="kg")],
            ),
            defer_stock_exit=True,
        )
        self.session.execute(update(SaleModel).where(SaleModel.id == sale.id).values(
            sale_date=datetime.combine(day, datetime.min.time()), payment_status=status.value))
        self.session.commit()
        self.session.expire_all()
        return sale.id

    def title(self, due: date, *, settled=False, touched: datetime | None = None) -> str:
        title = self.svcs.title_service.create_title(FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE, issue_date=TODAY, first_due_date=TODAY, total_amount=Decimal(50),
            origin_type=TitleOriginType.MANUAL, member_id=self.member, description="Título",
        ))[0]
        if settled:
            self.svcs.title_service.settle_title(FinancialTitleSettlementCreateDTO(
                title_id=title.id, command_id=str(uuid4()), settlement_date=TODAY, amount=Decimal(50)))
        values = {"due_date": due} | ({"updated_at": touched} if touched else {})
        self.session.execute(update(FinancialTitleModel).where(FinancialTitleModel.id == title.id).values(**values))
        self.session.commit()
        self.session.expire_all()
        return title.id


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def world(db_session, qapp):
    return _World(db_session)


@pytest.fixture
def messages(monkeypatch):
    seen: list[str] = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda _p, _t, text, *_a, **_k: seen.append(text))
    return seen


def _sales(world) -> SalesView:
    view = SalesView(world.svcs.sale_service, world.svcs.buyer_service, world.svcs.product_service)
    view.refresh()
    return view


def _ids(rows) -> set[str]:
    return {row.id for row in rows}


# --- Vendas ---------------------------------------------------------------------------------------


def test_sales_start_in_this_year_and_say_what_is_left_out(world):
    first_day, today = world.sell(NEW_YEAR), world.sell(TODAY)
    unpaid, paid = world.sell(LAST_YEAR), world.sell(LAST_YEAR, PaymentStatus.PAID)
    view = _sales(world)
    assert _ids(view.current_sales) == {first_day, today}
    note = view.older_sales_note
    assert view.card_total_revenue.raw_value == "R$ 20,00"
    assert view.card_total_revenue.sub_label.text() == f"No ano de {TODAY.year}"
    assert not note.isHidden() and "2 vendas anteriores" in note.text() and "1 ainda a receber" in note.text()
    view.period_combo.setCurrentIndex(1)
    assert _ids(view.current_sales) == {first_day, today, unpaid, paid} and note.isHidden()
    assert view.card_total_revenue.raw_value == "R$ 40,00"
    assert view.card_total_revenue.sub_label.text() == "Em todo o histórico"
    view.reset_session()
    assert view.period_combo.start() == NEW_YEAR and note.isHidden()


def test_sales_note_follows_the_buyer(world):
    world.sell(LAST_YEAR, buyer=0)
    view = _sales(world)
    view.buyer_filter_combo.setCurrentIndex(view.buyer_filter_combo.findData(world.buyers[1]))
    assert view.older_sales_note.isHidden()
    view.buyer_filter_combo.setCurrentIndex(view.buyer_filter_combo.findData(world.buyers[0]))
    assert "1 venda anterior" in view.older_sales_note.text() and not view.older_sales_note.isHidden()
    # Nada este ano, mas há vendas antigas: não pode dizer "nenhuma venda registrada".
    assert "registrada" not in view.empty_sales.text()


def test_old_sales_that_need_checking_are_not_left_out_in_silence(world):
    """Recebida a mais ou cancelada com baixa: a baixa de outra estação pode chegar já no ano seguinte."""
    session, service = world.session, world.svcs.sale_service
    twice, cancelled, _paid, unpaid = (world.sell(LAST_YEAR) for _ in range(4))
    for sale in (twice, cancelled, _paid):
        service.register_sale_payment(
            sale, payment_date=TODAY, received_amount=Decimal(10), mark_as_paid=False)
    # A segunda baixa como o recebimento de um pacote a grava, e o cancelamento feito na outra estação.
    first = session.scalars(select(SalePaymentModel).where(SalePaymentModel.sale_id == twice)).one()
    values = {c.key: getattr(first, c.key) for c in SalePaymentModel.__mapper__.column_attrs}
    values |= {"id": str(uuid4()), "device_id": "outra-estacao", "financial_transaction_id": None}
    session.add(SalePaymentModel(**values))
    session.execute(update(SaleModel).where(SaleModel.id == cancelled).values(
        status="CANCELLED", payment_status="CANCELLED"))
    session.commit()
    session.expire_all()

    view = _sales(world)
    note = view.older_sales_note
    assert "4 vendas anteriores" in note.text() and "1 ainda a receber e 2 com pagamento a conferir" in note.text()
    # O aviso conta o que apareceria com o mesmo filtro em "Todo o histórico".
    for index in range(view.payment_filter_combo.count()):
        view.payment_filter_combo.setCurrentIndex(index)
        view.period_combo.setCurrentIndex(0)
        promised = 0 if note.isHidden() else int(note.text().split()[0])
        view.period_combo.setCurrentIndex(1)
        assert promised == len(view.current_sales)
    view.payment_filter_combo.setCurrentIndex(0)
    assert {s.id for s in view.current_sales if s.payment_alert} == {twice, cancelled}
    assert {s.id for s in view.current_sales if s.is_receivable} == {unpaid}


def test_a_new_sale_with_an_old_date_is_shown_after_saving(world, monkeypatch, messages):
    view = _sales(world)
    old = SaleCreateDTO(buyer_id=world.buyers[0], sale_date=LAST_YEAR, items=[])

    class _Dialog:
        in_parts_check = type("Check", (), {"isChecked": staticmethod(lambda: True)})

        def __init__(self, **_kwargs):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def get_create_dto(self):
            return old

    monkeypatch.setattr(sales_view, "SaleDialog", _Dialog)
    monkeypatch.setattr(view, "_accepts_promise", lambda _dialog: True)
    real = world.svcs.sale_service.create_sale

    def save(*_args, **_kwargs):
        monkeypatch.setattr(world.svcs.sale_service, "create_sale", real)  # ``sell`` usa o serviço de verdade
        world.sell(LAST_YEAR)

    monkeypatch.setattr(world.svcs.sale_service, "create_sale", save)
    view._open_new_sale_dialog()
    assert len(view.current_sales) == 1 and view.period_combo.start() is None


# --- Títulos --------------------------------------------------------------------------------------


def test_open_titles_of_any_year_are_always_listed(world):
    long_ago = datetime.combine(LAST_YEAR, datetime.min.time(), tzinfo=UTC) - timedelta(days=30)
    open_old = world.title(LAST_YEAR, touched=long_ago)
    closed_old = world.title(LAST_YEAR, settled=True, touched=long_ago)
    closed_now = world.title(LAST_YEAR, settled=True)
    closed_this_year = world.title(TODAY, settled=True, touched=long_ago)
    panel = TitlesPanel(world.svcs.title_service, world.svcs.member_service)
    panel.refresh()
    assert _ids(panel.current_titles) == {open_old, closed_now, closed_this_year}
    panel.period_combo.setCurrentIndex(1)
    assert _ids(panel.current_titles) == {open_old, closed_old, closed_now, closed_this_year}
    panel.reset_session()
    assert panel.period_combo.start() == NEW_YEAR


def test_only_old_closed_titles_does_not_say_there_are_none(world):
    long_ago = datetime.combine(LAST_YEAR, datetime.min.time(), tzinfo=UTC) - timedelta(days=30)
    panel = TitlesPanel(world.svcs.title_service, world.svcs.member_service)
    panel.refresh()
    assert "registrado" in panel.empty_state.title_label.text()
    world.title(LAST_YEAR, settled=True, touched=long_ago)
    panel.refresh()
    assert panel.current_titles == [] and "filtros atuais" in panel.empty_state.title_label.text()
    assert "período" in panel.empty_state.description_label.text()


def test_period_is_calculated_at_each_reading(qapp, monkeypatch):
    from coopera.presentation.components import period_combo

    combo = PeriodCombo("Período")
    assert combo.start() == NEW_YEAR

    class _NextYear(date):
        @classmethod
        def today(cls):
            return cls(TODAY.year + 1, 1, 2)

    monkeypatch.setattr(period_combo, "date", _NextYear)
    assert combo.start() == date(TODAY.year + 1, 1, 1)


# --- Cópia rápida ---------------------------------------------------------------------------------


@pytest.mark.parametrize("screen", ["main", "backup"])
def test_quick_backup_leaves_the_window_answering(world, monkeypatch, messages, screen):
    from coopera.presentation.main_window import MainWindow

    window = MainWindow(services=world.svcs)
    seen: dict = {}

    def slow_copy():
        seen["thread"] = threading.current_thread()
        seen["user"] = SessionContext.get_current_username()
        time.sleep(0.3)

    ticks: list[int] = []
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start(20)
    try:
        monkeypatch.setattr(window.backup_service, "create_auto_backup_if_stale", slow_copy)
        window._quick_backup() if screen == "main" else window.view_backup._run_quick_backup()
        assert seen["thread"] is not threading.main_thread() and seen["user"] == "etapa.cinco"
        assert len(ticks) >= 3
        assert len(messages) == 1 and "em dia" in messages[0].lower().replace("atualizadas", "em dia")

        def broken():
            raise CooperaDomainError("Sem espaço no disco.")

        monkeypatch.setattr(window.backup_service, "create_auto_backup_if_stale", broken)
        window._quick_backup() if screen == "main" else window.view_backup._run_quick_backup()
        assert messages[1:] == ["Sem espaço no disco."]
        assert QApplication.overrideCursor() is None
    finally:
        timer.stop()
        window.close()


def test_background_task_gives_back_the_result(world):
    from PySide6.QtWidgets import QWidget

    assert run_in_background(QWidget(), "Título", "Mensagem", lambda: 42) == 42


# --- Espera do login ------------------------------------------------------------------------------


def _wrong_password_times(dialog, times):
    for _ in range(times):
        dialog.input_username.setText("ninguem")
        dialog.input_password.setText("errada-de-teste")
        dialog._handle_login()


def test_login_wait_keeps_the_window_answering_and_refuses_a_second_try(db_session, qapp, monkeypatch, messages):
    monkeypatch.setattr(AuthService, "FAILURE_DELAY_SECONDS", 0.3)
    service = AuthService()
    dialog = LoginDialog(service)
    calls: list[str] = []
    real = service.login
    monkeypatch.setattr(service, "login", lambda **kw: calls.append(kw["username"]) or real(**kw))
    _wrong_password_times(dialog, 3)
    assert not dialog._waiting and len(messages) == 3

    during: dict = {}

    def poke():
        during["enabled"] = dialog.btn_login.isEnabled() or dialog.input_password.isEnabled()
        dialog._handle_login()
        dialog.reject()
        during["waiting"] = dialog._waiting

    QTimer.singleShot(100, poke)
    started = time.monotonic()
    _wrong_password_times(dialog, 1)
    assert time.monotonic() - started >= 0.29  # a espera continua valendo
    assert during == {"enabled": False, "waiting": True}
    assert len(calls) == 4 and len(messages) == 4
    assert dialog.btn_login.isEnabled() and dialog.btn_login.text() == "Acessar Sistema"


def test_login_without_a_window_still_waits(db_session, monkeypatch):
    from coopera.domain.exceptions import InvalidCredentialsError

    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)
    service = AuthService()
    for _ in range(4):
        with pytest.raises(InvalidCredentialsError):
            service.login("ninguem", "errada-de-teste")
    assert slept == [AuthService.FAILURE_DELAY_SECONDS]
