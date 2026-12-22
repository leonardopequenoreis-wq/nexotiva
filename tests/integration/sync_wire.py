# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Lançamento sintético completo, como o Nexotiva envia (incremento 68, 6/12/2026).

O Nexotiva envia sempre todos os campos da projeção, inclusive os vazios, ``created_at``, ``updated_at``
e ``version`` (a impressão do estado é a do registro guardado). Desde a decisão "Recusar fora do padrão",
o recebimento recusa lançamento que, guardado, ficaria diferente do enviado; testes que montam eventos à
mão completam o dicionário com esta função antes de projetar e calcular a impressão.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from coopera.application.sync.activation_service import SYNCABLE_ENTITY_MODELS
from coopera.application.sync.projections import SYNCABLE_PROJECTIONS


def wire_complete(entity_type: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Completa ``raw`` com os campos que faltam, com o valor que a gravação daria a cada um."""
    table = dict(SYNCABLE_ENTITY_MODELS)[entity_type].__table__
    now = datetime.now(UTC)
    full = dict(raw)
    for name in SYNCABLE_PROJECTIONS[entity_type]:
        if name in full or name not in table.c:  # campo permitido que a tabela não tem nunca é enviado
            continue
        if name in ("created_at", "updated_at"):
            full[name] = now
        elif name == "version":
            full[name] = 1
        else:
            default = getattr(table.c.get(name), "default", None)
            full[name] = default.arg if default is not None and default.is_scalar else None
    return full
