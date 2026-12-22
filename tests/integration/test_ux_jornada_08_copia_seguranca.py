# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Simulação de UX — Jornada 08: Cópia de segurança e restauração (Inc 196).

Percorre o caminho feliz completo (criação de backup, inspeção real do pacote
.coopera-backup, saúde do backup no Painel Inicial e na tela de Cópias de
Segurança, restauração em base sintética temporária, verificação dos dados,
cópia de emergência, auditoria e invalidação da sessão), desvios realistas
(backup sem administrador ativo, cancelamento de diálogos, cópia externa sem
assinatura local com senha errada e correta, arquivos corrompidos, perfis
restritos) e registra os atritos reproduzidos na simulação.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import zipfile
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QFileDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
)

from coopera.application.backup_service import BackupService  # noqa: E402
from coopera.application.bootstrap import build_application_services  # noqa: E402
from coopera.application.dtos import (  # noqa: E402
    BuyerCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    ProductionRecordCreateDTO,
    RestoreAccountsDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    UserCreateDTO,
    UserDTO,
)
from coopera.application.restore_coordinator import RestoreCoordinator  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.config import config  # noqa: E402
from coopera.domain.backup_exceptions import (  # noqa: E402
    InvalidBackupArchiveError,
    RestoreFailedError,
)
from coopera.domain.exceptions import InvalidCredentialsError, PermissionDeniedError  # noqa: E402
from coopera.domain.value_objects import (  # noqa: E402
    AuditAction,
    BuyerType,
    MovementType,
    UserRole,
)
from coopera.infrastructure.backup.validator import BackupValidator  # noqa: E402
from coopera.infrastructure.repositories.audit_repo import AuditRepository  # noqa: E402
from coopera.infrastructure.repositories.member_repo import MemberRepository  # noqa: E402
from coopera.presentation.dialogs.confirm_restore_dialog import ConfirmRestoreDialog  # noqa: E402
from coopera.presentation.main_window import MainWindow  # noqa: E402
from coopera.presentation.views.backup_view import BackupView  # noqa: E402
from coopera.presentation.views.dashboard_view import DashboardView  # noqa: E402

_BR_DATETIME_RE = re.compile(r"\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}")


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def _cleanup_widget(widget) -> None:
    if widget is not None:
        worker = getattr(widget, "worker", None)
        if worker is not None and worker.isRunning():
            worker.wait(5000)
        widget.close()
        widget.deleteLater()
        _qapp().processEvents()


def _wait_worker(view: BackupView, timeout_ms: int = 8000) -> None:
    """Aguarda a thread de trabalho da BackupView concluir e drena eventos Qt."""
    app = _qapp()
    worker = view.worker
    if worker is not None and worker.isRunning():
        assert worker.wait(timeout_ms), "Worker de backup/restauração não concluiu no tempo esperado."
    for _ in range(10):
        app.processEvents()


def _seed_real_admin_and_operational_data(svcs, admin_password: str) -> dict:
    """Popula base sintética com administrador real, cooperado, produto, entrega e venda."""
    svcs.auth_service.bootstrap_first_admin(
        full_name="Administrador Piloto",
        username="admin.j8",
        password=admin_password,
    )
    svcs.auth_service.login(username="admin.j8", password=admin_password)

    with SessionContext.system_scope():
        svcs.user_service.create_user(
            UserCreateDTO(
                username="tecnico.j8",
                full_name="Técnico de Campo",
                password=f"Tec-{admin_password}",
                role=UserRole.TECNICO,
            )
        )
    svcs.auth_service.login(username="admin.j8", password=admin_password)

    member = svcs.member_service.create_member(
        MemberCreateDTO(
            name="Raimunda Costa",
            community="Vila Boa Vista",
        )
    )
    product = svcs.product_service.create_product(
        ProductCreateDTO(
            name="Açaí Nativo",
            category="Fruto",
            default_unit="kg",
        )
    )
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            member_id=member.id,
            product_id=product.id,
            production_date=date.today(),
            quantity=Decimal("8.000"),
            unit="kg",
            unit_price=Decimal("12.00"),
            total_value=Decimal("96.00"),
        )
    )
    svcs.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=product.id,
            movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
            quantity=Decimal("8.000"),
            unit="kg",
            movement_date=date.today(),
            notes="Entrada inicial sintética para simulação da Jornada 08",
        )
    )
    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(
            name="Mercado Regional do Rio",
            buyer_type=BuyerType.MERCADO,
        )
    )
    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date.today(),
            items=[
                SaleItemCreateDTO(
                    product_id=product.id,
                    quantity=Decimal("2.000"),
                    unit="kg",
                    unit_price=Decimal("18.00"),
                )
            ],
        )
    )
    return {
        "member": member,
        "product": product,
        "buyer": buyer,
        "sale": sale,
    }


def _set_admins_active(db_path: Path, active: bool) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "UPDATE users SET is_active = ? WHERE role = ?",
            (1 if active else 0, UserRole.ADMINISTRADOR.value),
        )
        conn.commit()


def _make_user(role: UserRole, username: str) -> UserDTO:
    return UserDTO(
        id=f"u-j8-{role.value.lower()}",
        username=username,
        full_name=f"Operador {role.value}",
        role=role,
        is_active=True,
    )


# ---------------------------------------------------------------------------
# 1. Caminho feliz completo + inspeção real do artefato .coopera-backup
# ---------------------------------------------------------------------------


