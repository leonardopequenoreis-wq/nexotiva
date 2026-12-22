# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A02 (Inc 123): dados dos esquemas 013-018 ficam só na estação, e adesão/readesão são travadas.

Decisão do responsável pelo produto (9/12/2026, "Só na estação + trava" e "Aviso na tela"):
títulos, contribuições, custódia, reservas, entregas, contratos, conciliação, fixação, laudos etc.
não entram na sincronização. Para não deixar registros soltos, a estação que tem esses lançamentos
não gera pacote de adesão nem entra/readere; a tela de sincronização avisa de forma fixa.
Bases sintéticas (fixture ``join`` de test_spoke_join).
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from sqlalchemy import func, select

from coopera.application.sync.activation_service import SYNCABLE_ENTITY_MODELS
from coopera.application.sync.station_local import (
    STATION_LOCAL_CONFIG_MODELS,
    STATION_LOCAL_MODELS,
    STATION_LOCAL_NOTICE,
)
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.database.models import (
    Base,
    CollectionPointModel,
    CooperativeFeatureProfileModel,
    SyncDatasetMetadataModel,
    SyncMixin,
    SyncPairingModel,
)
from tests.integration.test_spoke_join import (  # noqa: F401 - join é fixture
    NEW,
    _accept,
    _identity,
    _issue,
    join,
)

# Tabelas locais por natureza, anteriores ao esquema 013 (operadores, dados da cooperativa, falhas de login).
PRE_013_LOCAL = {"UserModel", "CooperativeModel", "LoginFailureModel"}


def _point(session, *, deleted: bool = False) -> None:
    session.add(CollectionPointModel(
        id=f"ponto-{datetime.now(UTC).timestamp()}", name="Ponto sintético", community="Gleba Norte",
        deleted_at=datetime.now(UTC) if deleted else None,
    ))
    session.commit()


def test_every_sync_model_is_synced_or_declared_station_local():
    synced = {model.__name__ for _name, model in SYNCABLE_ENTITY_MODELS}
    declared = {model.__name__ for _name, model in STATION_LOCAL_MODELS}
    config_only = {model.__name__ for model in STATION_LOCAL_CONFIG_MODELS}
    every = {m.class_.__name__ for m in Base.registry.mappers if issubclass(m.class_, SyncMixin)}
    assert every - synced - declared - config_only - PRE_013_LOCAL == set()
    assert len(declared) == 21
    assert not (declared & synced)


def test_hub_with_station_local_data_does_not_issue_join_package(db_session, join, tmp_path):  # noqa: F811
    st = join
    _point(db_session)
    pairings = db_session.scalar(select(func.count()).select_from(SyncPairingModel))
    with pytest.raises(ValidationError, match="ficam só nesta estação") as refused:
        st["h"].check_join_preparation(spoke_device_id=NEW)
    assert "Ponto de Coleta: 1" in str(refused.value)
    with pytest.raises(ValidationError, match="gerar o pacote de adesão"):
        _issue(st, tmp_path)
    assert not any(p.suffix == ".coopera-join" for p in tmp_path.iterdir())
    assert db_session.scalar(select(func.count()).select_from(SyncPairingModel)) == pairings
    assert st["h_keys"]._store == {}


def test_deleted_station_local_rows_still_lock(db_session, join, tmp_path):  # noqa: F811
    _point(db_session, deleted=True)
    with pytest.raises(ValidationError, match="ficam só nesta estação"):
        _issue(join, tmp_path)


def test_module_profile_alone_does_not_lock(db_session, join, tmp_path):  # noqa: F811
    db_session.add(CooperativeFeatureProfileModel(id="perfil-1", profile_key="default"))
    db_session.commit()
    assert _issue(join, tmp_path).join_code


def test_station_with_local_data_cannot_join(join, tmp_path, monkeypatch):  # noqa: F811
    st = join
    issued = _issue(st, tmp_path)
    _point(st["n_session"])
    with pytest.raises(ValidationError, match="entrar ou readerir"):
        _accept(st, monkeypatch, issued)
    n = st["n_session"]
    n.expire_all()
    assert n.scalar(select(func.count()).select_from(SyncDatasetMetadataModel)) == 0
    assert st["n_keys"]._store == {}


def test_rejoin_is_refused_before_backup(join, tmp_path, monkeypatch):  # noqa: F811
    st = join
    issued = _issue(st, tmp_path)
    _point(st["n_session"])
    backup_dir = tmp_path / "backup"
    backup_dir.mkdir()
    with _identity(monkeypatch, NEW):
        with pytest.raises(ValidationError, match="ficam só nesta estação"):
            st["n"].preview_rejoin(package_path=issued.package_path, join_code=issued.join_code)
        with pytest.raises(ValidationError, match="entrar ou readerir"):
            st["n"].import_join_package(
                package_path=issued.package_path, join_code=issued.join_code, replace_local_data=True,
                backup_dir=backup_dir, report_path=tmp_path / "planilha.xlsx",
            )
    assert list(backup_dir.iterdir()) == []
    assert not (tmp_path / "planilha.xlsx").exists()


def test_sync_screen_shows_fixed_station_local_notice():
    from PySide6.QtWidgets import QApplication

    from coopera.application.sync.management_service import SyncOverviewDTO
    from coopera.presentation.views.sync_view import SyncView

    QApplication.instance() or QApplication([])
    service = Mock()
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 0)
    service.list_peers.return_value = []
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    view = SyncView(service)
    view.refresh()
    assert view.lbl_station_local.text() == STATION_LOCAL_NOTICE
    assert "ficam só nesta estação" in STATION_LOCAL_NOTICE
    assert not view.lbl_station_local.isHidden()
