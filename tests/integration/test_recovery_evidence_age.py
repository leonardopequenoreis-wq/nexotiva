# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Idade de uma evidência de recuperação (B9, 7/12/2026).

Decisão do responsável pelo produto, "Mostrar, sem recusar": a data de captura declarada pelo par
é autenticada e mostrada, mas nunca recusa por antiguidade (nem por estar no futuro). Relógios
offline não são confiáveis; quem comprova atualidade é o pedido respondido (B8). Só uma data mal
formada é recusada (``test_recovery_evidence_v2.py``, caso ``data_invalida``).
"""

import pytest

from coopera.application.sync.management_service import SyncManagementService
from tests.integration.test_recovery_evidence_v2 import PEER, _paired, _valid_payload, _write_signed


@pytest.mark.parametrize("captured", [
    "2001-01-01T00:00:00.000000Z",  # relógio muito atrasado ou evidência guardada por anos
    "2099-12-31T23:59:59.999999Z",  # relógio adiantado
], ids=["muito-antiga", "no-futuro"])
def test_capture_date_is_shown_and_never_refused(db_session, tmp_path, captured):
    generation, _, sender, receiver = _paired(db_session)
    payload = {**_valid_payload(db_session, generation), "captured_at_utc": captured}
    path = _write_signed(db_session, sender, payload, tmp_path / "evidencia.coopera-data")
    comparison = SyncManagementService(db_session, receiver).compare_recovery_package(peer_id=PEER, package_path=path)
    assert comparison.remote_captured_at_utc == captured
    assert comparison.only_remote == ((PEER, 1),)
