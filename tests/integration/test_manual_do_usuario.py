# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O manual do usuário acompanha o sistema (Inc 221).

Os menus, os perfis e os números citados no manual são lidos do próprio código: um menu novo, uma
permissão que mude ou uma regra de senha diferente fazem este teste falhar até o manual ser
atualizado.
"""

from __future__ import annotations

import re
from pathlib import Path

from coopera.application.auth_service import AuthService
from coopera.application.backup_service import BackupService
from coopera.application.dtos import UserDTO
from coopera.domain.value_objects import ROLE_PERMISSIONS, Permission, UserRole
from coopera.infrastructure.security.password_hasher import PasswordHasher

ROOT = Path(__file__).resolve().parents[2]
MANUAL = (ROOT / "docs" / "manual_do_usuario.md").read_text(encoding="utf-8")
SIDEBAR = (ROOT / "src" / "coopera" / "presentation" / "components" / "sidebar.py").read_text(encoding="utf-8")


def _menus() -> dict[str, str]:
    """Chave -> rótulo dos itens do menu lateral, na ordem da tela."""
    return dict(re.findall(r'_add_nav_item\(nav_layout, "([a-z_]+)", "([^"]+)"', SIDEBAR))


def _menu_permissions() -> dict[str, set[Permission]]:
    """Chave -> permissões que mostram o menu (qualquer uma basta), lidas do ``perms_map``."""
    block = SIDEBAR.split("perms_map = {", 1)[1].split("\n        }\n", 1)[0]
    result: dict[str, set[Permission]] = {}
    for key, body in re.findall(r'"([a-z_]+)":(.*?)(?=\n            "[a-z_]+":|\Z)', block, re.DOTALL):
        result[key] = {Permission[name] for name in re.findall(r"Permission\.([A-Z_]+)", body)}
    return result


def _role_label(role: UserRole) -> str:
    return UserDTO(id="x", username="x", full_name="x", role=role, is_active=True).role_label


def test_every_menu_has_its_own_section_in_the_manual():
    menus = _menus()
    assert len(menus) == 16
    for label in menus.values():
        assert f"\n### {label}\n" in MANUAL, label


def test_profile_table_matches_the_permissions_of_each_role():
    menus = _menus()
    permissions = _menu_permissions()
    assert set(permissions) == set(menus)
    rows = dict(re.findall(r"^\| ([^|]+?) \| ([^|]+?) \|$", MANUAL, re.MULTILINE))
    for role in UserRole:
        expected = [label for key, label in menus.items() if permissions[key] & ROLE_PERMISSIONS[role]]
        assert rows[_role_label(role)].split(", ") == expected, role


def test_numbers_quoted_in_the_manual_are_the_system_rules():
    assert PasswordHasher.MIN_PASSWORD_LENGTH == 10
    assert "pelo menos 10 caracteres" in MANUAL
    assert AuthService.MAX_FAILED_ATTEMPTS == 5 and AuthService.LOCKOUT_DURATION_SECONDS == 60.0
    assert "**5 tentativas erradas** em um minuto" in MANUAL and "**até 1 minuto**" in MANUAL
    assert BackupService.BACKUP_STALE_DAYS == 7
    assert "mais de 7 dias" in MANUAL


def test_readme_and_roadmap_point_to_the_manual():
    assert "(docs/manual_do_usuario.md)" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert "(manual_do_usuario.md)" in (ROOT / "docs" / "roadmap.md").read_text(encoding="utf-8")
    assert "(atualizacao.md)" in MANUAL


def test_buttons_named_in_the_manual_exist_on_the_screens():
    sources = "\n".join(
        path.read_text(encoding="utf-8") for path in (ROOT / "src" / "coopera" / "presentation").rglob("*.py")
    )
    for button in (
        "Criar Administrador e Iniciar",
        "Acessar Sistema",
        "Gravar Nova Senha",
        "+ Nova Venda",
        "Restaurar Cópia Selecionada",
        "Escolher Destino / Pendrive...",
        "Selecionar Arquivo .coopera-backup...",
        "Proteger com Frase-senha...",
        "Imprimir as Duas Folhas...",
        "Ligar Proteção",
        "Trocar Frase-senha...",
        "Manter Estado Local",
        "Aceitar Estado Remoto",
        "Lançar entrada automaticamente no Financeiro",
        "Redefinir Senha",
        "Ver Detalhes do Evento",
        "Registrar para conferência",
        "+ Autorizar Liberação",
        "+ Registrar Colheita",
    ):
        assert button in MANUAL, button
        assert button in sources, button
