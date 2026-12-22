# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Simulação de UX — Jornada 09: Sincronização entre duas estações sintéticas (Inc 197).

Monta duas estações sintéticas isoladas em arquivos SQLite separados (Estação
Principal HUB "Sede" e Estação Secundária SPOKE "Posto Rio Acará"), cada uma
com seu próprio keystore e sua própria tela real ``SyncView`` (PySide6 offscreen).

Percorre o caminho feliz completo (ativação, preparo de adesão, adesão com
código, envio/importação de lote .coopera-data, confirmação por comprovante ACK,
conflito concorrente e resolução pela tela), desvios realistas (cancelamentos,
código incorreto, arquivo corrompido, revogação de dispositivo, RBAC e seção
Avançado) e registra cada atrito reproduzido.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QFileDialog,
    QInputDialog,
    QMessageBox,
)
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from coopera.application.dtos import MemberCreateDTO, MemberUpdateDTO, UserDTO  # noqa: E402
from coopera.application.member_service import MemberService  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.application.sync.keystore import FakeSecureChannelKeyStore  # noqa: E402
from coopera.application.sync.management_service import SyncManagementService  # noqa: E402
from coopera.config import config  # noqa: E402
from coopera.domain.exceptions import (  # noqa: E402
    CooperaDomainError,
    PermissionDeniedError,
    SyncCausalError,
)
from coopera.domain.value_objects import UserRole  # noqa: E402
from coopera.infrastructure.database.connection import DatabaseManager  # noqa: E402
from coopera.infrastructure.database.models import (  # noqa: E402
    MemberModel,
    SyncPeerStreamCheckpointModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository  # noqa: E402
from coopera.infrastructure.repositories.member_repo import MemberRepository  # noqa: E402
from coopera.presentation.views.sync_view import SyncView  # noqa: E402

SPOKE_ID = "estacao-posto-rio-acara-0001"
SPOKE_NAME = "Posto Rio Acará"
HUB_NAME = "Sede da Cooperativa"


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def _cleanup_widget(widget) -> None:
    if widget is not None:
        widget.close()
        widget.deleteLater()
        _qapp().processEvents()


@contextmanager
def _as_device(monkeypatch, device_id: str):
    with monkeypatch.context() as patch:
        patch.setattr(type(config.sync), "device_id", property(lambda _self: device_id))
        patch.setenv("COOPERA_DEVICE_ID", device_id)
        yield


def _make_user(role: UserRole, username: str) -> UserDTO:
    return UserDTO(
        id=f"u-j9-{role.value.lower()}",
        username=username,
        full_name=f"Operador {role.value}",
        role=role,
        is_active=True,
    )


def _member_service_for(session: Session) -> MemberService:
    member_repo = MemberRepository(session=session)
    audit_repo = AuditRepository(session=session)
    return MemberService(member_repo=member_repo, audit_repo=audit_repo)


@pytest.fixture
def two_stations(db_session, tmp_path):
    """Cria duas estações sintéticas isoladas: HUB (base ativa) e SPOKE (base limpa separada)."""
    spoke_db = tmp_path / "estacao_posto.sqlite"
    with sqlite3.connect(DatabaseManager.get_active_db_path()) as src, sqlite3.connect(spoke_db) as dst:
        src.backup(dst)
    src.close()
    dst.close()

    hub_id = config.sync.device_id
    hub_keys = FakeSecureChannelKeyStore()
    spoke_keys = FakeSecureChannelKeyStore()
    spoke_engine = create_engine(f"sqlite:///{spoke_db.as_posix()}")
    spoke_session = Session(spoke_engine)

    try:
        yield {
            "hub_id": hub_id,
            "spoke_id": SPOKE_ID,
            "hub_session": db_session,
            "spoke_session": spoke_session,
            "hub_keys": hub_keys,
            "spoke_keys": spoke_keys,
            "hub_sync": SyncManagementService(db_session, hub_keys),
            "spoke_sync": SyncManagementService(spoke_session, spoke_keys),
        }
    finally:
        spoke_session.close()
        spoke_engine.dispose()


def _activate_and_pair_via_services(st: dict, tmp_path: Path, monkeypatch) -> tuple[str, object]:
    """Ativa a Sede, cadastra 1 cooperado inicial e faz a adesão da estação Posto."""
    gen_id = st["hub_sync"].activate_local_generation()
    initial_member = _member_service_for(st["hub_session"]).create_member(
        MemberCreateDTO(name="Maria das Graças", community="Vila Esperança")
    )
    issued = st["hub_sync"].export_join_package(
        spoke_device_id=st["spoke_id"],
        spoke_device_name=SPOKE_NAME,
        output_path=tmp_path / "adesao_inicial.coopera-join",
        hub_device_name=HUB_NAME,
    )
    with _as_device(monkeypatch, st["spoke_id"]):
        st["spoke_sync"].import_join_package(package_path=issued.package_path, join_code=issued.join_code)
    return gen_id, initial_member


def _create_concurrent_conflict(st: dict, member_id: str, tmp_path: Path, monkeypatch) -> Path:
    """Altera o mesmo cooperado nas duas estações para gerar um conflito real na Sede."""
    hub_members = _member_service_for(st["hub_session"])
    spoke_members = _member_service_for(st["spoke_session"])

    hub_members.update_member(
        MemberUpdateDTO(id=member_id, name="Maria das Graças", community="Comunidade Sede Nova"),
    )
    with _as_device(monkeypatch, st["spoke_id"]):
        spoke_members.update_member(
            MemberUpdateDTO(id=member_id, name="Maria das Graças", community="Comunidade Rio Acará"),
        )
        pkg_path = tmp_path / "posto_conflito.coopera-data"
        st["spoke_sync"].export_peer_package(peer_id=st["hub_id"], output_path=pkg_path)
    st["hub_sync"].import_peer_package(peer_id=st["spoke_id"], package_path=pkg_path)
    return pkg_path


# ---------------------------------------------------------------------------
# 1. Caminho feliz completo entre duas estações sintéticas
# ---------------------------------------------------------------------------


def test_j9_caminho_feliz_duas_estacoes_ativacao_adesao_lotes_confirmacao_e_conflito(
    two_stations,
    tmp_path,
    monkeypatch,
):
    """Caminho feliz: ativação -> adesão -> troca de lotes -> ACK -> conflito e resolução pela SyncView."""
    _qapp()
    st = two_stations
    hub_members = _member_service_for(st["hub_session"])
    maria = hub_members.create_member(MemberCreateDTO(name="Maria das Graças", community="Vila Esperança"))

    infos: list[tuple[str, str]] = []
    errors: list[tuple[str, str]] = []
    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, t, m, *a, **k: infos.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, t, m, *a, **k: warnings.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, t, m, *a, **k: errors.append((t, m)) or QMessageBox.StandardButton.Ok),
    )

    hub_view = SyncView(st["hub_sync"])
    spoke_view = SyncView(st["spoke_sync"])
    try:
        # 1) Ativação na Sede pela SyncView
        hub_view.refresh()
        assert hub_view.btn_activate_v09.isVisibleTo(hub_view) or not hub_view.btn_activate_v09.isHidden()
        hub_view.btn_activate_v09.click()
        assert not errors and not warnings
        assert any("ativada" in t.lower() for t, _ in infos)

        # 2) Preparar adesão na Sede pela SyncView (captura código mostrado na caixa)
        join_file = tmp_path / "adesao_posto.coopera-join"
        prompts = iter([st["spoke_id"], SPOKE_NAME, HUB_NAME])
        monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: (next(prompts), True)))
        monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(join_file), "")))
        issued_boxes: list[str] = []

        def _capture_box_exec(box: QMessageBox) -> int:
            issued_boxes.append(box.text())
            return QMessageBox.StandardButton.Ok

        monkeypatch.setattr(QMessageBox, "exec", _capture_box_exec)
        hub_view.btn_prepare_join.click()

        assert join_file.exists()
        assert len(issued_boxes) == 1
        code_line = next(line.strip() for line in issued_boxes[0].splitlines() if line.startswith("    "))
        assert len(code_line) == 23 and code_line.count("-") == 3

        # 3) Adesão no Posto pela SyncView com o arquivo e o código
        with _as_device(monkeypatch, st["spoke_id"]):
            spoke_view.refresh()
            monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
            monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(join_file), "")))
            monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: (code_line, True)))
            spoke_view.btn_join.click()

            assert not errors and not warnings
            assert spoke_view.combo_peers.count() == 1
            assert "Pareamento ativo" in spoke_view.combo_peers.currentText()

            st["spoke_session"].expire_all()
            spoke_names = sorted(st["spoke_session"].scalars(select(MemberModel.name)).all())
            assert spoke_names == ["Maria das Graças"]

        # 4) Sede cria novo cooperado e exporta pacote pela SyncView ->
        #    Posto importa pela SyncView salvando o comprovante (opção marcada por padrão) ->
        #    Sede importa o comprovante pela SyncView e confirma o avanço do checkpoint
        hub_members.create_member(MemberCreateDTO(name="José Ribamar", community="Igarapé Azul"))
        batch_1 = tmp_path / "lote_sede_1.coopera-data"
        ack_1 = tmp_path / "comprovante_posto_1.coopera-data"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(batch_1), "")))
        hub_view.refresh()
        hub_view.btn_export_pkg.click()
        assert batch_1.exists()

        with _as_device(monkeypatch, st["spoke_id"]):
            assert spoke_view.chk_save_ack.isChecked()
            monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(batch_1), "")))
            monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(ack_1), "")))
            spoke_view.btn_import_pkg.click()
            assert ack_1.exists()
            assert not errors and not warnings
            st["spoke_session"].expire_all()
            assert sorted(st["spoke_session"].scalars(select(MemberModel.name)).all()) == [
                "José Ribamar",
                "Maria das Graças",
            ]

        monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(ack_1), "")))
        hub_view.btn_import_ack.click()
        assert not errors and not warnings
        st["hub_session"].expire_all()
        gen_id = st["hub_sync"].get_overview().active_generation_id
        cp = st["hub_session"].get(SyncPeerStreamCheckpointModel, (st["spoke_id"], gen_id, st["hub_id"]))
        assert cp is not None and cp.last_acknowledged_custody_sequence == cp.last_sent_sequence

        # 6) Conflito concorrente e resolução pela SyncView (Manter Estado Local)
        _create_concurrent_conflict(st, maria.id, tmp_path, monkeypatch)
        hub_view.refresh()
        assert hub_view.table_conflicts.rowCount() == 1
        assert not hub_view.btn_keep_local.isEnabled()

        hub_view.table_conflicts.selectRow(0)
        _qapp().processEvents()
        assert hub_view.btn_keep_local.isEnabled()
        assert "Comunidade Sede Nova" in hub_view.txt_local_payload.toPlainText()
        assert "Comunidade Rio Acará" in hub_view.txt_remote_payload.toPlainText()

        monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
        hub_view.btn_keep_local.click()
        assert hub_view.table_conflicts.rowCount() == 0
        assert not errors
        st["hub_session"].expire_all()
        assert st["hub_session"].get(MemberModel, maria.id).community == "Comunidade Sede Nova"
    finally:
        _cleanup_widget(hub_view)
        _cleanup_widget(spoke_view)


