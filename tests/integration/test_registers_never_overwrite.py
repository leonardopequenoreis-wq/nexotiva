# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Editar um cadastro sobre a lista velha: a mudança de outra pessoa não pode sumir (24/12/2026)."""

import os
import sqlite3
from contextlib import closing

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from coopera.application import dtos as d  # noqa: E402
from coopera.application.bootstrap import build_application_services  # noqa: E402
from coopera.domain.exceptions import DuplicateEntityError, StaleRecordError  # noqa: E402
from coopera.domain.value_objects import BuyerType, UserRole  # noqa: E402
from coopera.infrastructure.database.models import (  # noqa: E402
    BuyerModel,
    MemberModel,
    ProductModel,
    UserModel,
)

KINDS = ["cooperado", "produto", "comprador", "operador"]
CPF, OTHER_CPF = "529.982.247-25", "111.444.777-35"


class Register:
    """Um cadastro aberto na lista; ``other_station`` muda, por outra conexão, um campo que a pessoa não tocou."""

    def __init__(self, kind, services, path):
        self.kind, self.s, self.path = kind, services, path
        if kind == "cooperado":
            self.table, self.column, self.new, self.model = "members", "phone", "91988887777", MemberModel
            services.member_service.create_member(d.MemberCreateDTO(name="Pessoa Fictícia", phone="91911112222"))
        elif kind == "produto":
            self.table, self.column, self.new, self.model = "products", "category", "Frutas", ProductModel
            services.product_service.create_product(d.ProductCreateDTO(name="Cacau"))
        elif kind == "comprador":
            self.table, self.column, self.new, self.model = "buyers", "phone", "91988887777", BuyerModel
            services.buyer_service.create_buyer(d.BuyerCreateDTO(name="Mercado Fictício", buyer_type=BuyerType.OUTRO_PRIVADO))
        else:
            self.table, self.column, self.new, self.model = "users", "role", "TECNICO", UserModel
            services.user_service.create_user(
                d.UserCreateDTO(username="operador.teste", full_name="Operador Teste", role=UserRole.CONSULTA, password="Teste@12345")
            )

    @property
    def service(self):
        return {
            "cooperado": self.s.member_service, "produto": self.s.product_service,
            "comprador": self.s.buyer_service, "operador": self.s.user_service,
        }[self.kind]

    def read(self):
        if self.kind == "operador":
            return next(user for user in self.service.list_users() if user.username == "operador.teste")
        lists = {
            "cooperado": "list_members", "produto": "list_products", "comprador": "list_buyers",
        }
        [shown] = getattr(self.service, lists[self.kind])(include_inactive=True)
        return shown

    def _where(self):
        return " WHERE username = 'operador.teste'" if self.kind == "operador" else ""

    def other_station(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(  # noqa: S608 - nomes fixos
                f"UPDATE {self.table} SET {self.column} = ?, version = version + 1{self._where()}", (self.new,)
            )

    def stored(self):
        name = "full_name" if self.kind == "operador" else "name"
        with closing(sqlite3.connect(self.path)) as conn:
            return conn.execute(  # noqa: S608 - nomes fixos
                f"SELECT {name}, {self.column}, is_active FROM {self.table}{self._where()}"
            ).fetchone()

    def audits(self):
        with closing(sqlite3.connect(self.path)) as conn:
            return conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]

    def guard(self, shown):
        return {"seen": shown} if self.kind == "operador" else {"expected_version": shown.version}

    def rename(self, shown, name="Nome Novo", **over):
        if self.kind == "cooperado":
            dto = d.MemberUpdateDTO(id=shown.id, **{"name": name, "phone": shown.phone, **over})
            return self.service.update_member(dto, **self.guard(shown))
        if self.kind == "produto":
            dto = d.ProductUpdateDTO(id=shown.id, name=name, category=shown.category)
            return self.service.update_product(dto, **self.guard(shown))
        if self.kind == "comprador":
            dto = d.BuyerUpdateDTO(id=shown.id, name=name, buyer_type=shown.buyer_type, phone=shown.phone)
            return self.service.update_buyer(dto, **self.guard(shown))
        return self.service.update_user(d.UserUpdateDTO(id=shown.id, full_name=name, role=shown.role), **self.guard(shown))

    def deactivate(self, shown):
        verb = {"cooperado": "member", "produto": "product", "comprador": "buyer", "operador": "user"}[self.kind]
        return getattr(self.service, f"deactivate_{verb}")(shown.id, **self.guard(shown))


@pytest.fixture(params=KINDS)
def register(request, test_engine, temp_db_path):
    QApplication.instance() or QApplication([])
    return Register(request.param, build_application_services(), temp_db_path)


@pytest.mark.parametrize("action", ["rename", "deactivate"])
def test_old_list_never_overwrites_what_someone_else_saved(register, action):
    shown, before = register.read(), register.stored()
    repo = getattr(register.service, {
        "cooperado": "member_repo", "produto": "product_repo", "comprador": "buyer_repo", "operador": "user_repo",
    }[register.kind])
    in_memory = repo.session.query(register.model).all()  # a sessão que guarda o registro velho não pode responder
    register.other_station()
    audits = register.audits()
    with pytest.raises(StaleRecordError, match="Nada foi gravado"):
        getattr(register, action)(shown)
    assert register.stored() == (before[0], register.new, 1) and register.audits() == audits
    assert in_memory
    getattr(register, action)(register.read())  # com a lista atualizada, a mesma ação vale e guarda os dois
    assert register.stored() == (("Nome Novo", register.new, 1) if action == "rename" else (before[0], register.new, 0))


def test_the_same_person_edits_twice_in_a_row(register):
    second = register.rename(register.read(), "Primeiro")
    register.rename(second, "Segundo")
    register.deactivate(register.read())
    assert register.stored()[0] == "Segundo" and register.stored()[2] == 0


