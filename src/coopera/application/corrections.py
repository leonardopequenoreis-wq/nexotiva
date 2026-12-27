# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Correções com motivo e o antes e depois na auditoria (C7 e C8, 22/12/2026)."""

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from enum import Enum

from coopera.domain.exceptions import ValidationError
from coopera.utils.text import MAX_DESCRIPTION_LENGTH, clean_text

MIN_REASON_LENGTH = 3
PROTECTED = "dado pessoal, não mostrado"
# A auditoria é lida por mais gente que o cadastro: destes campos fica só que mudaram.
_PERSONAL = frozenset({"cpf", "document", "phone", "email", "address", "personal_notes"})


def required_reason(reason: str | None, *, what: str) -> str:
    """Motivo sem espaços nas pontas; ``what`` completa a mensagem ("da correção")."""
    text = clean_text(reason or "").strip()
    if len(text) < MIN_REASON_LENGTH:
        raise ValidationError(f"Escreva o motivo {what}.")
    return text[:500]


def check_description_length(text: str) -> None:
    """Recusa a descrição digitada que passa do limite (A7, 26/12/2026).

    Vale só para o que a pessoa digita. O programa monta descrições maiores ("Baixa de título: …") a partir de
    textos já gravados, e recusar ali impediria a baixa de um título antigo.
    """
    if len(text) > MAX_DESCRIPTION_LENGTH:
        raise ValidationError(
            f"A descrição pode ter até {MAX_DESCRIPTION_LENGTH} letras, e esta tem {len(text)}. "
            "Encurte a descrição e use o campo Observações para o resto."
        )


def _plain(value: object) -> object:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


def snapshot(entity: object, fields: Mapping[str, str]) -> dict[str, object]:
    """Valores atuais dos campos (atributo → nome na auditoria), tirados antes de alterar."""
    return {label: _plain(getattr(entity, attribute)) for attribute, label in fields.items()}


def changed_fields(before: Mapping[str, object], after: Mapping[str, object]) -> dict[str, dict[str, object]]:
    """Só o que mudou: ``{campo: {"before": ..., "after": ...}}``. Dado pessoal vai sem o valor."""
    changes: dict[str, dict[str, object]] = {}
    for name in before:
        pair = [None if value == "" else value for value in (before[name], after.get(name))]
        if pair[0] == pair[1]:
            continue
        if name in _PERSONAL:
            pair = [None if value is None else PROTECTED for value in pair]
        changes[name] = {"before": pair[0], "after": pair[1]}
    return changes