def test_j8_caminho_feliz_criar_inspecionar_saude_e_restaurar_em_base_temporaria(
    test_engine,
    temp_db_path,
    tmp_path,
    monkeypatch,
):
    """Caminho feliz: painel alerta -> cria backup -> inspeciona ZIP -> restaura -> valida tudo."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(RestoreCoordinator, "verify_backup_origin", staticmethod(lambda _m: True))

    admin_pw = "AdmJ8-CaminhoFeliz-2026!"
    svcs = build_application_services()
    seeded = _seed_real_admin_and_operational_data(svcs, admin_pw)

    infos: list[tuple[str, str]] = []
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, title, text, *a, **k: infos.append((title, text)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, title, text, *a, **k: errors.append((title, text)) or QMessageBox.StandardButton.Ok),
    )

    dash = DashboardView(svcs.dashboard_service)
    bkp_view = BackupView(svcs.backup_service, svcs.restore_coordinator)
    try:
        # 1) Painel Inicial acusa falta de backup e mostra "Backup Rápido"
        dash.show()
        dash.refresh()
        _qapp().processEvents()
        assert dash.alerts_box.isVisible()
        assert dash.btn_quick_backup.isVisible()
        assert "Backup:" in dash.alerts_label.toolTip()

        # 2) Tela de Cópias de Segurança mostra "nenhuma cópia" e cria cópia na pasta padrão
        bkp_view.show()
        bkp_view.refresh()
        _qapp().processEvents()
        assert "nenhuma cópia" in bkp_view.backup_health_label.text().lower()
        assert bkp_view.table.rowCount() == 0

        bkp_view.btn_create_local.click()
        _wait_worker(bkp_view)

        assert not errors, f"Erro inesperado ao criar backup: {errors}"
        assert len(infos) == 1
        assert bkp_view.table.rowCount() == 1
        assert "em dia" in bkp_view.backup_health_label.text().lower()

        # 3) Inspeção real do arquivo .coopera-backup gerado no disco
        backup_files = list(config.backups_dir.glob("*.coopera-backup"))
        assert len(backup_files) == 1
        archive_path = backup_files[0]
        assert archive_path.stat().st_size > 0

        with zipfile.ZipFile(archive_path, "r") as zf:
            names = set(zf.namelist())
            assert {"metadata.json", "database.sqlite"} <= names
            meta = json.loads(zf.read("metadata.json").decode("utf-8"))
            extracted_db = tmp_path / "inspected_db.sqlite"
            extracted_db.write_bytes(zf.read("database.sqlite"))

        assert BackupValidator.calculate_sha256(extracted_db) == meta["database"]["sha256"]
        assert meta["database"]["counts"]["members"] == 1
        assert meta["database"]["counts"]["production_records"] == 1
        assert meta["database"]["counts"]["sales"] == 1
        with closing(sqlite3.connect(extracted_db)) as conn:
            assert conn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"

        # 4) Painel Inicial agora oculta o alerta de backup e o botão "Backup Rápido"
        dash.refresh()
        _qapp().processEvents()
        assert not dash.btn_quick_backup.isVisible()
        assert "Backup:" not in dash.alerts_label.toolTip()

        # 5) Modifica a base sintética após o backup (adiciona cooperado intruso)
        intruder = svcs.member_service.create_member(
            MemberCreateDTO(name="Cooperado Pós-Backup", community="Comunidade Extra")
        )
        assert svcs.member_service.get_member(intruder.id) is not None

        # 6) Restaura pela BackupView usando ConfirmRestoreDialog real (preenchido via monkeypatch no exec)
        restore_signals: list[bool] = []
        bkp_view.restore_completed.connect(lambda: restore_signals.append(True))

        def _accept_real_confirm_dialog(dlg: ConfirmRestoreDialog) -> int:
            assert not dlg.btn_restore.isEnabled()
            dlg.input_confirm.setText("RESTAURAR")
            assert dlg.btn_restore.isEnabled()
            return ConfirmRestoreDialog.DialogCode.Accepted

        monkeypatch.setattr(ConfirmRestoreDialog, "exec", _accept_real_confirm_dialog)

        # Fecha sessão aberta do serviço antes da troca atômica do arquivo temporário
        svcs.member_service.member_repo.session.close()
        btn_rst = bkp_view.table.cellWidget(0, 5)
        assert isinstance(btn_rst, QPushButton)
        btn_rst.click()
        _wait_worker(bkp_view)

        assert not errors, f"Erro inesperado ao restaurar: {errors}"
        assert restore_signals == [True]
        assert SessionContext.is_authenticated() is False

        # 7) Confirma reversão fiel dos dados, safety snapshot e trilha de auditoria
        fresh_members = MemberRepository()
        assert fresh_members.get_by_id(seeded["member"].id) is not None
        assert fresh_members.get_by_id(intruder.id) is None

        recovery_dir = temp_db_path.parent / "recovery"
        assert list(recovery_dir.glob("coopera_pre_restore_*.db"))

        audit_logs = AuditRepository().list_recent(limit=20)
        actions = {log.action for log in audit_logs}
        assert AuditAction.BACKUP_RESTORED in actions
    finally:
        _cleanup_widget(bkp_view)
        _cleanup_widget(dash)


# ---------------------------------------------------------------------------
# 2. Desvio obrigatório: backup sem administrador ativo
# ---------------------------------------------------------------------------


def test_j8_desvio_backup_sem_administrador_ativo_e_recusado_preservando_base(
    test_engine,
    temp_db_path,
    backup_service,
    restore_coordinator,
    tmp_path,
    monkeypatch,
):
    """Backup sem Administrador ativo é recusado já na inspeção sem tocar na base."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(RestoreCoordinator, "verify_backup_origin", staticmethod(lambda _m: True))

    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, "AdmJ8-SemAdmin-2026!")

    # Gera backup sintético com o único administrador desativado (1 técnico ainda ativo)
    _set_admins_active(temp_db_path, False)
    with SessionContext.system_scope():
        bad_backup = Path(backup_service.create_backup(destination_dir=tmp_path / "ext").file_path)
    _set_admins_active(temp_db_path, True)

    with closing(sqlite3.connect(temp_db_path)) as conn:
        users_before = conn.execute("SELECT id, role, is_active FROM users ORDER BY id").fetchall()

    # Serviço recusa na inspeção e na restauração
    with pytest.raises(InvalidBackupArchiveError, match="nenhum Administrador ativo"):
        restore_coordinator.inspect_restore_candidate(bad_backup)
    with pytest.raises(InvalidBackupArchiveError, match="Nada foi restaurado"):
        restore_coordinator.restore_backup(bad_backup)

    # Interface recusa antes de abrir ConfirmRestoreDialog
    dialog_opened = False
    monkeypatch.setattr(
        ConfirmRestoreDialog,
        "exec",
        lambda _self: (_ for _ in ()).throw(AssertionError("ConfirmRestoreDialog não deve abrir")),
    )
    boxes: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, t, m, *a, **k: boxes.append(("warning", t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, t, m, *a, **k: boxes.append(("critical", t, m)) or QMessageBox.StandardButton.Ok),
    )

    view = BackupView(backup_service, restore_coordinator)
    try:
        view._prompt_and_restore(bad_backup)
        assert not dialog_opened
        assert len(boxes) == 1
        assert "nenhum administrador ativo" in boxes[0][2].lower()
        assert "nada foi restaurado" in boxes[0][2].lower()
    finally:
        _cleanup_widget(view)

    # Base ativa permanece rigorosamente intacta
    with closing(sqlite3.connect(temp_db_path)) as conn:
        users_after = conn.execute("SELECT id, role, is_active FROM users ORDER BY id").fetchall()
    assert users_after == users_before


