# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para o PasswordHasher e política de senhas (COOPERA v0.7)."""

import pytest

from coopera.domain.exceptions import WeakPasswordError
from coopera.infrastructure.security.password_hasher import PasswordHasher


class TestPasswordHasher:
    """Validação da derivação com scrypt, autodescrição e política de senhas."""

    def test_hash_creates_self_describing_scrypt_format(self):
        password = "senha-secreta-forte-2026"
        hashed = PasswordHasher.hash_password(password)

        assert hashed.startswith("scrypt$v=1$")
        parts = hashed.split("$")
        assert len(parts) == 8
        assert parts[0] == "scrypt"
        assert parts[1] == "v=1"
        assert f"n={PasswordHasher.DEFAULT_N}" in parts[2]
        assert "r=8" in parts[3]
        assert "p=1" in parts[4]
        assert "dklen=32" in parts[5]
        assert parts[6].startswith("salt=")
        assert parts[7].startswith("hash=")

    def test_verify_password_success_and_failure(self):
        password = "frase de acesso cooperativa castanha"
        hashed = PasswordHasher.hash_password(password)

        assert PasswordHasher.verify_password(password, hashed) is True
        assert PasswordHasher.verify_password("senha-errada", hashed) is False
        assert PasswordHasher.verify_password(password.upper(), hashed) is False

    def test_verify_password_rejects_corrupted_or_legacy_hash(self):
        assert PasswordHasher.verify_password("qualquer", "") is False
        assert PasswordHasher.verify_password("qualquer", "md5$invalido$123") is False
        assert PasswordHasher.verify_password("qualquer", "scrypt$v=1$incompleto") is False
        assert PasswordHasher.verify_password("qualquer", "plain_text_password") is False

    def test_password_policy_minimum_length(self):
        # Menos de 10 caracteres deve ser rejeitado
        with pytest.raises(WeakPasswordError, match="mínimo de 10 caracteres"):
            PasswordHasher.validate_password_policy("123456789")

        # 10 caracteres deve ser aceito
        PasswordHasher.validate_password_policy("1234567890")

    def test_password_policy_accepts_passphrase_with_spaces(self):
        passphrase = "castanha do para saf 2026"
        assert len(passphrase) >= 10
        PasswordHasher.validate_password_policy(passphrase)

    def test_password_policy_rejects_empty_or_whitespace_only(self):
        with pytest.raises(WeakPasswordError):
            PasswordHasher.validate_password_policy("")

        with pytest.raises(WeakPasswordError):
            PasswordHasher.validate_password_policy("          ")

    def test_password_policy_rejects_excessive_length(self):
        with pytest.raises(WeakPasswordError, match="128 caracteres"):
            PasswordHasher.validate_password_policy("a" * 129)

    def test_scrypt_benchmark_returns_positive_latency(self):
        latency_ms = PasswordHasher.benchmark_hash(iterations=2)
        assert isinstance(latency_ms, float)
        assert latency_ms > 0.0