# ---------------------------------------------------------------------------
# 2. Desvios realistas: cancelamento, código errado, arquivo corrompido e revogação
# ---------------------------------------------------------------------------


def test_j9_desvios_cancelar_codigo_errado_arquivo_corrompido_e_revogacao(
    two_stations,
    tmp_path,
    monkeypatch,
):
    """Cancelamentos não erram; código errado/arquivo inválido são recusados; revogação bloqueia trocas."""
    _qapp()
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)

    warnings: list[tuple[str, str]] = []
    criticals: list[tuple[str, str]] = []
    infos: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, t, m, *a, **k: warnings.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, t, m, *a, **k: criticals.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, t, m, *a, **k: infos.append((t, m)) or QMessageBox.StandardButton.Ok),
    )

    hub_view = SyncView(st["hub_sync"])
    try:
        hub_view.refresh()

        # Cancelamento dos QFileDialogs -> zero alertas
        monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", "")))
        monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("", "")))
        hub_view.btn_export_pkg.click()
        hub_view.btn_import_pkg.click()
        hub_view.btn_import_ack.click()
        assert not warnings and not criticals

        # Importação de arquivo .coopera-data corrompido -> recusado com warning seguro (sem critical)
        corrupt_pkg = tmp_path / "corrompido.coopera-data"
        corrupt_pkg.write_bytes(b"nao-e-um-pacote-valido")
        hub_view.chk_save_ack.setChecked(False)
        monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(corrupt_pkg), "")))
        hub_view.btn_import_pkg.click()
        assert len(warnings) == 1 and not criticals

        # Código de adesão incorreto em nova estação -> recusado no serviço
        join_pkg = st["hub_sync"].export_join_package(
            spoke_device_id="estacao-extra-02",
            spoke_device_name="Posto Extra",
            output_path=tmp_path / "adesao_extra.coopera-join",
            hub_device_name=HUB_NAME,
        )
        with _as_device(monkeypatch, "estacao-extra-02"):
            with pytest.raises((CooperaDomainError, ValueError)):
                st["spoke_sync"].import_join_package(
                    package_path=join_pkg.package_path,
                    join_code="AAAA-BBBB-CCCC-DDDD",
                )

        # Revogação do dispositivo pela SyncView
        hub_view.refresh()
        idx = hub_view.combo_peers.findData(st["spoke_id"])
        assert idx >= 0
        hub_view.combo_peers.setCurrentIndex(idx)
        monkeypatch.setattr(QInputDialog, "getMultiLineText", staticmethod(lambda *a, **k: ("Notebook extraviado", True)))
        monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
        hub_view.btn_revoke_peer.click()

        assert "Acesso revogado" in hub_view.combo_peers.currentText()
        assert not hub_view.btn_export_pkg.isEnabled()
        with pytest.raises(SyncCausalError):
            st["hub_sync"].export_peer_package(peer_id=st["spoke_id"], output_path=tmp_path / "pos_revog.coopera-data")
    finally:
        _cleanup_widget(hub_view)


