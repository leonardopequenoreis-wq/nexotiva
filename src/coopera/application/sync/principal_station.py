# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Quem é a estação principal (a Sede) da rede desta base."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.domain.value_objects import SyncPeerRole, SyncPeerStatus
from coopera.infrastructure.database.models import SyncPeerModel


def principal_station_name(session: Session) -> str | None:
    """Nome da Sede quando esta estação é um posto dela. ``None`` na própria Sede e em quem trabalha sozinho.

    Vale até alguém revogar a Sede. O pareamento parado (chave do canal perdida, recomeço de geração) não basta:
    a Sede continua trabalhando, e o posto que se julgasse sozinho repetiria o que ela faz.
    """
    return session.scalar(select(SyncPeerModel.device_name).where(
        SyncPeerModel.role == SyncPeerRole.HUB.value, SyncPeerModel.status != SyncPeerStatus.REVOKED.value,
    ).limit(1))
