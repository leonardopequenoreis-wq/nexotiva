# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 185 — A-N06 (rodada 3, ainda aberto na rodada 4): uma leitura só do pacote de recuperação.

A quarentena lia a devolução três vezes (bytes para a cópia, ZIP para autenticar, resumo para
conferir) e a comparação lia a evidência duas vezes, sem teto. Trocar o arquivo entre as leituras
e devolvê-lo depois (A-B-A) fazia a estação autenticar um conteúdo e registrar outro. Agora os
bytes são lidos uma vez, com limite, e a autenticação, o resumo e a cópia usam esses mesmos bytes.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from coopera.application.sync import management_service as management_module
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.sync.recovery_transport import RecoveryEvidenceTransport
from tests.integration import test_recovery_challenge as _challenge
from tests.integration import test_recovery_quarantine as _quarantine
from tests.integration.test_security_s06_s07_s14_inc158 import _returned_package

stations = _quarantine.stations
quarantine_dir = _quarantine.quarantine_dir
challenge_stations = _challenge.stations

GARBAGE = b"isto nao e um pacote"


def _swap_during(monkeypatch, method: str, package: Path) -> list[str]:
    """Troca o arquivo por lixo enquanto o transporte autentica e devolve o original depois (A-B-A)."""
    real = getattr(RecoveryEvidenceTransport, method)
    original = package.read_bytes()
    calls: list[str] = []

    def swapped(self, *args, **kwargs):
        calls.append(method)
        package.write_bytes(GARBAGE)
        try:
            return real(self, *args, **kwargs)
        finally:
            package.write_bytes(original)

    monkeypatch.setattr(RecoveryEvidenceTransport, method, swapped)
    return calls


# --- quarentena ------------------------------------------------------------------------------------


def test_quarantine_authenticates_the_bytes_it_read(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    st = stations
    package = _returned_package(db_session, st, monkeypatch, tmp_path)
    original = package.read_bytes()
    calls = _swap_during(monkeypatch, "import_events", package)

    result = st["r"].quarantine_recovery_events(peer_id=_quarantine.PEER, package_path=package)

    assert calls == ["import_events"]
    digest = hashlib.sha256(original).hexdigest()
    assert result.package_sha256 == digest
    assert result.classification.recovered_sequences == (2,)
    assert (quarantine_dir / f"{digest}.coopera-data").read_bytes() == original


def test_quarantine_refuses_a_path_with_traversal_before_reading(stations, tmp_path):
    with pytest.raises(ValidationError, match="Path Traversal"):
        stations["r"].quarantine_recovery_events(
            peer_id=_quarantine.PEER, package_path=tmp_path / ".." / "devolucao.coopera-data"
        )


# --- comparação de evidência -------------------------------------------------------------------------


def _answer(st, monkeypatch, tmp_path) -> Path:
    st["r"].export_recovery_challenge(peer_id=_challenge.PEER, output_path=tmp_path / "pedido.coopera-data")
    return _challenge._respond(
        st, monkeypatch, tmp_path / "pedido.coopera-data", tmp_path / "resposta.coopera-data"
    )


def test_comparison_authenticates_the_bytes_it_read(db_session, challenge_stations, tmp_path, monkeypatch):
    st = challenge_stations
    answer = _answer(st, monkeypatch, tmp_path)
    original = answer.read_bytes()
    calls = _swap_during(monkeypatch, "import_evidence", answer)

    comparison = st["r"].compare_recovery_package(peer_id=_challenge.PEER, package_path=answer)

    assert calls == ["import_evidence"]
    assert comparison.package_sha256 == hashlib.sha256(original).hexdigest()
    assert comparison.freshness == "COMPROVADA"


def test_comparison_reads_the_evidence_with_a_limit(db_session, challenge_stations, tmp_path, monkeypatch):
    st = challenge_stations
    answer = _answer(st, monkeypatch, tmp_path)
    size = answer.stat().st_size
    monkeypatch.setattr(management_module, "MAX_PACKAGE_ARCHIVE_BYTES", size - 1)
    with pytest.raises(ValidationError, match="excede o tamanho máximo"):
        st["r"].compare_recovery_package(peer_id=_challenge.PEER, package_path=answer)
    monkeypatch.setattr(management_module, "MAX_PACKAGE_ARCHIVE_BYTES", size)
    assert st["r"].compare_recovery_package(peer_id=_challenge.PEER, package_path=answer).matching_count == 1


# --- resumo das cópias guardadas ---------------------------------------------------------------------


def test_stored_copy_digest_has_a_limit(tmp_path, monkeypatch):
    stored = tmp_path / "copia.coopera-data"
    stored.write_bytes(b"x" * 11)
    monkeypatch.setattr(management_module, "MAX_PACKAGE_ARCHIVE_BYTES", 10)
    with pytest.raises(ValidationError, match="excede o tamanho máximo"):
        management_module._file_sha256(stored)
    monkeypatch.setattr(management_module, "MAX_PACKAGE_ARCHIVE_BYTES", 11)
    assert management_module._file_sha256(stored) == hashlib.sha256(b"x" * 11).hexdigest()