# ---------------------------------------------------------------------------
# 3. Desvio de RBAC nos serviços e comportamento da seção Avançado
# ---------------------------------------------------------------------------


def test_j9_desvio_rbac_perfis_restritos_e_secao_avancado(two_stations, tmp_path, monkeypatch):
    """Perfis sem permissão são recusados nos serviços; GESTOR só troca/resolve e não gerencia dispositivos."""
    _qapp()
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)

    # Perfis sem nenhuma permissão de sincronização são bloqueados nos serviços
    for role in (UserRole.CONSULTA, UserRole.FINANCEIRO, UserRole.TECNICO):
        with SessionContext.scope_user(_make_user(role, f"u.{role.value.lower()}")):
            with pytest.raises(PermissionDeniedError):
                st["hub_sync"].get_overview()
            with pytest.raises(PermissionDeniedError):
                st["hub_sync"].export_peer_package(peer_id=st["spoke_id"], output_path=tmp_path / "neg.coopera-data")

    # GESTOR pode trocar pacotes/resolver conflitos, mas NÃO pode preparar adesão nem revogar dispositivo
    view = SyncView(st["hub_sync"])
    try:
        with SessionContext.scope_user(_make_user(UserRole.GESTOR, "gestor.j9")):
            view.show()
            view.refresh()
            _qapp().processEvents()
            assert not view.advanced_box.isVisible()
            assert view.btn_export_pkg.isEnabled()
            assert not view.btn_prepare_join.isEnabled()
            assert not view.btn_revoke_peer.isEnabled()
            with pytest.raises(PermissionDeniedError):
                st["hub_sync"].revoke_peer(peer_id=st["spoke_id"], reason="Tentativa de gestor")
    finally:
        _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 4. Atrito J9-01 (BLOQUEIO): Importar pacote na SyncView não oferece salvar comprovante (ACK)
