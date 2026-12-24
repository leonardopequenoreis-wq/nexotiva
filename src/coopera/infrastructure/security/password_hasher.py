# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Utilitário de criptografia, hashing de senhas e políticas de segurança.

Utiliza exclusivamente a biblioteca padrão do Python (hashlib.scrypt, secrets, hmac)
com formato de hash autodescritivo para evolução transparente de parâmetros.
"""

import hashlib
import hmac
import secrets
import time

from coopera.domain.exceptions import WeakPasswordError


class PasswordHasher:
    """Implementa hashing seguro via scrypt e validação de políticas de senha."""

    # Parâmetros padrão calibrados para hardware de cooperativas (mínimo OWASP: 2^15 / 32 MiB)
    DEFAULT_N = 32768  # 2^15 custo de memória (32 MiB) e CPU
    DEFAULT_R = 8
    DEFAULT_P = 1
    DEFAULT_DKLEN = 32
    SALT_BYTES = 16

    MIN_PASSWORD_LENGTH = 10
    MAX_PASSWORD_LENGTH = 128

    # Limites defensivos contra DoS por parâmetros scrypt adulterados no banco
    MIN_SCRYPT_N = 1024
    MAX_SCRYPT_N = 131072  # 2^17
    MIN_SCRYPT_R = 1
    MAX_SCRYPT_R = 16
    MIN_SCRYPT_P = 1
    MAX_SCRYPT_P = 4
    MIN_SCRYPT_DKLEN = 16
    MAX_SCRYPT_DKLEN = 64
    MIN_SALT_BYTES = 16
    MAX_SALT_BYTES = 64
    MAX_SCRYPT_MEM = 128 * 1024 * 1024  # 128 MiB
    # O OpenSSL conta também os blocos de trabalho, 128 * r * (p + 2) bytes: sem a folga, o custo máximo era recusado.
    OPENSSL_MAXMEM = MAX_SCRYPT_MEM + 1024 * 1024

    # Hash dummy pré-computado (constante pública não-secreta) para equalização CWE-208 em custo 1x desde a 1ª chamada
    _dummy_hash_cache: str | None = (
        "scrypt$v=1$n=32768$r=8$p=1$dklen=32$"
        "salt=000102030405060708090a0b0c0d0e0f$"
        "hash=1271be681210d6642230b1f7c8aea004daf7103a41b4e989f456c3ced1162c62"
    )

    @classmethod
    def validate_password_policy(cls, password: str) -> None:
        """Valida se a senha informada atende aos requisitos mínimos de segurança.

        Regras:
        - Mínimo de 10 caracteres;
        - Máximo de 128 caracteres (prevenção contra ataques DoS no hashing);
        - Não pode ser vazia ou composta exclusivamente por espaços;
        - Espaços internos são permitidos e incentivados para frases-senha.
        """
        if not password or password.strip() == "":
            raise WeakPasswordError("A senha não pode ser vazia ou composta apenas por espaços.")

        if len(password) < cls.MIN_PASSWORD_LENGTH:
            raise WeakPasswordError(
                f"A senha deve conter no mínimo de {cls.MIN_PASSWORD_LENGTH} caracteres. "
                "Frases-senha com espaços são permitidas e recomendadas."
            )

        if len(password) > cls.MAX_PASSWORD_LENGTH:
            raise WeakPasswordError(
                f"A senha não pode exceder {cls.MAX_PASSWORD_LENGTH} caracteres."
            )

    @classmethod
    def hash_password(
        cls,
        raw_password: str,
        n: int = DEFAULT_N,
        r: int = DEFAULT_R,
        p: int = DEFAULT_P,
        dklen: int = DEFAULT_DKLEN,
    ) -> str:
        """Gera hash scrypt seguro em formato autodescritivo.

        Formato: scrypt$v=1$n=<N>$r=<r>$p=<p>$dklen=<dklen>$salt=<salt_hex>$hash=<hash_hex>
        """
        cls.validate_password_policy(raw_password)

        salt = secrets.token_bytes(cls.SALT_BYTES)
        derived = hashlib.scrypt(
            raw_password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=cls.OPENSSL_MAXMEM,
            dklen=dklen,
        )

        return (
            f"scrypt$v=1$n={n}$r={r}$p={p}$dklen={dklen}"
            f"$salt={salt.hex()}$hash={derived.hex()}"
        )

    @classmethod
    def _validate_scrypt_params(cls, n: int, r: int, p: int, dklen: int, salt_len: int) -> bool:
        """Valida limites rígidos para parâmetros scrypt antes de alocar CPU/memória."""
        if not (cls.MIN_SCRYPT_N <= n <= cls.MAX_SCRYPT_N) or (n & (n - 1)) != 0:
            return False
        if not (cls.MIN_SCRYPT_R <= r <= cls.MAX_SCRYPT_R):
            return False
        if not (cls.MIN_SCRYPT_P <= p <= cls.MAX_SCRYPT_P):
            return False
        if not (cls.MIN_SCRYPT_DKLEN <= dklen <= cls.MAX_SCRYPT_DKLEN):
            return False
        if not (cls.MIN_SALT_BYTES <= salt_len <= cls.MAX_SALT_BYTES):
            return False
        # Custo de memória estimado pelo scrypt: 128 * r * n bytes
        return 128 * r * n <= cls.MAX_SCRYPT_MEM

    @classmethod
    def verify_password(cls, raw_password: str, stored_hash: str | None) -> bool:
        """Verifica a senha informada contra o hash armazenado de forma timing-safe.

        Retorna False se o hash for nulo, malformado, fora dos limites seguros ou desconhecido.
        """
        if not isinstance(raw_password, str) or len(raw_password) > cls.MAX_PASSWORD_LENGTH:
            return False

        if not stored_hash or not isinstance(stored_hash, str):
            return False

        if not stored_hash.startswith("scrypt$v=1$"):
            return False

        try:
            parts = stored_hash.split("$")
            if len(parts) != 8:
                return False

            # parts[0] == 'scrypt', parts[1] == 'v=1'
            params: dict[str, str] = {}
            for segment in parts[2:]:
                if "=" in segment:
                    k, v = segment.split("=", 1)
                    params[k] = v

            n = int(params["n"])
            r = int(params["r"])
            p = int(params["p"])
            dklen = int(params["dklen"])
            salt = bytes.fromhex(params["salt"])
            expected_hash = bytes.fromhex(params["hash"])

            if not cls._validate_scrypt_params(n, r, p, dklen, len(salt)):
                return False
            if len(expected_hash) != dklen:
                return False

            computed_hash = hashlib.scrypt(
                raw_password.encode("utf-8"),
                salt=salt,
                n=n,
                r=r,
                p=p,
                maxmem=cls.OPENSSL_MAXMEM,
                dklen=dklen,
            )

            return hmac.compare_digest(computed_hash, expected_hash)
        except Exception:
            return False

    @classmethod
    def verify_dummy(cls, raw_password: str) -> None:
        """Executa verificação dummy de scrypt para equalizar latência (anti-enumeração CWE-208)."""
        if cls._dummy_hash_cache is None:
            cls._dummy_hash_cache = cls.hash_password("coopera-dummy-timing-equalization-key")
        candidate = raw_password[: cls.MAX_PASSWORD_LENGTH] if isinstance(raw_password, str) else ""
        cls.verify_password(candidate, cls._dummy_hash_cache)

    @classmethod
    def benchmark_hash(cls, iterations: int = 3) -> float:
        """Mede a latência média de hashing no hardware local em milissegundos.

        Útil para comprovar a calibração do algoritmo na máquina de destino.
        Faixa recomendada para máquinas modestas: 30ms a 150ms.
        """
        test_pass = "senha_de_teste_calibracao_123"  # noqa: S105 - senha fixa só para medir o tempo do scrypt
        times: list[float] = []

        for _ in range(iterations):
            start = time.perf_counter()
            cls.hash_password(test_pass)
            elapsed = (time.perf_counter() - start) * 1000.0
            times.append(elapsed)

        return sum(times) / len(times)
