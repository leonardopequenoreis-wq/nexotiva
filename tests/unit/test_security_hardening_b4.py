# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes adversariais de segurança da Fase B4: sanitização de auditoria, Path Traversal e RBAC."""

from pathlib import Path

import pytest

from coopera.application.backup_service import BackupService
from coopera.application.dtos import UserDTO
from coopera.application.report_service import ReportService
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError, UnauthenticatedError, ValidationError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.repositories.audit_repo import sanitize_audit_details


class TestSecurityHardeningB4:
    def test_sanitize_audit_details_strips_secrets_hashes_seeds_and_nested_lists(self):
        """RISCO-B-07: Remove credenciais, seeds, hashes, tokens e chaves em dicts e listas aninhadas."""
        payload = {
            "buyer": "Cooperativa Tapajós",
            "sha256": "abc123publicdigest",
            "password": "plain-password",
            "hash": "secret-hash",
            "seed": "mnemonic-seed",
            "hmac": "hmac-tag",
            "sync_secret": "s3cr3t",
            "api_token": "tok-999",
            "derived_key": "kdf-key",
            "nested": {
                "ok_field": 42,
                "master_key": "mk-1",
                "private_key_pem": "-----BEGIN PRIVATE KEY-----",
            },
            "items": [
                {"name": "Açaí", "key_seed": "should-be-removed", "salt": "s1"},
                {"name": "Castanha", "user_credential": "cred-1"},
            ],
        }

        cleaned = sanitize_audit_details(payload)

        assert cleaned == {
            "buyer": "Cooperativa Tapajós",
            "sha256": "abc123publicdigest",
            "nested": {"ok_field": 42},
            "items": [{"name": "Açaí"}, {"name": "Castanha"}],
        }

    @pytest.mark.parametrize(
        "malicious_name",
        [
            "..\\escape.coopera-backup",
            "../escape.coopera-backup",
            "sub/escape.coopera-backup",
            "sub\\escape.coopera-backup",
            "C:\\Windows\\Temp\\escape.coopera-backup",
            "bad\x00name.coopera-backup",
            "..",
            "   ",
        ],
    )
    def test_backup_service_rejects_path_traversal_custom_filename(self, tmp_path: Path, malicious_name: str):
        """BackupService.create_backup deve bloquear Path Traversal em custom_filename."""
        svc = BackupService()
        with pytest.raises(ValidationError):
            svc.create_backup(destination_dir=tmp_path, custom_filename=malicious_name)

    @pytest.mark.parametrize(
        "malicious_path",
        [
            "../escape.pdf",
            "subdir/../../escape.pdf",
            "report\x00.pdf",
            "   ",
        ],
    )
    def test_report_service_rejects_path_traversal_output_path(self, malicious_path: str):
        """ReportService deve bloquear Path Traversal e NUL bytes em caminhos de saída."""
        with pytest.raises(ValueError):
            ReportService._validate_safe_output_path(malicious_path)

    def test_report_service_enforces_rbac_for_unauthorized_role(self, tmp_path: Path):
        """Operador não autenticado ou sem permissão é bloqueado por SessionContext."""
        SessionContext.clear()
        svc = ReportService()
        with pytest.raises(UnauthenticatedError):
            svc.export_anonymized_research_dataset(tmp_path / "out.xlsx")

        # Perfil CONSULTA sem BACKUP_CREATE deve receber PermissionDeniedError em BackupService
        operator = UserDTO(
            id="u-op-b4",
            username="consulta_b4",
            full_name="Consulta B4",
            role=UserRole.CONSULTA,
            is_active=True,
            must_change_password=False,
        )
        SessionContext.set_current_user(operator)
        try:
            with pytest.raises(PermissionDeniedError):
                BackupService().create_backup(destination_dir=tmp_path)
        finally:
            SessionContext.clear()