# ---------------------------------------------------------------------------


def test_j9_01_importar_pacote_com_sem_comprovante_e_falha_ao_gravar_ack(
    two_stations,
    tmp_path,
    monkeypatch,
):
    """J9-01: ciclo completo com comprovante, importação sem comprovante e falha isolada ao gravar ACK."""
    _qapp()
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)

    hub_members = _member_service_for(st["hub_session"])
    hub_members.create_member(MemberCreateDTO(name="Benedito Silva", community="Vila Nova"))
    batch_1 = tmp_path / "lote_1.coopera-data"
    st["hub_sync"].export_peer_package(peer_id=st["spoke_id"], output_path=batch_1)

    suggested_names: list[str] = []
    infos: list[tuple[str, str]] = []
    warnings: list[tuple[str, str]] = []
    criticals: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, t, m, *a, **k: infos.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, t, m, *a, **k: warnings.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, t, m, *a, **k: criticals.append((t, m)) or QMessageBox.StandardButton.Ok),
    )

    ack_dest = tmp_path / "comprovante_posto_editado"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(batch_1), "")))
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda _p, _t, suggested, *_a, **_k: suggested_names.append(suggested) or (str(ack_dest), "")),
    )

    spoke_view = SyncView(st["spoke_sync"])
    hub_view = SyncView(st["hub_sync"])
    try:
        # 1) Opção marcada por padrão, nome sugerido editável com .coopera-data e comprovante gravado
        with _as_device(monkeypatch, st["spoke_id"]):
            spoke_view.refresh()
            assert spoke_view.chk_save_ack.isChecked()
            spoke_view.btn_import_pkg.click()
            assert suggested_names and suggested_names[0].endswith(".coopera-data")
            ack_saved = tmp_path / "comprovante_posto_editado.coopera-data"
            assert ack_saved.exists()
            assert infos and "Comprovante de recebimento salvo" in infos[-1][1]
            assert not warnings and not criticals

        # 2) Estação de origem importa o comprovante pela interface e avança o checkpoint
        hub_view.refresh()
        monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(ack_saved), "")))
        hub_view.btn_import_ack.click()
        assert not warnings and not criticals
        st["hub_session"].expire_all()
        gen_id = st["hub_sync"].get_overview().active_generation_id
        cp = st["hub_session"].get(SyncPeerStreamCheckpointModel, (st["spoke_id"], gen_id, st["hub_id"]))
        assert cp is not None and cp.last_acknowledged_custody_sequence == cp.last_sent_sequence

        # 3) Opção explícita de importar SEM comprovante
        hub_members.create_member(MemberCreateDTO(name="Raimunda Costa", community="Boca do Rio"))
        batch_2 = tmp_path / "lote_2.coopera-data"
        st["hub_sync"].export_peer_package(peer_id=st["spoke_id"], output_path=batch_2)
        save_calls = []
        monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(batch_2), "")))
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            staticmethod(lambda *a, **k: save_calls.append(a) or ("", "")),
        )
        with _as_device(monkeypatch, st["spoke_id"]):
            spoke_view.chk_save_ack.setChecked(False)
            spoke_view.btn_import_pkg.click()
            assert not save_calls
            assert "sem salvar comprovante" in infos[-1][1].lower()
            st["spoke_session"].expire_all()
            assert "Raimunda Costa" in st["spoke_session"].scalars(select(MemberModel.name)).all()

        # 4) Importação concluída + falha ao gravar comprovante -> informa os dois resultados separadamente
        hub_members.create_member(MemberCreateDTO(name="Antônio Moraes", community="Ponta Alta"))
        batch_3 = tmp_path / "lote_3.coopera-data"
        st["hub_sync"].export_peer_package(peer_id=st["spoke_id"], output_path=batch_3)
        from coopera.infrastructure.sync.package_transport import SyncPackageTransport

        monkeypatch.setattr(
            SyncPackageTransport,
            "export_ack_package",
            lambda *_a, **_k: (_ for _ in ()).throw(OSError("Disco protegido contra gravação")),
        )
        with _as_device(monkeypatch, st["spoke_id"]):
            spoke_view.chk_save_ack.setChecked(True)
            monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(batch_3), "")))
            monkeypatch.setattr(
                QFileDialog,
                "getSaveFileName",
                staticmethod(lambda *a, **k: (str(tmp_path / "falha_ack.coopera-data"), "")),
            )
            spoke_view.btn_import_pkg.click()
            assert len(warnings) == 1 and not criticals
            title, body = warnings[-1]
            assert "Comprovante não salvo" in title
            assert "Resultado da importação" in body and "Resultado do comprovante" in body
            st["spoke_session"].expire_all()
            assert "Antônio Moraes" in st["spoke_session"].scalars(select(MemberModel.name)).all()
    finally:
        _cleanup_widget(spoke_view)
        _cleanup_widget(hub_view)


