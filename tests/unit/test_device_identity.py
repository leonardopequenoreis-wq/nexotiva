# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para o módulo de identificação persistente do dispositivo (COOPERA v0.8)."""

import uuid
from pathlib import Path

from coopera.utils.device import get_or_create_device_id


def test_first_run_generates_and_persists_valid_uuid4(tmp_path: Path):
    """Verifica que na primeira execução gera um UUID v4 novo e o persiste em disco."""
    device_file = tmp_path / "device_id"
    assert not device_file.exists()

    dev_id = get_or_create_device_id(data_dir=tmp_path)

    # Verifica validade de UUID v4
    parsed = uuid.UUID(dev_id, version=4)
    assert str(parsed) == dev_id

    # Verifica que o arquivo foi gravado com o mesmo valor
    assert device_file.exists()
    assert device_file.read_text(encoding="utf-8").strip() == dev_id


def test_stability_across_simulated_restarts(tmp_path: Path):
    """Verifica que execuções subsequentes leem exatamente o mesmo identificador."""
    first_id = get_or_create_device_id(data_dir=tmp_path)
    second_id = get_or_create_device_id(data_dir=tmp_path)
    third_id = get_or_create_device_id(data_dir=tmp_path)

    assert first_id == second_id == third_id


def test_different_data_dirs_generate_distinct_device_ids(tmp_path: Path):
    """Verifica que duas instâncias com diretórios de dados independentes geram IDs distintos."""
    dir_a = tmp_path / "instance_a"
    dir_b = tmp_path / "instance_b"

    id_a = get_or_create_device_id(data_dir=dir_a)
    id_b = get_or_create_device_id(data_dir=dir_b)

    assert id_a != id_b
    assert uuid.UUID(id_a, version=4)
    assert uuid.UUID(id_b, version=4)


def test_corrupted_file_recovery_and_backup(tmp_path: Path):
    """Verifica que arquivo corrompido é copiado como backup e um novo UUID v4 é gerado."""
    device_file = tmp_path / "device_id"
    device_file.write_text("DADO_CORROMPIDO_NAO_UUID", encoding="utf-8")

    new_id = get_or_create_device_id(data_dir=tmp_path)

    # Novo ID é válido
    assert uuid.UUID(new_id, version=4)
    assert new_id != "DADO_CORROMPIDO_NAO_UUID"

    # Arquivo principal foi atualizado com o novo ID
    assert device_file.read_text(encoding="utf-8").strip() == new_id

    # Um arquivo de backup .corrupted foi gerado no diretório
    corrupted_backups = list(tmp_path.glob("device_id.corrupted.*"))
    assert len(corrupted_backups) == 1
    assert corrupted_backups[0].read_text(encoding="utf-8").strip() == "DADO_CORROMPIDO_NAO_UUID"


def test_explicit_override_id_precedence(tmp_path: Path):
    """Verifica precedência de override explícito sobre arquivo em disco."""
    custom_override = "custom-override-node-99"
    resolved = get_or_create_device_id(data_dir=tmp_path, override_id=custom_override)

    assert resolved == custom_override
    # Não deve ter criado arquivo nem modificado nada
    assert not (tmp_path / "device_id").exists()


def test_environment_variable_override_precedence(tmp_path: Path, monkeypatch):
    """Verifica precedência da variável de ambiente COOPERA_DEVICE_ID."""
    env_id = "node-cluster-env-42"
    monkeypatch.setenv("COOPERA_DEVICE_ID", env_id)

    resolved = get_or_create_device_id(data_dir=tmp_path)
    assert resolved == env_id
    assert not (tmp_path / "device_id").exists()
