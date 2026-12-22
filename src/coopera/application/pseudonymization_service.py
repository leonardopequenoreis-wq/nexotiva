# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de pseudonimização de dados pessoais para conformidade com a LGPD.

Permite a extração de conjuntos de dados analíticos anonimizados sem expor a
identidade civil dos cooperados, substituindo nomes, CPFs e contatos por
identificadores pseudo-anônimos reproduzíveis na mesma sessão de exportação.
"""

import hashlib
import secrets
import unicodedata

# Decisão do responsável pelo produto em 12/12/2026 ("Pseudônimo maior e mês", Inc 161):
# 12 caracteres hexadecimais (48 bits) em vez de 6, e nenhum pseudônimo repetido na exportação.
PSEUDONYM_HEX_CHARS = 12
_MAX_COLLISION_ATTEMPTS = 1000


def community_key(community: str | None) -> str:
    """Chave de comparação da comunidade no extrator: sem acento, sem maiúscula e com espaço único.

    C-12 (Inc 183). DECISÃO (14/12/2026, responsável pelo produto: "Maiúscula, espaço e acento"):
    "São José", "sao  jose" e "SAO JOSE" são a mesma comunidade na contagem e no código anônimo.
    Vazio (ou só espaços) devolve ``""``. O nome guardado no cadastro não muda.
    """
    if not community:
        return ""
    decomposed = unicodedata.normalize("NFKD", community)
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(without_accents.casefold().split())


class PseudonymizationService:
    """Gerencia mapeamentos determinísticos por exportação para pseudonimização (LGPD)."""

    def __init__(self, salt: str | None = None):
        self._salt = salt if salt is not None else secrets.token_hex(16)
        self._member_cache: dict[str, str] = {}
        self._issued_member_ids: set[str] = set()
        self._community_cache: dict[str, str] = {}

    def _digest(self, member_id: str, attempt: int) -> str:
        """SHA-256 de ``sal:id`` (1ª tentativa) ou ``sal:id:n`` (tentativa n após colisão)."""
        material = f"{self._salt}:{member_id}" if attempt == 0 else f"{self._salt}:{member_id}:{attempt}"
        return hashlib.sha256(material.encode()).hexdigest()

    def get_anonymous_member_id(self, member_id: str) -> str:
        """Gera um código anônimo determinístico para o cooperado (ex: COOP-1A2B3C4D5E6F).

        Se o código já foi dado a outro cooperado nesta exportação (colisão), tenta de novo com um
        contador no material do resumo, até achar um código livre.
        """
        if member_id in self._member_cache:
            return self._member_cache[member_id]

        for attempt in range(_MAX_COLLISION_ATTEMPTS):
            anon_id = f"COOP-{self._digest(member_id, attempt)[:PSEUDONYM_HEX_CHARS].upper()}"
            if anon_id not in self._issued_member_ids:
                break
        else:  # pragma: no cover - exigiria 1000 colisões seguidas de 48 bits
            raise RuntimeError("Não foi possível gerar um pseudônimo único para o cooperado.")
        self._member_cache[member_id] = anon_id
        self._issued_member_ids.add(anon_id)
        return anon_id

    def get_anonymous_community(self, community: str | None) -> str:
        """Gera um identificador geográfico anonimizado (ex: COMUNIDADE-01).

        As grafias com a mesma :func:`community_key` recebem o mesmo identificador (C-12, Inc 183).
        """
        comm_clean = community_key(community)
        if not comm_clean:
            return "COMUNIDADE-INDETERMINADA"
        if comm_clean in self._community_cache:
            return self._community_cache[comm_clean]

        count = len(self._community_cache) + 1
        anon_comm = f"COMUNIDADE-{count:02d}"
        self._community_cache[comm_clean] = anon_comm
        return anon_comm
