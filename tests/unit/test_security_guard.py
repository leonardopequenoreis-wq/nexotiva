# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para o guarda de segurança do ambiente de testes (tests/security_guard.py)."""

import os
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.security_guard import SecurityIsolationError, assert_disposable_test_environment


def test_guard_missing_data_dir():
    """Deve rejeitar quando COOPERA_DATA_DIR estiver ausente ou vazio."""
    with pytest.raises(SecurityIsolationError, match="COOPERA_DATA_DIR não está definida"):
        assert_disposable_test_environment(data_dir_override="", db_path_override="test.db")


def test_guard_missing_db_path(tmp_path: Path):
    """Deve rejeitar quando COOPERA_DB_PATH estiver ausente ou vazio."""
    guid_dir = tmp_path / str(uuid.uuid4())
    guid_dir.mkdir()
    with pytest.raises(SecurityIsolationError, match="COOPERA_DB_PATH não está definida"):
        assert_disposable_test_environment(data_dir_override=guid_dir, db_path_override="")


def test_guard_no_guid_in_data_dir_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Deve rejeitar quando o nome do diretório não contiver GUID."""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path.parent))
    plain_dir = tmp_path / "diretorio_sem_guid"
    plain_dir.mkdir()
    with pytest.raises(SecurityIsolationError, match="não possui um GUID/UUID v4 exclusivo"):
        assert_disposable_test_environment(
            data_dir_override=plain_dir,
            db_path_override=plain_dir / "test.db",
        )


def test_guard_non_existent_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Deve rejeitar quando o diretório com GUID não existir fisicamente."""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path.parent))
    non_existent = tmp_path / f"coopera_test_{uuid.uuid4()}"
    with pytest.raises(SecurityIsolationError, match="não existe no disco"):
        assert_disposable_test_environment(
            data_dir_override=non_existent,
            db_path_override=non_existent / "test.db",
        )