def test_operator_who_just_logged_in_can_still_be_edited(test_engine, temp_db_path):
    """O login aumenta a versão do operador, e isso não é mudança que a edição apague."""
    register = Register("operador", build_application_services(), temp_db_path)
    shown = register.read()
    with closing(sqlite3.connect(temp_db_path)) as conn, conn:
        conn.execute("UPDATE users SET last_login_at = '2026-12-24 12:00:00.000000', version = version + 1")
    register.rename(shown)
    assert register.stored()[0] == "Nome Novo"
    with closing(sqlite3.connect(temp_db_path)) as conn:
        assert conn.execute("SELECT last_login_at FROM users WHERE username = 'operador.teste'").fetchone()[0]


def test_refused_member_edit_frees_the_turn_and_keeps_the_cpf_message(test_engine, temp_db_path):
    register = Register("cooperado", build_application_services(), temp_db_path)
    shown = register.read()
    register.service.create_member(d.MemberCreateDTO(name="Outra Pessoa", cpf=CPF))
    with pytest.raises(DuplicateEntityError, match="Já existe outro cooperado"):
        register.rename(shown, cpf=CPF)
    with closing(sqlite3.connect(temp_db_path, timeout=0.2)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")  # a recusa não deixa o banco travado
    register.rename(shown, cpf=OTHER_CPF)


def test_buyers_window_says_when_the_list_cannot_be_reread(test_engine, temp_db_path, monkeypatch):
    """Recusou e a recarga também falhou: a lista velha não pode ficar na janela como se valesse."""
    from coopera.presentation.dialogs.buyers_dialog import BuyersDialog

    QApplication.instance() or QApplication([])
    register = Register("comprador", build_application_services(), temp_db_path)
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **_kw: messages.append(args[-1]))
    dialog = BuyersDialog(register.service)
    dialog.table.selectRow(0)

    def confirm(*_args, **_kw):
        register.other_station()
        return QMessageBox.StandardButton.Yes

    def fail(*_args, **_kw):
        raise OSError("leitura fictícia")

    monkeypatch.setattr(QMessageBox, "question", confirm)
    with monkeypatch.context() as broken:
        broken.setattr(register.service, "list_buyers", fail)
        dialog._toggle()
    assert len(messages) == 1 and "foi alterado depois" in messages[0]
    assert dialog.table.rowCount() == 0 and not dialog.btn_toggle.isEnabled()
    assert not dialog._load_failure_banner.isHidden()
    assert dialog.refresh() and dialog.table.rowCount() == 1 and dialog._load_failure_banner.isHidden()
    dialog.deleteLater()


@pytest.mark.parametrize(
    ("register", "action"),  # o produto é inativado pelo próprio formulário de edição
    [(kind, action) for kind in KINDS for action in ("edit", "toggle") if (kind, action) != ("produto", "toggle")],
    indirect=["register"],
)
def test_screen_warns_once_and_shows_the_new_value(register, action, monkeypatch):
    from coopera.presentation.dialogs.buyer_dialog import BuyerDialog
    from coopera.presentation.dialogs.buyers_dialog import BuyersDialog
    from coopera.presentation.dialogs.member_dialog import MemberDialog
    from coopera.presentation.dialogs.product_dialog import ProductDialog
    from coopera.presentation.dialogs.user_form_dialog import UserFormDialog
    from coopera.presentation.main_window import MainWindow
    from coopera.presentation.views.products_view import ProductsView

    messages, opened = [], []
    for kind in ("warning", "critical", "information"):
        monkeypatch.setattr(QMessageBox, kind, lambda *args, **_kw: messages.append(args[-1]))

    def confirm(*_args, **_kw):
        opened.append(None)
        register.other_station()
        return QMessageBox.StandardButton.Yes

    def fill(dialog):
        opened.append(dialog)
        assert len(opened) == 1, "o formulário velho reabriu"
        register.other_station()
        field = dialog.input_full_name if register.kind == "operador" else dialog.name_input
        field.setText("Nome Novo")
        if register.kind == "operador":
            dialog._handle_save()
        return dialog.DialogCode.Accepted

    monkeypatch.setattr(QMessageBox, "question", confirm)
    for cls in (BuyerDialog, MemberDialog, ProductDialog, UserFormDialog):
        monkeypatch.setattr(cls, "exec", fill)
    before = register.stored()
    window = MainWindow(services=register.s)
    try:
        if register.kind == "comprador":
            view = BuyersDialog(register.service)
            edit, toggle = view._edit, view._toggle
        elif register.kind == "produto":
            view = ProductsView(register.service)
            edit, toggle = view.open_edit_product_dialog, None
        elif register.kind == "cooperado":
            view = window.view_members
            edit, toggle = view.open_edit_member_dialog, view.toggle_member_status
        else:
            view = window.view_users
            edit, toggle = view._edit_user, view._toggle_active
        view.refresh()
        rows = range(view.table.rowCount())
        texts = lambda row: [view.table.item(row, c).text() for c in range(view.table.columnCount()) if view.table.item(row, c)]  # noqa: E731
        [row] = [r for r in rows if before[0] in texts(r)]
        view.table.setCurrentCell(row, 0)
        view.table.selectRow(row)
        (edit if action == "edit" else toggle)()
        assert len(opened) == 1 and len(messages) == 1 and "foi alterado depois" in messages[0], messages
        assert register.stored() == (before[0], register.new, 1)
        shown = " ".join(text for r in range(view.table.rowCount()) for text in texts(r))
        assert {"cooperado": "98888-7777", "comprador": "91988887777", "produto": "Frutas", "operador": "Técnico"}[register.kind] in shown
    finally:
        window.deleteLater()
