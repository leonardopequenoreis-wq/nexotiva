# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Título do diálogo de recusa de identidade do dispositivo (B11, incremento 94).

Quando um lançamento é recusado por ``SyncDeviceIdentityError`` (arquivo de identidade
faltando, danificado ou sem contador próprio), a janela de aviso deve usar o título
``"Identidade deste computador"`` em vez de ``"Erro de Validação"``, mantendo o título
original para erros comuns de validação.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.dtos import MemberCreateDTO, MemberDTO, MemberUpdateDTO
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import MISSING, identity_file_problem_message
from coopera.domain.exceptions import SyncDeviceIdentityError, ValidationError
from coopera.presentation.views.members_view import MembersView


def _ensure_qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_b11_domain_error_title_helper_distinguishes_identity_error():
    from coopera.domain.device_identity import IDENTITY_DIALOG_TITLE, domain_error_title

    identity_err = SyncDeviceIdentityError(identity_file_problem_message(MISSING))
    val_err = ValidationError("CPF inválido")

    assert IDENTITY_DIALOG_TITLE == "Identidade deste computador"
    assert domain_error_title(identity_err, "Erro de Validação") == "Identidade deste computador"
    assert domain_error_title(val_err, "Erro de Validação") == "Erro de Validação"


def test_b11_members_view_uses_identity_title_for_new_and_edit(monkeypatch):
    _ensure_qapp()
    monkeypatch.setattr(SessionContext, "has_permission", staticmethod(lambda _p: True))

    service = MagicMock()
    service.list_members.return_value = []
    view = MembersView(service)

    captured: list[tuple[str, str]] = []

    def fake_warning(_parent, title, text, *_args, **_kwargs):
        captured.append((title, text))
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(fake_warning))

    # 1. Cadastro com SyncDeviceIdentityError -> título "Identidade deste computador"
    identity_msg = identity_file_problem_message(MISSING)
    service.create_member.side_effect = SyncDeviceIdentityError(identity_msg)

    class _FakeNewDialog:
        def __init__(self, *args, **kwargs):
            self._calls = 0

        def exec(self):
            self._calls += 1
            return 1 if self._calls == 1 else 0

        def get_create_dto(self):
            return MemberCreateDTO(name="Maria Silva")

    monkeypatch.setattr("coopera.presentation.views.members_view.MemberDialog", _FakeNewDialog)
    view.open_new_member_dialog()
    assert captured == [("Identidade deste computador", identity_msg)]

    # 2. Cadastro com ValidationError comum -> mantém "Erro de Validação"
    captured.clear()
    service.create_member.side_effect = ValidationError("Nome obrigatório")
    view.open_new_member_dialog()
    assert captured == [("Erro de Validação", "Nome obrigatório")]

    # 3. Edição com SyncDeviceIdentityError -> título "Identidade deste computador"
    captured.clear()
    fake_member = MemberDTO(id="m-1", name="Maria Silva", is_active=True)
    monkeypatch.setattr(view, "_get_selected_member", lambda: fake_member)
    service.update_member.side_effect = SyncDeviceIdentityError(identity_msg)

    class _FakeEditDialog:
        def __init__(self, *args, **kwargs):
            self._calls = 0

        def exec(self):
            self._calls += 1
            return 1 if self._calls == 1 else 0

        def get_update_dto(self):
            return MemberUpdateDTO(id="m-1", name="Maria Silva")

    monkeypatch.setattr("coopera.presentation.views.members_view.MemberDialog", _FakeEditDialog)
    view.open_edit_member_dialog()
    assert captured == [("Identidade deste computador", identity_msg)]
    view.close()


def test_b11_all_launch_views_import_and_use_domain_error_title():
    """Garante por AST que todas as views de lançamento importam e usam domain_error_title."""
    import ast
    from pathlib import Path

    views_dir = Path(__file__).resolve().parents[2] / "src" / "coopera" / "presentation" / "views"
    checked_views = (
        "members_view.py",
        "finance_view.py",
        "production_view.py",
        "inventory_view.py",
        "products_view.py",
        "sales_view.py",
    )
    for name in checked_views:
        src = (views_dir / name).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=name)
        has_import = any(
            isinstance(node, ast.ImportFrom)
            and node.module == "coopera.domain.device_identity"
            and any(alias.name == "domain_error_title" for alias in node.names)
            for node in ast.walk(tree)
        )
        if "try_save(" in src:
            assert "domain_error_title(" in (views_dir.parent / "components" / "screen_feedback.py").read_text(
                encoding="utf-8"
            )
            continue  # toda gravação passa por try_save, que usa domain_error_title (22/12/2026)
        assert has_import, f"{name} não importa domain_error_title de coopera.domain.device_identity"
        assert "domain_error_title(" in src, f"{name} não chama domain_error_title para SyncDeviceIdentityError"
        assert "Erro de Validação" not in src or 'domain_error_title(e, "Erro de Validação")' in src
