# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serialização JSON canônica e determinística para contratos e lotes de sincronização do COOPERA."""

import json
import uuid
from dataclasses import asdict, is_dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any


class CooperaJsonEncoder(json.JSONEncoder):
    """Codificador JSON customizado que trata tipos de domínio e sincronização com precisão estrita."""

    def default(self, obj: Any) -> Any:
        if isinstance(obj, Decimal):
            # Preserva precisão monetária e quantitativa exata sem conversão para float
            return str(obj)

        if isinstance(obj, datetime):
            # Garante formato ISO 8601 UTC explícito com sufixo 'Z'.
            # Datetimes ingênuos (naive) são rejeitados para evitar ambiguidades temporais na sincronização.
            if obj.tzinfo is None or obj.utcoffset() is None:
                raise ValueError("Objetos datetime em sincronização devem possuir timezone explícito (não podem ser naive).")
            dt_utc = obj.astimezone(UTC)
            if dt_utc.microsecond:
                return dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

        if isinstance(obj, date):
            return obj.isoformat()

        if isinstance(obj, Enum):
            return obj.value

        if isinstance(obj, uuid.UUID):
            return str(obj)

        if is_dataclass(obj) and not isinstance(obj, type):
            return asdict(obj)

        return super().default(obj)


class CooperaJsonSerializer:
    """Serializador e deserializador canônico para envelopes e contratos de sincronização."""

    @classmethod
    def dumps(cls, obj: Any, indent: int | None = None) -> str:
        """Gera string JSON determinística com chaves ordenadas e precisão preservada."""
        separators = (",", ":") if indent is None else (", ", ": ")
        return json.dumps(
            obj,
            cls=CooperaJsonEncoder,
            sort_keys=True,
            ensure_ascii=False,
            separators=separators,
            indent=indent,
        )

    @classmethod
    def loads(cls, json_str: str) -> Any:
        """Carrega string JSON em estruturas Python primitivas."""
        return json.loads(json_str)

    @classmethod
    def to_dict(cls, obj: Any) -> dict[str, Any]:
        """Converte objeto ou dataclass para dicionário puro serializável."""
        # Round-trip seguro via dumps canônico para normalizar Decimal, Enum e datetimes
        return json.loads(cls.dumps(obj))