# ---------------------------------------------------------------------------
# 5. Atrito J9-02: Identidade local copiável e aviso em campo obrigatório vazio
# ---------------------------------------------------------------------------


def test_j9_02_copiar_identidade_local_e_aviso_em_campo_vazio(two_stations, tmp_path, monkeypatch):
    """J9-02: copia apenas o ID local com confirmação discreta e reabre diálogo ao confirmar em branco."""
    _qapp()
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)

    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, t, m, *a, **k: warnings.append((t, m)) or QMessageBox.StandardButton.Ok),
    )

    view = SyncView(st["hub_sync"])
    try:
        view.show()
        view.refresh()
        _qapp().processEvents()

        # 1) Copiar identidade copia SOMENTE o identificador e mostra confirmação discreta
        view.btn_copy_device_id.click()
        assert QApplication.clipboard().text() == st["hub_id"]
        assert view.lbl_copy_feedback.isVisibleTo(view)
        assert "copiada" in view.lbl_copy_feedback.text().lower()

        # 2) Confirmar campo em branco em Preparar adesão avisa e mantém o diálogo aberto (nova leitura)
        prompts = iter([("   ", True), ("", False)])
        calls = []

        def _fake_get_text(*args, **kwargs):
            calls.append(args)
            return next(prompts)

        monkeypatch.setattr(QInputDialog, "getText", staticmethod(_fake_get_text))
        view.btn_prepare_join.click()
        assert len(warnings) == 1
        assert len(calls) == 2

        # 3) Confirmar motivo em branco na revogação também avisa e mantém o diálogo aberto
        rev_prompts = iter([("   ", True), ("", False)])
        rev_calls = []

        def _fake_get_multi(*args, **kwargs):
            rev_calls.append(args)
            return next(rev_prompts)

        monkeypatch.setattr(QInputDialog, "getMultiLineText", staticmethod(_fake_get_multi))
        view.btn_revoke_peer.click()
        assert len(warnings) == 2
        assert len(rev_calls) == 2
    finally:
        _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 6. Atrito J9-03: Conflito em pt-BR, horário local, detalhes recolhidos e 'Não' padrão
