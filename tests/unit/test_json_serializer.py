# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para o serializador JSON canônico e determinístico do COOPERA."""

import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum

from coopera.utils.serialization import CooperaJsonSerializer


class SampleEnum(str, Enum):
    ALPHA = "ALPHA"
    BETA = "BETA"


def test_serialize_primitives_and_complex_types():
    raw_uuid = uuid.uuid4()
    utc_dt = datetime(2026, 10, 7, 14, 30, 45, tzinfo=UTC)
    sample_date = date(2026, 10, 7)

    payload = {
        "z_last": "zebra",
        "a_first": "abacate",
        "decimal_val": Decimal("1500.50"),
        "zero_decimal": Decimal("0.00"),
        "uuid_val": raw_uuid,
        "utc_dt": utc_dt,
        "sample_date": sample_date,
        "enum_val": SampleEnum.ALPHA,
        "nested": {
            "b_sub": 2,
            "a_sub": 1,
            "sub_dec": Decimal("10.00"),
        },
    }

    json_str = CooperaJsonSerializer.dumps(payload)
    parsed = json.loads(json_str)

    # 1. Decimal deve ser serializado como string numérica exata sem notação científica
    assert parsed["decimal_val"] == "1500.50"
    assert parsed["zero_decimal"] == "0.00"

    # 2. UUID deve ser string
    assert parsed["uuid_val"] == str(raw_uuid)

    # 3. Datetime UTC deve terminar com Z
    assert parsed["utc_dt"] == "2026-10-07T14:30:45Z"

    # 4. Date deve estar no formato ISO YYYY-MM-DD
    assert parsed["sample_date"] == "2026-10-07"

    # 5. Enum deve ser serializado pelo seu value
    assert parsed["enum_val"] == "ALPHA"

    # 6. Chaves devem ser ordenadas no output
    keys = list(parsed.keys())
    assert keys == sorted(keys)
    nested_keys = list(parsed["nested"].keys())
    assert nested_keys == sorted(nested_keys)


def test_to_dict_normalization():
    payload = {
        "price": Decimal("99.90"),
        "enum": SampleEnum.BETA,
        "dt": datetime(2026, 5, 1, 10, 0, 0, tzinfo=UTC),
    }

    norm = CooperaJsonSerializer.to_dict(payload)
    assert norm["price"] == "99.90"
    assert norm["enum"] == "BETA"
    assert norm["dt"] == "2026-05-01T10:00:00Z"