# ---------------------------------------------------------------------------
# 3. Desvios realistas: cancelamento de diálogos + cópia externa + senha
# ---------------------------------------------------------------------------


def test_j8_desvio_cancelar_dialogos_e_copia_externa_com_senha(
    test_engine,
    temp_db_path,
    backup_service,
    restore_coordinator,
    tmp_path,
    monkeypatch,
):
    """Cancelar QFileDialog não falha; cópia externa exige ciência + senha conferida no serviço."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))

    admin_pw = "AdmJ8-Externa-2026!"
    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, admin_pw)

    alerts: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, t, m, *a, **k: alerts.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, t, m, *a, **k: alerts.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("", "")))

    view = BackupView(backup_service, restore_coordinator)
    try:
        view.btn_create_custom.click()
        view.btn_select_restore.click()
        _qapp().processEvents()
        assert not alerts
        assert view.worker is None
    finally:
        _cleanup_widget(view)

    # Cria backup e simula origem externa (sem assinatura local válida)
    ext_backup = Path(backup_service.create_backup(destination_dir=tmp_path / "pendrive").file_path)
    monkeypatch.setattr(RestoreCoordinator, "verify_backup_origin", staticmethod(lambda _m: False))

    candidate = restore_coordinator.inspect_restore_candidate(ext_backup)
    dlg = ConfirmRestoreDialog(
        candidate.metadata,
        ext_backup.name,
        origin_verified=False,
        accounts=candidate.accounts,
    )
    try:
        assert dlg.lbl_accounts is not None
        assert "na cópia: 2 ativos, 1 administrador" in dlg.lbl_accounts.text()
        assert "na base atual: 2 ativos, 1 administrador" in dlg.lbl_accounts.text()
        assert dlg.input_password is not None
        assert dlg.input_password.echoMode() == QLineEdit.EchoMode.Password
        assert dlg.chk_show_password is not None
        assert not dlg.chk_show_password.isChecked()

        dlg.input_confirm.setText("RESTAURAR")
        assert not dlg.btn_restore.isEnabled()
        dlg.chk_allow_unverified.setChecked(True)
        assert not dlg.btn_restore.isEnabled()
        dlg.input_password.setText("senha-errada-j8")
        assert dlg.btn_restore.isEnabled()
    finally:
        _cleanup_widget(dlg)

    # Senha errada é recusada pelo serviço antes de tocar na base
    with pytest.raises(InvalidCredentialsError, match="senha"):
        restore_coordinator.restore_backup(
            ext_backup,
            allow_unverified_origin=True,
            operator_password="senha-errada-j8",
        )

    # Senha correta conclui a restauração na base temporária
    svcs.member_service.member_repo.session.close()
    res = restore_coordinator.restore_backup(
        ext_backup,
        allow_unverified_origin=True,
        operator_password=admin_pw,
    )
    assert res.success is True


# ---------------------------------------------------------------------------
# 4. Atrito J8-01: Datas em formato ISO em vez de padrão brasileiro dd/MM/yyyy
# ---------------------------------------------------------------------------


def test_j8_01_datas_no_padrao_brasileiro_na_tabela_dialogo_e_pos_restauracao(
    test_engine,
    backup_service,
    restore_coordinator,
    tmp_path,
    monkeypatch,
):
    """J8-01: datas visíveis na tabela, no diálogo de restauração e no retorno devem ser dd/MM/yyyy."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(RestoreCoordinator, "verify_backup_origin", staticmethod(lambda _m: True))

    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, "AdmJ8-Datas-2026!")
    bkp = backup_service.create_backup(destination_dir=config.backups_dir)

    today_br = date.today().strftime("%d/%m/%Y")
    today_iso = date.today().strftime("%Y-%m-%d")

    view = BackupView(backup_service, restore_coordinator)
    try:
        view.refresh()
        _qapp().processEvents()
        table_date = view.table.item(0, 1).text()
        assert today_br in table_date and today_iso not in table_date and _BR_DATETIME_RE.fullmatch(table_date), (
            f"J8-01: coluna 'Data de Criação' na BackupView deve ser dd/MM/yyyy HH:mm:ss ({table_date!r})."
        )
    finally:
        _cleanup_widget(view)

    candidate = restore_coordinator.inspect_restore_candidate(bkp.file_path)
    dlg = ConfirmRestoreDialog(candidate.metadata, bkp.file_name, origin_verified=True, accounts=candidate.accounts)
    try:
        meta_table = dlg.findChild(QTableWidget)
        dialog_date = meta_table.item(1, 1).text()
        assert today_br in dialog_date and today_iso not in dialog_date and _BR_DATETIME_RE.fullmatch(dialog_date), (
            f"J8-01: 'Data da Cópia' no ConfirmRestoreDialog deve ser dd/MM/yyyy HH:mm:ss ({dialog_date!r})."
        )
    finally:
        _cleanup_widget(dlg)

    svcs.member_service.member_repo.session.close()
    res = restore_coordinator.restore_backup(bkp.file_path)
    assert today_br in res.backup_date and today_iso not in res.backup_date and _BR_DATETIME_RE.fullmatch(res.backup_date), (
        f"J8-01: RestoreResultDTO.backup_date deve ser dd/MM/yyyy HH:mm:ss ({res.backup_date!r})."
    )