def test_guard_data_dir_is_a_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Deve rejeitar quando o caminho de dados for um arquivo e não um diretório."""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path.parent))
    file_path = tmp_path / f"coopera_file_{uuid.uuid4()}"
    file_path.write_text("not a dir", encoding="utf-8")
    with pytest.raises(SecurityIsolationError, match="não é um diretório"):
        assert_disposable_test_environment(
            data_dir_override=file_path,
            db_path_override=file_path / "test.db",
        )


def test_guard_data_dir_equals_temp_root_directly():
    """Deve rejeitar quando o diretório for a raiz temporária diretamente."""
    valid_guid = str(uuid.uuid4())
    temp_root = Path(tempfile.gettempdir()).resolve()
    guid_dir = temp_root / f"coopera_test_{valid_guid}"
    guid_dir.mkdir(exist_ok=True)
    try:
        # Simula a raiz temporária do SO sendo exatamente o diretório de dados configurado
        with patch("tempfile.gettempdir", return_value=str(guid_dir)):
            with pytest.raises(SecurityIsolationError, match="não pode ser a raiz temporária"):
                assert_disposable_test_environment(
                    data_dir_override=guid_dir,
                    db_path_override=guid_dir / "test.db",
                )
    finally:
        if guid_dir.exists():
            guid_dir.rmdir()


def test_guard_data_dir_outside_temp():
    """Deve rejeitar quando o diretório residir fora da pasta temporária do sistema."""
    outside_dir = Path.cwd() / f"test_outside_{uuid.uuid4()}"
    outside_dir.mkdir(exist_ok=True)
    try:
        with pytest.raises(SecurityIsolationError, match="está fora da raiz temporária"):
            assert_disposable_test_environment(
                data_dir_override=outside_dir,
                db_path_override=outside_dir / "test.db",
            )
    finally:
        if outside_dir.exists():
            outside_dir.rmdir()


def test_guard_db_path_outside_data_dir(tmp_path: Path):
    """Deve rejeitar quando o banco de dados residir fora do diretório de dados do teste."""
    valid_guid = str(uuid.uuid4())
    temp_root = Path(tempfile.gettempdir()).resolve()
    data_dir = temp_root / f"coopera_test_{valid_guid}"
    data_dir.mkdir(exist_ok=True)
    other_dir = temp_root / f"other_{uuid.uuid4()}"
    other_dir.mkdir(exist_ok=True)
    try:
        with pytest.raises(SecurityIsolationError, match="não reside dentro do diretório de dados"):
            assert_disposable_test_environment(
                data_dir_override=data_dir,
                db_path_override=other_dir / "test.db",
            )
    finally:
        data_dir.rmdir()
        other_dir.rmdir()


def test_guard_valid_isolated_guid_environment():
    """Deve aceitar com sucesso quando o ambiente for devidamente isolado em subdiretório temporário com GUID."""
    valid_guid = str(uuid.uuid4())
    temp_root = Path(tempfile.gettempdir()).resolve()
    data_dir = temp_root / f"coopera_test_{valid_guid}"
    data_dir.mkdir(exist_ok=True)
    db_path = data_dir / "test.db"
    try:
        # Não deve lançar nenhuma exceção
        assert_disposable_test_environment(
            data_dir_override=data_dir,
            db_path_override=db_path,
        )
    finally:
        if data_dir.exists():
            data_dir.rmdir()


def test_guard_detects_symlink(tmp_path: Path):
    """Deve rejeitar links simbólicos no diretório de dados."""
    import errno

    valid_guid = str(uuid.uuid4())
    temp_root = Path(tempfile.gettempdir()).resolve()
    real_dir = temp_root / f"coopera_real_{valid_guid}"
    real_dir.mkdir(exist_ok=True)
    symlink_dir = temp_root / f"coopera_link_{uuid.uuid4()}"
    try:
        try:
            os.symlink(str(real_dir), str(symlink_dir), target_is_directory=True)
        except NotImplementedError as exc:
            pytest.skip(f"Links simbólicos não suportados neste ambiente ({exc})")
        except OSError as exc:
            winerr = getattr(exc, "winerror", None)
            if winerr in {1314, 1, 50} or exc.errno in {
                errno.EPERM,
                errno.EACCES,
                errno.ENOTSUP,
            }:
                pytest.skip(
                    f"Criação de links simbólicos sem privilégio neste ambiente ({exc})"
                )
            raise

        with pytest.raises(SecurityIsolationError, match=r"[Ll]ink simbólico ou junção"):
            assert_disposable_test_environment(
                data_dir_override=symlink_dir,
                db_path_override=symlink_dir / "test.db",
            )
    finally:
        if symlink_dir.is_symlink():
            symlink_dir.unlink()
        if real_dir.exists():
            real_dir.rmdir()


def test_guard_detects_symlink_mocked(monkeypatch: pytest.MonkeyPatch):
    """Garante cobertura determinística da rejeição de symlink mesmo sem privilégio OS."""
    valid_guid = str(uuid.uuid4())
    temp_root = Path(tempfile.gettempdir()).resolve()
    fake_link_dir = temp_root / f"coopera_test_{valid_guid}"
    fake_link_dir.mkdir(exist_ok=True)
    orig_is_symlink = Path.is_symlink

    def _patched_is_symlink(self: Path) -> bool:
        if self == fake_link_dir:
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", _patched_is_symlink)
    try:
        with pytest.raises(SecurityIsolationError, match=r"[Ll]ink simbólico ou junção"):
            assert_disposable_test_environment(
                data_dir_override=fake_link_dir,
                db_path_override=fake_link_dir / "test.db",
            )
    finally:
        if fake_link_dir.exists():
            fake_link_dir.rmdir()


def _install_fs_boundary_spy(monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
    """Instala duplo na fronteira do sistema de arquivos para registrar consultas físicas."""
    orig_exists = Path.exists
    orig_is_dir = Path.is_dir
    orig_resolve = Path.resolve
    orig_is_symlink = Path.is_symlink
    orig_lstat = os.lstat

    def spy_exists(self: Path) -> bool:
        events.append(f"physical:exists:{self}")
        return orig_exists(self)

    def spy_is_dir(self: Path) -> bool:
        events.append(f"physical:is_dir:{self}")
        return orig_is_dir(self)

    def spy_resolve(self: Path, strict: bool = False) -> Path:
        events.append(f"physical:resolve:{self}")
        return orig_resolve(self, strict=strict)

    def spy_is_symlink(self: Path) -> bool:
        events.append(f"physical:is_symlink:{self}")
        return orig_is_symlink(self)

    def spy_lstat(path, *args, **kwargs):
        events.append(f"physical:lstat:{path}")
        return orig_lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", spy_exists)
    monkeypatch.setattr(Path, "is_dir", spy_is_dir)
    monkeypatch.setattr(Path, "resolve", spy_resolve)
    monkeypatch.setattr(Path, "is_symlink", spy_is_symlink)
    monkeypatch.setattr(os, "lstat", spy_lstat)


def test_guard_rejects_lexically_invalid_input_with_zero_physical_queries(monkeypatch: pytest.MonkeyPatch):
    """ACH-01 (Caso 1): entrada lexicalmente inválida é rejeitada com zero consultas físicas."""
    events: list[str] = []
    _install_fs_boundary_spy(monkeypatch, events)

    invalid_dir = rf"C:\Users\synthetic\..\coopera_test_{uuid.uuid4()}"
    invalid_db = rf"{invalid_dir}\test.db"

    with pytest.raises(SecurityIsolationError, match="lexicalmente inválido"):
        assert_disposable_test_environment(
            data_dir_override=invalid_dir,
            db_path_override=invalid_db,
        )

    assert events == []


def test_guard_rejects_lexically_valid_out_of_scope_with_zero_physical_queries(monkeypatch: pytest.MonkeyPatch):
    """ACH-01 (Caso 2): entrada lexicalmente válida fora do escopo autorizado é rejeitada com zero consultas físicas."""
    events: list[str] = []
    _install_fs_boundary_spy(monkeypatch, events)

    valid_guid = str(uuid.uuid4())
    out_of_scope_dir = rf"C:\coopera_fora_escopo\coopera_test_{valid_guid}"
    out_of_scope_db = rf"{out_of_scope_dir}\test.db"

    with pytest.raises(SecurityIsolationError, match="está fora da raiz temporária"):
        assert_disposable_test_environment(
            data_dir_override=out_of_scope_dir,
            db_path_override=out_of_scope_db,
        )

    assert events == []


def test_guard_valid_authorized_input_reaches_physical_inspection_in_strict_order(monkeypatch: pytest.MonkeyPatch):
    """ACH-01 (Caso 3): entrada válida e autorizada chega à inspeção física somente após as duas barreiras."""
    import tests.security_guard as sg

    events: list[str] = []
    orig_b1 = sg._validate_lexical_and_confinement
    orig_b2 = sg._verify_authorized_scope

    def spy_b1(*args, **kwargs):
        events.append("barrier_1_lexical_confinement")
        return orig_b1(*args, **kwargs)

    def spy_b2(*args, **kwargs):
        events.append("barrier_2_authorization")
        return orig_b2(*args, **kwargs)

    valid_guid = str(uuid.uuid4())
    temp_root = Path(tempfile.gettempdir()).resolve()
    data_dir = temp_root / f"coopera_test_{valid_guid}"
    data_dir.mkdir(exist_ok=True)
    db_path = data_dir / "test.db"

    monkeypatch.setattr(sg, "_validate_lexical_and_confinement", spy_b1)
    monkeypatch.setattr(sg, "_verify_authorized_scope", spy_b2)
    _install_fs_boundary_spy(monkeypatch, events)
    try:
        assert_disposable_test_environment(
            data_dir_override=data_dir,
            db_path_override=db_path,
        )
    finally:
        if data_dir.exists():
            data_dir.rmdir()

    assert len(events) > 2
    assert events[0] == "barrier_1_lexical_confinement"
    assert events[1] == "barrier_2_authorization"
    assert all(ev.startswith("physical:") for ev in events[2:])


def test_guard_rejects_workspace_under_temp_in_second_barrier_with_zero_physical_queries(
    monkeypatch: pytest.MonkeyPatch,
):
    """ACH-01 (Barreira 2): caminho passa na Barreira 1, mas falha na Barreira 2 por estar em workspace sob temp."""
    import tests.security_guard as sg

    events: list[str] = []
    orig_b1 = sg._validate_lexical_and_confinement
    orig_b2 = sg._verify_authorized_scope

    def spy_b1(*args, **kwargs):
        res = orig_b1(*args, **kwargs)
        events.append("barrier_1_passed")
        return res

    def spy_b2(*args, **kwargs):
        events.append("barrier_2_entered")
        return orig_b2(*args, **kwargs)

    synth_temp = rf"C:\SyntheticTemp\root_{uuid.uuid4()}"
    synth_ws = rf"{synth_temp}\synthetic_ws_{uuid.uuid4()}"
    synth_data_dir = rf"{synth_ws}\coopera_test_{uuid.uuid4()}"
    synth_db_path = rf"{synth_data_dir}\test.db"

    monkeypatch.setattr(tempfile, "gettempdir", lambda: synth_temp)
    monkeypatch.setattr(os, "getcwd", lambda: synth_ws)
    monkeypatch.setattr(os.path, "expanduser", lambda p: r"C:\Users\synthetic_user" if p == "~" else p)
    monkeypatch.setattr(sg, "_validate_lexical_and_confinement", spy_b1)
    monkeypatch.setattr(sg, "_verify_authorized_scope", spy_b2)
    _install_fs_boundary_spy(monkeypatch, events)

    with pytest.raises(SecurityIsolationError, match="reside dentro do repositório/workspace"):
        assert_disposable_test_environment(
            data_dir_override=synth_data_dir,
            db_path_override=synth_db_path,
        )

    assert events == ["barrier_1_passed", "barrier_2_entered"]


def test_guard_rejects_invalid_workspace_reference_with_zero_physical_queries(
    monkeypatch: pytest.MonkeyPatch,
):
    """ACH-01 (Barreira 2): referência do workspace lexicalmente inválida é rejeitada fail-closed sem I/O."""
    events: list[str] = []
    synth_temp = rf"C:\SyntheticTemp\root_{uuid.uuid4()}"
    synth_data_dir = rf"{synth_temp}\coopera_test_{uuid.uuid4()}"
    synth_db_path = rf"{synth_data_dir}\test.db"

    monkeypatch.setattr(tempfile, "gettempdir", lambda: synth_temp)
    monkeypatch.setattr(os, "getcwd", lambda: r"C:\Users\synthetic\..\invalid_ws")
    monkeypatch.setattr(os.path, "expanduser", lambda p: r"C:\Users\synthetic_user" if p == "~" else p)
    _install_fs_boundary_spy(monkeypatch, events)

    with pytest.raises(SecurityIsolationError, match="repositório/workspace lexicalmente inválida"):
        assert_disposable_test_environment(
            data_dir_override=synth_data_dir,
            db_path_override=synth_db_path,
        )

    assert events == []


def test_guard_rejects_invalid_home_reference_with_zero_physical_queries(
    monkeypatch: pytest.MonkeyPatch,
):
    """ACH-01 (Barreira 2): referência da pasta pessoal lexicalmente inválida é rejeitada fail-closed sem I/O."""
    events: list[str] = []
    synth_temp = rf"C:\SyntheticTemp\root_{uuid.uuid4()}"
    synth_data_dir = rf"{synth_temp}\coopera_test_{uuid.uuid4()}"
    synth_db_path = rf"{synth_data_dir}\test.db"

    monkeypatch.setattr(tempfile, "gettempdir", lambda: synth_temp)
    monkeypatch.setattr(os, "getcwd", lambda: r"C:\Users\synthetic_ws")
    monkeypatch.setattr(os.path, "expanduser", lambda p: r"C:\Users\synthetic\..\invalid_home" if p == "~" else p)
    _install_fs_boundary_spy(monkeypatch, events)

    with pytest.raises(SecurityIsolationError, match="pasta home do usuário lexicalmente inválida"):
        assert_disposable_test_environment(
            data_dir_override=synth_data_dir,
            db_path_override=synth_db_path,
        )

    assert events == []
