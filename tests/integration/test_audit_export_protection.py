# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para proteção contra Formula Injection (CWE-1236) nas exportações da auditoria."""

import tempfile
from pathlib import Path

import openpyxl

from coopera.application.audit_service import AuditService
from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import AuditAction, UserRole
from coopera.infrastructure.repositories.audit_repo import AuditRepository


class TestAuditExportProtection:
    """Valida a neutralização de comandos e fórmulas em arquivos CSV e planilhas XLSX."""

    def test_audit_csv_export_neutralizes_formulas(
        self,
        audit_repo: AuditRepository,
        audit_service: AuditService,
    ):
        admin = UserDTO(
            id="admin-export-id",
            username="admin.export",
            full_name="Admin Export",
            role=UserRole.ADMINISTRADOR,
            must_change_password=False,
        )
        SessionContext.set_current_user(admin)

        # Injeta registros com caracteres disparadores de fórmula
        audit_repo.log(
            action=AuditAction.CREATE,
            entity_name="=cmd|' /C calc'!A0",
            entity_id="+12345",
            user="@hacker_user",
            details={"notes": "-5+10"},
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            csv_path = Path(tmp_dir) / "teste_auditoria.csv"
            audit_service.export_audit_csv(file_path=csv_path)

            assert csv_path.exists()
            content = csv_path.read_text(encoding="utf-8-sig")

            # Verifica que foram desarmados com o apóstrofo (')
            assert "'+12345" in content
            assert "'=cmd|" in content
            assert "'@hacker_user" in content

    def test_audit_xlsx_export_treats_formulas_as_plain_text(
        self,
        audit_repo: AuditRepository,
        audit_service: AuditService,
    ):
        admin = UserDTO(
            id="admin-export-id",
            username="admin.export",
            full_name="Admin Export",
            role=UserRole.ADMINISTRADOR,
            must_change_password=False,
        )
        SessionContext.set_current_user(admin)

        audit_repo.log(
            action=AuditAction.CREATE,
            entity_name="=SUM(A1:A10)",
            entity_id="@injection",
            user="+operador_teste",
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            xlsx_path = Path(tmp_dir) / "teste_auditoria.xlsx"
            audit_service.export_audit_xlsx(file_path=xlsx_path)

            assert xlsx_path.exists()
            wb = openpyxl.load_workbook(xlsx_path)
            ws = wb.active

            # Inspeciona as células da linha 2
            row2_values = [cell.value for cell in ws[2]]
            row2_types = [cell.data_type for cell in ws[2]]

            # Todos os campos textuais devem ser strings explícitas ('s' ou 'inlineStr'), nunca fórmulas ('f')
            assert all(t in ("s", "inlineStr") for t in row2_types if t is not None)
            assert all(t != "f" for t in row2_types)
            # Os valores devem possuir prefixo ' para desarmar no Excel
            assert any(str(v).startswith("'+") for v in row2_values if v)
            assert any(str(v).startswith("'@") for v in row2_values if v)
