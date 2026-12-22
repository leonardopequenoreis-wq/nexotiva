# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 170 — quarentena guardada no formato antigo (N02 do segundo agente).

Cópia guardada antes do Inc 159 (sem criptografia) não entra na cobertura, aparece para o Administrador
e não trava a aplicação do resto.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from coopera.domain.value_objects import AuditAction
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.sync.package_transport import PACKAGE_FORMAT_VERSION, is_legacy_package
from coopera.presentation.views.sync_view import SyncView
from tests.integration.test_recovery_apply import _lost
from tests.integration.test_recovery_quarantine import (
    PEER,
    _ask_events,
    _audit,
    _block,
    _into_inbox,
    _template,
    quarantine_dir,  # noqa: F401 (fixture)
    stations,  # noqa: F401 (fixture)
)

# --- N02: quarentena em formato antigo -----------------------------------------------------------


def _legacy_zip(path: Path, version: int = 2) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format_version": version, "package_kind": "RECOVERY_EVENTS"}))
        zf.writestr("payload.json", json.dumps({"events": []}))
    return path


def _with_legacy_copy(db_session, st, quarantine_dir, tmp_path, monkeypatch, *, legacy_sequences):  # noqa: F811
    template = _template(db_session, st["r_id"])
    for event in (_lost(template, 2, "Perdida R2"), _lost(template, 3, "Perdida R3")):
        _into_inbox(st["p_session"], event)
    _block(db_session, st["generation"])
    st["r"].quarantine_recovery_events(peer_id=PEER, package_path=_ask_events(st, monkeypatch, tmp_path))

    # Guarda feita numa versão anterior ao Inc 159: arquivo íntegro, mas no formato sem criptografia.
    legacy = _legacy_zip(tmp_path / "antigo.coopera-data")
    digest = hashlib.sha256(legacy.read_bytes()).hexdigest()
    (quarantine_dir / f"{digest}.coopera-data").write_bytes(legacy.read_bytes())
    record = dict(_audit(db_session, "SyncRecoveryQuarantine")[-1])
    record.update(package_sha256=digest, recovered_ranges=[[s, s] for s in legacy_sequences])
    AuditRepository(db_session).log(
        action=AuditAction.CREATE, entity_name="SyncRecoveryQuarantine", entity_id=digest,
        user="administrador", details=record, session=db_session, commit=True,
    )
    db_session.commit()
    return digest


def test_legacy_copy_is_not_counted_and_is_shown_to_the_admin(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch  # noqa: F811
):
    _with_legacy_copy(db_session, stations, quarantine_dir, tmp_path, monkeypatch, legacy_sequences=[4])
    coverage = stations["r"].get_recovery_coverage()
    assert coverage.quarantined_sequences == (2, 3)
    assert coverage.missing_sequences == (4,) and coverage.highest_known_sequence == 4
    assert coverage.legacy_quarantine_packages == 1 and coverage.damaged_quarantine_packages == 0
    text = SyncView.format_recovery_coverage(coverage)
    assert "formato antigo" in text and "nova devolução" in text


def test_apply_skips_the_legacy_copy_and_applies_the_rest(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch  # noqa: F811
):
    digest = _with_legacy_copy(db_session, stations, quarantine_dir, tmp_path, monkeypatch, legacy_sequences=[4])
    result = stations["r"].apply_recovery_quarantine()
    assert result.applied_own_sequences == (2, 3) and result.packages_used == 1
    assert (quarantine_dir / f"{digest}.coopera-data").is_file()  # continua guardada como evidência


@pytest.mark.parametrize(
    ("content", "expected"),
    [("v1", True), ("v2", True), ("atual", False), ("nao_zip", False), ("manifesto_quebrado", False)],
)
def test_only_old_package_formats_are_detected_as_legacy(tmp_path, content, expected):
    path = tmp_path / "pacote.coopera-data"
    if content in ("v1", "v2"):
        _legacy_zip(path, int(content[1]))
    elif content == "atual":
        _legacy_zip(path, PACKAGE_FORMAT_VERSION)
    elif content == "nao_zip":
        path.write_bytes(b"isto nao e um zip")
    else:
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("manifest.json", b"{quebrado")
    assert is_legacy_package(path) is expected