# ---------------------------------------------------------------------------
# 5. Atrito J8-02: Concordância singular/plural, terminologia e estado vazio
# ---------------------------------------------------------------------------


def test_j8_02_concordancia_singular_plural_terminologia_e_estado_vazio(
    test_engine,
    backup_service,
    restore_coordinator,
    tmp_path,
    monkeypatch,
):
    """J8-02: singular/plural corretos, vendas não chamadas de contratos e estado vazio na tabela."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))

    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, "AdmJ8-Plural-2026!")

    view = BackupView(backup_service, restore_coordinator)
    try:
        # Pasta padrão vazia -> deve haver indicação/rodapé de contagem
        view.refresh()
        _qapp().processEvents()
        has_footer_or_empty = hasattr(view, "footer_label") or hasattr(view, "empty_label")
        assert has_footer_or_empty, (
            "J8-02: BackupView sem cópias exibe tabela totalmente em branco, sem rodapé de contagem nem estado vazio."
        )

        # Com 1 cooperado, 1 entrega e 1 venda
        bkp = backup_service.create_backup(destination_dir=config.backups_dir)
        view.refresh()
        _qapp().processEvents()
        members_cell = view.table.item(0, 3).text()
        prods_cell = view.table.item(0, 4).text()
        assert "1 produtores" not in members_cell and "1 lotes" not in prods_cell, (
            f"J8-02: erro de concordância singular/plural na tabela da BackupView: "
            f"{members_cell!r} / {prods_cell!r}."
        )
    finally:
        _cleanup_widget(view)

    candidate = restore_coordinator.inspect_restore_candidate(bkp.file_path)
    dlg = ConfirmRestoreDialog(candidate.metadata, bkp.file_name, origin_verified=True, accounts=candidate.accounts)
    try:
        meta_table = dlg.findChild(QTableWidget)
        coop_val = meta_table.item(4, 1).text()
        prod_sales_val = meta_table.item(5, 1).text()
        assert "1 cadastros" not in coop_val, f"J8-02: singular incorreto em cooperados: {coop_val!r}."
        assert "1 entregas" not in prod_sales_val, f"J8-02: singular incorreto em entregas: {prod_sales_val!r}."
        assert "contratos" not in prod_sales_val.lower(), (
            f"J8-02: vendas são chamadas de 'contratos' no ConfirmRestoreDialog: {prod_sales_val!r}."
        )
    finally:
        _cleanup_widget(dlg)


# ---------------------------------------------------------------------------
# 6. Atrito J8-03: RBAC resiliente, set_action_state, acessibilidade e bloqueio
# ---------------------------------------------------------------------------


def test_j8_03_rbac_set_action_state_acessibilidade_e_bloqueio_tabela(
    test_engine,
    backup_service,
    restore_coordinator,
    tmp_path,
    monkeypatch,
):
    """J8-03: perfis restritos não quebram BackupView, botões têm accessibleName e tabela trava em execução."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))

    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, "AdmJ8-Rbac-2026!")
    backup_service.create_backup(destination_dir=config.backups_dir)

    # Serviços recusam todos os perfis não-administradores
    for role in (UserRole.GESTOR, UserRole.FINANCEIRO, UserRole.TECNICO, UserRole.CONSULTA):
        with SessionContext.scope_user(_make_user(role, f"user.{role.value.lower()}")):
            with pytest.raises(PermissionDeniedError):
                backup_service.create_backup(destination_dir=tmp_path / "negado")
            with pytest.raises(PermissionDeniedError):
                backup_service.list_available_backups()
            with pytest.raises(PermissionDeniedError):
                restore_coordinator.inspect_restore_candidate(tmp_path / "x.coopera-backup")

    # DashboardView não mostra alerta de backup nem botão para CONSULTA
    dash = DashboardView(svcs.dashboard_service)
    try:
        with SessionContext.scope_user(_make_user(UserRole.CONSULTA, "consulta.j8")):
            dash.show()
            dash.refresh()
            _qapp().processEvents()
            assert not dash.btn_quick_backup.isVisible()
            assert "Backup:" not in dash.alerts_label.toolTip()
    finally:
        _cleanup_widget(dash)

    view = BackupView(backup_service, restore_coordinator)
    try:
        # Acessibilidade nos botões principais
        for attr in ("btn_create_local", "btn_create_custom", "btn_quick_backup", "btn_select_restore"):
            btn = getattr(view, attr)
            assert btn.accessibleName().strip(), (
                f"J8-03: botão BackupView.{attr} não possui accessibleName configurado."
            )

        # Durante operação em andamento, botões 'Restaurar' da tabela também devem ficar desabilitados
        view.refresh()
        _qapp().processEvents()
        row_btn = view.table.cellWidget(0, 5)
        assert isinstance(row_btn, QPushButton)
        view._set_buttons_enabled(False)
        assert not row_btn.isEnabled(), (
            "J8-03: botão 'Restaurar' na linha da tabela continua habilitado durante operação em andamento."
        )
        view._set_buttons_enabled(True)

        # Perfil restrito (CONSULTA) não pode explodir em refresh() e deve ver ações desabilitadas com explicação
        with SessionContext.scope_user(_make_user(UserRole.CONSULTA, "consulta.j8")):
            try:
                view.refresh()
            except PermissionDeniedError as exc:
                pytest.fail(
                    f"J8-03: BackupView.refresh() levantou PermissionDeniedError sem tratamento para CONSULTA: {exc}"
                )
            assert not view.btn_create_local.isEnabled()
            assert view.btn_create_local.toolTip().strip()
            assert not view.btn_select_restore.isEnabled()
            assert view.btn_select_restore.toolTip().strip()
    finally:
        _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 7. Atrito J8-04: warning vs critical e ausência de jargão técnico / "COOPERA"
# ---------------------------------------------------------------------------