# ---------------------------------------------------------------------------


def test_j9_03_conflito_exibe_nome_dispositivo_horario_local_ptbr_e_nao_padrao(
    two_stations,
    tmp_path,
    monkeypatch,
):
    """J9-03: conflitos mostram nome do dispositivo, pt-BR, detalhes recolhidos e 'Não' padrão."""
    _qapp()
    st = two_stations
    _, maria = _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    _create_concurrent_conflict(st, maria.id, tmp_path, monkeypatch)

    view = SyncView(st["hub_sync"])
    try:
        view.show()
        view.refresh()
        _qapp().processEvents()
        assert view.table_conflicts.rowCount() == 1

        # 1) Coluna Origem Remota exibe nome cadastrado do dispositivo
        assert view.table_conflicts.item(0, 4).text() == SPOKE_NAME

        # 2) Cabeçalho sem '(UTC)' e formato dd/MM/yyyy HH:mm:ss
        date_header = view.table_conflicts.horizontalHeaderItem(5).text()
        assert "(UTC)" not in date_header
        ts_text = view.table_conflicts.item(0, 5).text()
        assert len(ts_text) == 19 and ts_text[2] == "/" and ts_text[5] == "/" and ts_text[13] == ":"

        # 3) Painéis lado a lado em pt-BR sem JSON técnico + detalhes técnicos recolhidos por padrão
        view.table_conflicts.selectRow(0)
        _qapp().processEvents()
        local_text = view.txt_local_payload.toPlainText()
        remote_text = view.txt_remote_payload.toPlainText()
        assert "Comunidade: Comunidade Sede Nova" in local_text
        assert "Comunidade: Comunidade Rio Acará" in remote_text
        assert '"admission_date"' not in local_text and '"is_active"' not in local_text
        assert not view.conflict_technical_box.isVisibleTo(view)

        view.btn_toggle_conflict_details.click()
        _qapp().processEvents()
        assert view.conflict_technical_box.isVisibleTo(view)
        assert maria.id in view.txt_conflict_technical.toPlainText()

        # 4) Confirmação usa rótulo pt-BR ('Cooperado') e 'Não' como padrão
        question_calls: list[tuple] = []

        def _capture_question(_parent, title, text, buttons=None, default_button=None):
            question_calls.append((title, text, buttons, default_button))
            return QMessageBox.StandardButton.No

        monkeypatch.setattr(QMessageBox, "question", staticmethod(_capture_question))
        view.btn_keep_local.click()
        assert len(question_calls) == 1
        _title, qtext, _btns, default_btn = question_calls[0]
        assert "Member" not in qtext and "Cooperado" in qtext
        assert default_btn == QMessageBox.StandardButton.No
    finally:
        _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 7. Atrito J9-04: Mensagens simplificadas de ativação, comprovante e recuperação
# ---------------------------------------------------------------------------


