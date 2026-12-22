# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import pytest


def test_proposal_rejects_an_unversioned_payload():
    from coopera.application.receiving_contracts import parse_receiving_proposal
    from coopera.domain.exceptions import ValidationError

    with pytest.raises(ValidationError, match="versão"):
        parse_receiving_proposal({"schema_version": True})


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ({"unit": "L"}, "proposta original"),
        ({"status": "ACCEPTED"}, "estornada"),
    ],
)
def test_receiving_resolution_preserves_original_proposal_and_reversal(changed, message):
    from coopera.application.sync.reconciliation_service import _validate_receiving_transition
    from coopera.domain.exceptions import ValidationError

    original = {"unit": "kg", "status": "REVERSED", "version": 3}
    with pytest.raises(ValidationError, match=message):
        _validate_receiving_transition(original, dict(original, **changed), resolution=True)