def test_j8_04_erros_esperados_usam_warning_e_sem_jargao_tecnico_ou_coopera(
    test_engine,
    temp_db_path,
    backup_service,
    restore_coordinator,
    tmp_path,
    monkeypatch,
):
    """J8-04: erros esperados de domínio usam warning e textos visíveis evitam jargão técnico/inglês."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))

    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, "AdmJ8-Jargao-2026!")

    # 1) Arquivo não-ZIP corrompido
    not_zip = tmp_path / "corrompido.coopera-backup"
    not_zip.write_text("isto nao e um zip", encoding="utf-8")

    # 2) ZIP com estrutura inesperada
    bad_zip = tmp_path / "estrutura_errada.coopera-backup"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("outro.txt", "conteudo")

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

    view = BackupView(backup_service, restore_coordinator)
    try:
        view._prompt_and_restore(not_zip)
        view._prompt_and_restore(bad_zip)
        assert len(warnings) == 2 and not criticals, (
            f"J8-04: erros esperados de arquivo inválido abriram QMessageBox.critical "
            f"(warnings={len(warnings)}, criticals={len(criticals)})."
        )
        all_msgs = " ".join(m for _, m in warnings + criticals)
        assert "File is not a zip file" not in all_msgs, (
            f"J8-04: mensagem de erro expõe texto em inglês do zipfile: {all_msgs!r}"
        )
        assert "{" not in all_msgs, (
            f"J8-04: mensagem de erro expõe conjunto Python cru: {all_msgs!r}"
        )
    finally:
        _cleanup_widget(view)

    # ConfirmRestoreDialog sem jargão criptográfico/inglês ("HMAC-DPAPI", "Schema:")
    valid_bkp = backup_service.create_backup(destination_dir=config.backups_dir)
    cand = restore_coordinator.inspect_restore_candidate(valid_bkp.file_path)
    dlg = ConfirmRestoreDialog(cand.metadata, valid_bkp.file_name, origin_verified=True, accounts=cand.accounts)
    try:
        meta_table = dlg.findChild(QTableWidget)
        table_texts = " | ".join(
            f"{meta_table.item(r, 0).text()}: {meta_table.item(r, 1).text()}"
            for r in range(meta_table.rowCount())
        )
        assert "HMAC-DPAPI" not in table_texts and "Schema" not in table_texts, (
            f"J8-04: ConfirmRestoreDialog expõe jargão técnico/inglês ao produtor: {table_texts!r}"
        )
    finally:
        _cleanup_widget(dlg)


# ---------------------------------------------------------------------------
# 8. Atrito J8-05: Proteção contra Enter acidental e explicação no ConfirmRestoreDialog
# ---------------------------------------------------------------------------


def test_j8_05_confirm_restore_protecao_enter_e_explicacao_botao_desabilitado(tmp_path):
    """J8-05: btn_restore deve desativar default/autoDefault e explicar por que está desabilitado."""
    _qapp()
    accounts = RestoreAccountsDTO(
        backup_active_users=2,
        backup_active_admins=1,
        current_active_users=2,
        current_active_admins=1,
    )
    meta = {
        "created_at_local": "2026-12-15 09:00:00",
        "app_version": "0.9.4",
        "schema_version": "020_cooperative_state_and_pairing_method",
        "cooperative": {"trade_name": "Cooperativa Tapajós"},
        "database": {"counts": {"members": 2, "production_records": 3, "sales": 2}},
    }

    dlg = ConfirmRestoreDialog(meta, "copia.coopera-backup", origin_verified=False, accounts=accounts)
    try:
        assert not dlg.btn_restore.autoDefault() and not dlg.btn_restore.isDefault(), (
            "J8-05: botão destrutivo 'Substituir e Restaurar Dados' está com autoDefault=True "
            "(risco de confirmação acidental ao pressionar Enter)."
        )
        assert not dlg.btn_cancel.autoDefault() and not dlg.btn_cancel.isDefault()
        assert dlg.btn_restore.toolTip().strip(), (
            "J8-05: botão 'Substituir e Restaurar Dados' desabilitado não explica o motivo (set_action_state)."
        )
        assert "outra instalação" in dlg.btn_restore.toolTip().lower()
        # Decisão 1: aceita 'restaurar' sem distinção de caixa e com espaços nas pontas
        dlg.chk_allow_unverified.setChecked(True)
        dlg.input_password.setText("senha-ok-j8")
        dlg.input_confirm.setText("  restaurar  ")
        assert dlg.btn_restore.isEnabled()
        # Decisão 4: rótulo de cópia de outra instalação (sem sugerir que é inválida)
        meta_table = dlg.findChild(QTableWidget)
        assert "cópia de outra instalação" in meta_table.item(6, 1).text().lower()
    finally:
        _cleanup_widget(dlg)

    # Decisão 5: fallback seguro quando app_version estiver ausente
    meta_no_ver = dict(meta)
    meta_no_ver.pop("app_version", None)
    dlg_no_ver = ConfirmRestoreDialog(meta_no_ver, "copia.coopera-backup", origin_verified=True, accounts=accounts)
    try:
        meta_table = dlg_no_ver.findChild(QTableWidget)
        assert meta_table.item(3, 1).text() == "Versão não informada"
    finally:
        _cleanup_widget(dlg_no_ver)


# ---------------------------------------------------------------------------
# 9. Atrito J8-06: Saúde do backup conta arquivo corrompido como "em dia"
# ---------------------------------------------------------------------------


def test_j8_06_saude_do_backup_ignora_arquivo_corrompido(
    test_engine,
    backup_service,
    tmp_path,
    monkeypatch,
):
    """J8-06: arquivo .coopera-backup corrompido não pode marcar 'backup em dia'."""
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))
    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, "AdmJ8-Saude-2026!")

    corrupt_dir = tmp_path / "only_corrupt"
    corrupt_dir.mkdir()
    (corrupt_dir / "quebrado.coopera-backup").write_bytes(b"arquivo corrompido sem zip")

    listed = backup_service.list_available_backups(backup_dir=corrupt_dir)
    health = BackupService.inspect_backup_health(backup_dir=corrupt_dir)
    assert listed == []
    assert health.has_backup is False and health.is_stale is True, (
        "J8-06: inspect_backup_health() marcou 'backup em dia' (has_backup=True, is_stale=False) "
        "mesmo havendo apenas 1 arquivo .coopera-backup corrompido e 0 cópias válidas listadas."
    )
    assert health.invalid_backups_count == 1

    # Decisão 2: pasta padrão só com arquivos inválidos mantém alerta no Dashboard e exibe contagem no rodapé
    (config.backups_dir / "invalido_1.coopera-backup").write_bytes(b"lixo-1")
    dash = DashboardView(svcs.dashboard_service)
    bkp_view = BackupView(backup_service, svcs.restore_coordinator)
    try:
        dash.show()
        dash.refresh()
        bkp_view.refresh()
        _qapp().processEvents()
        assert dash.alerts_box.isVisible()
        assert dash.btn_quick_backup.isVisible()
        assert "1 arquivo inválido ignorado" in bkp_view.footer_label.text()

        (config.backups_dir / "invalido_2.coopera-backup").write_bytes(b"lixo-2")
        bkp_view.refresh()
        _qapp().processEvents()
        assert "2 arquivos inválidos ignorados" in bkp_view.footer_label.text()
    finally:
        _cleanup_widget(bkp_view)
        _cleanup_widget(dash)


# ---------------------------------------------------------------------------
# 10. Atrito J8-07: Listagem ordena por nome alfabético em vez de data recente
# ---------------------------------------------------------------------------


def test_j8_07_listagem_ordena_por_data_mais_recente_nao_por_prefixo(
    test_engine,
    backup_service,
    tmp_path,
    monkeypatch,
):
    """J8-07: backup automático mais recente deve aparecer acima de backup manual antigo."""
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))
    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, "AdmJ8-Ordem-2026!")

    order_dir = tmp_path / "order_dir"
    order_dir.mkdir()
    old_manual = backup_service.create_backup(
        destination_dir=order_dir,
        custom_filename="coopera_backup_20260101_080000.coopera-backup",
    )
    old_ts = (datetime.now(UTC) - timedelta(days=10)).timestamp()
    os.utime(old_manual.file_path, (old_ts, old_ts))

    recent_auto = backup_service.create_auto_backup_if_stale(destination_dir=order_dir)
    assert recent_auto is not None

    ordered = backup_service.list_available_backups(backup_dir=order_dir)
    assert len(ordered) == 2
    assert ordered[0].file_name == recent_auto.file_name, (
        f"J8-07: listagem ordenou por nome alfabético ({ordered[0].file_name!r} antes de "
        f"{recent_auto.file_name!r}) em vez de colocar a cópia mais recente no topo."
    )


# ---------------------------------------------------------------------------
# 11. Atrito J8-08: Barra de progresso travada em (0, 0) após restauração
# ---------------------------------------------------------------------------


def test_j8_08_barra_progresso_restaura_faixa_deterministica_pos_restore(
    test_engine,
    backup_service,
    restore_coordinator,
    tmp_path,
    monkeypatch,
):
    """J8-08: após restauração, progress_bar deve voltar para (0, 100) em vez de ficar presa em (0, 0)."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok),
    )

    view = BackupView(backup_service, restore_coordinator)
    try:
        view.progress_bar.setRange(0, 0)
        view._on_restore_error("Falha simulada")
        assert view.progress_bar.maximum() == 100, (
            f"J8-08: progress_bar ficou travada em modo indeterminado "
            f"({view.progress_bar.minimum()}, {view.progress_bar.maximum()}) após restauração."
        )

        # Próxima criação de backup real pela BackupView usa faixa determinada (0, 100)
        monkeypatch.setattr(
            QMessageBox,
            "information",
            staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok),
        )
        observed_ranges: list[tuple[int, int]] = []
        orig_progress = view._on_backup_progress

        def _spy_progress(remaining: int, total: int) -> None:
            observed_ranges.append((view.progress_bar.minimum(), view.progress_bar.maximum()))
            orig_progress(remaining, total)

        monkeypatch.setattr(view, "_on_backup_progress", _spy_progress)
        view.btn_create_local.click()
        assert (view.progress_bar.minimum(), view.progress_bar.maximum()) == (0, 100)
        _wait_worker(view)
        assert observed_ranges and all(rng == (0, 100) for rng in observed_ranges)
    finally:
        _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 12. Atrito J8-09: Dashboard exibe botão 'Backup Rápido' mas oculta o texto do aviso
