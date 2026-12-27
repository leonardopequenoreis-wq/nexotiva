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

# 25/12/2026: o id do cooperado, que é o mesmo em todas as estações. Vem antes do documento e do nome, que são
# digitados: nada do que a pessoa escreve pode passar por ele. O nome continua no fim porque o programa anterior
# reconhece a liberação por ele.
_OWNER_ID = re.compile(r"^(Liberação comercial de custódia )\[([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\] (?=\()")
_RELEASE = re.compile(r"^Liberação comercial de custódia \((.*)\) — (.+)$", re.DOTALL)

DELIVERY_NOTE = "Entrega parcial da venda"
RETURN_NOTE = "Devolução da venda"
REJECTION_NOTE = "Retorno ao estoque de quantidade recusada na entrega"

# 25/12/2026: a perda de uma recusa não gera movimento e não chega às outras estações. Por isso cada movimento
# de entrega, devolução ou recusa termina com o que já se perdeu na venda. É um total que só cresce: chegando
# fora de ordem, vale o maior. O texto que a pessoa digita fica antes, entre parênteses.
# X-12 (27/12/2026): a unidade é a do próprio movimento. Pode ter espaço, como "saca 50 kg"; aceitar qualquer texto no
# lugar dela deixaria o documento digitado passar por perda.
_LOST = r"(?:\)|^[^()]*) · perdido na venda até aqui: (\d+,\d{{3}}){unit}(?:, e (\d+,\d{{3}}){unit} em outra estação)?\s*\Z"


def release_note(document: str, owner: str, owner_id: str) -> str:
    """Observação da saída da custódia: o id do cooperado, o documento e, no fim, o nome dele."""
    return f"Liberação comercial de custódia [{owner_id}] ({document}){OWNER_SEPARATOR}{owner}"


def release_owner_id(notes: str) -> str | None:
    """Id do cooperado escrito em :func:`release_note`. ``None`` nas liberações anteriores a 25/12/2026."""
    found = _OWNER_ID.match(notes)
    return found[2] if found else None


def without_owner_id(notes: str) -> str:
    """A observação como a pessoa a lê: o id só serve ao programa."""
    return _OWNER_ID.sub(r"\1", notes)


def release_document_and_owner(notes: str) -> tuple[str, str]:
    """Documento e nome escritos em :func:`release_note`, só para mostrar na tela."""
    found = _RELEASE.match(without_owner_id(notes))
    return (found[1], found[2]) if found else ("", "")


def lost_note(here: Decimal, elsewhere: Decimal, unit: str) -> str:
    """``here``: perdido nesta estação. ``elsewhere``: o que um Gestor informou como perdido em outras."""
    if here <= 0 and elsewhere <= 0:
        return ""
    there = f", e {elsewhere:.3f} {unit} em outra estação" if elsewhere > 0 else ""
    return f" · perdido na venda até aqui: {here:.3f} {unit}".replace(".", ",") + there.replace(".", ",")


def lost_in(notes: str, unit: str | None) -> tuple[Decimal, Decimal]:
    """O que ``lost_note`` escreveu na unidade ``unit``, a do movimento; zero quando não há nada."""
    written = re.escape((unit or "").strip().replace(".", ","))
    found = re.search(_LOST.format(unit=rf"\s*{written}"), notes, re.IGNORECASE)
    here, elsewhere = found.groups() if found else (None, None)
    return Decimal((here or "0,000").replace(",", ".")), Decimal((elsewhere or "0,000").replace(",", "."))
