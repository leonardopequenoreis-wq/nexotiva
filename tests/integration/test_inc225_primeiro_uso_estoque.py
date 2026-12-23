# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 225 — pendências do teste de usabilidade de 20/12/2026: U3, U5, U9 e U10.

- U3: a primeira instalação pede o nome, a cidade e a UF da cooperativa.
- U5: Entradas/Saídas não contam a baixa de custódia (troca interna de regime) e o cartão
  "Com saldo disponível" conta só o que pode ser vendido agora.
- U9: o Administrador criado na primeira instalação tem o primeiro acesso registrado.
- U10: a troca obrigatória de senha não pede de novo a senha temporária digitada no login.

Dados 100% sintéticos; as senhas abaixo existem só para estes testes.
"""

from __future__ import annotations

import json
import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
from sqlalchemy import select

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CustodyAuthorizationCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    StockReservationCreateDTO,
    UserCreateDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import BuyerType, UserRole
from coopera.infrastructure.database.models import AuditLogModel, UserModel
from coopera.presentation.dialogs import initial_setup_dialog as setup_dialog_module
from coopera.presentation.dialogs.force_change_password_dialog import ForceChangePasswordDialog
from coopera.presentation.dialogs.initial_setup_dialog import InitialSetupDialog
from coopera.presentation.dialogs.login_dialog import LoginDialog
from coopera.presentation.views.inventory_view import InventoryView

TEMP_PWD = "senha temporaria 2026"
NEW_PWD = "castanha nova 2026"
ADMIN_PWD = "castanha admin 2026"


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def boxes(monkeypatch):
    """Anota cada caixa de mensagem e responde "OK"; o teste confere o que foi mostrado.

    Uma caixa modal real esperaria um clique que nunca vem. Lançar erro também não serve:
    dentro de um slot do Qt o PySide só imprime a exceção.
    """
    shown: list[tuple[str, str, str]] = []

    def _make(kind):
        def _record(_parent, title, text, *args, **kwargs):
            shown.append((kind, title, text))
            return QMessageBox.StandardButton.Ok

        return staticmethod(_record)

    for kind in ("warning", "critical", "information", "question"):
        monkeypatch.setattr(QMessageBox, kind, _make(kind))
    return shown


def _fill_admin(dlg: InitialSetupDialog, username: str = "maria.admin") -> None:
    dlg.input_full_name.setText("Maria Francisca")
    dlg.input_username.setText(username)
    dlg.input_password.setText(ADMIN_PWD)
    dlg.input_confirm.setText(ADMIN_PWD)


# --- U9 -----------------------------------------------------------------------------


def test_u9_first_admin_has_first_access_recorded(db_session):
    SessionContext.clear()
    svcs = build_application_services()
    admin = svcs.auth_service.bootstrap_first_admin(
        full_name="Maria Francisca", username="maria.admin", password=ADMIN_PWD
    )

    row = db_session.scalars(select(UserModel).where(UserModel.id == admin.id)).one()
    assert row.last_login_at is not None, "o primeiro acesso ficou em branco (tela mostra 'Nunca acessou')"

    logins = db_session.scalars(
        select(AuditLogModel).where(
            AuditLogModel.action == "LOGIN", AuditLogModel.entity_id == admin.id
        )
    ).all()
    assert len(logins) == 1
    details = json.loads(logins[0].details_json)
    assert details["event"] == "initial_bootstrap"
    assert details["username"] == "maria.admin"
    assert logins[0].user == "maria.admin"


# --- U10 ----------------------------------------------------------------------------


def _operator_with_temporary_password(svcs, username: str = "joao.tecnico") -> None:
    svcs.user_service.create_user(
        UserCreateDTO(
            username=username,
            full_name="João Técnico",
            role=UserRole.TECNICO,
            password=TEMP_PWD,
            must_change_password=True,
        )
    )


def test_u10_login_hands_the_checked_password_to_the_mandatory_change(db_session, monkeypatch, boxes):
    _qapp()
    svcs = build_application_services()
    _operator_with_temporary_password(svcs)
    SessionContext.clear()
    seen: dict[str, object] = {}

    def _fake_exec(self: ForceChangePasswordDialog) -> int:
        seen["old_hidden"] = self.input_old.isHidden()
        seen["label_hidden"] = self.lbl_old.isHidden()
        self.input_new.setText(NEW_PWD)
        self.input_confirm.setText(NEW_PWD)
        self._handle_submit()
        seen["changed"] = self.password_changed_successfully
        return QDialog.DialogCode.Accepted if self.password_changed_successfully else QDialog.DialogCode.Rejected

    monkeypatch.setattr(ForceChangePasswordDialog, "exec", _fake_exec)
    login = LoginDialog(auth_service=svcs.auth_service)
    login.input_username.setText("joao.tecnico")
    login.input_password.setText(TEMP_PWD)
    login._handle_login()

    assert seen == {"old_hidden": True, "label_hidden": True, "changed": True}
    assert login.authenticated_user is not None
    assert not [b for b in boxes if b[0] in ("warning", "critical")]
    # A nova senha vale de verdade; a temporária, não.
    SessionContext.clear()
    assert svcs.auth_service.login("joao.tecnico", NEW_PWD).username == "joao.tecnico"
    login.close()


def test_u10_without_a_known_password_the_current_password_field_stays(db_session):
    _qapp()
    dlg = ForceChangePasswordDialog("joao.tecnico", build_application_services().auth_service)
    assert not dlg.input_old.isHidden()
    assert not dlg.lbl_old.isHidden()
    dlg.close()


def test_u10_the_service_still_checks_the_handed_password(db_session, boxes):
    _qapp()
    svcs = build_application_services()
    _operator_with_temporary_password(svcs)
    SessionContext.clear()
    dlg = ForceChangePasswordDialog(
        "joao.tecnico", svcs.auth_service, current_password="nao e a senha 2026"
    )
    dlg.input_new.setText(NEW_PWD)
    dlg.input_confirm.setText(NEW_PWD)
    dlg._handle_submit()
    assert dlg.password_changed_successfully is False
    assert boxes, "a recusa precisa aparecer para a pessoa"
    dlg.close()


# --- U3 -----------------------------------------------------------------------------


def test_u3_first_run_saves_the_cooperative_name_city_and_state(db_session, boxes):
    _qapp()
    SessionContext.clear()
    svcs = build_application_services()
    dlg = InitialSetupDialog(auth_service=svcs.auth_service, cooperative_service=svcs.cooperative_service)
    assert dlg.input_coop_name is not None and dlg.combo_coop_state is not None
    dlg.input_coop_name.setText("  Cooperativa Mista do Arapiuns ")
    dlg.input_coop_city.setText("Santarém")
    dlg.combo_coop_state.setCurrentIndex(dlg.combo_coop_state.findData("PA"))
    _fill_admin(dlg)
    dlg._handle_submit()

    assert dlg.created_admin is not None
    coop = svcs.cooperative_service.get_current()
    assert coop.trade_name == "Cooperativa Mista do Arapiuns"
    assert coop.city == "Santarém"
    assert coop.state == "PA"
    assert [b[0] for b in boxes] == ["information"]
    dlg.close()


def test_u3_missing_cooperative_name_stops_before_creating_the_admin(db_session, boxes):
    _qapp()
    SessionContext.clear()
    svcs = build_application_services()
    dlg = InitialSetupDialog(auth_service=svcs.auth_service, cooperative_service=svcs.cooperative_service)
    dlg.input_coop_name.setText(" x ")
    _fill_admin(dlg)
    dlg._handle_submit()

    assert dlg.created_admin is None
    assert svcs.auth_service.check_system_initialization_status() == "UNINITIALIZED"
    assert boxes and boxes[0][0] == "warning" and "cooperativa" in boxes[0][2]
    dlg.close()


def test_u3_a_failure_saving_the_cooperative_keeps_the_admin_and_explains(db_session, boxes, monkeypatch):
    _qapp()
    SessionContext.clear()
    svcs = build_application_services()

    def _fail(_dto):
        raise RuntimeError("disco cheio (simulado)")

    monkeypatch.setattr(svcs.cooperative_service, "update_cooperative", _fail)
    dlg = InitialSetupDialog(auth_service=svcs.auth_service, cooperative_service=svcs.cooperative_service)
    dlg.input_coop_name.setText("Cooperativa Teste")
    _fill_admin(dlg)
    dlg._handle_submit()

    assert dlg.created_admin is not None
    kinds = [b[0] for b in boxes]
    assert kinds == ["warning", "information"]
    assert "Configurar" in boxes[0][2] and "disco cheio" not in boxes[0][2]  # o texto técnico vai para o log
    dlg.close()


def test_u3_without_the_cooperative_service_the_section_is_not_shown(db_session):
    _qapp()
    dlg = InitialSetupDialog(auth_service=build_application_services().auth_service)
    assert dlg.input_coop_name is None and dlg.combo_coop_state is None
    dlg.close()


def test_u3_main_window_hands_the_cooperative_service_to_the_first_run(db_session, monkeypatch):
    _qapp()
    from coopera.presentation.main_window import MainWindow

    SessionContext.clear()
    seen: dict[str, object] = {}

    def _fake_exec(self: InitialSetupDialog) -> int:
        seen["service"] = self.cooperative_service
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(setup_dialog_module.InitialSetupDialog, "exec", _fake_exec)
    window = MainWindow()
    try:
        assert window.authenticate_and_initialize() is False
        assert seen["service"] is window.cooperative_service
    finally:
        window.close()


# --- U5 -----------------------------------------------------------------------------


def _received_in_custody(svcs, qty: Decimal):
    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtor Carlos", community="Gleba Norte"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Cacau Seco", default_unit="kg", category="Agrofloresta")
    )
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Feira de Sábado", buyer_type=BuyerType.FEIRANTE))
    origin = svcs.receiving_service.create_origin(member.id, "Secador Gleba Norte")
    rid = str(uuid4())
    prop = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid,
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            occurred_on=date(2026, 12, 1),
            measurement_mode="DIRECT",
            measured_quantity=qty,
        )
    )
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid,
            command_id=str(uuid4()),
            expected_version=prop.version,
            accepted_quantity=qty,
            reason="",
        )
    )
    return member, product, buyer, rid


def _release(svcs, member, product, rid, qty: Decimal) -> None:
    svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=f"auth-{uuid4()}",
            member_id=member.id,
            product_id=product.id,
            receiving_id=rid,
            quantity=qty,
            authorization_date=date(2026, 12, 2),
            document_reference="Termo sintético 01/2026",
        )
    )


def test_u5_custody_release_is_not_counted_as_entry_and_exit(db_session):
    svcs = build_application_services()
    member, product, buyer, rid = _received_in_custody(svcs, Decimal("128.000"))
    _release(svcs, member, product, rid, Decimal("100.000"))

    one = svcs.inventory_service.get_product_balance(product.id)
    assert one.total_entries == Decimal("128.000"), "só chegaram 128 kg"
    assert one.total_exits == Decimal("0.000")
    assert (one.own_balance, one.custody_balance, one.balance) == (
        Decimal("100.000"),
        Decimal("28.000"),
        Decimal("128.000"),
    )
    listed = {s.product_id: s for s in svcs.inventory_service.get_stock_position()}[product.id]
    assert (listed.total_entries, listed.total_exits, listed.balance) == (
        one.total_entries,
        one.total_exits,
        one.balance,
    )

    svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 12, 3),
            items=[
                SaleItemCreateDTO(
                    product_id=product.id, quantity=Decimal("22.000"), unit="kg", unit_price=Decimal("15.00")
                )
            ],
        )
    )
    after = svcs.inventory_service.get_product_balance(product.id)
    assert (after.total_entries, after.total_exits, after.balance) == (
        Decimal("128.000"),
        Decimal("22.000"),
        Decimal("106.000"),
    )
    assert after.total_entries - after.total_exits == after.balance


def _in_stock_card(svcs) -> str:
    _qapp()
    view = InventoryView(
        svcs.inventory_service,
        svcs.product_service,
        custody_authorization_service=svcs.custody_authorization_service,
        stock_reservation_service=svcs.stock_reservation_service,
        member_service=svcs.member_service,
        buyer_service=svcs.buyer_service,
    )
    try:
        view.refresh()
        return view.card_in_stock.value_label.text()
    finally:
        view.close()


def test_u5_available_card_ignores_stock_that_cannot_be_sold_now(db_session):
    svcs = build_application_services()
    member, product, buyer, rid = _received_in_custody(svcs, Decimal("50.000"))
    assert _in_stock_card(svcs) == "0", "só em custódia: a venda não enxerga"

    _release(svcs, member, product, rid, Decimal("20.000"))
    assert _in_stock_card(svcs) == "1"

    svcs.stock_reservation_service.create_reservation(
        StockReservationCreateDTO(
            command_id=f"res-{uuid4()}",
            product_id=product.id,
            quantity=Decimal("20.000"),
            buyer_id=buyer.id,
            reference_type="PNAE_CONTRACT",
            notes="Reserva sintética",
        )
    )
    assert _in_stock_card(svcs) == "0", "tudo reservado: nada livre para vender"