def test_j9_04_sem_jargao_v09_e_checkpoint_nas_mensagens_ao_operador(two_stations, tmp_path, monkeypatch):
    """J9-04: ativação sem 'v0.9', comprovante claro sem 'Checkpoint' e sem prometer conclusão total."""
    _qapp()
    st = two_stations

    infos: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, t, m, *a, **k: infos.append((t, m)) or QMessageBox.StandardButton.Ok),
    )

    hub_view = SyncView(st["hub_sync"])
    try:
        hub_view.refresh()
        hub_view.btn_activate_v09.click()
        assert infos
        assert "v0.9" not in infos[-1][1]
        assert "ID da geração" not in infos[-1][1]

        # Testa também a mensagem de importação de comprovante (ACK)
        issued = st["hub_sync"].export_join_package(
            spoke_device_id=st["spoke_id"],
            spoke_device_name=SPOKE_NAME,
            output_path=tmp_path / "j04.coopera-join",
            hub_device_name=HUB_NAME,
        )
        with _as_device(monkeypatch, st["spoke_id"]):
            st["spoke_sync"].import_join_package(package_path=issued.package_path, join_code=issued.join_code)
        _member_service_for(st["hub_session"]).create_member(MemberCreateDTO(name="Luzia", community="Ilha"))
        pkg = tmp_path / "j04_pkg.coopera-data"
        ack = tmp_path / "j04_ack.coopera-data"
        st["hub_sync"].export_peer_package(peer_id=st["spoke_id"], output_path=pkg)
        with _as_device(monkeypatch, st["spoke_id"]):
            st["spoke_sync"].import_peer_package(peer_id=st["hub_id"], package_path=pkg, ack_output_path=ack)

        hub_view.refresh()
        monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(ack), "")))
        hub_view.btn_import_ack.click()
        ack_msg = infos[-1][1]
        assert "Checkpoint" not in ack_msg
        assert SPOKE_NAME in ack_msg
        assert "apenas o que já chegou" in ack_msg.lower()
    finally:
        _cleanup_widget(hub_view)


# ---------------------------------------------------------------------------
# 8. Atrito J9-05: Acessibilidade, set_action_state e refresh resiliente sem permissão
# ---------------------------------------------------------------------------


def test_j9_05_acessibilidade_set_action_state_e_refresh_resiliente(two_stations, tmp_path, monkeypatch):
    """J9-05: accessibleName, set_action_state e limpeza completa de dados/ações ao perder permissão."""
    _qapp()
    st = two_stations
    _, maria = _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    _create_concurrent_conflict(st, maria.id, tmp_path, monkeypatch)

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok))

    view = SyncView(st["hub_sync"])
    try:
        view.refresh()
        for attr in (
            "btn_activate_v09",
            "btn_copy_device_id",
            "btn_export_pkg",
            "btn_import_pkg",
            "btn_import_ack",
            "chk_save_ack",
            "btn_keep_local",
            "btn_keep_remote",
            "btn_toggle_conflict_details",
            "btn_reject_pending",
        ):
            widget = getattr(view, attr)
            assert widget.accessibleName().strip(), f"J9-05: {attr} sem accessibleName."

        # Sem conflito selecionado -> btn_keep_local desabilitado explica o motivo no tooltip
        assert not view.btn_keep_local.isEnabled()
        assert view.btn_keep_local.toolTip().strip()

        # Seleciona conflito para popular painéis e detalhes técnicos
        view.table_conflicts.selectRow(0)
        _qapp().processEvents()
        assert view.txt_local_payload.toPlainText().strip()
        assert view.txt_conflict_technical.toPlainText().strip()

        # Ao trocar para perfil sem permissão (CONSULTA), refresh() desabilita ações e limpa dados/seleções
        assert view.btn_export_pkg.isEnabled()
        with SessionContext.scope_user(_make_user(UserRole.CONSULTA, "consulta.j9")):
            view.refresh()
            assert not view.btn_export_pkg.isEnabled()
            assert not view.btn_import_pkg.isEnabled()
            assert not view.btn_keep_local.isEnabled()
            assert not view.btn_copy_device_id.isEnabled()
            assert view.table_conflicts.rowCount() == 0
            assert view.combo_peers.count() == 0
            assert view.txt_local_payload.toPlainText() == ""
            assert view.txt_remote_payload.toPlainText() == ""
            assert view.txt_conflict_technical.toPlainText() == ""
    finally:
        _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 9. Atrito J9-06: Recusas esperadas usam warning; falhas operacionais/I/O usam critical
# ---------------------------------------------------------------------------


