# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Bateria adversarial de segurança e pré-empacotamento Windows do COOPERA (v0.9).

Cobre:
1. HTML Injection em relatórios PDF (ReportService) e fallback neutro de localidade.
2. Formula Injection avançada (CWE-1236) em cabeçalhos e células CSV/XLSX.
3. Zip Bomb real por streaming em BackupArchive (.coopera-backup) e SyncPackageTransport (.coopera-data).
4. WindowsDpapiChannelKeyStore real (cifragem DPAPI, detecção de adulteração, anti-Path Traversal).
5. Proteção contra DoS em parâmetros scrypt (PasswordHasher) e equalização de latência (CWE-208).
6. Higiene SQLite em repouso (PRAGMA secure_delete=ON e PRAGMA temp_store=MEMORY).
7. Resolução PyInstaller sys._MEIPASS para migrações Alembic e compliance de empacotamento.
8. Matriz ampliada de RBAC para CooperativeService e SyncManagementService.
"""

from __future__ import annotations

import csv
import json
import sys
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest
from sqlalchemy import text

from coopera.application.audit_service import sanitize_for_formula_injection
from coopera.application.auth_service import AuthService
from coopera.application.cooperative_service import CooperativeService, CooperativeUpdateDTO
from coopera.application.dashboard_service import DashboardService
from coopera.application.dtos import UserDTO
from coopera.application.economic_indicators_service import EconomicIndicatorsService
from coopera.application.export_service import ExportService
from coopera.application.report_service import ReportService
from coopera.application.session_context import SessionContext
from coopera.application.sync.keystore import (
    FakeSecureChannelKeyStore,
    KeyStoreUnavailableError,
    WindowsDpapiChannelKeyStore,
)
from coopera.application.sync.management_service import SyncManagementService
from coopera.config import config
from coopera.domain.backup_exceptions import ZipSecurityError
from coopera.domain.entities import (
    Cooperative,
    FinancialCategory,
    FinancialTransaction,
    Member,
    Product,
    ProductionRecord,
)
from coopera.domain.exceptions import (
    InvalidCredentialsError,
    PermissionDeniedError,
    UnauthenticatedError,
    ValidationError,
)
from coopera.domain.value_objects import TransactionType, UserRole
from coopera.infrastructure.backup import archive as archive_mod
from coopera.infrastructure.backup.archive import BackupArchive
from coopera.infrastructure.database import migration_service
from coopera.infrastructure.database.connection import DatabaseManager, create_db_engine
from coopera.infrastructure.repositories.cooperative_repo import CooperativeRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from coopera.infrastructure.security.password_hasher import PasswordHasher
from coopera.infrastructure.sync import package_transport as transport_mod
from coopera.infrastructure.sync.package_transport import SyncPackageTransport
from coopera.utils.validators import parse_decimal
from tests.integration.sync_wire import wire_complete


class _CapturingPdfRenderer:
    """Duplo de renderização PDF que captura o HTML exato enviado ao motor Qt."""

    def __init__(self) -> None:
        self.last_html: str = ""

    def render_html_to_pdf(self, html_content: str, output_path: str | Path) -> Path:
        self.last_html = html_content
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF-1.4\n%captured\n")
        return out


def _as_role(role: UserRole) -> None:
    SessionContext.set_current_user(
        UserDTO(
            id=f"user-{role.value.lower()}",
            username=role.value.lower(),
            full_name=f"Operador {role.value}",
            role=role,
            is_active=True,
            must_change_password=False,
        )
    )


# ---------------------------------------------------------------------------
# 1. HTML Injection em PDFs e fallback neutro de localidade
# ---------------------------------------------------------------------------


def test_pdf_reports_escape_html_injection_and_use_neutral_city_fallback(db_session, tmp_path):
    _as_role(UserRole.ADMINISTRADOR)

    coop_repo = CooperativeRepository(session=db_session)
    member_repo = MemberRepository(session=db_session)
    product_repo = ProductRepository(session=db_session)
    finance_repo = FinanceRepository(session=db_session)
    prod_repo = ProductionRepository(session=db_session)

    xss_coop = '<script>alert("coop")</script>'
    xss_member = '<img src=x onerror=alert("m")>'
    xss_product = '</td></tr><table border="9">P'
    xss_desc = '<b>Compra</b> & <script>evil()</script>'

    coop_repo.save(Cooperative(legal_name=xss_coop, trade_name=xss_coop, city="", state=""))
    member = member_repo.add(Member(name=xss_member, cpf=None, community="Comunidade A"))
    product = product_repo.add(Product(name=xss_product, default_unit="kg", category="SAF"))
    cat = finance_repo.add_category(
        FinancialCategory(name='<script>cat</script>', category_type=TransactionType.ENTRADA)
    )
    finance_repo.add_transaction(
        FinancialTransaction(
            transaction_type=TransactionType.ENTRADA,
            category_id=cat.id,
            description=xss_desc,
            amount=Decimal("150.00"),
            transaction_date=date(2026, 5, 10),
            member_id=member.id,
        )
    )
    prod_repo.add(
        ProductionRecord(
            member_id=member.id,
            product_id=product.id,
            quantity=Decimal("12.50"),
            unit="kg",
            unit_price=Decimal("10.00"),
            total_value=Decimal("125.00"),
            production_date=date(2026, 5, 10),
        )
    )

    renderer = _CapturingPdfRenderer()
    report_service = ReportService(
        coop_repo=coop_repo,
        member_repo=member_repo,
        finance_repo=finance_repo,
        production_repo=prod_repo,
        product_repo=product_repo,
        pdf_renderer=renderer,
    )

    report_service.generate_financial_statement_pdf(None, None, tmp_path / "fin.pdf")
    fin_html = renderer.last_html
    assert "<script>" not in fin_html
    assert "<img " not in fin_html
    assert "&lt;script&gt;alert(&quot;coop&quot;)&lt;/script&gt;" in fin_html
    assert "&lt;script&gt;cat&lt;/script&gt;" in fin_html
    assert "&lt;script&gt;evil()&lt;/script&gt;" in fin_html
    assert "&lt;img src=x onerror=alert(&quot;m&quot;)&gt;" in fin_html
    assert "Localidade não configurada" in fin_html
    assert "Região Amazônica / PA" not in fin_html

    report_service.generate_production_report_pdf(None, None, tmp_path / "prod.pdf", member_id=member.id)
    prod_html = renderer.last_html
    assert "<script>" not in prod_html
    assert "<img " not in prod_html
    assert '<table border="9">' not in prod_html
    assert "&lt;/td&gt;&lt;/tr&gt;&lt;table border=&quot;9&quot;&gt;P" in prod_html


# ---------------------------------------------------------------------------
# 2. Formula Injection (CWE-1236) em CSV, XLSX e multisheet XLSX
# ---------------------------------------------------------------------------


def test_export_service_neutralizes_formula_injection_bypasses_and_headers(tmp_path):
    malicious_headers = ["=CMD|' /C calc'!A0", " +1+1", "Normal"]
    malicious_rows = [
        [" =HYPERLINK(\"http://example.invalid\")", "\t+2+2", "\n@SUM(A1:A2)"],
        ["  -5+1", "\r=1+1", Decimal("42.50")],
    ]

    csv_path = ExportService.export_to_csv(malicious_headers, malicious_rows, tmp_path / "out.csv")
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        parsed_csv = list(csv.reader(f, delimiter=";"))
    assert parsed_csv[0][0].startswith("'=")
    assert parsed_csv[0][1].startswith("' +")
    assert parsed_csv[0][2] == "Normal"
    assert parsed_csv[1][0].startswith("' =")
    assert parsed_csv[1][1].startswith("'\t+")
    assert parsed_csv[1][2].startswith("'\n@")
    assert parsed_csv[2][0].startswith("'  -")
    assert parsed_csv[2][1].startswith("'\r=")
    assert parsed_csv[2][2] == "42,50"

    xlsx_path = ExportService.export_to_xlsx("Dados", malicious_headers, malicious_rows, tmp_path / "out.xlsx")
    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb["Dados"]
    assert ws["A1"].value.startswith("'=")
    assert ws["B1"].value.startswith("' +")
    assert ws["A2"].value.startswith("' =")
    assert ws["B2"].value.startswith("'\t+")
    assert ws["C2"].value.startswith("'\n@")
    assert ws["A3"].value.startswith("'  -")
    assert ws["B3"].value.startswith("'") and "=1+1" in ws["B3"].value
    wb.close()

    multi_path = ExportService.export_multisheet_xlsx(
        {"Aba1": (malicious_headers, malicious_rows)},
        tmp_path / "multi.xlsx",
    )
    wb2 = openpyxl.load_workbook(multi_path)
    ws2 = wb2["Aba1"]
    assert ws2["A1"].value.startswith("'=")
    assert ws2["A2"].value.startswith("' =")
    wb2.close()


# ---------------------------------------------------------------------------
# 3. Zip Bomb real por streaming em BackupArchive e SyncPackageTransport
# ---------------------------------------------------------------------------


def test_backup_archive_blocks_streaming_zip_bomb_and_oversized_metadata(tmp_path, monkeypatch):
    pkg = tmp_path / "bomb.coopera-backup"
    with zipfile.ZipFile(pkg, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("metadata.json", json.dumps({"ok": True}).encode("utf-8"))
        zf.writestr("database.sqlite", b"A" * 4096)

    # Força limite baixo apenas na extração para simular cabeçalho forjado que passa em validate_structure
    monkeypatch.setattr(archive_mod, "MAX_METADATA_BYTES", 8)
    with pytest.raises(ZipSecurityError, match=r"metadata.json"):
        BackupArchive.extract_package(pkg, tmp_path / "out_meta")

    monkeypatch.setattr(archive_mod, "MAX_METADATA_BYTES", 1024 * 1024)
    monkeypatch.setattr(archive_mod, "MAX_UNCOMPRESSED_BYTES", 10 * 1024 * 1024)
    # Simula stream que excede limite real durante a cópia de database.sqlite
    original_validate = BackupArchive.validate_structure
    monkeypatch.setattr(BackupArchive, "validate_structure", staticmethod(lambda _p: None))
    monkeypatch.setattr(archive_mod, "MAX_UNCOMPRESSED_BYTES", 1024)
    dest_dir = tmp_path / "out_db"
    with pytest.raises(ZipSecurityError, match=r"Zip Bomb|tamanho total descompactado.*excede o limite seguro"):
        BackupArchive.extract_package(pkg, dest_dir)
    assert not (dest_dir / "database.sqlite").exists()
    monkeypatch.setattr(BackupArchive, "validate_structure", original_validate)


def test_sync_package_transport_blocks_streaming_zip_bomb(db_session, tmp_path, monkeypatch):
    pkg = tmp_path / "sync_bomb.coopera-data"
    with zipfile.ZipFile(pkg, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", b'{"format_version": 1}' + b" " * 2048)
        zf.writestr("batch.json", b"{}")

    monkeypatch.setattr(transport_mod, "MAX_MANIFEST_BYTES", 64)
    transport = SyncPackageTransport(db_session, FakeSecureChannelKeyStore())
    with pytest.raises(ValidationError, match="limite real de descompressão"):
        transport.import_batch_package(package_path=pkg, peer_id="peer-1")


# ---------------------------------------------------------------------------
# 4. WindowsDpapiChannelKeyStore real (cifragem, integridade e anti-traversal)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Requer Windows DPAPI (crypt32.dll)")
def test_windows_dpapi_channel_keystore_roundtrip_tamper_and_traversal(tmp_path):
    ks_dir = tmp_path / "dpapi_keys"
    ks = WindowsDpapiChannelKeyStore(ks_dir)

    tx = b"\x11" * 32
    rx = b"\x22" * 32
    key_ref = "peer-android-01_epoch_1"

    assert ks.contains_channel_keys(key_ref) is False
    assert ks.load_channel_keys(key_ref) is None

    ks.store_channel_keys(key_ref, tx, rx, metadata={"peer": "android-01"})
    assert ks.contains_channel_keys(key_ref) is True

    # Verifica que o blob em disco está realmente cifrado (não contém chaves em claro)
    raw_disk = (ks_dir / f"{key_ref}.dpapi").read_bytes()
    assert tx not in raw_disk
    assert tx.hex().encode("ascii") not in raw_disk
    assert rx.hex().encode("ascii") not in raw_disk

    loaded_tx, loaded_rx = ks.load_channel_keys(key_ref)
    assert loaded_tx == tx
    assert loaded_rx == rx

    # Adulteração de 1 byte no blob DPAPI deve falhar fail-closed
    tampered = bytearray(raw_disk)
    tampered[-1] ^= 0xFF
    (ks_dir / f"{key_ref}.dpapi").write_bytes(bytes(tampered))
    with pytest.raises(KeyStoreUnavailableError):
        ks.load_channel_keys(key_ref)

    assert ks.delete_channel_keys(key_ref) is True
    assert ks.delete_channel_keys(key_ref) is False

    # Referências maliciosas (Path Traversal / ADS / NUL) devem ser bloqueadas
    for bad_ref in ("../escape", "..", ".", "a/b", "a\\b", "key:stream", "bad\x00ref", ""):
        with pytest.raises(ValueError):
            ks.store_channel_keys(bad_ref, tx, rx)
        with pytest.raises(ValueError):
            ks.load_channel_keys(bad_ref)


# ---------------------------------------------------------------------------
# 5. PasswordHasher DoS bounds + AuthService timing equalization (CWE-208)
# ---------------------------------------------------------------------------


def test_password_hasher_rejects_abusive_scrypt_parameters_fail_closed():
    salt = "00" * 16
    digest = "aa" * 32
    abusive_hashes = [
        f"scrypt$v=1$n={2**30}$r=8$p=1$dklen=32$salt={salt}$hash={digest}",  # n gigante (DoS)
        f"scrypt$v=1$n=1000$r=8$p=1$dklen=32$salt={salt}$hash={digest}",  # n não potência de 2
        f"scrypt$v=1$n=16384$r=999$p=1$dklen=32$salt={salt}$hash={digest}",  # r abusivo
        f"scrypt$v=1$n=16384$r=8$p=99$dklen=32$salt={salt}$hash={digest}",  # p abusivo
        f"scrypt$v=1$n=16384$r=8$p=1$dklen=999$salt={salt}$hash={digest}",  # dklen abusivo
        f"scrypt$v=1$n=16384$r=8$p=1$dklen=32$salt=0011$hash={digest}",  # salt curto demais
    ]
    for h in abusive_hashes:
        assert PasswordHasher.verify_password("senha-valida-1234", h) is False

    # Senha gigantesca (> MAX_PASSWORD_LENGTH) também é rejeitada sem rodar scrypt
    valid_hash = PasswordHasher.hash_password("senha-valida-1234")
    assert PasswordHasher.verify_password("A" * 5000, valid_hash) is False
    assert PasswordHasher.verify_password("senha-valida-1234", valid_hash) is True


def test_auth_service_invokes_dummy_scrypt_for_nonexistent_user(db_session, monkeypatch):
    called = {"dummy": 0}
    orig_dummy = PasswordHasher.verify_dummy

    def _spy_dummy(raw_password: str) -> None:
        called["dummy"] += 1
        orig_dummy(raw_password)

    monkeypatch.setattr(PasswordHasher, "verify_dummy", classmethod(lambda cls, pwd: _spy_dummy(pwd)))
    auth = AuthService()
    with pytest.raises(InvalidCredentialsError):
        auth.login("usuario_inexistente_xyz", "senha-qualquer-123")
    assert called["dummy"] == 1


# ---------------------------------------------------------------------------
# 6. Higiene SQLite (secure_delete=ON e temp_store=MEMORY)
# ---------------------------------------------------------------------------


def test_sqlite_engine_and_raw_connection_enable_secure_delete_and_memory_temp_store(tmp_path):
    db_file = tmp_path / "hygiene.db"
    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
            assert conn.execute(text("PRAGMA secure_delete")).scalar() == 1
            assert conn.execute(text("PRAGMA temp_store")).scalar() == 2  # MEMORY
    finally:
        engine.dispose()

    raw = DatabaseManager.create_raw_connection(str(db_file))
    try:
        assert raw.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert raw.execute("PRAGMA secure_delete").fetchone()[0] == 1
        assert raw.execute("PRAGMA temp_store").fetchone()[0] == 2
    finally:
        raw.close()


# ---------------------------------------------------------------------------
# 7. Resolução PyInstaller sys._MEIPASS no Alembic + Compliance do build_exe.py
# ---------------------------------------------------------------------------


def test_migration_service_resolves_meipass_when_frozen(tmp_path, monkeypatch):
    bundle_dir = tmp_path / "_meipass_bundle"
    migrations_dir = bundle_dir / "coopera" / "infrastructure" / "database" / "migrations"
    migrations_dir.mkdir(parents=True)
    ini_path = bundle_dir / "alembic.ini"
    ini_path.write_text("[alembic]\nscript_location = migrations\n", encoding="utf-8")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle_dir), raising=False)

    resolved_ini, resolved_mig = migration_service.resolve_alembic_paths()
    assert resolved_ini == ini_path
    assert resolved_mig == migrations_dir

    cfg = migration_service.get_alembic_config(db_url="sqlite:///:memory:")
    assert Path(cfg.get_main_option("script_location")) == migrations_dir

    # Fail-closed se alembic.ini estiver ausente no bundle
    ini_path.unlink()
    with pytest.raises(FileNotFoundError):
        migration_service.resolve_alembic_paths()


def test_build_recipe_includes_license_notice_and_v09_dependencies():
    repo_root = Path(__file__).resolve().parents[2]
    build_script = (repo_root / "COOPERA.spec").read_text(encoding="utf-8")
    assert "LICENSE" in build_script
    assert "NOTICE" in build_script
    assert "alembic.ini" in build_script
    assert "migrations" in build_script
    assert "rfc8785" in build_script
    assert "openpyxl" in build_script
    assert "exclude_binaries=True" in build_script and "COLLECT(" in build_script  # uma pasta, não um arquivo só


# ---------------------------------------------------------------------------
# 8. Matriz ampliada de RBAC para CooperativeService e SyncManagementService
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "role",
    [UserRole.GESTOR, UserRole.FINANCEIRO, UserRole.TECNICO, UserRole.CONSULTA],
)
def test_cooperative_update_denied_for_non_admin_roles(db_session, role):
    _as_role(role)
    svc = CooperativeService(coop_repo=CooperativeRepository(session=db_session))
    with pytest.raises(PermissionDeniedError):
        svc.update_cooperative(CooperativeUpdateDTO(trade_name="Tentativa Não Autorizada"))


@pytest.mark.parametrize("role", [UserRole.FINANCEIRO, UserRole.CONSULTA])
def test_sync_management_overview_denied_for_roles_without_sync_permission(db_session, role):
    _as_role(role)
    svc = SyncManagementService(session=db_session, keystore=FakeSecureChannelKeyStore())
    with pytest.raises(PermissionDeniedError):
        svc.get_overview()


# ---------------------------------------------------------------------------
# 9. Regressão dos achados da Revisão Final de Segurança (FSR)
# ---------------------------------------------------------------------------


def test_fsr_rbac01_report_xlsx_exports_are_gated_and_repos_encapsulated(db_session, tmp_path):
    svc = ReportService(
        coop_repo=CooperativeRepository(session=db_session),
        member_repo=MemberRepository(session=db_session),
        finance_repo=FinanceRepository(session=db_session),
        production_repo=ProductionRepository(session=db_session),
        product_repo=ProductRepository(session=db_session),
    )
    # Repositórios internos não ficam expostos como atributos públicos
    for attr in ("finance_repo", "member_repo", "production_repo", "product_repo", "economic_service"):
        assert not hasattr(svc, attr)

    # Sem autenticação -> UnauthenticatedError
    SessionContext.clear()
    with pytest.raises(UnauthenticatedError):
        svc.export_financial_xlsx(None, None, tmp_path / "f.xlsx")

    # Perfil TECNICO não possui REPORT_EXPORT nem FINANCE_READ -> PermissionDeniedError
    _as_role(UserRole.TECNICO)
    with pytest.raises(PermissionDeniedError):
        svc.export_financial_xlsx(None, None, tmp_path / "f.xlsx")
    with pytest.raises(PermissionDeniedError):
        svc.export_production_xlsx(None, None, tmp_path / "p.xlsx")
    with pytest.raises(PermissionDeniedError):
        svc.export_economic_indicators_xlsx(None, None, tmp_path / "e.xlsx")

    # Perfil ADMINISTRADOR exporta normalmente
    _as_role(UserRole.ADMINISTRADOR)
    assert svc.export_financial_xlsx(None, None, tmp_path / "fin_ok.xlsx").is_file()
    assert svc.export_production_xlsx(None, None, tmp_path / "prod_ok.xlsx").is_file()
    assert svc.export_economic_indicators_xlsx(None, None, tmp_path / "econ_ok.xlsx").is_file()


def test_fsr_rbac02_and_rbac03_economic_and_dashboard_services_require_permissions(db_session):
    econ = EconomicIndicatorsService(
        member_repo=MemberRepository(session=db_session),
        product_repo=ProductRepository(session=db_session),
        production_repo=ProductionRepository(session=db_session),
    )
    SessionContext.clear()
    with pytest.raises(UnauthenticatedError):
        econ.get_all_products_indicators()

    _as_role(UserRole.TECNICO)
    with pytest.raises(PermissionDeniedError):
        econ.get_economic_report_summary()
    with pytest.raises(PermissionDeniedError):
        econ.get_all_products_indicators()
    with pytest.raises(PermissionDeniedError):
        econ.get_average_revenue_per_member()
    with pytest.raises(PermissionDeniedError):
        econ.get_top_products_by_margin()

    dash = DashboardService(member_repo=MemberRepository(session=db_session))
    SessionContext.clear()
    with pytest.raises(UnauthenticatedError):
        dash.get_metrics()


def test_fsr_inj01_audit_formula_sanitizer_blocks_leading_whitespace_bypasses():
    assert sanitize_for_formula_injection(" =HYPERLINK(\"http://example.invalid\")").startswith("' =")
    assert sanitize_for_formula_injection("\n@SUM(A1:A2)").startswith("'\n@")
    assert sanitize_for_formula_injection("  +1+1").startswith("'  +")
    assert sanitize_for_formula_injection("Normal") == "Normal"


def test_fsr_db_schema01_money01_auth02_keystore01_and_lic01(tmp_path):
    # A revisão local pode avançar sem alterar o protocolo de sincronização.
    assert config.sync.schema_version == "007_sync_v09_foundation"
    assert config.schema_version == "024_sale_ledger_sync_metadata"

    # MONEY-01: ROUND_HALF_UP em vez de banker's rounding (vírgula pt-BR e Decimal)
    with pytest.raises(ValueError, match="no máximo 2 casas"):  # rodada 6: digitado não é arredondado calado
        parse_decimal("2,345")
    assert parse_decimal(Decimal("2.345")) == Decimal("2.35")
    assert parse_decimal(Decimal("2.345")) == Decimal("2.35")
    rec = ProductionRecord(
        member_id="m1",
        product_id="p1",
        quantity=Decimal("0.50"),
        unit_price=Decimal("0.05"),
    )
    rec.validate()
    assert rec.total_value == Decimal("0.03")

    # AUTH-02: parâmetro scrypt N >= mínimo OWASP (32768)
    assert PasswordHasher.DEFAULT_N >= 32768

    # KEYSTORE-01: nomes reservados de dispositivo Windows bloqueados
    if sys.platform == "win32":
        ks = WindowsDpapiChannelKeyStore(tmp_path / "ks_reserved")
        for reserved in ("CON", "NUL", "PRN", "AUX", "COM1", "LPT1", "con.key"):
            with pytest.raises(ValueError):
                ks.store_channel_keys(reserved, b"\x01" * 32, b"\x02" * 32)

    # LIC-01 / FSR-06: textos integrais da LGPLv3 e GPLv3 presentes e empacotados
    repo_root = Path(__file__).resolve().parents[2]
    lgpl_file = repo_root / "LICENSES" / "LGPL-3.0.txt"
    gpl_file = repo_root / "LICENSES" / "GPL-3.0.txt"
    assert lgpl_file.is_file()
    assert gpl_file.is_file()
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in lgpl_file.read_text(encoding="utf-8")
    assert "GNU GENERAL PUBLIC LICENSE" in gpl_file.read_text(encoding="utf-8")
    for recipe in ("scripts/build_exe.py", "COOPERA.spec"):
        build_text = (repo_root / recipe).read_text(encoding="utf-8")
        assert '"LGPL-3.0.txt"' in build_text
        assert '"GPL-3.0.txt"' in build_text


# ---------------------------------------------------------------------------
# 10. Regressão dos achados da segunda FSR independente (Codex: FSR-01..FSR-14)
# ---------------------------------------------------------------------------


def test_codex_fsr01_mainwindow_constructs_unauthenticated_and_tecnico_login_works(test_engine):
    import os

    from PySide6.QtWidgets import QApplication

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication.instance() or QApplication(sys.argv)
    assert app is not None

    # FSR-01: MainWindow() DEVE montar sem lançar UnauthenticatedError antes do login
    SessionContext.clear()
    from coopera.presentation.main_window import MainWindow

    window = MainWindow()
    try:
        # Login como TECNICO (sem FINANCE_READ) não pode quebrar no Dashboard
        tecnico = UserDTO(
            id="u-tec",
            username="tecnico_teste",
            full_name="Técnico Teste",
            role=UserRole.TECNICO,
            is_active=True,
            must_change_password=False,
        )
        window.set_authenticated_operator(tecnico)
        assert window.stack.currentIndex() == 2  # ProductionView
    finally:
        window.close()


def test_codex_fsr03_tecnico_cannot_export_sync_packages(db_session):
    _as_role(UserRole.TECNICO)
    svc = SyncManagementService(session=db_session, keystore=FakeSecureChannelKeyStore())
    with pytest.raises(PermissionDeniedError):
        svc.get_overview()


def test_codex_fsr04_reconciliation_rejects_negative_financial_amount(db_session):
    from datetime import UTC, datetime

    from coopera.application.sync.reconciliation_service import SyncReconciliationService

    recon = SyncReconciliationService(db_session)
    with pytest.raises(ValidationError, match="amount deve ser > 0"):
        recon._apply_payload_to_orm(
            entity_type="FinancialTransaction",
            entity_id="tx-neg-1",
            payload={
                "description": "Entrada adulterada",
                "amount": "-50.00",
                "transaction_type": "ENTRADA",
                "transaction_date": "2026-06-01",
            },
            device_id="dev-remoto",
            now=datetime.now(UTC),
        )


def test_codex_fsr09_overlong_password_runs_dummy_scrypt_uniformly(db_session, monkeypatch):
    called = {"dummy": 0}
    orig_dummy = PasswordHasher.verify_dummy

    def _spy(raw_password: str) -> None:
        called["dummy"] += 1
        orig_dummy(raw_password)

    monkeypatch.setattr(PasswordHasher, "verify_dummy", classmethod(lambda cls, pwd: _spy(pwd)))
    auth = AuthService()
    with pytest.raises(InvalidCredentialsError):
        auth.login("qualquer_conta", "X" * 300)
    assert called["dummy"] == 1


def test_codex_fsr10_cooperative_get_current_requires_auth_and_is_read_only(db_session):
    from sqlalchemy import func, select

    from coopera.infrastructure.database.models import CooperativeModel

    SessionContext.clear()
    svc = CooperativeService(coop_repo=CooperativeRepository(session=db_session))
    with pytest.raises(UnauthenticatedError):
        svc.get_current()

    _as_role(UserRole.CONSULTA)
    dto = svc.get_current()
    assert dto.trade_name
    # Leitura não deve criar linha implicitamente no banco
    count = db_session.execute(select(func.count()).select_from(CooperativeModel)).scalar_one()
    assert count == 0


def test_codex_fsr12_fsr13_fsr14_pdf_internal_path_pseudonym_salt_and_doc_hygiene():
    # FSR-12: bloquear escrita de relatório dentro de config.data_dir
    with pytest.raises(ValueError, match="diretório interno"):
        ReportService._validate_safe_output_path(config.data_dir / "coopera.db")

    # FSR-13: cada nova instância de PseudonymizationService gera salt exclusivo por exportação
    from coopera.application.pseudonymization_service import PseudonymizationService

    p1 = PseudonymizationService()
    p2 = PseudonymizationService()
    assert p1.get_anonymous_member_id("member-1") == p1.get_anonymous_member_id("member-1")
    assert p1.get_anonymous_member_id("member-1") != p2.get_anonymous_member_id("member-1")

    # FSR-14: documentação pública sem referência residual a documentos acadêmicos ou seed_pilot. Desde 27/12/2026
    # (X-19) vale para todos os documentos; o plano que motivou esta conferência saiu do repositório.
    docs = sorted((Path(__file__).resolve().parents[2] / "docs").rglob("*.md"))
    assert docs
    for doc in docs:
        text = doc.read_text(encoding="utf-8")
        assert "documentos acadêmicos" not in text and "seed_pilot.py" not in text, doc.name


# ---------------------------------------------------------------------------
# 11. Regressão dos achados finais (Claude F-01..F-11 + Codex FSR-01..FSR-12)
# ---------------------------------------------------------------------------


def test_final_fsr_last_admin_cannot_be_deactivated_via_update_user(db_session):
    from coopera.application.dtos import UserCreateDTO, UserUpdateDTO
    from coopera.application.user_service import UserService
    from coopera.domain.exceptions import CannotDeactivateLastAdminError
    from coopera.infrastructure.repositories.user_repo import UserRepository

    _as_role(UserRole.ADMINISTRADOR)
    user_repo = UserRepository(session=db_session)
    svc = UserService(user_repo=user_repo)
    admin = svc.create_user(
        UserCreateDTO(
            username="admin_unico_fsr",
            full_name="Admin Único",
            role=UserRole.ADMINISTRADOR,
            initial_password="senha-admin-forte-2026",
        )
    )
    with pytest.raises(CannotDeactivateLastAdminError):
        svc.update_user(
            UserUpdateDTO(
                id=admin.id,
                full_name="Admin Único",
                role=UserRole.ADMINISTRADOR,
                is_active=False,
            )
        )


def test_final_fsr_backup_validator_rejects_malicious_sqlite_triggers_and_views(tmp_path):
    import sqlite3

    from coopera.domain.backup_exceptions import CorruptDatabaseError
    from coopera.infrastructure.backup.validator import CURRENT_SCHEMA_VERSION, BackupValidator

    db_file = tmp_path / "rogue_trigger.sqlite"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL);")
    conn.execute("INSERT INTO alembic_version VALUES (?);", (CURRENT_SCHEMA_VERSION,))
    conn.execute("CREATE TABLE members (id TEXT PRIMARY KEY, deleted_at TEXT);")
    conn.execute(
        "CREATE TRIGGER rogue_trig AFTER INSERT ON members BEGIN SELECT 1; END;"
    )
    conn.commit()
    conn.close()

    with pytest.raises(CorruptDatabaseError, match="triggers/views"):
        BackupValidator.validate_sqlite_database(db_file)


def test_final_fsr_audit_export_blocks_internal_data_dir_and_active_db(db_session):
    from coopera.application.audit_service import AuditService
    from coopera.infrastructure.repositories.audit_repo import AuditRepository

    _as_role(UserRole.ADMINISTRADOR)
    svc = AuditService(audit_repo=AuditRepository(session=db_session))
    with pytest.raises(ValueError, match="diretório interno"):
        svc.export_audit_csv(file_path=config.data_dir / "coopera.db")
    with pytest.raises(ValueError, match=r"diretório interno|banco de dados ativo"):
        svc.export_audit_xlsx(file_path=config.database_path)


def test_final_fsr_reconciliation_blocks_pk_override_and_invalid_inventory_or_sale_subtotal(db_session):
    from datetime import UTC, datetime

    from coopera.application.sync.reconciliation_service import SyncReconciliationService

    recon = SyncReconciliationService(db_session)
    now = datetime.now(UTC)

    # F-07: payload.id divergente de entity_id
    with pytest.raises(ValidationError, match="diverge de entity_id"):
        recon._apply_payload_to_orm(
            entity_type="Member",
            entity_id="member-real",
            payload={"id": "member-outro", "name": "Produtor"},
            device_id="dev-1",
            now=now,
        )

    # FSR-03: InventoryMovement com quantidade negativa
    with pytest.raises(ValidationError, match=r"InventoryMovement.quantity"):
        recon._apply_payload_to_orm(
            entity_type="InventoryMovement",
            entity_id="inv-1",
            payload={"quantity": "-5.000", "unit_cost": "10.00"},
            device_id="dev-1",
            now=now,
        )

    # FSR-03: SaleItem com subtotal incompatível com quantity * unit_price
    with pytest.raises(ValidationError, match=r"SaleItem.subtotal"):
        recon._apply_payload_to_orm(
            entity_type="SaleItem",
            entity_id="si-1",
            payload={"quantity": "2.000", "unit_price": "10.00", "subtotal": "999.00"},
            device_id="dev-1",
            now=now,
        )


def test_final_fsr_keystore_blocks_com0_lpt0_and_third_party_licenses_present(tmp_path):
    if sys.platform == "win32":
        ks = WindowsDpapiChannelKeyStore(tmp_path / "ks_zero")
        for reserved in ("COM0", "LPT0", "com0.dpapi"):
            with pytest.raises(ValueError):
                ks.store_channel_keys(reserved, b"\x01" * 32, b"\x02" * 32)

    repo_root = Path(__file__).resolve().parents[2]
    third_party = repo_root / "LICENSES" / "THIRD_PARTY.txt"
    assert third_party.is_file()
    txt = third_party.read_text(encoding="utf-8")
    assert "SQLAlchemy" in txt
    assert "PySide6" in txt
    assert "rfc8785" in txt and "Apache-2.0" in txt
    assert "PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2" in txt.upper()
    assert "generate_third_party_licenses" in (repo_root / "scripts" / "build_exe.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 12. Regressão dos achados da Rodada 3 (Codex R3-01..R3-10 + Claude R3-01..R3-06)
# ---------------------------------------------------------------------------


def test_r3_01_snapshot_creation_failure_never_overwrites_active_db(
    backup_service,
    member_repo,
    tmp_path: Path,
    monkeypatch,
):
    """Codex R3-01: falha ao criar/validar o snapshot de segurança não sobrescreve o banco original."""
    from coopera.application.restore_coordinator import RestoreCoordinator
    from coopera.domain.backup_exceptions import RestoreFailedError
    from coopera.domain.entities import Member
    from coopera.infrastructure.database.connection import DatabaseManager, MaintenanceState

    _as_role(UserRole.ADMINISTRADOR)
    orig = member_repo.add(Member(name="Cooperado Intacto R3", community="Santarém"))
    bkp_dto = backup_service.create_backup(destination_dir=tmp_path)
    member_repo.session.close()

    active_db = DatabaseManager.get_active_db_path()
    coordinator = RestoreCoordinator(active_db_path=active_db)

    def _corrupt_partial_snapshot(target_snapshot_path: Path) -> None:
        # Simula disco cheio deixando arquivo parcial/corrompido no destino do snapshot
        target_snapshot_path.write_bytes(b"SQLite partial corrupt bytes")
        raise OSError("No space left on device (simulado)")

    monkeypatch.setattr(coordinator, "_create_safety_snapshot", _corrupt_partial_snapshot)

    with pytest.raises(RestoreFailedError, match="permanece intacta"):
        coordinator.restore_backup(bkp_dto.file_path)

    assert DatabaseManager.get_maintenance_state() == MaintenanceState.NORMAL
    fresh_repo = MemberRepository()
    preserved = fresh_repo.get_by_id(orig.id)
    assert preserved is not None
    assert preserved.name == "Cooperado Intacto R3"


def test_r3_02_cross_process_lock_and_direct_dml_barrier(db_session, tmp_path: Path):
    """Codex R3-02: lock interprocessos bloqueia escritores concorrentes e barreira cobre DML Core direto."""
    from sqlalchemy import update

    from coopera.domain.backup_exceptions import DatabaseUnderMaintenanceError
    from coopera.infrastructure.database.connection import (
        CrossProcessDatabaseLock,
        DatabaseManager,
        MaintenanceState,
    )
    from coopera.infrastructure.database.models import MemberModel

    lock_db = tmp_path / "locked_instance.db"
    lock_db.write_bytes(b"")

    excl_lock = CrossProcessDatabaseLock(lock_db, exclusive=True)
    excl_lock.acquire(timeout=0.0)
    try:
        # Outra instância tentando escrever (shared) ou restaurar (exclusive) falha fechado
        shared_other = CrossProcessDatabaseLock(lock_db, exclusive=False)
        assert shared_other.try_acquire() is False
        with pytest.raises(DatabaseUnderMaintenanceError):
            shared_other.acquire(timeout=0.0)

        excl_other = CrossProcessDatabaseLock(lock_db, exclusive=True)
        assert excl_other.try_acquire() is False
    finally:
        excl_lock.release()

    # Após liberação, lock compartilhado volta a ser concedido
    shared_ok = CrossProcessDatabaseLock(lock_db, exclusive=False)
    assert shared_ok.try_acquire() is True
    shared_ok.release()

    # DML Core direto via session.execute(update(...)) respeita MaintenanceState
    DatabaseManager.set_maintenance_state(MaintenanceState.RESTORE_PREPARATION)
    try:
        with pytest.raises(DatabaseUnderMaintenanceError):
            db_session.execute(update(MemberModel).where(MemberModel.id == "inexistente").values(name="X"))
    finally:
        DatabaseManager.set_maintenance_state(MaintenanceState.NORMAL)


def test_r3_03_reconciliation_quarantines_invalid_event_and_applies_valid_subsequent_events(db_session):
    """Codex R3-03: evento remoto inválido vai para REJECTED com auditoria sem travar eventos válidos seguintes."""
    import hashlib
    import uuid
    from datetime import UTC, datetime

    from sqlalchemy import select

    from coopera.application.sync.activation_service import SyncActivationService
    from coopera.application.sync.contracts import (
        SyncBatchV1,
        SyncEventV1,
        compute_event_fingerprint_v1,
        jcs_canonical_bytes,
    )
    from coopera.application.sync.inbox_service import SyncInboxService
    from coopera.application.sync.projections import project_sync_payload
    from coopera.application.sync.reconciliation_service import SyncReconciliationService
    from coopera.domain.value_objects import SyncInboxStatus, SyncOperation
    from coopera.infrastructure.database.models import (
        AuditLogModel,
        MemberModel,
        SyncInboxEventModel,
    )

    _as_role(UserRole.ADMINISTRADOR)
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    now = datetime.now(UTC)
    origin = "peer-r3-quarantine"

    # Evento 1: FinancialTransaction com amount negativo (viola invariante de domínio)
    bad_tx_id = str(uuid.uuid4())
    bad_payload = project_sync_payload(
        "FinancialTransaction",
        {
            "id": bad_tx_id,
            "description": "Lançamento negativo inválido",
            "amount": "-25.00",
            "transaction_type": "ENTRADA",
            "transaction_date": "2026-06-01",
        },
    )
    bad_ev_id = str(uuid.uuid4())
    bad_hash = hashlib.sha256(jcs_canonical_bytes(bad_payload)).hexdigest()
    bad_fp = compute_event_fingerprint_v1(
        event_id=bad_ev_id,
        protocol_version=1,
        sync_generation_id=gen_id,
        origin_device_id=origin,
        sequence=1,
        entity_type="FinancialTransaction",
        entity_id=bad_tx_id,
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        base_state_hash=None,
        new_state_hash=bad_hash,
        payload=bad_payload,
        created_at_utc=now,
        resolution_metadata_json=None,
    )
    ev_bad = SyncEventV1(
        event_id=bad_ev_id,
        protocol_version=1,
        sync_generation_id=gen_id,
        origin_device_id=origin,
        sequence=1,
        entity_type="FinancialTransaction",
        entity_id=bad_tx_id,
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        base_state_hash=None,
        new_state_hash=bad_hash,
        payload=bad_payload,
        event_fingerprint=bad_fp,
        created_at_utc=now,
    )

    # Evento 2: Member válido logo após o evento inválido
    good_ev_id = str(uuid.uuid4())
    good_member_id = str(uuid.uuid4())
    good_payload = project_sync_payload(
        "Member",
        wire_complete("Member", {"id": good_member_id, "name": "Cooperado Válido Pós-Quarentena", "is_active": True}),
    )
    good_hash = hashlib.sha256(jcs_canonical_bytes(good_payload)).hexdigest()
    good_fp = compute_event_fingerprint_v1(
        event_id=good_ev_id,
        protocol_version=1,
        sync_generation_id=gen_id,
        origin_device_id=origin,
        sequence=2,
        entity_type="Member",
        entity_id=good_member_id,
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        base_state_hash=None,
        new_state_hash=good_hash,
        payload=good_payload,
        created_at_utc=now,
        resolution_metadata_json=None,
    )
    ev_good = SyncEventV1(
        event_id=good_ev_id,
        protocol_version=1,
        sync_generation_id=gen_id,
        origin_device_id=origin,
        sequence=2,
        entity_type="Member",
        entity_id=good_member_id,
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        base_state_hash=None,
        new_state_hash=good_hash,
        payload=good_payload,
        event_fingerprint=good_fp,
        created_at_utc=now,
    )

    batch = SyncBatchV1(
        protocol_version=1,
        schema_version=config.schema_version,
        app_version=config.version,
        batch_id=str(uuid.uuid4()),
        sync_generation_id=gen_id,
        sender_device_id=origin,
        origin_device_id=origin,
        created_at_utc=now,
        first_sequence=1,
        last_sequence=2,
        events_count=2,
        events=(ev_bad, ev_good),
    )

    SyncInboxService(db_session).ingest_batch(batch)
    summary = SyncReconciliationService(db_session).reconcile_origin_stream(origin)
    assert summary.rejected_count == 1
    assert summary.applied_count == 1
    assert summary.last_applied_contiguous_sequence == 2

    # Evento inválido persistido como REJECTED com motivo e auditoria; evento válido aplicado
    rejected_row = db_session.execute(
        select(SyncInboxEventModel).where(SyncInboxEventModel.event_id == ev_bad.event_id)
    ).scalar_one()
    assert rejected_row.status == SyncInboxStatus.REJECTED.value
    assert rejected_row.rejection_code == "DOMAIN_INVARIANT_VIOLATION"
    assert "amount deve ser > 0" in (rejected_row.rejection_reason or "")

    assert db_session.get(MemberModel, good_member_id) is not None
    audit_row = db_session.execute(
        select(AuditLogModel).where(AuditLogModel.entity_id == ev_bad.event_id)
    ).scalar_one_or_none()
    assert audit_row is not None

    # Segunda chamada reconhece a rejeição sem reprocessar nem travar
    summary2 = SyncReconciliationService(db_session).reconcile_origin_stream(origin)
    assert summary2.rejected_count == 0
    assert summary2.applied_count == 0
    assert summary2.last_applied_contiguous_sequence == 2


def test_r3_07_r3_08_r3_10_and_claude_r3_01_gates_uri_dummy_and_disaster_dialog(db_session, monkeypatch):
    """Valida gates RBAC públicos de sync, caminhos com '#', dummy hash 1x e diálogo de recuperação."""
    import hashlib
    import os

    from PySide6.QtWidgets import QApplication

    from coopera.application.sync.batch_export_service import SyncBatchExportService
    from coopera.application.sync.outbox_service import SyncOutboxService
    from coopera.application.sync.pairing_service import SyncPairingService
    from coopera.infrastructure.database.migration_service import resolve_sqlite_path_from_url
    from coopera.presentation.dialogs.confirm_restore_dialog import ConfirmRestoreDialog

    # R3-07: APIs públicas de sync exigem permissão mesmo fora da fachada
    _as_role(UserRole.TECNICO)
    with pytest.raises(PermissionDeniedError):
        SyncBatchExportService(db_session).export_batch_from_sequence()
    with pytest.raises(PermissionDeniedError):
        SyncOutboxService().generate_export_batch()
    with pytest.raises(PermissionDeniedError):
        SyncPairingService(db_session, FakeSecureChannelKeyStore()).create_pending_pairing("p", "g")

    # R3-08: resolve_sqlite_path_from_url preserva '#' no caminho
    resolved = resolve_sqlite_path_from_url("sqlite:///C:/Coopera#1/base#v2.db")
    assert resolved == Path("C:/Coopera#1/base#v2.db")

    # R3-10: verify_dummy usa hash pré-computado executando exatamente 1 derivação scrypt (nunca 2)
    scrypt_calls = {"count": 0}
    real_scrypt = hashlib.scrypt

    def _counting_scrypt(*args, **kwargs):
        scrypt_calls["count"] += 1
        return real_scrypt(*args, **kwargs)

    monkeypatch.setattr(hashlib, "scrypt", _counting_scrypt)
    PasswordHasher.verify_dummy("senha_inexistente_teste")
    assert scrypt_calls["count"] == 1

    # Claude R3-01: diálogo de restauração exige confirmação explícita adicional para cópia sem assinatura local
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    _app = QApplication.instance() or QApplication(sys.argv)
    dlg = ConfirmRestoreDialog(
        metadata={"created_at_local": "01/01/2026", "app_version": "0.9.0", "schema_version": "007"},
        file_name="externo.coopera-backup",
        origin_verified=False,
    )
    try:
        dlg.input_confirm.setText("RESTAURAR")
        assert dlg.btn_restore.isEnabled() is False
        assert dlg.allow_unverified_origin is False
        assert dlg.chk_allow_unverified is not None
        dlg.chk_allow_unverified.setChecked(True)
        assert dlg.btn_restore.isEnabled() is False  # S03 (Inc 155): falta a senha
        dlg.input_password.setText("senha-do-operador")
        assert dlg.btn_restore.isEnabled() is True
        assert dlg.allow_unverified_origin is True
    finally:
        dlg.close()


# ---------------------------------------------------------------------------
# 13. Regressão dos achados da Rodada 4 (Codex R4-01..R4-07 + Claude R4-01..R4-04)
# ---------------------------------------------------------------------------


def test_r4_01_restore_rejects_swapped_backup_between_inspect_and_restore(
    backup_service,
    member_repo,
    tmp_path: Path,
):
    """Codex R4-01: confirmação externa vinculada ao SHA-256 inspecionado rejeita troca TOCTOU do arquivo."""
    from coopera.application.restore_coordinator import RestoreCoordinator
    from coopera.domain.backup_exceptions import ChecksumMismatchError
    from coopera.domain.entities import Member
    from coopera.infrastructure.database.connection import DatabaseManager

    _as_role(UserRole.ADMINISTRADOR)
    member_repo.add(Member(name="Produtor Original R4", community="Óbidos"))
    bkp1 = backup_service.create_backup(destination_dir=tmp_path)
    member_repo.session.close()

    coordinator = RestoreCoordinator(active_db_path=DatabaseManager.get_active_db_path())
    inspected = coordinator.inspect_backup(bkp1.file_path)
    assert inspected["database"]["sha256"]

    # Simula arquivo diferente (SHA-256 divergente do artefato exibido ao operador)
    with pytest.raises(ChecksumMismatchError, match="modificado após a inspeção inicial"):
        coordinator.restore_backup(
            bkp1.file_path,
            allow_unverified_origin=True,
            expected_db_sha256="0" * 64,
        )


def test_r4_02_cte_dml_write_detection_and_migration_exclusive_lock(db_session, tmp_path: Path):
    """Codex R4-02: barreira cobre DML com CTE (WITH) e migrações adquirem lock exclusivo por banco."""
    from sqlalchemy import text

    from coopera.domain.backup_exceptions import DatabaseUnderMaintenanceError
    from coopera.infrastructure.database.connection import (
        CrossProcessDatabaseLock,
        DatabaseManager,
        MaintenanceState,
        _is_write_sql_statement,
    )
    from coopera.infrastructure.database.migration_service import run_database_migrations

    # CTE de leitura permitida; CTE com UPDATE/DELETE/INSERT classificada como escrita
    assert _is_write_sql_statement("WITH c AS (SELECT 1) SELECT * FROM c") is False
    assert _is_write_sql_statement("WITH c AS (SELECT 'a') UPDATE members SET name='x' WHERE id IN c") is True
    assert _is_write_sql_statement("WITH c AS (SELECT 'a') DELETE FROM members WHERE id IN c") is True

    # Execução de CTE com escrita via session.execute é bloqueada em RESTORE_PREPARATION
    DatabaseManager.set_maintenance_state(MaintenanceState.RESTORE_PREPARATION)
    try:
        with pytest.raises(DatabaseUnderMaintenanceError):
            db_session.execute(
                text("WITH t(x) AS (SELECT 'nao-existe') DELETE FROM members WHERE id IN (SELECT x FROM t)")
            )
    finally:
        DatabaseManager.set_maintenance_state(MaintenanceState.NORMAL)

    # Migração falha fechado se outra instância detém lock exclusivo sobre o banco alvo
    locked_db = tmp_path / "mig_locked.db"
    locked_db.write_bytes(b"")
    excl = CrossProcessDatabaseLock(locked_db, exclusive=True)
    excl.acquire(timeout=0.0)
    try:
        with pytest.raises(DatabaseUnderMaintenanceError):
            run_database_migrations(db_url=f"sqlite:///{locked_db.as_posix()}")
    finally:
        excl.release()


def test_r4_03_reconciliation_quarantines_invalid_date_and_fk_errors_without_blocking_stream(db_session):
    """Codex R4-03 / Claude R4-01: data impossível (ValueError) e FK órfã (IntegrityError) vão para REJECTED."""
    import hashlib
    import uuid
    from datetime import UTC, datetime

    from sqlalchemy import select

    from coopera.application.sync.activation_service import SyncActivationService
    from coopera.application.sync.contracts import (
        SyncBatchV1,
        SyncEventV1,
        compute_event_fingerprint_v1,
        jcs_canonical_bytes,
    )
    from coopera.application.sync.inbox_service import SyncInboxService
    from coopera.application.sync.projections import project_sync_payload
    from coopera.application.sync.reconciliation_service import SyncReconciliationService
    from coopera.domain.value_objects import SyncInboxStatus, SyncOperation
    from coopera.infrastructure.database.models import MemberModel, SyncInboxEventModel

    _as_role(UserRole.ADMINISTRADOR)
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    now = datetime.now(UTC)
    origin = "peer-r4-coercion-fk"

    def _ev(seq: int, etype: str, eid: str, raw: dict) -> SyncEventV1:
        ev_id = str(uuid.uuid4())
        proj = project_sync_payload(etype, wire_complete(etype, raw))
        sh = hashlib.sha256(jcs_canonical_bytes(proj)).hexdigest()
        fp = compute_event_fingerprint_v1(
            event_id=ev_id,
            protocol_version=1,
            sync_generation_id=gen_id,
            origin_device_id=origin,
            sequence=seq,
            entity_type=etype,
            entity_id=eid,
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            base_state_hash=None,
            new_state_hash=sh,
            payload=proj,
            created_at_utc=now,
            resolution_metadata_json=None,
        )
        return SyncEventV1(
            event_id=ev_id,
            protocol_version=1,
            sync_generation_id=gen_id,
            origin_device_id=origin,
            sequence=seq,
            entity_type=etype,
            entity_id=eid,
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            base_state_hash=None,
            new_state_hash=sh,
            payload=proj,
            event_fingerprint=fp,
            created_at_utc=now,
        )

    tx_id = str(uuid.uuid4())
    ev_bad_date = _ev(
        1,
        "FinancialTransaction",
        tx_id,
        {
            "id": tx_id,
            "description": "Data impossível",
            "amount": "50.00",
            "transaction_type": "ENTRADA",
            "transaction_date": "2026-02-31",
        },
    )

    si_id = str(uuid.uuid4())
    ev_overflow_decimal = _ev(
        2,
        "SaleItem",
        si_id,
        {
            "id": si_id,
            "sale_id": "sale-1",
            "product_id": "prod-1",
            "quantity": "999999999999999999999",
            "unit_price": "999999999999999999999",
            "subtotal": "10.00",
        },
    )

    good_mid = str(uuid.uuid4())
    ev_good = _ev(3, "Member", good_mid, {"id": good_mid, "name": "Cooperado Pós-Erros R4", "is_active": True})

    batch = SyncBatchV1(
        protocol_version=1,
        schema_version=config.schema_version,
        app_version=config.version,
        batch_id=str(uuid.uuid4()),
        sync_generation_id=gen_id,
        sender_device_id=origin,
        origin_device_id=origin,
        created_at_utc=now,
        first_sequence=1,
        last_sequence=3,
        events_count=3,
        events=(ev_bad_date, ev_overflow_decimal, ev_good),
    )
    SyncInboxService(db_session).ingest_batch(batch)
    summary = SyncReconciliationService(db_session).reconcile_origin_stream(origin)
    assert summary.rejected_count == 2
    assert summary.applied_count == 1
    assert summary.last_applied_contiguous_sequence == 3
    assert db_session.get(MemberModel, good_mid) is not None

    r1 = db_session.execute(select(SyncInboxEventModel).where(SyncInboxEventModel.event_id == ev_bad_date.event_id)).scalar_one()
    r2 = db_session.execute(
        select(SyncInboxEventModel).where(SyncInboxEventModel.event_id == ev_overflow_decimal.event_id)
    ).scalar_one()
    assert r1.status == SyncInboxStatus.REJECTED.value
    assert r1.rejection_code == "DOMAIN_INVARIANT_VIOLATION"
    assert r2.status == SyncInboxStatus.REJECTED.value
    assert r2.rejection_code == "DOMAIN_INVARIANT_VIOLATION"


def test_r4_04_r4_07_and_claude_r4_03_identity_fail_closed_cpython_license_and_modal(tmp_path: Path, monkeypatch):
    """Valida gate de device_id fail-closed em DB ilegível, CPython LICENSE fail-closed e modal anti-Esc."""
    import importlib.util
    import os

    from PySide6.QtWidgets import QApplication

    from coopera.domain.exceptions import SyncCausalError
    from coopera.presentation.components.background_task import NonClosableProgressDialog
    from coopera.utils.device import get_or_create_device_id

    # R4-04: banco existente mas corrompido/ilegível bloqueia regeneração silenciosa do device_id
    monkeypatch.delenv("COOPERA_DEVICE_ID", raising=False)
    corrupt_db = tmp_path / "corrupt_coopera.db"
    corrupt_db.write_bytes(b"NOT A VALID SQLITE DATABASE HEADER" * 16)
    with pytest.raises(SyncCausalError, match="DEVICE_ID_RECOVERY_REQUIRED"):
        get_or_create_device_id(data_dir=tmp_path / "data_empty", db_path=corrupt_db)

    # R4-07: gerador de licenças falha fechado se CPython LICENSE.txt estiver ausente
    repo_root = Path(__file__).resolve().parents[2]
    gen_script = repo_root / "scripts" / "generate_third_party_licenses.py"
    spec = importlib.util.spec_from_file_location("gen_tp_r4_test", gen_script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod.sys, "base_prefix", str(tmp_path / "no_license_prefix"))
    with pytest.raises(RuntimeError, match=r"PSF-2.0"):
        mod.generate_third_party_licenses(tmp_path / "OUT_THIRD_PARTY.txt")

    # Claude R4-03: modal de progresso ignora reject() até allow_close=True
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    _app = QApplication.instance() or QApplication(sys.argv)
    modal = NonClosableProgressDialog("Restaurando...", None, 0, 0)
    try:
        modal.show()
        modal.reject()
        assert modal.isVisible() is True
        modal.allow_close = True
        modal.reject()
        assert modal.isVisible() is False
    finally:
        modal.allow_close = True
        modal.close()


# ---------------------------------------------------------------------------
# 14. Regressão dos achados da Rodada 5 (Codex R5-01..R5-05 + Claude R5-01)
# ---------------------------------------------------------------------------


def test_r5_01_fk_dependency_stays_pending_and_reapplies_when_parent_arrives(db_session):
    """Codex R5-01: evento válido cuja FK ainda não chegou fica PENDING_DEPENDENCY e reaplica depois."""
    import hashlib
    import uuid
    from datetime import UTC, datetime

    from sqlalchemy import select

    from coopera.application.sync.activation_service import SyncActivationService
    from coopera.application.sync.contracts import (
        SyncBatchV1,
        SyncEventV1,
        compute_event_fingerprint_v1,
        jcs_canonical_bytes,
    )
    from coopera.application.sync.inbox_service import SyncInboxService
    from coopera.application.sync.projections import project_sync_payload
    from coopera.application.sync.reconciliation_service import SyncReconciliationService
    from coopera.domain.value_objects import SyncInboxStatus, SyncOperation
    from coopera.infrastructure.database.models import (
        MemberModel,
        ProductionRecordModel,
        ProductModel,
        SyncInboxEventModel,
    )

    _as_role(UserRole.ADMINISTRADOR)
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    now = datetime.now(UTC)
    origin = "peer-r5-fk-pending"

    member_id = str(uuid.uuid4())
    product_id = str(uuid.uuid4())
    prod_rec_id = str(uuid.uuid4())

    proj = project_sync_payload(
        "ProductionRecord",
        {
            "id": prod_rec_id,
            "member_id": member_id,
            "product_id": product_id,
            "production_date": "2026-06-15",
            "quantity": "12.500",
            "unit": "kg",
            "unit_price": "10.00",
            "total_value": "125.00",
        },
    )
    proj = project_sync_payload("ProductionRecord", wire_complete("ProductionRecord", proj))
    ev_id = str(uuid.uuid4())
    sh = hashlib.sha256(jcs_canonical_bytes(proj)).hexdigest()
    fp = compute_event_fingerprint_v1(
        event_id=ev_id,
        protocol_version=1,
        sync_generation_id=gen_id,
        origin_device_id=origin,
        sequence=1,
        entity_type="ProductionRecord",
        entity_id=prod_rec_id,
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        base_state_hash=None,
        new_state_hash=sh,
        payload=proj,
        created_at_utc=now,
        resolution_metadata_json=None,
    )
    ev = SyncEventV1(
        event_id=ev_id,
        protocol_version=1,
        sync_generation_id=gen_id,
        origin_device_id=origin,
        sequence=1,
        entity_type="ProductionRecord",
        entity_id=prod_rec_id,
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        base_state_hash=None,
        new_state_hash=sh,
        payload=proj,
        event_fingerprint=fp,
        created_at_utc=now,
    )
    batch = SyncBatchV1(
        protocol_version=1,
        schema_version=config.schema_version,
        app_version=config.version,
        batch_id=str(uuid.uuid4()),
        sync_generation_id=gen_id,
        sender_device_id=origin,
        origin_device_id=origin,
        created_at_utc=now,
        first_sequence=1,
        last_sequence=1,
        events_count=1,
        events=(ev,),
    )
    SyncInboxService(db_session).ingest_batch(batch)

    # 1ª rodada: member e product ainda não chegaram -> PENDING_DEPENDENCY (NÃO REJECTED)
    s1 = SyncReconciliationService(db_session).reconcile_origin_stream(origin)
    assert s1.applied_count == 0
    assert s1.rejected_count == 0
    assert s1.last_applied_contiguous_sequence == 0
    row1 = db_session.execute(select(SyncInboxEventModel).where(SyncInboxEventModel.event_id == ev_id)).scalar_one()
    assert row1.status == SyncInboxStatus.PENDING_DEPENDENCY.value

    # Entidades referenciadas chegam posteriormente
    db_session.add(MemberModel(id=member_id, name="Produtor Pai R5", is_active=True))
    db_session.add(ProductModel(id=product_id, name="Açaí R5", default_unit="kg", is_active=True))
    db_session.commit()

    # 2ª rodada: evento pendente é reaplicado automaticamente
    s2 = SyncReconciliationService(db_session).reconcile_origin_stream(origin)
    assert s2.applied_count == 1
    assert s2.rejected_count == 0
    assert s2.last_applied_contiguous_sequence == 1
    assert db_session.get(ProductionRecordModel, prod_rec_id) is not None


def test_r5_04_r5_05_and_claude_r5_01_partial_schema_archive_digest_and_qt_notices(
    backup_service,
    member_repo,
    tmp_path: Path,
    monkeypatch,
):
    """Codex R5-04/R5-05 e Claude R5-01: esquema parcial bloqueia ID, digest integral do pacote e avisos Qt."""
    import sqlite3

    from coopera.application.restore_coordinator import RestoreCoordinator
    from coopera.domain.backup_exceptions import ChecksumMismatchError
    from coopera.domain.entities import Member
    from coopera.domain.exceptions import SyncCausalError
    from coopera.infrastructure.database.connection import DatabaseManager
    from coopera.utils.device import get_or_create_device_id

    # R5-04: banco com sync_generations mas sem sync_pairings (esquema parcial) falha fechado
    monkeypatch.delenv("COOPERA_DEVICE_ID", raising=False)
    partial_db = tmp_path / "partial_sync.db"
    conn = sqlite3.connect(str(partial_db))
    conn.execute("CREATE TABLE sync_generations (generation_id TEXT PRIMARY KEY);")
    conn.execute("INSERT INTO sync_generations VALUES ('gen-1');")
    conn.commit()
    conn.close()
    with pytest.raises(SyncCausalError, match="DEVICE_ID_RECOVERY_REQUIRED"):
        get_or_create_device_id(data_dir=tmp_path / "data_partial", db_path=partial_db)

    # R5-05: expected_archive_sha256 protege o pacote inteiro (manifesto + metadados + SQLite)
    _as_role(UserRole.ADMINISTRADOR)
    member_repo.add(Member(name="Produtor Pacote R5", community="Almeirim"))
    bkp = backup_service.create_backup(destination_dir=tmp_path)
    member_repo.session.close()
    coordinator = RestoreCoordinator(active_db_path=DatabaseManager.get_active_db_path())
    with pytest.raises(ChecksumMismatchError, match="arquivo ou manifesto"):
        coordinator.restore_backup(
            bkp.file_path,
            allow_unverified_origin=True,
            expected_archive_sha256="f" * 64,
        )

    # Claude R5-01: THIRD_PARTY.txt inclui atribuições dos componentes embutidos nas DLLs do Qt
    repo_root = Path(__file__).resolve().parents[2]
    third_party_txt = (repo_root / "LICENSES" / "THIRD_PARTY.txt").read_text(encoding="utf-8")
    for token in ("zlib", "FreeType", "HarfBuzz", "PCRE2", "licenses-used-in-qt.html"):
        assert token in third_party_txt


# ---------------------------------------------------------------------------
# 15. Regressão dos achados da Rodada 6 (Codex R6-01..R6-04 + Claude R6-01/R6-02)
# ---------------------------------------------------------------------------


def test_r6_01_cross_origin_pending_dependency_resumed_and_explicit_reject_unblocks(db_session):
    """Codex/Claude R6-01: dependência chegada por outra origem retoma pendência; descarte explícito destrava fila."""
    import hashlib
    import uuid
    from datetime import UTC, datetime

    from sqlalchemy import select

    from coopera.application.sync.activation_service import SyncActivationService
    from coopera.application.sync.contracts import (
        SyncBatchV1,
        SyncEventV1,
        compute_event_fingerprint_v1,
        jcs_canonical_bytes,
    )
    from coopera.application.sync.inbox_service import SyncInboxService
    from coopera.application.sync.management_service import SyncManagementService
    from coopera.application.sync.projections import project_sync_payload
    from coopera.application.sync.reconciliation_service import SyncReconciliationService
    from coopera.domain.value_objects import SyncInboxStatus, SyncOperation
    from coopera.infrastructure.database.models import (
        AuditLogModel,
        MemberModel,
        ProductionRecordModel,
        SyncInboxEventModel,
    )

    _as_role(UserRole.ADMINISTRADOR)
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    now = datetime.now(UTC)

    def _ev(origin: str, seq: int, etype: str, eid: str, raw: dict) -> SyncEventV1:
        ev_id = str(uuid.uuid4())
        proj = project_sync_payload(etype, wire_complete(etype, raw))
        sh = hashlib.sha256(jcs_canonical_bytes(proj)).hexdigest()
        fp = compute_event_fingerprint_v1(
            event_id=ev_id,
            protocol_version=1,
            sync_generation_id=gen_id,
            origin_device_id=origin,
            sequence=seq,
            entity_type=etype,
            entity_id=eid,
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            base_state_hash=None,
            new_state_hash=sh,
            payload=proj,
            created_at_utc=now,
            resolution_metadata_json=None,
        )
        return SyncEventV1(
            event_id=ev_id,
            protocol_version=1,
            sync_generation_id=gen_id,
            origin_device_id=origin,
            sequence=seq,
            entity_type=etype,
            entity_id=eid,
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            base_state_hash=None,
            new_state_hash=sh,
            payload=proj,
            event_fingerprint=fp,
            created_at_utc=now,
        )

    member_id = str(uuid.uuid4())
    product_id = str(uuid.uuid4())
    prod_rec_id = str(uuid.uuid4())

    # 1. Origem A envia ProductionRecord antes das entidades pai chegarem pela Origem B
    ev_a1 = _ev(
        "origin-r6-A",
        1,
        "ProductionRecord",
        prod_rec_id,
        {
            "id": prod_rec_id,
            "member_id": member_id,
            "product_id": product_id,
            "production_date": "2026-06-20",
            "quantity": "8.000",
            "unit": "kg",
            "unit_price": "10.00",
            "total_value": "80.00",
        },
    )
    batch_a = SyncBatchV1(
        protocol_version=1,
        schema_version=config.schema_version,
        app_version=config.version,
        batch_id=str(uuid.uuid4()),
        sync_generation_id=gen_id,
        sender_device_id="origin-r6-A",
        origin_device_id="origin-r6-A",
        created_at_utc=now,
        first_sequence=1,
        last_sequence=1,
        events_count=1,
        events=(ev_a1,),
    )
    SyncInboxService(db_session).ingest_batch(batch_a)
    recon = SyncReconciliationService(db_session)
    s_a1 = recon.reconcile_origin_stream("origin-r6-A")
    assert s_a1.applied_count == 0
    assert s_a1.last_applied_contiguous_sequence == 0

    # Pendência deve aparecer visível no overview da gestão de sync
    mgmt = SyncManagementService(session=db_session, keystore=FakeSecureChannelKeyStore())
    assert mgmt.get_overview().pending_inbox_count >= 1

    # 2. Origem B envia Member e Product; reconcile_pending_origins retoma Origem A automaticamente
    ev_b1 = _ev("origin-r6-B", 1, "Member", member_id, {"id": member_id, "name": "Produtor B", "is_active": True})
    ev_b2 = _ev(
        "origin-r6-B",
        2,
        "Product",
        product_id,
        {"id": product_id, "name": "Castanha B", "default_unit": "kg", "is_active": True},
    )
    batch_b = SyncBatchV1(
        protocol_version=1,
        schema_version=config.schema_version,
        app_version=config.version,
        batch_id=str(uuid.uuid4()),
        sync_generation_id=gen_id,
        sender_device_id="origin-r6-B",
        origin_device_id="origin-r6-B",
        created_at_utc=now,
        first_sequence=1,
        last_sequence=2,
        events_count=2,
        events=(ev_b1, ev_b2),
    )
    SyncInboxService(db_session).ingest_batch(batch_b)
    s_b = recon.reconcile_origin_stream("origin-r6-B")
    assert s_b.applied_count == 2
    resumed = recon.reconcile_pending_origins(exclude_origin_device_id="origin-r6-B")
    assert sum(s.applied_count for s in resumed) == 1
    assert db_session.get(ProductionRecordModel, prod_rec_id) is not None

    # 3. Referência irrecuperável na Origem C pode ser descartada explicitamente com auditoria, destravando seq 2
    orphan_rec_id = str(uuid.uuid4())
    valid_c_mid = str(uuid.uuid4())
    ev_c1 = _ev(
        "origin-r6-C",
        1,
        "ProductionRecord",
        orphan_rec_id,
        {
            "id": orphan_rec_id,
            "member_id": "nao-existe-nunca",
            "product_id": "nao-existe-nunca",
            "production_date": "2026-06-21",
            "quantity": "5.000",
            "unit": "kg",
            "unit_price": "10.00",
            "total_value": "50.00",
        },
    )
    ev_c2 = _ev("origin-r6-C", 2, "Member", valid_c_mid, {"id": valid_c_mid, "name": "Cooperado C2", "is_active": True})
    batch_c = SyncBatchV1(
        protocol_version=1,
        schema_version=config.schema_version,
        app_version=config.version,
        batch_id=str(uuid.uuid4()),
        sync_generation_id=gen_id,
        sender_device_id="origin-r6-C",
        origin_device_id="origin-r6-C",
        created_at_utc=now,
        first_sequence=1,
        last_sequence=2,
        events_count=2,
        events=(ev_c1, ev_c2),
    )
    SyncInboxService(db_session).ingest_batch(batch_c)
    s_c1 = recon.reconcile_origin_stream("origin-r6-C")
    assert s_c1.applied_count == 0
    assert db_session.get(MemberModel, valid_c_mid) is None

    s_c_unblocked = recon.reject_pending_dependency_event(
        ev_c1.event_id,
        reason="Entidades referenciadas inexistentes no emissor.",
    )
    assert s_c_unblocked.applied_count == 1
    assert s_c_unblocked.last_applied_contiguous_sequence == 2
    assert db_session.get(MemberModel, valid_c_mid) is not None
    c1_row = db_session.execute(select(SyncInboxEventModel).where(SyncInboxEventModel.event_id == ev_c1.event_id)).scalar_one()
    assert c1_row.status == SyncInboxStatus.REJECTED.value
    assert c1_row.rejection_code == "DEPENDENCY_UNRESOLVABLE"
    assert db_session.execute(select(AuditLogModel).where(AuditLogModel.entity_id == ev_c1.event_id)).scalar_one_or_none() is not None


def test_r6_03_r6_04_and_claude_r6_02_canonical_lock_v09_markers_and_qt_license_texts(tmp_path: Path, monkeypatch):
    """Codex R6-03/R6-04 e Claude R6-02: lock canônico, marcador v0.9 parcial fail-closed e textos Qt únicos."""
    import sqlite3

    from coopera.domain.exceptions import SyncCausalError
    from coopera.infrastructure.database.connection import CrossProcessDatabaseLock
    from coopera.utils.device import get_or_create_device_id

    # R6-03: caminhos não normalizados para o mesmo DB derivam exatamente o mesmo arquivo de lock
    sub = tmp_path / "sub"
    sub.mkdir()
    db_real = tmp_path / "base.db"
    db_real.write_bytes(b"")
    alias_path = sub / ".." / "base.db"
    l1 = CrossProcessDatabaseLock(db_real, exclusive=False)
    l2 = CrossProcessDatabaseLock(alias_path, exclusive=False)
    assert l1.lock_path == l2.lock_path

    # R6-04: banco com apenas sync_dataset_metadata (sem sync_generations/sync_pairings) falha fechado
    monkeypatch.delenv("COOPERA_DEVICE_ID", raising=False)
    marker_db = tmp_path / "marker_v09.db"
    conn = sqlite3.connect(str(marker_db))
    conn.execute("CREATE TABLE sync_dataset_metadata (id INTEGER PRIMARY KEY);")
    conn.commit()
    conn.close()
    with pytest.raises(SyncCausalError, match="DEVICE_ID_RECOVERY_REQUIRED"):
        get_or_create_device_id(data_dir=tmp_path / "data_marker", db_path=marker_db)

    # Claude R6-02 / R7-03: textos e avisos dos componentes Qt emitidos em seção única consolidada
    repo_root = Path(__file__).resolve().parents[2]
    txt = (repo_root / "LICENSES" / "THIRD_PARTY.txt").read_text(encoding="utf-8")
    assert txt.count("Bundled Third-Party Components (QtCore/QtGui/QtWidgets/ImageFormats)") == 1
    assert "Portions of this software are copyright (C) The FreeType Project (www.freetype.org)." in txt
    assert "This software is based in part on the work of the Independent JPEG Group." in txt
    assert "[zlib — zlib License]" in txt
    assert "[libpng — libpng License]" in txt
    assert "[PCRE2 — BSD-3-Clause License with Binary Library-Like Package Exemption]" in txt
    assert "[Double-Conversion — BSD-3-Clause License]" in txt
    assert "https://doc.qt.io/qt-6.11/sbom.html" in txt


# ---------------------------------------------------------------------------
# 16. Regressão dos achados da Rodada 7 (Codex R7-01..R7-06 + Claude R7-01..R7-03)
# ---------------------------------------------------------------------------


def test_r7_01_and_r7_02_suspended_origin_isolated_and_sync_view_discards_pending(db_session):
    """Codex R7-01/R7-02 e Claude R7-01/R7-02: origem SUSPENDED não quebra retomada; SyncView descarta pendência."""
    import hashlib
    import os
    import uuid
    from datetime import UTC, datetime

    from PySide6.QtWidgets import QApplication
    from sqlalchemy import select

    from coopera.application.sync.activation_service import SyncActivationService
    from coopera.application.sync.contracts import (
        SyncBatchV1,
        SyncEventV1,
        compute_event_fingerprint_v1,
        jcs_canonical_bytes,
    )
    from coopera.application.sync.inbox_service import SyncInboxService
    from coopera.application.sync.management_service import SyncManagementService
    from coopera.application.sync.projections import project_sync_payload
    from coopera.application.sync.reconciliation_service import SyncReconciliationService
    from coopera.domain.value_objects import SyncInboxStatus, SyncOperation, SyncOriginStreamStatus
    from coopera.infrastructure.database.models import (
        MemberModel,
        ProductionRecordModel,
        ProductModel,
        SyncInboxEventModel,
        SyncOriginStateModel,
    )
    from coopera.presentation.views.sync_view import SyncView

    _as_role(UserRole.ADMINISTRADOR)
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    now = datetime.now(UTC)

    def _ev(origin: str, seq: int, etype: str, eid: str, raw: dict) -> SyncEventV1:
        ev_id = str(uuid.uuid4())
        proj = project_sync_payload(etype, wire_complete(etype, raw))
        sh = hashlib.sha256(jcs_canonical_bytes(proj)).hexdigest()
        fp = compute_event_fingerprint_v1(
            event_id=ev_id,
            protocol_version=1,
            sync_generation_id=gen_id,
            origin_device_id=origin,
            sequence=seq,
            entity_type=etype,
            entity_id=eid,
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            base_state_hash=None,
            new_state_hash=sh,
            payload=proj,
            created_at_utc=now,
            resolution_metadata_json=None,
        )
        return SyncEventV1(
            event_id=ev_id,
            protocol_version=1,
            sync_generation_id=gen_id,
            origin_device_id=origin,
            sequence=seq,
            entity_type=etype,
            entity_id=eid,
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            base_state_hash=None,
            new_state_hash=sh,
            payload=proj,
            event_fingerprint=fp,
            created_at_utc=now,
        )

    # 1. Origem S fica PENDING_DEPENDENCY e depois SUSPENDED
    s_rec_id = str(uuid.uuid4())
    ev_s1 = _ev(
        "origin-r7-susp",
        1,
        "ProductionRecord",
        s_rec_id,
        {
            "id": s_rec_id,
            "member_id": "missing-s-m",
            "product_id": "missing-s-p",
            "production_date": "2026-06-25",
            "quantity": "3.000",
            "unit": "kg",
            "unit_price": "10.00",
            "total_value": "30.00",
        },
    )
    SyncInboxService(db_session).ingest_batch(
        SyncBatchV1(
            protocol_version=1,
            schema_version=config.schema_version,
            app_version=config.version,
            batch_id=str(uuid.uuid4()),
            sync_generation_id=gen_id,
            sender_device_id="origin-r7-susp",
            origin_device_id="origin-r7-susp",
            created_at_utc=now,
            first_sequence=1,
            last_sequence=1,
            events_count=1,
            events=(ev_s1,),
        )
    )
    recon = SyncReconciliationService(db_session)
    recon.reconcile_origin_stream("origin-r7-susp")
    susp_state = db_session.execute(
        select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == "origin-r7-susp",
        )
    ).scalar_one()
    susp_state.status = SyncOriginStreamStatus.SUSPENDED.value
    db_session.commit()

    # 2. Origem A (ACTIVE) tem pendência que pode ser resolvida; Origem S SUSPENDED NÃO pode derrubar retomada
    m_id = str(uuid.uuid4())
    p_id = str(uuid.uuid4())
    a_rec_id = str(uuid.uuid4())
    ev_a1 = _ev(
        "origin-r7-act",
        1,
        "ProductionRecord",
        a_rec_id,
        {
            "id": a_rec_id,
            "member_id": m_id,
            "product_id": p_id,
            "production_date": "2026-06-26",
            "quantity": "4.000",
            "unit": "kg",
            "unit_price": "10.00",
            "total_value": "40.00",
        },
    )
    SyncInboxService(db_session).ingest_batch(
        SyncBatchV1(
            protocol_version=1,
            schema_version=config.schema_version,
            app_version=config.version,
            batch_id=str(uuid.uuid4()),
            sync_generation_id=gen_id,
            sender_device_id="origin-r7-act",
            origin_device_id="origin-r7-act",
            created_at_utc=now,
            first_sequence=1,
            last_sequence=1,
            events_count=1,
            events=(ev_a1,),
        )
    )
    recon.reconcile_origin_stream("origin-r7-act")

    # Entidades pai chegam e reconcile_pending_origins() retoma Origem A sem lançar erro por causa de Origem S
    db_session.add(MemberModel(id=m_id, name="Produtor R7", is_active=True))
    db_session.add(ProductModel(id=p_id, name="Cacau R7", default_unit="kg", is_active=True))
    db_session.commit()

    resumed = recon.reconcile_pending_origins()
    assert sum(s.applied_count for s in resumed) == 1
    assert db_session.get(ProductionRecordModel, a_rec_id) is not None

    # 3. SyncView exibe pendências (PENDING_DEPENDENCY) e permite descarte explícito auditado
    u_rec_id = str(uuid.uuid4())
    ev_u1 = _ev(
        "origin-r7-ui",
        1,
        "ProductionRecord",
        u_rec_id,
        {
            "id": u_rec_id,
            "member_id": "missing-ui-m",
            "product_id": "missing-ui-p",
            "production_date": "2026-06-27",
            "quantity": "2.000",
            "unit": "kg",
            "unit_price": "10.00",
            "total_value": "20.00",
        },
    )
    SyncInboxService(db_session).ingest_batch(
        SyncBatchV1(
            protocol_version=1,
            schema_version=config.schema_version,
            app_version=config.version,
            batch_id=str(uuid.uuid4()),
            sync_generation_id=gen_id,
            sender_device_id="origin-r7-ui",
            origin_device_id="origin-r7-ui",
            created_at_utc=now,
            first_sequence=1,
            last_sequence=1,
            events_count=1,
            events=(ev_u1,),
        )
    )
    recon.reconcile_origin_stream("origin-r7-ui")

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    _app = QApplication.instance() or QApplication(sys.argv)
    mgmt = SyncManagementService(session=db_session, keystore=FakeSecureChannelKeyStore())
    view = SyncView(mgmt)
    try:
        view.refresh()
        assert "Pendências na caixa de entrada:" in view.lbl_pending.text()
        assert view.table_pending.rowCount() >= 1
        # Localiza a linha correspondente ao evento ev_u1 e aciona descarte via UI
        target_row = next(
            i for i, p in enumerate(view._pending_events) if p.event_id == ev_u1.event_id
        )
        view.table_pending.selectRow(target_row)
        assert view.btn_reject_pending.isEnabled() is True
        assert view.reject_selected_pending("Dependência irrecuperável confirmada via UI", confirm=False) is True
        row_u1 = db_session.execute(
            select(SyncInboxEventModel).where(SyncInboxEventModel.event_id == ev_u1.event_id)
        ).scalar_one()
        assert row_u1.status == SyncInboxStatus.REJECTED.value
        assert row_u1.rejection_code == "DEPENDENCY_UNRESOLVABLE"
    finally:
        view.close()


def test_r7_03_r7_04_and_r7_05_bounded_copy_inspect_and_006_vs_007_identity(
    backup_service,
    member_repo,
    tmp_path: Path,
    monkeypatch,
):
    """Codex R7-03/R7-04/R7-05: cópia privada limitada em streaming e classificação 006 vs 007."""
    import sqlite3

    from coopera.application.restore_coordinator import RestoreCoordinator
    from coopera.domain.backup_exceptions import InvalidBackupArchiveError
    from coopera.domain.entities import Member
    from coopera.domain.exceptions import SyncCausalError
    from coopera.infrastructure.database.connection import DatabaseManager
    from coopera.utils.device import get_or_create_device_id

    # R7-03: inspect_backup_with_digest retorna (metadata, archive_sha256) numa única cópia privada
    _as_role(UserRole.ADMINISTRADOR)
    member_repo.add(Member(name="Produtor R7 Inspect", community="Santarém"))
    bkp = backup_service.create_backup(destination_dir=tmp_path)
    member_repo.session.close()
    coordinator = RestoreCoordinator(active_db_path=DatabaseManager.get_active_db_path())
    meta, digest = coordinator.inspect_backup_with_digest(bkp.file_path)
    assert meta["database"]["sha256"]
    assert digest == coordinator.calculate_archive_sha256(bkp.file_path)

    # R7-04: cópia privada limitada recusa arquivo acima do teto e remove destino parcial
    oversized = tmp_path / "oversized.coopera-backup"
    oversized.write_bytes(b"X" * 512)
    partial_dst = tmp_path / "partial_dst.tmp"
    monkeypatch.setattr(RestoreCoordinator, "MAX_BACKUP_ARCHIVE_BYTES", 128)
    with pytest.raises(InvalidBackupArchiveError, match="limite máximo"):
        RestoreCoordinator._copy_archive_bounded_and_hash(oversized, partial_dst)
    assert not partial_dst.exists()

    # R7-05a: banco legado na revisão 006 com sync_sequence_counters NÃO é confundido com v0.9 parcial
    monkeypatch.delenv("COOPERA_DEVICE_ID", raising=False)
    db_006 = tmp_path / "legacy_006.db"
    c6 = sqlite3.connect(str(db_006))
    c6.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL);")
    c6.execute("INSERT INTO alembic_version VALUES ('006_sync_tracking');")
    c6.execute("CREATE TABLE sync_sequence_counters (source_device_id TEXT PRIMARY KEY, last_sequence INTEGER);")
    c6.commit()
    c6.close()
    dev_id_006 = get_or_create_device_id(data_dir=tmp_path / "data_006", db_path=db_006)
    assert len(dev_id_006) == 36

    # R7-05b: banco na revisão 007 com sync_generations e sync_pairings vazias mas faltando outra tabela v0.9 -> bloqueado
    db_007_partial = tmp_path / "partial_007.db"
    c7 = sqlite3.connect(str(db_007_partial))
    c7.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL);")
    c7.execute("INSERT INTO alembic_version VALUES ('007_sync_v09_foundation');")
    c7.execute("CREATE TABLE sync_generations (generation_id TEXT PRIMARY KEY);")
    c7.execute("CREATE TABLE sync_pairings (pairing_id TEXT PRIMARY KEY);")
    c7.commit()
    c7.close()
    with pytest.raises(SyncCausalError, match="DEVICE_ID_RECOVERY_REQUIRED"):
        get_or_create_device_id(data_dir=tmp_path / "data_007_partial", db_path=db_007_partial)


def test_r8_01_backup_and_restore_share_2gib_archive_limit(
    backup_service,
    member_repo,
    tmp_path: Path,
    monkeypatch,
):
    """Codex R8-01 / Claude R8-01: criação e restauração compartilham o mesmo teto de 2 GiB."""
    from coopera.application.backup_service import BackupService
    from coopera.application.restore_coordinator import RestoreCoordinator
    from coopera.domain.backup_exceptions import InvalidBackupArchiveError
    from coopera.domain.entities import Member
    from coopera.infrastructure.backup.archive import MAX_UNCOMPRESSED_BYTES

    assert RestoreCoordinator.MAX_BACKUP_ARCHIVE_BYTES == MAX_UNCOMPRESSED_BYTES
    assert BackupService.MAX_BACKUP_ARCHIVE_BYTES == MAX_UNCOMPRESSED_BYTES
    assert RestoreCoordinator.MAX_BACKUP_ARCHIVE_BYTES == 2 * 1024 * 1024 * 1024

    _as_role(UserRole.ADMINISTRADOR)
    member_repo.add(Member(name="Produtor R8 Limite", community="Santarém"))
    out_dir = tmp_path / "r8_bkp_out"
    out_dir.mkdir()
    monkeypatch.setattr(BackupService, "MAX_BACKUP_ARCHIVE_BYTES", 128)
    with pytest.raises(InvalidBackupArchiveError, match="limite máximo suportado"):
        backup_service.create_backup(destination_dir=out_dir)
    assert list(out_dir.glob("*.coopera-backup")) == []


@pytest.mark.parametrize("busy", [False, True])
def test_r8_02_and_r8_03_maintenance_isolation_and_suspended_origin_discard(
    db_session,
    monkeypatch,
    busy,
):
    """Codex R8-02/R8-03 / Claude R8-02: manutenção isolada na retomada e descarte sem erro em origem SUSPENDED."""
    import hashlib
    import os
    import sqlite3
    import uuid
    from datetime import UTC, datetime

    from PySide6.QtWidgets import QApplication
    from sqlalchemy import select
    from sqlalchemy.exc import OperationalError

    from coopera.application.sync.activation_service import SyncActivationService
    from coopera.application.sync.contracts import (
        SyncBatchV1,
        SyncEventV1,
        compute_event_fingerprint_v1,
        jcs_canonical_bytes,
    )
    from coopera.application.sync.inbox_service import SyncInboxService
    from coopera.application.sync.management_service import SyncManagementService
    from coopera.application.sync.projections import project_sync_payload
    from coopera.application.sync.reconciliation_service import SyncReconciliationService
    from coopera.domain.backup_exceptions import DatabaseUnderMaintenanceError
    from coopera.domain.value_objects import (
        SyncInboxStatus,
        SyncOperation,
        SyncOriginStreamStatus,
    )
    from coopera.infrastructure.database.models import SyncInboxEventModel, SyncOriginStateModel
    from coopera.presentation.views.sync_view import SyncView

    _as_role(UserRole.ADMINISTRADOR)
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    now = datetime.now(UTC)

    def _ev(origin: str, seq: int, etype: str, eid: str, raw: dict) -> SyncEventV1:
        ev_id = str(uuid.uuid4())
        proj = project_sync_payload(etype, raw)
        sh = hashlib.sha256(jcs_canonical_bytes(proj)).hexdigest()
        fp = compute_event_fingerprint_v1(
            event_id=ev_id,
            protocol_version=1,
            sync_generation_id=gen_id,
            origin_device_id=origin,
            sequence=seq,
            entity_type=etype,
            entity_id=eid,
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            base_state_hash=None,
            new_state_hash=sh,
            payload=proj,
            created_at_utc=now,
            resolution_metadata_json=None,
        )
        return SyncEventV1(
            event_id=ev_id,
            protocol_version=1,
            sync_generation_id=gen_id,
            origin_device_id=origin,
            sequence=seq,
            entity_type=etype,
            entity_id=eid,
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            base_state_hash=None,
            new_state_hash=sh,
            payload=proj,
            event_fingerprint=fp,
            created_at_utc=now,
        )

    # Origem ativa pendente para testar isolamento de DatabaseUnderMaintenanceError na retomada (R8-02)
    m_rec_id = str(uuid.uuid4())
    ev_maint = _ev(
        "origin-r8-maint",
        1,
        "ProductionRecord",
        m_rec_id,
        {
            "id": m_rec_id,
            "member_id": str(uuid.uuid4()),
            "product_id": str(uuid.uuid4()),
            "production_date": "2026-11-29",
            "quantity": "1.000",
            "unit": "kg",
            "unit_price": "10.00",
            "total_value": "10.00",
        },
    )
    SyncInboxService(db_session).ingest_batch(
        SyncBatchV1(
            protocol_version=1,
            schema_version=config.schema_version,
            app_version=config.version,
            batch_id=str(uuid.uuid4()),
            sync_generation_id=gen_id,
            sender_device_id="origin-r8-maint",
            origin_device_id="origin-r8-maint",
            created_at_utc=now,
            first_sequence=1,
            last_sequence=1,
            events_count=1,
            events=(ev_maint,),
        )
    )
    recon = SyncReconciliationService(db_session)
    recon.reconcile_origin_stream("origin-r8-maint")

    def _raise_maintenance(_origin_id: str):
        if busy:
            error = sqlite3.OperationalError("database is locked")
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise OperationalError("BEGIN IMMEDIATE", (), error)
        raise DatabaseUnderMaintenanceError("Banco sob manutenção concorrente simulada.")

    monkeypatch.setattr(recon, "reconcile_origin_stream", _raise_maintenance)
    deferred_summaries = recon.reconcile_pending_origins()
    assert len(deferred_summaries) == 1
    assert deferred_summaries[0].origin_device_id == "origin-r8-maint"
    assert deferred_summaries[0].resumed is False
    expected = "ocupado" if busy else "manutenção"
    assert expected in (deferred_summaries[0].resume_deferred_reason or "").lower()

    # R8-03: Descarte de evento pendente em origem SUSPENDED grava descarte, atualiza UI e não gera erro
    s_rec_id = str(uuid.uuid4())
    ev_susp = _ev(
        "origin-r8-susp",
        1,
        "ProductionRecord",
        s_rec_id,
        {
            "id": s_rec_id,
            "member_id": str(uuid.uuid4()),
            "product_id": str(uuid.uuid4()),
            "production_date": "2026-11-29",
            "quantity": "2.000",
            "unit": "kg",
            "unit_price": "10.00",
            "total_value": "20.00",
        },
    )
    SyncInboxService(db_session).ingest_batch(
        SyncBatchV1(
            protocol_version=1,
            schema_version=config.schema_version,
            app_version=config.version,
            batch_id=str(uuid.uuid4()),
            sync_generation_id=gen_id,
            sender_device_id="origin-r8-susp",
            origin_device_id="origin-r8-susp",
            created_at_utc=now,
            first_sequence=1,
            last_sequence=1,
            events_count=1,
            events=(ev_susp,),
        )
    )
    recon_real = SyncReconciliationService(db_session)
    recon_real.reconcile_origin_stream("origin-r8-susp")
    susp_state = db_session.execute(
        select(SyncOriginStateModel).where(SyncOriginStateModel.origin_device_id == "origin-r8-susp")
    ).scalar_one()
    susp_state.status = SyncOriginStreamStatus.SUSPENDED.value
    db_session.commit()

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    _app = QApplication.instance() or QApplication(sys.argv)
    mgmt = SyncManagementService(session=db_session, keystore=FakeSecureChannelKeyStore())
    view = SyncView(mgmt)
    try:
        view.refresh()
        target_row = next(i for i, p in enumerate(view._pending_events) if p.event_id == ev_susp.event_id)
        view.table_pending.selectRow(target_row)
        assert view.reject_selected_pending("Origem suspensa com FK irrecuperável", confirm=False) is True
        assert view._last_pending_reject_summary.resumed is False
        assert "SUSPENDED" in (view._last_pending_reject_summary.resume_deferred_reason or "")
        assert all(p.event_id != ev_susp.event_id for p in view._pending_events)
        row_susp = db_session.execute(
            select(SyncInboxEventModel).where(SyncInboxEventModel.event_id == ev_susp.event_id)
        ).scalar_one()
        assert row_susp.status == SyncInboxStatus.REJECTED.value
        assert row_susp.rejection_code == "DEPENDENCY_UNRESOLVABLE"
    finally:
        view.close()


def test_r8_04_pcre2_attribution_and_exemption_in_third_party_licenses():
    """Codex R8-04: atribuição dedicada de PCRE2 com titulares e exceção de biblioteca binária."""
    repo_root = Path(__file__).resolve().parents[2]
    third_party = (repo_root / "LICENSES" / "THIRD_PARTY.txt").read_text(encoding="utf-8")
    assert "[PCRE2 — BSD-3-Clause License with Binary Library-Like Package Exemption]" in third_party
    assert "University of Cambridge" in third_party
    assert "Zoltán Herczeg" in third_party
    assert "EXEMPTION FOR" in third_party and "BINARY LIBRARY-LIKE PACKAGES" in third_party
    assert "https://doc.qt.io/qt-6.11/qtcore-attribution-pcre2.html" in third_party
    assert "[Double-Conversion — BSD-3-Clause License]" in third_party