# ---------------------------------------------------------------------------


def test_j8_09_dashboard_mantem_aviso_de_backup_visivel_quando_botao_aparece(
    test_engine,
    tmp_path,
    monkeypatch,
):
    """J8-09: quando btn_quick_backup está visível no Dashboard, o texto do alerta de Backup também deve aparecer."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))
    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, "AdmJ8-Dash-2026!")

    dash = DashboardView(svcs.dashboard_service)
    try:
        dash.show()
        dash.refresh()
        _qapp().processEvents()
        assert dash.btn_quick_backup.isVisible()
        assert "Backup:" in dash.alerts_label.text(), (
            "J8-09: DashboardView exibe o botão 'Backup Rápido' mas escondeu o texto do aviso de "
            f"Backup atrás de '+ N alertas adicionais': {dash.alerts_label.text()!r}"
        )
    finally:
        _cleanup_widget(dash)


# ---------------------------------------------------------------------------
# 13. J8-00 (MainWindow): restauração, rollback, falha de rollback e recusa prévia
# ---------------------------------------------------------------------------


def test_j8_00_mainwindow_reapresenta_login_uma_vez_em_restauracao_e_rollback(
    test_engine,
    temp_db_path,
    tmp_path,
    monkeypatch,
):
    """J8-00: MainWindow reapresenta o login uma única vez em restauração e rollback concluídos."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(RestoreCoordinator, "verify_backup_origin", staticmethod(lambda _m: True))

    admin_pw = "AdmJ8-MainWin-2026!"
    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, admin_pw)
    bkp = svcs.backup_service.create_backup(destination_dir=config.backups_dir)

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

    window = MainWindow(services=svcs)
    try:
        window.set_authenticated_operator(SessionContext.get_current_user())
        login_calls: list[str] = []
        monkeypatch.setattr(
            window,
            "authenticate_and_initialize",
            lambda: login_calls.append("login") or False,
        )
        monkeypatch.setattr(window, "close", lambda: True)

        # A) Restauração concluída pela BackupView acoplada ao MainWindow -> login 1 vez e zero consulta autenticada pós-clear
        monkeypatch.setattr(
            ConfirmRestoreDialog,
            "exec",
            lambda dlg: (dlg.input_confirm.setText("restaurar"), ConfirmRestoreDialog.DialogCode.Accepted)[1],
        )
        post_clear_calls: list[str] = []
        orig_health = BackupService.inspect_backup_health
        orig_list = svcs.backup_service.list_available_backups

        def _spy_health(*a, **k):
            if not SessionContext.is_authenticated():
                post_clear_calls.append("inspect_backup_health")
            return orig_health(*a, **k)

        def _spy_list(*a, **k):
            if not SessionContext.is_authenticated():
                post_clear_calls.append("list_available_backups")
            return orig_list(*a, **k)

        monkeypatch.setattr(BackupService, "inspect_backup_health", staticmethod(_spy_health))
        monkeypatch.setattr(svcs.backup_service, "list_available_backups", _spy_list)

        svcs.member_service.member_repo.session.close()
        window.view_backup._prompt_and_restore(Path(bkp.file_path))
        _wait_worker(window.view_backup)

        assert not warnings and not criticals
        assert post_clear_calls == []
        assert any("Restauração Concluída" in t for t, _ in infos)
        assert login_calls == ["login"], f"Login deveria ser reapresentado exatamente 1 vez: {login_calls}"
        assert not SessionContext.is_authenticated()

        # Recusa antes da substituição -> warning, sessão preservada e NÃO pede novo login
        svcs.auth_service.login(username="admin.j8", password=admin_pw)
        window.set_authenticated_operator(SessionContext.get_current_user())
        login_calls.clear()
        warnings.clear()
        criticals.clear()

        def _refuse_before_swap(*_a, **_k):
            raise RestoreFailedError(
                "A restauração foi cancelada antes de substituir o banco de dados; a base original permanece intacta."
            )

        monkeypatch.setattr(svcs.restore_coordinator, "restore_backup", _refuse_before_swap)
        window.view_backup._prompt_and_restore(Path(bkp.file_path))
        _wait_worker(window.view_backup)

        assert login_calls == []
        assert SessionContext.is_authenticated()
        assert len(warnings) == 1 and "permanece intacta" in warnings[0][1]
        assert not criticals

        # Falha catastrófica no rollback -> comunica via critical com caminho da cópia de emergência
        warnings.clear()
        criticals.clear()

        def _catastrophic_rollback(*_a, **_k):
            raise RestoreFailedError(
                "Erro catastrófico no rollback de emergência: disco bloqueado. "
                "O arquivo original permanece preservado em: C:\\temp\\emergencia.db."
            )

        monkeypatch.setattr(svcs.restore_coordinator, "restore_backup", _catastrophic_rollback)
        window.view_backup._prompt_and_restore(Path(bkp.file_path))
        _wait_worker(window.view_backup)

        assert len(criticals) == 1
        assert "rollback de emergência" in criticals[0][1].lower()
        assert "emergencia.db" in criticals[0][1]
    finally:
        _cleanup_widget(window)


