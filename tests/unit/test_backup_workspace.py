# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Sobras de cópia e restauração interrompidas (achado Q1 de 25/12/2026).

Uma queda no meio de uma cópia deixava a base inteira, sem cifra, na pasta temporária. A próxima abertura
apaga essas sobras, e só elas: nem a pasta de uma cópia em andamento em outra janela, nem arquivo alheio.
"""

import os
import tempfile
import time

import pytest

from coopera.application import backup_workspace as work
from coopera.infrastructure.database.connection import CrossProcessDatabaseLock

HOURS = 3600


@pytest.fixture
def temp(tmp_path, monkeypatch):
    folder = tmp_path / "temporaria"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.fixture
def base(tmp_path):
    folder = tmp_path / "dados"
    folder.mkdir()
    db = folder / "coopera.db"
    db.write_bytes(b"base em uso")
    return db


def _crashed(temp, name="coopera_bkp_ab12cd_9", *, locked=True):
    """Pasta como fica depois de uma queda: a trava existe no disco, mas ninguém a segura."""
    folder = temp / name
    folder.mkdir()
    (folder / "snapshot.sqlite").write_bytes(b"SQLite format 3")
    if locked:
        lock = CrossProcessDatabaseLock(folder / "em-uso", exclusive=True)
        lock.acquire()
        lock.release()
    return folder


def _later(monkeypatch, seconds):
    now = time.time()
    monkeypatch.setattr(work.time, "time", lambda: now + seconds)


def test_work_folder_disappears_at_the_end_even_after_an_error(temp):
    def interrupted():
        with work.work_folder("coopera_bkp_") as folder:
            (folder / "snapshot.sqlite").write_bytes(b"x")
            raise RuntimeError("falha")

    with pytest.raises(RuntimeError):
        interrupted()
    assert list(temp.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="só o Windows recusa apagar arquivo aberto")
def test_a_finished_copy_is_not_lost_because_the_folder_is_held(temp, base, monkeypatch, caplog):
    """Um antivírus lendo a pasta no fim fazia a cópia pronta parecer que falhou."""
    with work.work_folder("coopera_bkp_") as folder:
        (folder / "snapshot.sqlite").write_bytes(b"base inteira")
        held = open(folder / "outro.bin", "wb")  # noqa: SIM115 - fica aberto de propósito
    with held:
        assert not (folder / "snapshot.sqlite").exists()  # o resto sai mesmo assim
        assert "fica para a próxima abertura" in caplog.text
    _later(monkeypatch, 2 * HOURS)
    assert work.remove_interrupted_work(base) == 1
    assert list(temp.iterdir()) == []


@pytest.mark.parametrize("kind", ["bkp", "rst", "insp", "enc"])
def test_next_opening_removes_what_a_crash_left(temp, base, monkeypatch, kind):
    folder = _crashed(temp, f"coopera_{kind}_ab12cd_9")
    _later(monkeypatch, 60)
    assert work.remove_interrupted_work(base) == 1
    assert not folder.exists()
    assert base.read_bytes() == b"base em uso"


def test_a_copy_running_in_another_window_is_left_alone(temp, base, monkeypatch):
    with work.work_folder("coopera_bkp_") as folder:
        # "amostra" vem antes da trava na ordem da pasta: sem consultar a trava, ela seria apagada antes
        # de o Windows recusar o arquivo aberto.
        files = [folder / "amostra", folder / "snapshot.sqlite"]
        for file in files:
            file.write_bytes(b"x")
        _later(monkeypatch, 48 * HOURS)  # nem o tempo derruba uma cópia que ainda está viva
        assert work.remove_interrupted_work(base) == 0
        assert all(file.exists() for file in files)


def test_folder_that_was_just_created_is_left_alone(temp, base):
    folder = _crashed(temp)  # recém-criada: a outra janela pode estar prestes a travá-la
    assert work.remove_interrupted_work(base) == 0
    assert folder.exists()


def test_leftover_of_an_older_version_goes_after_one_hour(temp, base, monkeypatch):
    folder = _crashed(temp, locked=False)
    _later(monkeypatch, 60)
    assert work.remove_interrupted_work(base) == 0
    _later(monkeypatch, 2 * HOURS)
    assert work.remove_interrupted_work(base) == 1
    assert not folder.exists()


def test_only_names_the_program_creates_are_removed(temp, base, tmp_path, monkeypatch):
    backups = tmp_path / "copias"
    backups.mkdir()
    kept = [
        temp / "coopera_bkp_minha pasta", temp / "coopera_fotos_ab12cd_9", temp / "x_coopera_bkp_ab12cd_9",
    ]
    for folder in kept:
        folder.mkdir()
    files = [
        base.parent / "coopera.restore.tmp", base.parent / "coopera.db-wal", base.parent / f"coopera.restore.{'a' * 32}.db",
        backups / "coopera_backup_20261225_101010.coopera-backup", backups / ".coopera_bkp_anotado.tmp",
        temp / "coopera_bkp_ab12cd_7",  # arquivo, não pasta
    ]
    for file in files:
        file.write_bytes(b"x")
    _later(monkeypatch, 48 * HOURS)
    assert work.remove_interrupted_work(base, backups) == 0
    assert all(path.exists() for path in kept + files)


def test_half_written_files_beside_the_base_and_in_the_destination(temp, base, tmp_path, monkeypatch):
    backups = tmp_path / "copias"
    backups.mkdir()
    staged = base.parent / f"coopera.restore.{'0a' * 16}.tmp"
    half = backups / f".coopera_bkp_{'0f' * 8}.tmp"
    for file in (staged, half):
        file.write_bytes(b"x")
    assert work.remove_interrupted_work(base, backups) == 0  # recente: pode ser de outra janela
    _later(monkeypatch, 2 * HOURS)
    assert work.remove_interrupted_work(base, backups) == 2
    assert not staged.exists() and not half.exists() and base.exists()


def test_base_left_by_an_interrupted_rollback_is_removed(temp, base, monkeypatch):
    staged = base.parent / f".rollback_{'0a' * 16}.tmp"
    staged.write_bytes(b"base inteira")
    assert work.remove_interrupted_work(base) == 0 and staged.exists()
    _later(monkeypatch, 2 * HOURS)
    assert work.remove_interrupted_work(base) == 1 and not staged.exists()


def test_a_clock_that_was_ahead_does_not_protect_the_leftovers(temp, base, monkeypatch):
    """O relógio estava um ano adiantado na queda e foi acertado depois: as datas ficam no futuro."""
    locked, older = _crashed(temp), _crashed(temp, "coopera_rst_ab12cd_9", locked=False)
    _later(monkeypatch, -400 * 24 * HOURS)
    assert work.remove_interrupted_work(base) == 2
    assert not locked.exists() and not older.exists()


def test_no_temporary_folder_does_not_stop_the_opening(temp, base, monkeypatch, caplog):
    def missing():
        raise FileNotFoundError("nenhuma pasta temporária aceita escrita")

    monkeypatch.setattr(work.tempfile, "gettempdir", missing)
    assert work.remove_interrupted_work(base) == 0
    assert "Sem pasta temporária" in caplog.text


def test_staged_base_is_kept_when_the_main_one_is_missing(temp, base, monkeypatch):
    staged = base.parent / f"coopera.restore.{'0a' * 16}.tmp"
    staged.write_bytes(b"x")
    base.unlink()
    _later(monkeypatch, 48 * HOURS)
    assert work.remove_interrupted_work(base) == 0
    assert staged.exists()


def test_a_leftover_that_cannot_be_removed_does_not_stop_the_opening(temp, base, tmp_path, monkeypatch, caplog):
    _crashed(temp)
    _later(monkeypatch, 60)

    monkeypatch.setattr(work.shutil, "rmtree", lambda *_a, **_k: None)
    assert work.remove_interrupted_work(base, tmp_path / "pasta que não existe") == 0
    assert "fica para a próxima abertura" in caplog.text
    assert str(tmp_path) not in caplog.text  # o registro não leva o nome da pessoa que está no caminho


@pytest.mark.skipif(os.name != "nt", reason="atalho de pasta do Windows")
def test_a_shortcut_folder_is_never_followed(temp, base, tmp_path, monkeypatch):
    import _winapi

    target = tmp_path / "documentos"
    target.mkdir()
    (target / "importante.txt").write_text("x")
    _winapi.CreateJunction(str(target), str(temp / "coopera_bkp_ab12cd_9"))
    _later(monkeypatch, 48 * HOURS)
    work.remove_interrupted_work(base)
    assert (target / "importante.txt").exists()
