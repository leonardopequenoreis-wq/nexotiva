# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Dados e módulos da cooperativa: salvar numa janela velha não apaga o que outra pessoa gravou (24/12/2026)."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from coopera.application.bootstrap import build_application_services  # noqa: E402
from coopera.application.cooperative_service import CooperativeUpdateDTO  # noqa: E402
from coopera.application.dtos import AuditLogFilterDTO, CooperativeFeatureProfileDTO  # noqa: E402
from coopera.domain.exceptions import StaleRecordError  # noqa: E402
from coopera.presentation.dialogs.cooperative_settings_dialog import (
    CooperativeSettingsDialog,  # noqa: E402
)


@pytest.fixture
def stations(test_engine):
    """Duas estações sobre o mesmo banco, cada uma com a sua sessão."""
    QApplication.instance() or QApplication([])
    return build_application_services(), build_application_services()


@pytest.fixture
def said(monkeypatch):
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **_kw: messages.append(args[2]))
    return messages


def _open(services):
    return CooperativeSettingsDialog(services.cooperative_service, profile_service=services.cooperative_profile_service)


@pytest.mark.parametrize("already_saved", [False, True])
def test_service_refuses_an_old_version(stations, already_saved):
    """Vale também no primeiro cadastro, quando as duas janelas mostravam o texto padrão."""
    mine, other = (s.cooperative_service for s in stations)
    if already_saved:
        mine.update_cooperative(CooperativeUpdateDTO(trade_name="Cooperativa Antiga"))
    shown = mine.get_current()
    other.update_cooperative(CooperativeUpdateDTO(trade_name="Nome do Outro", phone="91988887777"))
    with pytest.raises(StaleRecordError, match="Nada foi gravado"):
        mine.update_cooperative(CooperativeUpdateDTO(trade_name="Nome Meu"), expected_version=shown.version)
    now = mine.get_current()
    assert (now.trade_name, now.phone) == ("Nome do Outro", "91988887777")
    mine.update_cooperative(CooperativeUpdateDTO(trade_name="Nome Meu"), expected_version=now.version)
    assert other.get_current().trade_name == "Nome Meu"  # e a recusa não deixou o banco travado


@pytest.mark.parametrize("already_saved", [False, True])
def test_modules_refuse_an_old_version(stations, already_saved):
    mine, other = (s.cooperative_profile_service for s in stations)
    if already_saved:
        mine.save_profile(CooperativeFeatureProfileDTO())
    shown = mine.get_profile()
    other.save_profile(CooperativeFeatureProfileDTO(enable_logistics=False))
    with pytest.raises(StaleRecordError):
        mine.save_profile(CooperativeFeatureProfileDTO(enable_documents=False), expected_version=shown.version)
    now = mine.get_profile()
    assert now.enable_documents and not now.enable_logistics
    assert not mine.save_profile(CooperativeFeatureProfileDTO(enable_documents=False), expected_version=now.version).enable_documents


def test_window_refuses_and_shows_what_the_other_person_saved(stations, said):
    mine, other = stations
    dialog = _open(mine)
    other.cooperative_service.update_cooperative(CooperativeUpdateDTO(trade_name="Nome do Outro", phone="91988887777"))
    dialog.input_city.setText("Belém")
    dialog.chk_mod_docs.setChecked(False)
    dialog._on_save()
    assert len(said) == 1 and "Nada foi gravado" in said[0] and "dados atuais" in said[0]
    assert dialog.result() != QDialog.DialogCode.Accepted and dialog.outdated
    assert (dialog.input_trade_name.text(), dialog.input_phone.text()) == ("Nome do Outro", "91988887777")
    assert dialog.chk_mod_docs.isChecked() and mine.cooperative_profile_service.get_profile().enable_documents
    dialog.input_city.setText("Belém")  # refeito sobre os dados atuais, vale e guarda os dois
    dialog._on_save()
    saved = other.cooperative_service.get_current()
    assert dialog.result() == QDialog.DialogCode.Accepted and len(said) == 1
    assert (saved.trade_name, saved.city, saved.phone) == ("Nome do Outro", "Belém", "91988887777")
    dialog.deleteLater()


def test_window_says_when_only_the_modules_were_refused(stations, said):
    mine, other = stations
    dialog = _open(mine)
    other.cooperative_profile_service.save_profile(CooperativeFeatureProfileDTO(enable_logistics=False))
    dialog.input_trade_name.setText("Nome Meu")
    dialog.chk_mod_docs.setChecked(False)
    dialog._on_save()
    assert len(said) == 1 and "foram gravados, mas a escolha dos módulos não" in said[0]
    assert "Nada foi gravado" not in said[0]
    assert mine.cooperative_service.get_current().trade_name == "Nome Meu"
    assert not mine.cooperative_profile_service.get_profile().enable_logistics
    assert not dialog.chk_mod_logistics.isChecked()
    dialog._on_save()
    assert dialog.result() == QDialog.DialogCode.Accepted and len(said) == 1
    dialog.deleteLater()


