# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ajuste de testes que escolhem a identidade do hub na ativação.

No produto, o hub é ativado sempre com a identidade configurada deste computador
(``SyncManagementService`` chama a ativação com ``config.sync.device_id``). Alguns testes
antigos ativam com uma identidade literal e lançavam graças à adoção da origem existente, que
foi removida em 4/12/2026 (base copiada não pode lançar com identidade alheia). Este fixture
restaura o invariante do produto: a identidade configurada passa a ser a usada na ativação.
"""

import pytest

from coopera.application.sync.activation_service import SyncActivationService
from coopera.config import config


@pytest.fixture(autouse=True)
def configured_identity_follows_hub_activation(monkeypatch):
    original = SyncActivationService.execute_initial_hub_activation

    def activate(self, local_device_id: str) -> str:
        monkeypatch.setattr(type(config.sync), "device_id", property(lambda _self: local_device_id))
        return original(self, local_device_id)

    monkeypatch.setattr(SyncActivationService, "execute_initial_hub_activation", activate)
