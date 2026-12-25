# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Textos que ligam uma movimentação de estoque ao que a causou em outra estação (S-01, 24/12/2026).

Autorizações de custódia e entregas de venda ficam só na estação que as registrou; as movimentações de
estoque chegam a todas. Estes textos são lidos de volta para reconhecer o que foi feito lá: mudar um
deles faz a outra estação deixar de reconhecer.
"""

from __future__ import annotations

import re
from decimal import Decimal

RELEASE_REFERENCE = "CUSTODY_AUTHORIZATION"
REVOKE_REFERENCE = "CUSTODY_AUTHORIZATION_REVOKE"
OWNER_SEPARATOR = " — "  # a observação da liberação termina com o nome do cooperado

_RELEASE = re.compile(r"^Liberação comercial de custódia \((.*?)\) — (.+)$", re.DOTALL)

DELIVERY_NOTE = "Entrega parcial da venda"
RETURN_NOTE = "Devolução da venda"
REJECTION_NOTE = "Retorno ao estoque de quantidade recusada na entrega"

# 25/12/2026: a perda de uma recusa não gera movimento e não chega às outras estações. Por isso cada movimento
# de entrega, devolução ou recusa termina com o que já se perdeu na venda. É um total que só cresce: chegando
# fora de ordem, vale o maior. O texto que a pessoa digita fica antes, entre parênteses.
_LOST = re.compile(r"(?:\)|^[^()]*) · perdido na venda até aqui: (\d+,\d{3}) \S+(?:, e (\d+,\d{3}) \S+ em outra estação)?$")


def release_note(document: str, owner: str) -> str:
    """Observação da saída da custódia: o documento e, no fim, o nome do cooperado."""
    return f"Liberação comercial de custódia ({document}){OWNER_SEPARATOR}{owner}"


def release_document_and_owner(notes: str) -> tuple[str, str]:
    """Documento e nome escritos em :func:`release_note`, só para mostrar na tela."""
    found = _RELEASE.match(notes)
    return (found[1], found[2]) if found else ("", "")


def lost_note(here: Decimal, elsewhere: Decimal, unit: str) -> str:
    """``here``: perdido nesta estação. ``elsewhere``: o que um Gestor informou como perdido em outras."""
    if here <= 0 and elsewhere <= 0:
        return ""
    there = f", e {elsewhere:.3f} {unit} em outra estação" if elsewhere > 0 else ""
    return f" · perdido na venda até aqui: {here:.3f} {unit}".replace(".", ",") + there.replace(".", ",")


def lost_in(notes: str) -> tuple[Decimal, Decimal]:
    """O que ``lost_note`` escreveu; zero quando não há nada."""
    found = _LOST.search(notes)
    here, elsewhere = found.groups() if found else (None, None)
    return Decimal((here or "0,000").replace(",", ".")), Decimal((elsewhere or "0,000").replace(",", "."))
