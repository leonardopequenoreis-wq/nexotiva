# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 163: S09 e apuração de venda particular, decisões do responsável pelo produto (12/12/2026).

* S09, "Restringir novas + avisar": pasta criada pelo Nexotiva nasce só para o usuário atual, SYSTEM e
  Administradores; pasta que já existe nunca é alterada, e o Administrador recebe um aviso, sem
  bloqueio, quando a pasta de dados está liberada a outros grupos, em pen drive, na rede ou sem NTFS.
* Apuração, "Só Admin e Gestor": apurar contribuição de venda particular exige PRIVATE_MEMBER_READ.

As permissões só são alteradas em pastas temporárias criadas pelos próprios testes.
"""

from __future__ import annotations

import os
import re
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from coopera.application.dtos import StorageExposureDTO
from coopera.application.session_context import SessionContext
from coopera.application.storage_security_service import StorageSecurityService
from coopera.domain.exceptions import PermissionDeniedError
from coopera.domain.value_objects import CommercialModality, UserRole
from coopera.infrastructure.database.models import ContributionAssessmentModel
from coopera.utils import private_storage as ps
from tests.integration.test_private_sales_decisions_inc160 import _operation, _product
from tests.integration.test_security_s01_s10_inc152 import _seed, _user

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="permissões NTFS só existem no Windows")
READ = "0x1200a9"


def _user_sid() -> str:
    return ps._token_sid(ps._TOKEN_USER)


def _full_sid(trustee: str) -> str:
    """SID completo de um titular de SDDL. O Windows abrevia alguns SIDs ao ler a DACL
    (ex.: "LA" para o Administrador embutido, final -500, que é a conta do runner da CI)."""
    if trustee.startswith("S-"):
        return trustee
    import ctypes
    from ctypes import wintypes as wt

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.ConvertStringSidToSidW.argtypes = [wt.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.ConvertStringSidToSidW.restype = wt.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)]
    advapi32.ConvertSidToStringSidW.restype = wt.BOOL
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    sid = ctypes.c_void_p()
    assert advapi32.ConvertStringSidToSidW(trustee, ctypes.byref(sid)), trustee
    text = wt.LPWSTR()
    try:
        assert advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)), trustee
        return text.value
    finally:
        kernel32.LocalFree(text)
        kernel32.LocalFree(sid)


def _allowed_sids(sddl: str) -> set[str]:
    return {_full_sid(ace.split(";")[5]) for ace in re.findall(r"\(([^)]*)\)", sddl) if ace.startswith("A;")}


@pytest.fixture
def open_base(tmp_path) -> Path:
    """Pasta que imita uma pasta fora do perfil (como C:\\Dados): liberada para leitura de Usuários."""
    base = tmp_path / "base_aberta"
    base.mkdir()
    ps.apply_dacl_sddl(base, f"D:P(A;OICI;FA;;;{_user_sid()})(A;OICI;{READ};;;BU)")
    return base


# --- Leitura de SDDL (todas as plataformas) --------------------------------------------------


def test_open_trustees_are_read_from_allow_aces_only():
    sddl = (
        "O:BAD:PAI(A;OICI;FA;;;SY)(A;OICIIO;0x1200a9;;;BU)(D;;FA;;;AU)"
        "(A;;0x1200a9;;;S-1-1-0)(A;OICI;FA;;;S-1-5-21-1-2-3-1001)S:AI"
    )
    assert ps.open_trustees_in_sddl(sddl) == ["Usuários", "Todos"]
    assert ps.open_trustees_in_sddl("D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)") == []
    assert ps.open_trustees_in_sddl("") == []


# --- Pasta nova privada; pasta existente intocada --------------------------------------------


@WINDOWS
def test_abbreviated_trustees_are_read_as_full_sids():
    # Regressão da CI #47: na conta do runner a DACL lida volta com "LA", não com o SID completo.
    sids = _allowed_sids("D:PAI(A;OICI;FA;;;LA)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(D;;FA;;;WD)")
    assert "S-1-5-18" in sids and "S-1-5-32-544" in sids and "S-1-1-0" not in sids
    assert any(sid.startswith("S-1-5-21-") and sid.endswith("-500") for sid in sids)


@WINDOWS
def test_new_folder_is_private_and_what_is_inside_inherits(open_base):
    assert any("Usuários" in p for p in ps.describe_exposure(open_base))
    created = ps.ensure_private_dir(open_base / "dados" / "backups")
    top = open_base / "dados"
    top_sddl = ps.read_dacl_sddl(top)
    assert top_sddl.startswith("D:P"), top_sddl  # protegida: não herda "Usuários" do pai
    assert {_user_sid(), "S-1-5-18", "S-1-5-32-544"} <= _allowed_sids(top_sddl), top_sddl
    assert ps.open_trustees_in_sddl(top_sddl) == []
    assert ps.open_trustees_in_sddl(ps.read_dacl_sddl(created)) == []
    assert ps.describe_exposure(top) == []
    (created / "arquivo.txt").write_text("ok", encoding="utf-8")  # o próprio usuário continua usando
    assert ps.open_trustees_in_sddl(ps.read_dacl_sddl(created / "arquivo.txt")) == []


@WINDOWS
def test_private_dacl_is_protected_and_lists_only_user_system_and_admins():
    sddl = ps.private_dacl_sddl()
    assert sddl.startswith("D:P(")
    assert sddl.count("(A;OICI;FA;;;") >= 3
    assert f"(A;OICI;FA;;;{_user_sid()})" in sddl and "(A;OICI;FA;;;SY)" in sddl and "(A;OICI;FA;;;BA)" in sddl
    assert ps.open_trustees_in_sddl(sddl) == []


@WINDOWS
def test_existing_folder_is_never_changed_only_reported(open_base):
    existing = open_base / "ja_existia"
    existing.mkdir()
    before = ps.read_dacl_sddl(existing)
    assert ps.ensure_private_dir(existing) == existing
    assert ps.read_dacl_sddl(existing) == before
    problems = ps.describe_exposure(existing)
    assert len(problems) == 1 and "liberada para: Usuários" in problems[0]


@WINDOWS
def test_app_folders_from_config_are_created_private(open_base, monkeypatch):
    from coopera.config import config

    data = open_base / "nexotiva_dados"
    monkeypatch.setenv("COOPERA_DATA_DIR", str(data))
    paths = config.paths
    for folder in (paths.data_dir, paths.backups_dir, paths.logs_dir, paths.sync_exports_dir):
        assert folder.is_dir()
        assert ps.open_trustees_in_sddl(ps.read_dacl_sddl(folder)) == [], folder
    assert ps.read_dacl_sddl(data).startswith("D:P")


def test_failure_to_restrict_does_not_stop_the_app(tmp_path, monkeypatch):
    def refuse(_path):
        raise OSError("disco sem permissões por usuário")

    # Captura direta: o log técnico do "coopera" pode estar sem propagação para o caplog nesta suíte.
    warnings: list[str] = []
    monkeypatch.setattr(ps.logger, "warning", lambda msg, *args: warnings.append(msg % args))
    monkeypatch.setattr(ps, "restrict_to_current_user", refuse)
    created = ps.ensure_private_dir(tmp_path / "pendrive" / "dados")
    assert created.is_dir()
    assert any("Não foi possível restringir" in w and "disco sem permissões" in w for w in warnings), warnings


def test_only_the_topmost_new_folder_is_restricted(tmp_path, monkeypatch):
    restricted: list[Path] = []
    monkeypatch.setattr(ps, "restrict_to_current_user", restricted.append)
    ps.ensure_private_dir(tmp_path / "a" / "b" / "c")
    assert restricted == [tmp_path / "a"]
    ps.ensure_private_dir(tmp_path / "a" / "b" / "c")  # já existe: nada a fazer
    assert restricted == [tmp_path / "a"]


# --- Diagnóstico ------------------------------------------------------------------------------


@WINDOWS
@pytest.mark.parametrize(("drive", "filesystem", "expected"), [
    (2, "FAT32", ["dispositivo removível", "usa FAT32"]),
    (4, "NTFS", ["pasta de rede"]),
    (3, "exFAT", ["usa exFAT"]),
    (3, "NTFS", []),
    (3, "ReFS", []),
])
def test_removable_network_and_filesystem_are_reported(tmp_path, monkeypatch, drive, filesystem, expected):
    monkeypatch.setattr(ps, "_drive_type", lambda _p: drive)
    monkeypatch.setattr(ps, "_filesystem_name", lambda _p: filesystem)
    monkeypatch.setattr(ps, "read_dacl_sddl", lambda _p: "D:P(A;OICI;FA;;;SY)")
    problems = ps.describe_exposure(tmp_path)
    assert len(problems) == len(expected), problems
    for fragment, problem in zip(expected, problems, strict=True):
        assert fragment in problem


def test_service_reports_only_existing_exposed_locations_to_admin(tmp_path):
    exposed, clean, missing = tmp_path / "exposta", tmp_path / "limpa", tmp_path / "nao_existe"
    exposed.mkdir()
    clean.mkdir()
    service = StorageSecurityService(
        locations=lambda: [exposed, clean, missing],
        # O inspetor acusaria também a pasta inexistente: o serviço não deve nem perguntar por ela.
        inspector=lambda p: ["A pasta de dados também está liberada para: Todos."] if p in (exposed, missing) else [],
    )
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR))
    assert service.check_data_locations() == [
        StorageExposureDTO(path=str(exposed), problems=["A pasta de dados também está liberada para: Todos."])
    ]


@pytest.mark.parametrize("role", [UserRole.GESTOR, UserRole.FINANCEIRO, UserRole.CONSULTA])
def test_service_is_admin_only(tmp_path, role):
    service = StorageSecurityService(locations=lambda: [tmp_path], inspector=lambda p: ["risco"])
    SessionContext.set_current_user(_user(role))
    with pytest.raises(PermissionDeniedError):
        service.check_data_locations()


# --- Aviso na janela principal ---------------------------------------------------------------


class _Findings:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def check_data_locations(self):
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


FINDING = StorageExposureDTO(
    path=r"C:\Dados\Nexotiva",
    problems=["A pasta de dados também está liberada para: Usuários. Outras contas deste computador podem ler."],
)


def _window(db_session, role, result):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from coopera.application.bootstrap import build_application_services
    from coopera.presentation.main_window import MainWindow

    _app = QApplication.instance() or QApplication([])
    svcs = build_application_services()
    stub = _Findings(result)
    svcs.storage_security_service = stub
    user = _user(role)
    SessionContext.set_current_user(user)
    window = MainWindow(services=svcs)
    window.set_authenticated_operator(user)
    return window, stub


def test_admin_gets_a_non_blocking_warning_once(db_session):
    window, stub = _window(db_session, UserRole.ADMINISTRADOR, [FINDING])
    try:
        box = window._storage_warning_box
        assert box is not None and not box.isModal()
        text = box.text()
        assert r"C:\Dados\Nexotiva" in text and "liberada para: Usuários" in text
        assert "BitLocker" in text and "conta do Windows" in text and "não mudou as permissões" in text
        window.set_authenticated_operator(_user(UserRole.ADMINISTRADOR))
        assert window._storage_warning_box is box and stub.calls == 1
        box.close()
    finally:
        window.close()


@pytest.mark.parametrize(("role", "result"), [
    (UserRole.FINANCEIRO, [FINDING]),
    (UserRole.GESTOR, [FINDING]),
    (UserRole.ADMINISTRADOR, []),
    (UserRole.ADMINISTRADOR, RuntimeError("falha no diagnóstico")),
])
def test_no_warning_for_other_roles_clean_folder_or_failed_check(db_session, role, result):
    window, _stub = _window(db_session, role, result)
    try:
        assert window._storage_warning_box is None
    finally:
        window.close()


# --- Apuração de venda particular -------------------------------------------------------------


def _count(db_session) -> int:
    db_session.expire_all()
    return db_session.scalar(select(func.count()).select_from(ContributionAssessmentModel))


def _private_operation(svcs, member):
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR))
    return svcs.commercial_operation_service.record_operation(
        _operation(member.id, _product(svcs), CommercialModality.PRIVATE_MEMBER))


def _assess(svcs, op, modality):
    return svcs.contribution_service.assess_contribution(
        command_id=str(uuid4()), modality=modality, operation_type="CommercialOperation",
        operation_id=op.id, member_id=op.member_id, operation_date=date(2026, 12, 6),
        base_amount=Decimal("50.00"),
    )


@pytest.mark.parametrize("modality", [CommercialModality.PRIVATE_MEMBER, "PRIVATE_MEMBER"])
def test_financeiro_cannot_assess_a_private_sale(db_session, modality):
    svcs, member, _mediated, _private = _seed()
    op = _private_operation(svcs, member)
    before = _count(db_session)
    SessionContext.set_current_user(_user(UserRole.FINANCEIRO))
    with pytest.raises(PermissionDeniedError):
        _assess(svcs, op, modality)
    assert _count(db_session) == before


def test_financeiro_still_assesses_mediated_and_gestor_assesses_private(db_session):
    svcs, member, _mediated, _private = _seed()
    op = _private_operation(svcs, member)
    SessionContext.set_current_user(_user(UserRole.GESTOR))
    assert _assess(svcs, op, CommercialModality.PRIVATE_MEMBER).modality == CommercialModality.PRIVATE_MEMBER.value
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR))
    mediated = svcs.commercial_operation_service.record_operation(
        _operation(member.id, _product(svcs), CommercialModality.MEDIATED_DIRECT))
    SessionContext.set_current_user(_user(UserRole.FINANCEIRO))
    assert _assess(svcs, mediated, CommercialModality.MEDIATED_DIRECT).modality == (
        CommercialModality.MEDIATED_DIRECT.value)


def test_security_guide_documents_the_accepted_risk_and_what_to_do():
    root = Path(__file__).resolve().parents[2]
    guide = (root / "docs" / "seguranca_do_computador.md").read_text(encoding="utf-8")
    for fragment in ("Uma conta do Windows para cada pessoa", "BitLocker", "DPAPI", "Proteção da pasta de dados",
                     "pen drive", "aceito pelo responsável pelo produto"):
        assert fragment in guide, fragment
    assert "seguranca_do_computador.md" in (root / "docs" / "atualizacao.md").read_text(encoding="utf-8")
