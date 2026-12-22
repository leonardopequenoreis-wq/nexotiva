# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O pacote de adesão que deixou de valer fica no disco (incremento 63, 5/12/2026).

Decisão do responsável pelo produto ("Sim, trate o pacote"), na forma conservadora proposta: o
programa não apaga arquivos sozinho; a pergunta do pacote novo e a mensagem final dizem onde está o
pacote anterior, para o operador apagá-lo. O caminho só é mostrado se o arquivo ainda está lá com o
mesmo conteúdo do pacote emitido (impressão SHA-256 registrada); senão, o aviso é genérico.
Pacotes emitidos antes deste incremento não têm o caminho registrado: aviso genérico.
Incremento 66 (6/12/2026, "Separar pasta e arquivo"): no executável, o caminho longo quebrava a linha logo
depois de "C:"; a tela passa a mostrar a pasta e o nome do arquivo em linhas próprias.
Bases sintéticas (fixture ``join``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from coopera.application.sync.spoke_join import SPOKE_JOIN_AUDIT_ENTITY, JoinPreparationCheckDTO
from coopera.domain.exceptions import SyncJoinReissueRequiredError
from coopera.infrastructure.database.models import AuditLogModel
from tests.integration.test_join_reissue_lost_code import _reissue
from tests.integration.test_spoke_join import (  # noqa: F401 - join é fixture
    NEW,
    _audits,
    _issue,
    join,
)


def _check(st):
    return st["h"].check_join_preparation(spoke_device_id=NEW)


def test_issued_package_records_where_it_was_saved(db_session, join, tmp_path):  # noqa: F811
    first = _issue(join, tmp_path, "adesao-1.coopera-join")
    issued = _audits(db_session, "JOIN_PACKAGE_ISSUED")
    assert issued[-1]["package_path"] == first.package_path
    assert Path(first.package_path).exists()


def test_question_and_new_package_point_to_the_old_file(db_session, join, tmp_path):  # noqa: F811
    st = join
    first = _issue(st, tmp_path, "adesao-1.coopera-join")
    assert _check(st).previous_package_path == first.package_path
    with pytest.raises(SyncJoinReissueRequiredError) as asked:
        _issue(st, tmp_path, "adesao-2.coopera-join")
    assert asked.value.previous_package_path == first.package_path

    second = _reissue(st, tmp_path, "adesao-2.coopera-join")
    assert second.superseded_package_path == first.package_path
    assert Path(first.package_path).exists()  # o programa não apaga o arquivo
    assert second.package_path != first.package_path


def test_old_file_already_deleted_gives_no_path(db_session, join, tmp_path):  # noqa: F811
    st = join
    first = _issue(st, tmp_path, "adesao-1.coopera-join")
    Path(first.package_path).unlink()
    assert _check(st).previous_package_path is None
    assert _reissue(st, tmp_path, "adesao-2.coopera-join").superseded_package_path is None


def test_other_file_with_the_same_name_is_never_pointed_at(db_session, join, tmp_path):  # noqa: F811
    st = join
    first = _issue(st, tmp_path, "adesao-1.coopera-join")
    Path(first.package_path).write_bytes(b"outro arquivo com o mesmo nome")
    assert _check(st).previous_package_path is None
    assert _reissue(st, tmp_path, "adesao-2.coopera-join").superseded_package_path is None


def test_package_issued_before_this_change_still_allows_reissue(db_session, join, tmp_path):  # noqa: F811
    st = join
    _issue(st, tmp_path, "adesao-1.coopera-join")
    for row in db_session.scalars(select(AuditLogModel).where(AuditLogModel.entity_name == SPOKE_JOIN_AUDIT_ENTITY)):
        details = json.loads(row.details_json)
        details.pop("package_path", None)
        row.details_json = json.dumps(details)
    db_session.commit()
    checked = _check(st)
    assert checked.needs_reissue_confirmation and checked.previous_package_path is None
    second = _reissue(st, tmp_path, "adesao-2.coopera-join")
    assert second.superseded_package_path is None


def _question_text(monkeypatch, previous_package_path):
    from PySide6.QtWidgets import QMessageBox

    from tests.integration.test_join_precheck import _screen

    checked = JoinPreparationCheckDTO(spoke_device_id=NEW, known_name="Galpão do Rio",
                                      needs_reissue_confirmation=True, previous_join_id="j-anterior",
                                      previous_package_path=previous_package_path)
    view, _service, _inputs, events = _screen(monkeypatch, checked=checked, answer=QMessageBox.StandardButton.No)
    view._on_prepare_join()
    view.close()
    return next(event[1] for event in events if isinstance(event, tuple) and event[0] == "pergunta")


def test_question_names_the_old_file(monkeypatch):
    text = _question_text(monkeypatch, "C:/pacotes/adesao-galpao.coopera-join")
    assert "Pasta: C:/pacotes\nArquivo: adesao-galpao.coopera-join" in text and "apague" in text


def test_question_without_path_gives_a_generic_notice(monkeypatch):
    text = _question_text(monkeypatch, None)
    assert "apague" in text and ".coopera-join" not in text and "Pasta:" not in text


def test_final_message_names_the_old_file_only_when_known():
    from dataclasses import replace

    from coopera.presentation.views.sync_view import SyncView
    from tests.integration.test_sync_join_names import ISSUED

    with_old = SyncView.format_join_issued(replace(ISSUED, superseded_package_path="C:/pacotes/antigo.coopera-join"))
    old_place = "Pasta: C:/pacotes\nArquivo: antigo.coopera-join"
    assert old_place in with_old and "apague" in with_old.lower()
    assert old_place in with_old.split("CÓDIGO")[1]  # depois do código, não no lugar dele
    without = SyncView.format_join_issued(ISSUED)
    assert "anterior" not in without


def test_late_question_at_save_time_also_names_the_old_file(monkeypatch):
    """O estado mudou entre a conferência e a gravação: a pergunta de reserva também diz onde está."""
    from PySide6.QtWidgets import QMessageBox

    from tests.integration.test_join_precheck import _screen
    from tests.integration.test_sync_join_names import _Inputs

    checked = JoinPreparationCheckDTO(spoke_device_id=NEW, known_name=None)
    view, service, _inputs, events = _screen(monkeypatch, checked=checked, answer=QMessageBox.StandardButton.No)
    _Inputs(monkeypatch, [NEW, "Galpão do Rio", None])  # identidade, nome da estação, nome desta (sugerido)
    service.export_join_package.side_effect = SyncJoinReissueRequiredError(
        "pacote anterior sem uso", station_name="Galpão do Rio", previous_join_id="j-anterior",
        previous_package_path="C:/pacotes/tardio.coopera-join")
    view._on_prepare_join()
    view.close()
    questions = [event[1] for event in events if isinstance(event, tuple) and event[0] == "pergunta"]
    assert len(questions) == 1 and "Pasta: C:/pacotes\nArquivo: tardio.coopera-join" in questions[0]


# Caminhos como os do exe13 (Windows, barras invertidas, longos).
EXE_FOLDER = r"C:\CooperaQA\exe13-20261206\cenario\5f1c2a9e-0000-4000-8000-0000000005ed"
EXE_OLD = EXE_FOLDER + r"\5f1c2a9e-0000-4000-8000-000000000c0b.coopera-join"


def test_long_windows_path_is_shown_as_folder_and_file_on_their_own_lines(monkeypatch):
    lines = _question_text(monkeypatch, EXE_OLD).splitlines()
    assert f"Pasta: {EXE_FOLDER}" in lines
    assert "Arquivo: 5f1c2a9e-0000-4000-8000-000000000c0b.coopera-join" in lines
    assert not any(EXE_OLD in line for line in lines)  # o caminho inteiro não fica numa linha só


def test_final_message_splits_both_the_new_and_the_old_package():
    from dataclasses import replace

    from coopera.presentation.views.sync_view import SyncView
    from tests.integration.test_sync_join_names import ISSUED

    issued = replace(ISSUED, package_path=EXE_FOLDER + r"\adesao.coopera-join", superseded_package_path=EXE_OLD)
    lines = SyncView.format_join_issued(issued).splitlines()
    assert lines.count(f"Pasta: {EXE_FOLDER}") == 2  # pacote novo e pacote anterior
    assert "Arquivo: adesao.coopera-join" in lines
    assert "Arquivo: 5f1c2a9e-0000-4000-8000-000000000c0b.coopera-join" in lines
    assert lines.index("Arquivo: adesao.coopera-join") < lines.index(next(line for line in lines if "CÓDIGO" in line))


def test_name_without_folder_is_shown_as_is():
    from coopera.presentation.views.sync_view import file_location_text

    assert file_location_text("adesao.coopera-join") == "Arquivo: adesao.coopera-join"