def test_j8_00_mainwindow_reapresenta_login_uma_vez_em_rollback_concluido(
    test_engine,
    temp_db_path,
    tmp_path,
    monkeypatch,
):
    """J8-00: rollback bem-sucedido após falha pós-substituição exibe aviso e reapresenta login 1 vez."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(RestoreCoordinator, "verify_backup_origin", staticmethod(lambda _m: True))

    admin_pw = "AdmJ8-Rollback-2026!"
    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, admin_pw)
    bkp = svcs.backup_service.create_backup(destination_dir=config.backups_dir)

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

    window = MainWindow(services=svcs)
    try:
        window.set_authenticated_operator(SessionContext.get_current_user())
        login_calls: list[str] = []
        monkeypatch.setattr(
            window,
            "authenticate_and_initialize",
            lambda: login_calls.append("login") or False,
        )
        monkeypatch.setattr(window, "close", lambda: True)
        monkeypatch.setattr(
            ConfirmRestoreDialog,
            "exec",
            lambda dlg: (dlg.input_confirm.setText("RESTAURAR"), ConfirmRestoreDialog.DialogCode.Accepted)[1],
        )

        validate_calls = {"n": 0}
        orig_validate = svcs.restore_coordinator._validate_active_database

        def _fail_first_then_ok():
            validate_calls["n"] += 1
            if validate_calls["n"] == 1:
                raise RestoreFailedError("Falha simulada após substituição")
            return orig_validate()

        monkeypatch.setattr(svcs.restore_coordinator, "_validate_active_database", _fail_first_then_ok)
        post_clear_calls: list[str] = []
        orig_health = BackupService.inspect_backup_health
        orig_list = svcs.backup_service.list_available_backups

        def _spy_health(*a, **k):
            if not SessionContext.is_authenticated():
                post_clear_calls.append("inspect_backup_health")
            return orig_health(*a, **k)

        def _spy_list(*a, **k):
            if not SessionContext.is_authenticated():
                post_clear_calls.append("list_available_backups")
            return orig_list(*a, **k)

        monkeypatch.setattr(BackupService, "inspect_backup_health", staticmethod(_spy_health))
        monkeypatch.setattr(svcs.backup_service, "list_available_backups", _spy_list)

        svcs.member_service.member_repo.session.close()
        window.view_backup._prompt_and_restore(Path(bkp.file_path))
        _wait_worker(window.view_backup)

        assert validate_calls["n"] == 2
        assert post_clear_calls == []
        assert login_calls == ["login"], (
            f"Rollback concluído deve reapresentar login 1 vez: login_calls={login_calls}, "
            f"warnings={warnings}, criticals={criticals}"
        )
        assert not SessionContext.is_authenticated()
        assert any("base original foi recuperada com sucesso" in m for _, m in warnings)
        assert not criticals
        assert not any("Sessão Finalizada por Restauração" in t for t, _ in infos)
    finally:
        _cleanup_widget(window)


# ---------------------------------------------------------------------------
# 14. Decisão 3: senha incorreta reabre o mesmo diálogo; C-14 bloqueia e volta ao login
# ---------------------------------------------------------------------------


def test_j8_decisao3_senha_errada_reabre_mesmo_dialogo_e_bloqueio_c14_encerra(
    test_engine,
    temp_db_path,
    tmp_path,
    monkeypatch,
):
    """Decisão 3: senha incorreta mantém diálogo/marcações e limpa só a senha; C-14 bloqueia."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))

    admin_pw = "AdmJ8-Retry-2026!"
    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, admin_pw)
    ext_bkp = Path(svcs.backup_service.create_backup(destination_dir=tmp_path / "ext").file_path)
    monkeypatch.setattr(RestoreCoordinator, "verify_backup_origin", staticmethod(lambda _m: False))

    warnings: list[tuple[str, str]] = []
    infos: list[tuple[str, str]] = []
    criticals: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, t, m, *a, **k: warnings.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, t, m, *a, **k: infos.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, t, m, *a, **k: criticals.append((t, m)) or QMessageBox.StandardButton.Ok),
    )

    window = MainWindow(services=svcs)
    try:
        window.set_authenticated_operator(SessionContext.get_current_user())
        login_calls: list[str] = []
        monkeypatch.setattr(window, "authenticate_and_initialize", lambda: login_calls.append("login") or False)
        monkeypatch.setattr(window, "close", lambda: True)

        # Parte A: 1ª tentativa erra senha -> warning + reabre o MESMO diálogo preservando marcações -> 2ª acerta
        seen_dialog_ids: list[int] = []
        step = {"n": 0}

        def _retry_dialog_exec(dlg: ConfirmRestoreDialog) -> int:
            step["n"] += 1
            seen_dialog_ids.append(id(dlg))
            if step["n"] == 1:
                dlg.chk_allow_unverified.setChecked(True)
                dlg.input_confirm.setText("restaurar")
                dlg.input_password.setText("senha-errada-1")
                return ConfirmRestoreDialog.DialogCode.Accepted
            # Na 2ª abertura: confirmações preservadas, senha limpa e Mostrar senha desligado
            assert dlg.chk_allow_unverified.isChecked() is True
            assert dlg.input_confirm.text() == "restaurar"
            assert dlg.input_password.text() == ""
            assert dlg.chk_show_password.isChecked() is False
            assert not dlg.btn_restore.isEnabled()
            dlg.input_password.setText(admin_pw)
            assert dlg.btn_restore.isEnabled()
            return ConfirmRestoreDialog.DialogCode.Accepted

        monkeypatch.setattr(ConfirmRestoreDialog, "exec", _retry_dialog_exec)
        svcs.member_service.member_repo.session.close()
        window.view_backup._prompt_and_restore(ext_bkp)
        # Drena 1ª worker (senha errada) e 2ª worker (senha correta disparada no retry)
        for _ in range(3):
            _wait_worker(window.view_backup)

        assert len(seen_dialog_ids) == 2
        assert seen_dialog_ids[0] == seen_dialog_ids[1], "Deve reutilizar a mesma instância do diálogo na nova tentativa."
        assert len(warnings) == 1 and "senha" in warnings[0][1].lower()
        assert not criticals
        assert login_calls == ["login"]

        # Parte B: atingir o limite do C-14 encerra a tentativa e volta ao login uma única vez
        svcs.auth_service.login(username="admin.j8", password=admin_pw)
        window.set_authenticated_operator(SessionContext.get_current_user())
        login_calls.clear()
        warnings.clear()
        criticals.clear()
        attempts = {"n": 0}

        def _always_wrong_password(dlg: ConfirmRestoreDialog) -> int:
            attempts["n"] += 1
            if attempts["n"] == 1:
                dlg.chk_allow_unverified.setChecked(True)
                dlg.input_confirm.setText("RESTAURAR")
            dlg.input_password.setText(f"senha-errada-{attempts['n']}")
            return ConfirmRestoreDialog.DialogCode.Accepted

        monkeypatch.setattr(ConfirmRestoreDialog, "exec", _always_wrong_password)
        window.view_backup._prompt_and_restore(ext_bkp)
        for _ in range(svcs.auth_service.MAX_FAILED_ATTEMPTS + 2):
            _wait_worker(window.view_backup)
            if login_calls:
                break

        assert attempts["n"] == svcs.auth_service.MAX_FAILED_ATTEMPTS
        assert len(criticals) == 1 and "bloquead" in criticals[0][1].lower()
        assert login_calls == ["login"]
        assert not SessionContext.is_authenticated()
    finally:
        _cleanup_widget(window)


