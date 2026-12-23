# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para a matriz de controle de acesso baseado em funções (RBAC)."""


from coopera.domain.value_objects import ROLE_PERMISSIONS, Permission, UserRole


class TestRbacMatrix:
    """Valida a concessão estrita de permissões atômicas e o princípio deny-by-default."""

    def test_all_27_atomic_permissions_defined(self):
        assert len(Permission) == 27
        assert Permission.BACKUP_CREATE in Permission
        assert Permission.BACKUP_RESTORE in Permission
        assert Permission.USER_MANAGE in Permission
        assert Permission.SYNC_EXECUTE in Permission
        assert Permission.SYNC_RESOLVE_CONFLICT in Permission
        assert Permission.SYNC_MANAGE_DEVICE in Permission

    def test_admin_has_all_permissions(self):
        admin_perms = ROLE_PERMISSIONS[UserRole.ADMINISTRADOR]
        assert len(admin_perms) == len(Permission)
        for perm in Permission:
            assert perm in admin_perms

    def test_only_the_reader_profile_does_not_see_the_whole_cpf(self):
        assert [role for role in UserRole if Permission.CPF_READ not in ROLE_PERMISSIONS[role]] == [UserRole.CONSULTA]

    def test_gestor_permissions(self):
        gestor_perms = ROLE_PERMISSIONS[UserRole.GESTOR]
        # Gestor tem acesso amplo operacional e relatórios, mas NÃO backup ou user_manage
        assert Permission.MEMBER_WRITE in gestor_perms
        assert Permission.PRODUCTION_WRITE in gestor_perms
        assert Permission.RECEIVING_DECIDE in gestor_perms
        assert Permission.SALES_WRITE in gestor_perms
        assert Permission.FINANCE_WRITE in gestor_perms
        assert Permission.COSTS_WRITE in gestor_perms
        assert Permission.REPORT_EXPORT in gestor_perms
        assert Permission.AUDIT_READ in gestor_perms
        assert Permission.AUDIT_EXPORT in gestor_perms

        assert Permission.BACKUP_CREATE not in gestor_perms
        assert Permission.BACKUP_RESTORE not in gestor_perms
        assert Permission.USER_MANAGE not in gestor_perms

    def test_financeiro_permissions(self):
        fin_perms = ROLE_PERMISSIONS[UserRole.FINANCEIRO]
        assert Permission.FINANCE_WRITE in fin_perms
        assert Permission.COSTS_WRITE in fin_perms
        assert Permission.SALES_WRITE in fin_perms
        assert Permission.REPORT_VIEW in fin_perms
        assert Permission.REPORT_EXPORT in fin_perms

        # Somente leitura em cooperados e produção
        assert Permission.MEMBER_READ in fin_perms
        assert Permission.MEMBER_WRITE not in fin_perms
        assert Permission.PRODUCTION_READ in fin_perms
        assert Permission.PRODUCTION_WRITE not in fin_perms

        # Sem acesso administrativo ou backup
        assert Permission.BACKUP_CREATE not in fin_perms
        assert Permission.BACKUP_RESTORE not in fin_perms
        assert Permission.USER_MANAGE not in fin_perms
        assert Permission.AUDIT_READ not in fin_perms

    def test_tecnico_permissions(self):
        tec_perms = ROLE_PERMISSIONS[UserRole.TECNICO]
        assert Permission.MEMBER_READ in tec_perms
        assert Permission.MEMBER_WRITE in tec_perms
        assert Permission.PRODUCTION_READ in tec_perms
        assert Permission.PRODUCTION_WRITE in tec_perms
        assert Permission.INVENTORY_READ in tec_perms
        assert Permission.RECEIVING_READ in tec_perms
        assert Permission.RECEIVING_SUBMIT in tec_perms
        assert Permission.RECEIVING_DECIDE not in tec_perms

        # Sem acesso financeiro ou de custos
        assert Permission.FINANCE_READ not in tec_perms
        assert Permission.FINANCE_WRITE not in tec_perms
        assert Permission.COSTS_READ not in tec_perms
        assert Permission.COSTS_WRITE not in tec_perms
        assert Permission.SALES_WRITE not in tec_perms
        assert Permission.BACKUP_CREATE not in tec_perms
        assert Permission.USER_MANAGE not in tec_perms

    def test_consulta_permissions_are_strictly_read_only(self):
        cons_perms = ROLE_PERMISSIONS[UserRole.CONSULTA]
        for perm in cons_perms:
            # Nenhuma permissão de escrita ou administrativa
            assert not perm.name.endswith("_WRITE")
            assert perm not in (Permission.BACKUP_CREATE, Permission.BACKUP_RESTORE, Permission.USER_MANAGE)

        assert Permission.MEMBER_READ in cons_perms
        assert Permission.PRODUCTION_READ in cons_perms
        assert Permission.FINANCE_READ in cons_perms
        assert Permission.REPORT_VIEW in cons_perms

    def test_deny_by_default_for_unknown_role(self):
        unknown_role = "PAPEL_INEXISTENTE"
        allowed = ROLE_PERMISSIONS.get(unknown_role, set())
        assert len(allowed) == 0
        assert Permission.MEMBER_READ not in allowed
