# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Validade de um pedido de evidência de recuperação (B8, 7/12/2026).

Decisão do responsável pelo produto, "Vale até a geração mudar": o pedido não expira por data
(relógios offline não são confiáveis), vale enquanto a geração for a mesma e aceita uma única
resposta comprovada. A resposta única já é coberta por ``test_recovery_challenge.py``.
"""

import json
from datetime import timedelta

from sqlalchemy import select

from coopera.infrastructure.database.models import AuditLogModel, SyncGenerationModel
from tests.integration.test_recovery_challenge import PEER, _respond, stations  # noqa: F401


def _challenge_row(db_session):
    return db_session.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_name == "SyncRecoveryChallenge")).one()


def _blocked_with_answer(db_session, st, tmp_path, monkeypatch):
    db_session.get(SyncGenerationModel, st["generation"]).status = "RECOVERY_INCOMPLETE"
    db_session.commit()
    st["r"].export_recovery_challenge(peer_id=PEER, output_path=tmp_path / "pedido.coopera-data")
    return _respond(st, monkeypatch, tmp_path / "pedido.coopera-data", tmp_path / "resposta.coopera-data")


def test_old_request_still_proves_freshness(db_session, stations, tmp_path, monkeypatch):  # noqa: F811
    st = stations
    answer = _blocked_with_answer(db_session, st, tmp_path, monkeypatch)
    row = _challenge_row(db_session)
    row.timestamp = row.timestamp - timedelta(days=400)  # viagem longa ao campo, relógio qualquer
    db_session.commit()
    assert st["r"].compare_recovery_package(peer_id=PEER, package_path=answer).freshness == "COMPROVADA"


def test_request_from_another_generation_does_not_prove_freshness(db_session, stations, tmp_path, monkeypatch):  # noqa: F811
    st = stations
    answer = _blocked_with_answer(db_session, st, tmp_path, monkeypatch)
    row = _challenge_row(db_session)
    row.details_json = json.dumps({**json.loads(row.details_json), "generation_id": "geracao-anterior-sintetica"})
    db_session.commit()
    assert st["r"].compare_recovery_package(peer_id=PEER, package_path=answer).freshness == "PEDIDO_DESCONHECIDO"