def test_saving_again_after_the_modules_failed_is_not_refused(stations, said, monkeypatch):
    """A própria gravação dos dados aumentou a versão; a pessoa não pode ser recusada por si mesma."""
    mine, _other = stations
    dialog = _open(mine)
    dialog.input_trade_name.setText("Nome Meu")
    dialog.chk_mod_docs.setChecked(False)

    def broken(*_args, **_kwargs):
        raise OSError("falha fictícia")

    with monkeypatch.context() as failing:
        failing.setattr(mine.cooperative_profile_service, "save_profile", broken)
        dialog._on_save()
    assert len(said) == 1 and "a escolha dos módulos não" in said[0]
    dialog._on_save()
    assert dialog.result() == QDialog.DialogCode.Accepted and len(said) == 1
    dialog.deleteLater()


@pytest.mark.parametrize("mine_is", ["dados", "módulos"])
def test_each_person_changes_a_different_half(stations, said, mine_is):
    """Quem só mexeu nos módulos não grava os dados, e vice-versa: ninguém é recusado à toa."""
    first, second = (_open(services) for services in stations)
    data, modules = (first, second) if mine_is == "dados" else (second, first)
    data.input_phone.setText("91988887777")
    modules.chk_mod_docs.setChecked(False)
    for dialog in (first, second):
        dialog._on_save()
        assert dialog.result() == QDialog.DialogCode.Accepted
    assert said == []
    assert stations[0].cooperative_service.get_current().phone == "91988887777"
    assert not stations[0].cooperative_profile_service.get_profile().enable_documents
    for dialog in (first, second):
        dialog.deleteLater()


def test_saving_without_changes_writes_nothing(stations, said):
    mine, _other = stations
    before = len(mine.audit_service.query_logs(AuditLogFilterDTO()))
    dialog = _open(mine)
    dialog._on_save()
    assert dialog.result() == QDialog.DialogCode.Accepted and said == []
    assert len(mine.audit_service.query_logs(AuditLogFilterDTO())) == before
    dialog.deleteLater()


def test_modules_saved_are_not_announced_as_lost_when_rereading_fails(stations, said, monkeypatch):
    mine, other = stations
    dialog = _open(mine)
    dialog.chk_mod_docs.setChecked(False)

    def broken(*_args, **_kwargs):
        raise OSError("leitura fictícia")

    monkeypatch.setattr(mine.cooperative_profile_service, "get_profile", broken)
    dialog._on_save()
    assert dialog.result() == QDialog.DialogCode.Accepted and said == []
    assert not other.cooperative_profile_service.get_profile().enable_documents
    dialog.deleteLater()


def test_window_closes_when_the_current_data_cannot_be_read(stations, said, monkeypatch):
    mine, other = stations
    dialog = _open(mine)
    other.cooperative_service.update_cooperative(CooperativeUpdateDTO(trade_name="Nome do Outro"))
    dialog.input_city.setText("Belém")

    def broken(*_args, **_kwargs):
        raise OSError("leitura fictícia")

    monkeypatch.setattr(mine.cooperative_service, "get_current", broken)
    closed = []
    dialog.rejected.connect(lambda: closed.append(True))
    dialog._on_save()
    assert len(said) == 1 and "Abra a janela de novo" in said[0] and closed == [True]
    dialog.deleteLater()


def test_segment_survives_a_change_of_modules(stations, said):
    """A janela não mostra o segmento, e por isso não pode apagá-lo."""
    mine, _other = stations
    mine.cooperative_profile_service.save_profile(CooperativeFeatureProfileDTO(cooperative_segment="APICULTURA", notes="nota"))
    dialog = _open(mine)
    dialog.chk_mod_docs.setChecked(False)
    dialog._on_save()
    profile = mine.cooperative_profile_service.get_profile()
    assert (profile.cooperative_segment, profile.notes, profile.enable_documents) == ("APICULTURA", "nota", False)
    dialog.deleteLater()


def test_main_window_follows_the_other_person_even_if_the_window_is_cancelled(stations, said, monkeypatch):
    from coopera.presentation.main_window import MainWindow

    mine, other = stations
    window = MainWindow(services=mine)

    def refused_then_cancelled(dialog):
        other.cooperative_service.update_cooperative(CooperativeUpdateDTO(trade_name="Nome do Outro"))
        dialog.input_city.setText("Belém")
        dialog._on_save()
        return dialog.DialogCode.Rejected

    done = []
    monkeypatch.setattr(CooperativeSettingsDialog, "exec", refused_then_cancelled)
    monkeypatch.setattr(window, "_refresh_header_cooperative_info", lambda: done.append("nome"))
    monkeypatch.setattr(window, "_apply_feature_profile", lambda: done.append("módulos"))
    window.open_cooperative_settings()
    assert done == ["nome", "módulos"]
    window.deleteLater()
