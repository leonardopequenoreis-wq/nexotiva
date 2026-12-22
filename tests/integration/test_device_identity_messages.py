# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Identidade deste computador: recusa mantida, explicada em português (B11, 7/12/2026).

Decisão do responsável pelo produto, "Manter recusa e explicar": arquivo de identidade faltando,
danificado ou trocado numa base que já sincroniza continua bloqueando lançamentos, sem adoção
automática. As três recusas (arquivo, serviço de recuperação e numeração) dizem o que houve, que
nada foi alterado e o que fazer, e trazem os códigos só no fim, para o suporte.
"""

import sqlite3
import uuid

import pytest

from coopera.application.sync.device_recovery_service import DeviceRecoveryService
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.application.sync.refusal_messages import looks_technical, plain_error_text
from coopera.domain.exceptions import SyncCausalError, SyncDeviceIdentityError
from coopera.utils.device import _V09_EXCLUSIVE_TABLES, get_or_create_device_id
from tests.integration.test_device_identity_guard import PEER, _identity, stations  # noqa: F401


def _db_with_sync_state(tmp_path):
    """Base sintética com o esquema de sincronização completo e uma geração registrada."""
    path = tmp_path / "estado.db"
    conn = sqlite3.connect(str(path))
    for table in sorted(_V09_EXCLUSIVE_TABLES):
        conn.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY);")
    conn.execute("INSERT INTO sync_generations VALUES ('geracao-sintetica');")
    conn.commit()
    conn.close()
    return path


def _assert_plain(message: str, problem_words: tuple[str, ...], code: str):
    body, _, _support = message.partition("\n\nCódigo para o suporte:")
    if "Identidade deste computador, para o suporte:" in body:
        body = body.split("\n\nIdentidade deste computador, para o suporte:")[0]
    for word in problem_words:
        assert word in body, word
    assert "Nada foi alterado." in body and "O que fazer:" in body
    assert "«device_id»" in body and "fluxo explícito" not in message
    assert not looks_technical(body), body
    assert message.rstrip().endswith(code)


@pytest.mark.parametrize("problem", ["faltando", "danificado"])
def test_identity_file_problem_is_explained(tmp_path, monkeypatch, problem):
    monkeypatch.delenv("COOPERA_DEVICE_ID", raising=False)
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    if problem == "danificado":
        (data_dir / "device_id").write_text("isto não é uma identidade", encoding="utf-8")
    with pytest.raises(SyncDeviceIdentityError) as refused:
        get_or_create_device_id(data_dir=data_dir, db_path=_db_with_sync_state(tmp_path))
    assert isinstance(refused.value, SyncCausalError)
    _assert_plain(str(refused.value), (f"está {problem}", "Não use o arquivo de outro computador"),
                  "DEVICE_ID_RECOVERY_REQUIRED")
    assert sorted(p.name for p in data_dir.iterdir()) == ([] if problem == "faltando" else ["device_id"])


@pytest.mark.parametrize("problem", ["faltando", "danificado"])
def test_recovery_service_gate_is_explained(db_session, tmp_path, problem):
    from coopera.application.sync.activation_service import SyncActivationService

    SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=str(uuid.uuid4()))
    device_file = tmp_path / "device_id"
    if problem == "danificado":
        device_file.write_text("x", encoding="utf-8")
    with pytest.raises(SyncDeviceIdentityError) as refused:
        DeviceRecoveryService(db_session).require_valid_device_id(device_file)
    _assert_plain(str(refused.value), (f"está {problem}",), "DEVICE_ID_RECOVERY_REQUIRED")


def test_identity_without_counter_is_explained(stations, monkeypatch):  # noqa: F811
    st = stations
    with _identity(monkeypatch, PEER), pytest.raises(SyncDeviceIdentityError) as refused:
        LocalSyncMutationCoordinator(st["p_session"]).device_id  # noqa: B018 - a leitura é o teste
    message = str(refused.value)
    _assert_plain(message, ("copiada", "apagado e recriado", "não lance nela"), "DEVICE_IDENTITY_WITHOUT_COUNTER")
    assert f"Identidade deste computador, para o suporte: {PEER}" in message
    assert st["r_id"] not in message


def test_sync_screen_shows_the_explanation_not_the_generic_text(tmp_path, monkeypatch):
    monkeypatch.delenv("COOPERA_DEVICE_ID", raising=False)
    with pytest.raises(SyncDeviceIdentityError) as refused:
        get_or_create_device_id(data_dir=tmp_path / "vazia", db_path=_db_with_sync_state(tmp_path))
    assert plain_error_text(refused.value, action="exportar o pacote") == str(refused.value)