# ---------------------------------------------------------------------------
# 15. Decisão 5: tooltips diferenciados + Backup Rápido padronizado + refresh da BackupView
# ---------------------------------------------------------------------------


def test_j8_decisao5_tooltips_e_backup_rapido_padronizado_atualiza_backup_view(
    test_engine,
    tmp_path,
    monkeypatch,
):
    """Decisão 5: tooltips diferenciam modos, Backup Rápido padroniza mensagem e atualiza BackupView."""
    _qapp()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "data"))

    svcs = build_application_services()
    _seed_real_admin_and_operational_data(svcs, "AdmJ8-Quick-2026!")

    infos: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, t, m, *a, **k: infos.append((t, m)) or QMessageBox.StandardButton.Ok),
    )

    window = MainWindow(services=svcs)
    try:
        window.set_authenticated_operator(SessionContext.get_current_user())
        window.view_backup.refresh()
        assert window.view_backup.table.rowCount() == 0

        # Tooltips diferenciam os dois modos de backup
        local_tip = window.view_backup.btn_create_local.toolTip().lower()
        quick_tip = window.view_backup.btn_quick_backup.toolTip().lower()
        assert "manual" in local_tip and "sem remoção automática" in local_tip
        assert "7 dias" in quick_tip and "5 cópias automáticas" in quick_tip

        # Backup Rápido disparado a partir do MainWindow (Dashboard) padroniza mensagem e atualiza BackupView
        window._quick_backup()
        _qapp().processEvents()

        assert len(infos) == 1
        title, body = infos[0]
        assert title == "Backup Rápido Concluído"
        assert "auto_backup_" in body
        assert "Tamanho:" in body
        assert "1 cooperado" in body
        assert window.view_backup.table.rowCount() == 1
    finally:
        _cleanup_widget(window)
