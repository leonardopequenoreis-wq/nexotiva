# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""CPF por inteiro só para quem trabalha com o cadastro (decisão do responsável pelo produto, 23/12/2026)."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import Permission
from coopera.utils.formatting import mask_cpf

# O identificador (UUID) vem antes na alternativa para passar inteiro: ele pode ter 11 algarismos seguidos.
_TYPED_CPF = re.compile(
    r"(?P<uuid>\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b)"
    r"|(?<!\d)\d{3}[-.,\s]?\d{3}[-.,\s]?\d{3}\s?[-./,\u2013\u2014]?\s?\d{2}(?!\d)",
    re.ASCII | re.IGNORECASE,
)


_checked: ContextVar[bool | None] = ContextVar("coopera_cpf_checked", default=None)


def can_read_cpf() -> bool:
    checked = _checked.get()
    return SessionContext.has_permission(Permission.CPF_READ) if checked is None else checked


@contextmanager
def one_cpf_check() -> Iterator[None]:
    """Para listagens: confere a permissão uma vez, no começo, e não uma vez por pessoa.

    Cada conferência relê o operador no banco. O resultado vale só enquanto a listagem roda.
    """
    token = _checked.set(SessionContext.has_permission(Permission.CPF_READ))
    try:
        yield
    finally:
        _checked.reset(token)


def visible_text(text: str | None) -> str | None:
    """Texto livre em que alguém pode ter digitado um CPF, como o número de um documento."""
    if not text or can_read_cpf():
        return text
    return _TYPED_CPF.sub(lambda found: found.group("uuid") or mask_cpf(found.group()) or "", text)


def visible_cpf(cpf: str | None) -> str | None:
    """O CPF que o operador atual pode ver: inteiro, ou só o miolo (``***.456.789-**``)."""
    return cpf if can_read_cpf() else mask_cpf(cpf)
