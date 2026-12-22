# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Limites físicos e estruturais antes da leitura do pacote de sincronização."""

import zipfile

import pytest

from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.sync import package_transport
from coopera.infrastructure.sync.package_transport import SyncPackageTransport


def test_rejects_sync_package_above_physical_budget(tmp_path, monkeypatch):
    package = tmp_path / "sync.coopera-data"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", "{}")
        archive.writestr("batch.json", "{}")

    monkeypatch.setattr(package_transport, "MAX_PACKAGE_ARCHIVE_BYTES", package.stat().st_size - 1)
    transport = SyncPackageTransport(None, FakeSecureChannelKeyStore())
    with pytest.raises(ValidationError, match="tamanho físico"):
        transport.import_batch_package(package_path=package, peer_id="fixture")


def test_rejects_sync_package_with_extra_entry(tmp_path):
    package = tmp_path / "sync.coopera-data"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", "{}")
        archive.writestr("batch.json", "{}")
        archive.writestr("notes.txt", "Texto informativo")

    transport = SyncPackageTransport(None, FakeSecureChannelKeyStore())
    with pytest.raises(ValidationError, match="diretório ZIP excede"):
        transport.import_batch_package(package_path=package, peer_id="fixture")