def test_j9_06_erros_esperados_de_exportacao_usam_warning_em_vez_de_critical(
    two_stations,
    tmp_path,
    monkeypatch,
):
    """J9-06: recusas esperadas usam QMessageBox.warning; OSError/falhas operacionais usam critical."""
    _qapp()
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    _member_service_for(st["hub_session"]).create_member(MemberCreateDTO(name="Pedro", community="Curuçá"))

    warnings: list[tuple[str, str]] = []
    criticals: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, t, m, *a, **k: warnings.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, t, m, *a, **k: criticals.append((t, m)) or QMessageBox.StandardButton.Ok),
    )

    view = SyncView(st["hub_sync"])
    try:
        view.refresh()
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            staticmethod(lambda *a, **k: (str(tmp_path / "falha.coopera-data"), "")),
        )
        # 1) Recusa de domínio -> warning
        monkeypatch.setattr(
            st["hub_sync"],
            "export_peer_package",
            lambda **_k: (_ for _ in ()).throw(SyncCausalError("Recusa de domínio simulada")),
        )
        view.btn_export_pkg.click()
        assert len(warnings) == 1 and not criticals

        # 2) Erro de I/O operacional -> critical
        monkeypatch.setattr(
            st["hub_sync"],
            "export_peer_package",
            lambda **_k: (_ for _ in ()).throw(OSError("Disco sem espaço")),
        )
        view.btn_export_pkg.click()
        assert len(warnings) == 1 and len(criticals) == 1
    finally:
        _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 10. Atrito J9-07: Exportação comum com 0 novos lançamentos (Opção A)
# ---------------------------------------------------------------------------


def test_j9_07_exportar_sem_novos_lancamentos_orienta_sem_gerar_confusao(
    two_stations,
    tmp_path,
    monkeypatch,
):
    """J9-07: sem novos lançamentos informa claramente e não cria nem sobrescreve arquivo."""
    _qapp()
    st = two_stations
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)

    infos: list[tuple[str, str]] = []
    warnings: list[tuple[str, str]] = []
    criticals: list[tuple[str, str]] = []
    save_dialog_calls: list[tuple] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, t, m, *a, **k: infos.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, t, m, *a, **k: warnings.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, t, m, *a, **k: criticals.append((t, m)) or QMessageBox.StandardButton.Ok),
    )

    existing_file = tmp_path / "existente.coopera-data"
    existing_file.write_bytes(b"conteudo-original-preservado")
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *a, **k: save_dialog_calls.append(a) or (str(existing_file), "")),
    )

    view = SyncView(st["hub_sync"])
    try:
        view.refresh()
        view.btn_export_pkg.click()
        assert not warnings and not criticals
        assert not save_dialog_calls
        assert existing_file.read_bytes() == b"conteudo-original-preservado"
        assert infos and "não há lançamentos novos para exportar" in infos[-1][1].lower()
    finally:
        _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 11. Atrito J9-08: Estação nova mostra adesão visível; com geração volta a Avançado + estados vazios
# ---------------------------------------------------------------------------


def test_j9_08_estacao_nova_mostra_adesao_visivel_e_tabelas_tem_estado_vazio(two_stations, monkeypatch):
    """J9-08: sem geração ativa, 'Aderir com código' fica ao lado de Ativar; com geração volta para Avançado."""
    _qapp()
    st = two_stations
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok))

    view = SyncView(st["spoke_sync"])
    try:
        view.show()
        view.refresh()
        _qapp().processEvents()

        # 1) Estação nova: Ativar e Aderir com código visíveis juntos + orientação + estados vazios
        assert view.btn_activate_v09.isVisibleTo(view)
        assert view.btn_join.isVisibleTo(view)
        assert view.lbl_first_setup_hint.isVisibleTo(view)
        assert "primeira estação" in view.lbl_first_setup_hint.text().lower()
        assert "nenhum conflito" in view.lbl_conflicts_status.text().lower()
        assert "nenhuma pendência" in view.lbl_pending_status.text().lower()

        # 2) Após ativar geração: Aderir com código volta para dentro de 'Avançado' (Inc 151)
        view.btn_activate_v09.click()
        _qapp().processEvents()
        assert not view.lbl_first_setup_hint.isVisibleTo(view)
        assert not view.btn_join.isVisibleTo(view)
        view.btn_toggle_advanced.click()
        _qapp().processEvents()
        assert view.btn_join.isVisibleTo(view)
    finally:
        _cleanup_widget(view)
