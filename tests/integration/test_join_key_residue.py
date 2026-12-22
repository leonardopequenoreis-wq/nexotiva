# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Sem chave sobrando depois de uma queda na adesão (decisão "Sim, ataque o resíduo", 5/12/2026).

O incremento 40 mostrou que uma queda entre guardar a chave do canal e confirmar a transação
deixava um arquivo de chave sem pareamento: a nova tentativa criava outro pareamento, com outra
referência. Agora a referência é fixa por adesão (geração, ``join_id`` e lado), então a nova
tentativa grava por cima do mesmo arquivo, com as mesmas chaves, e nada sobra. Nada é apagado.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from coopera.application.sync import spoke_join
from coopera.application.sync.management_service import SyncManagementService
from coopera.domain.exceptions import SyncCausalError
from coopera.infrastructure.database.models import SyncPairingModel
from tests.integration.test_spoke_join import (  # noqa: F401 - fixture
    _accept,
    _issue,
    join,
)


def _active_refs(session):
    session.expire_all()
    return sorted(session.scalars(
        select(SyncPairingModel.channel_key_ref).where(SyncPairingModel.status == "ACTIVE")).all())


def test_retry_after_crash_before_commit_leaves_no_extra_key(join, tmp_path, monkeypatch):  # noqa: F811
    st = join
    issued = _issue(st, tmp_path)

    # Queda depois de guardar a chave e antes do commit: nada desfaz o que foi para o keystore.
    with monkeypatch.context() as crash:
        crash.setattr(spoke_join.SpokeJoinImporter, "discard_side_effects", lambda self: None)
        crash.setattr(SyncManagementService, "_audit",
                      staticmethod(lambda *a, **k: (_ for _ in ()).throw(RuntimeError("queda simulada"))))
        with pytest.raises(RuntimeError, match="queda simulada"):
            _accept(st, monkeypatch, issued)
    left_by_crash = set(st["n_keys"]._store)
    assert len(left_by_crash) == 1 and _active_refs(st["n_session"]) == []

    _accept(st, monkeypatch, issued)  # o operador tenta de novo
    refs = _active_refs(st["n_session"])
    assert set(st["n_keys"]._store) == set(refs) == left_by_crash  # a mesma referência, nenhuma sobra
    assert refs[0].endswith(f"_{issued.join_id}_spoke")


def test_hub_and_spoke_never_share_a_key_reference(join, tmp_path, monkeypatch):  # noqa: F811
    st = join
    issued = _issue(st, tmp_path)
    _accept(st, monkeypatch, issued)
    hub_refs, spoke_refs = set(st["h_keys"]._store), set(st["n_keys"]._store)
    assert hub_refs.isdisjoint(spoke_refs)
    assert any(ref.endswith(f"_{issued.join_id}_hub") for ref in hub_refs)


def test_reference_already_used_by_another_pairing_is_refused_without_touching_keys(
        join, tmp_path, monkeypatch):  # noqa: F811
    st = join
    issued = _issue(st, tmp_path)
    _accept(st, monkeypatch, issued)
    n = st["n_session"]
    pairing = n.scalars(select(SyncPairingModel).where(SyncPairingModel.status == "ACTIVE")).one()
    keys_before = dict(st["n_keys"]._store)
    pairing.status = "SUPERSEDED"  # libera o índice de pareamento ativo para chegar à guarda
    n.flush()

    with pytest.raises(SyncCausalError, match="já pertence a outro pareamento"):
        spoke_join._register_paired_peer(
            n, st["n_keys"], peer_id=pairing.peer_id, device_name="Sede", role="HUB",
            generation_id=pairing.sync_generation_id, join_id=issued.join_id, tx_key=b"x" * 32,
            rx_key=b"y" * 32, transcript=("{}", "h", "s"), salt_hex="00", now=pairing.created_at_utc,
        )
    assert st["n_keys"]._store == keys_before
    n.rollback()
