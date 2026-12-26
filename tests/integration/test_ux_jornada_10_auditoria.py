# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Simulação UX — Jornada 10: Trilha de Auditoria (telas reais em Qt offscreen).

Percorre o caminho feliz pós-operações em múltiplos módulos (cooperados, produtos,
produção, financeiro, vendas, venda particular, autenticação), desvios realistas,
privacidade de vendas particulares, RBAC e reproduz os atritos encontrados na
AuditLogView, AuditDetailsDialog, AuditService e AuditRepository.
"""

from __future__ import annotations

import csv
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import openpyxl
import pytest
from sqlalchemy import insert, update

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QFileDialog,
    QMessageBox,
    QTableWidget,
)

from coopera.application.audit_service import PRIVATE_DETAILS_MASK, AuditService  # noqa: E402
from coopera.application.bootstrap import build_application_services  # noqa: E402
from coopera.application.dtos import (  # noqa: E402
    AuditLogFilterDTO,
    CommercialOperationCreateDTO,
    MemberCreateDTO,
    MemberUpdateDTO,
    ProductCreateDTO,
    ProductionRecordCreateDTO,
    TransactionCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.domain.exceptions import PermissionDeniedError, ValidationError  # noqa: E402
from coopera.domain.value_objects import (  # noqa: E402
    ROLE_PERMISSIONS,
    AuditAction,
    CommercialModality,
    Permission,
    TransactionType,
    UserRole,
)
from coopera.infrastructure.database.models import AuditLogModel  # noqa: E402
from coopera.infrastructure.repositories.audit_repo import AuditRepository  # noqa: E402
from coopera.presentation.dialogs.audit_details_dialog import AuditDetailsDialog  # noqa: E402
from coopera.presentation.views.audit_view import AuditLogView  # noqa: E402


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def _cleanup_widget(widget) -> None:
    widget.close()
    widget.deleteLater()
    _qapp().processEvents()


def _user(role: UserRole, username: str) -> UserDTO:
    return UserDTO(
        id=str(uuid4()),
        username=username,
        full_name=f"Operador {username}",
        role=role,
        is_active=True,
        must_change_password=False,
    )


def _seed_multi_module_activity():
    """Executa operações reais em múltiplos módulos para popular a trilha de auditoria."""
    svcs = build_application_services()
    admin = _user(UserRole.ADMINISTRADOR, "admin.sede")
    gestora = _user(UserRole.GESTOR, "maria.gestora")

    with SessionContext.scope_user(admin):
        member = svcs.member_service.create_member(
            MemberCreateDTO(name="Raimundo Nonato", community="Comunidade Tapajós")
        )
        svcs.member_service.update_member(
            MemberUpdateDTO(id=member.id, name="Raimundo Nonato", community="Vila Tapajós")
        )
        product = svcs.product_service.create_product(
            ProductCreateDTO(name="Açaí Nativo", default_unit="kg", category="Frutos")
        )
        svcs.production_service.record_production(
            ProductionRecordCreateDTO(
                member_id=member.id,
                product_id=product.id,
                quantity=Decimal("120.000"),
                unit="kg",
                production_date=date.today(),
            )
        )

    with SessionContext.scope_user(gestora):
        svcs.finance_service.record_transaction(
            TransactionCreateDTO(
                transaction_date=date.today(),
                description="Frete fluvial do lote",
                amount=Decimal("245.50"),
                transaction_type=TransactionType.SAIDA,
            )
        )
        mediated = svcs.commercial_operation_service.record_operation(
            CommercialOperationCreateDTO(
                command_id=str(uuid4()),
                modality=CommercialModality.MEDIATED_DIRECT,
                operation_date=date.today(),
                member_id=member.id,
                buyer_name="Empório Belém",
                product_id=product.id,
                product_name=product.name,
                quantity=Decimal("50.000"),
                unit="kg",
                gross_amount=Decimal("600.00"),
            )
        )
        private_op = svcs.commercial_operation_service.record_operation(
            CommercialOperationCreateDTO(
                command_id=str(uuid4()),
                modality=CommercialModality.PRIVATE_MEMBER,
                operation_date=date.today(),
                member_id=member.id,
                buyer_name="Feira Livre",
                product_id=product.id,
                product_name=product.name,
                quantity=Decimal("10.000"),
                unit="kg",
                gross_amount=Decimal("137.45"),
            )
        )

    return {
        "admin": admin,
        "gestora": gestora,
        "member": member,
        "product": product,
        "mediated": mediated,
        "private_op": private_op,
    }


# ---------------------------------------------------------------------------
# 1. Caminho feliz: eventos multi-módulo em pt-BR, filtros, detalhes e exportações
# ---------------------------------------------------------------------------


def test_j10_caminho_feliz_auditoria_multi_modulos_filtros_detalhes_e_exportacoes(
    db_session,
    tmp_path,
    monkeypatch,
):
    """Caminho feliz: eventos em pt-BR, filtros por entidade/ação/operador, detalhes e exportações CSV/XLSX."""
    _qapp()
    data = _seed_multi_module_activity()

    infos: list[tuple[str, str]] = []
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, t, m, *a, **k: infos.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, t, m, *a, **k: errors.append((t, m)) or QMessageBox.StandardButton.Ok),
    )

    with SessionContext.scope_user(data["admin"]):
        view = AuditLogView()
        try:
            view.refresh()
            assert not errors
            assert view.table.rowCount() >= 7

            # Todas as entidades exibidas na tabela devem estar traduzidas em pt-BR (sem nomes de classe crus)
            entities_shown = {view.table.item(r, 3).text() for r in range(view.table.rowCount())}
            assert "Cooperado" in entities_shown
            assert "Produto" in entities_shown
            assert "Registro de Produção" in entities_shown
            assert "Lançamento Financeiro" in entities_shown
            assert "Operação Comercial" in entities_shown
            for raw_cls in ("Member", "Product", "ProductionRecord", "FinancialTransaction", "CommercialOperation"):
                assert raw_cls not in entities_shown

            # Filtro por entidade (Cooperado)
            idx_member = view.combo_entity.findData("Member")
            assert idx_member > 0
            view.combo_entity.setCurrentIndex(idx_member)
            view.btn_apply.click()
            assert view.table.rowCount() == 2  # CREATE + UPDATE
            assert all(view.table.item(r, 3).text() == "Cooperado" for r in range(view.table.rowCount()))

            # Filtro combinado por ação (Alteração)
            idx_upd = view.combo_action.findData(AuditAction.UPDATE)
            assert idx_upd > 0
            view.combo_action.setCurrentIndex(idx_upd)
            view.btn_apply.click()
            assert view.table.rowCount() == 1
            assert view.table.item(0, 2).text() == "Alteração"

            # Limpar filtros e filtrar por operador exato (maria.gestora)
            view.btn_clear.click()
            view.input_user.setText("maria.gestora")
            view.btn_apply.click()
            assert view.table.rowCount() >= 3
            assert all(view.table.item(r, 1).text() == "maria.gestora" for r in range(view.table.rowCount()))

            # Abre diálogo de detalhes para a linha selecionada
            view.table.selectRow(0)
            selected_log = view.table.item(0, 0).data(Qt.ItemDataRole.UserRole)
            dlg = AuditDetailsDialog(log=selected_log, parent=view)
            try:
                meta_tbl = dlg.findChild(QTableWidget)
                assert meta_tbl is not None
                meta_map = {meta_tbl.item(r, 0).text(): meta_tbl.item(r, 1).text() for r in range(meta_tbl.rowCount())}
                assert "Data e Hora (horário local)" in meta_map
                assert "Data e Hora (UTC)" in meta_map
            finally:
                _cleanup_widget(dlg)

            # Exportação CSV e XLSX pela tela respeitando o filtro ativo (maria.gestora)
            csv_path = tmp_path / "auditoria_maria.csv"
            xlsx_path = tmp_path / "auditoria_maria.xlsx"
            monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(csv_path), "")))
            view.btn_export_csv.click()
            assert csv_path.exists() and not errors

            with open(csv_path, encoding="utf-8-sig", newline="") as fp:
                csv_rows = list(csv.reader(fp, delimiter=";"))
            assert len(csv_rows) - 1 == view.table.rowCount()
            assert all(r[2] == "maria.gestora" for r in csv_rows[1:])

            monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(xlsx_path), "")))
            view.btn_export_xlsx.click()
            assert xlsx_path.exists() and not errors

            wb = openpyxl.load_workbook(xlsx_path)
            try:
                ws = wb.active
                xlsx_rows = list(ws.iter_rows(min_row=2, values_only=True))
                assert len(xlsx_rows) == view.table.rowCount()
                assert all(r[2] == "maria.gestora" for r in xlsx_rows)
            finally:
                wb.close()
        finally:
            _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 2. Desvios: cancelar exportação, limpar filtros e mascaramento particular
# ---------------------------------------------------------------------------


def test_j10_desvios_cancelar_exportacao_e_mascaramento_venda_particular(
    db_session,
    tmp_path,
    monkeypatch,
):
    """Cancelar exportação não erra; CONSULTA vê existência do registro particular mas não seus valores."""
    _qapp()
    data = _seed_multi_module_activity()

    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, t, m, *a, **k: errors.append((t, m)) or QMessageBox.StandardButton.Ok),
    )

    with SessionContext.scope_user(data["admin"]):
        view = AuditLogView()
        try:
            view.refresh()
            monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", "")))
            view.btn_export_csv.click()
            view.btn_export_xlsx.click()
            assert not errors
        finally:
            _cleanup_widget(view)

    # Perfil CONSULTA: tem AUDIT_READ, não tem PRIVATE_MEMBER_READ nem AUDIT_EXPORT
    consulta = _user(UserRole.CONSULTA, "auditor.consulta")
    with SessionContext.scope_user(consulta):
        view = AuditLogView()
        try:
            view.refresh()
            assert not view.btn_export_csv.isEnabled()
            assert not view.btn_export_xlsx.isEnabled()

            logs_by_entity = {log.entity_id: log for log in view.current_logs}
            assert data["private_op"].id in logs_by_entity
            assert logs_by_entity[data["private_op"].id].details_json == PRIVATE_DETAILS_MASK
            # Valor particular 137.45 nunca pode vazar na tabela de CONSULTA
            for row in range(view.table.rowCount()):
                assert "137.45" not in view.table.item(row, 5).text()
                assert "137.45" not in view.table.item(row, 5).toolTip()
        finally:
            _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 3. Desvio de RBAC nos serviços de auditoria
# ---------------------------------------------------------------------------


def test_j10_desvio_rbac_perfis_restritos_nos_servicos(db_session, tmp_path):
    """FINANCEIRO e TECNICO não leem nem exportam auditoria; CONSULTA lê mas não exporta."""
    _seed_multi_module_activity()
    svc = AuditService()

    for role in (UserRole.FINANCEIRO, UserRole.TECNICO):
        with SessionContext.scope_user(_user(role, f"u.{role.value.lower()}")):
            with pytest.raises(PermissionDeniedError):
                svc.query_logs(AuditLogFilterDTO())
            with pytest.raises(PermissionDeniedError):
                svc.count_logs(AuditLogFilterDTO())
            with pytest.raises(PermissionDeniedError):
                svc.export_audit_csv(file_path=tmp_path / "neg.csv")
            with pytest.raises(PermissionDeniedError):
                svc.export_audit_xlsx(file_path=tmp_path / "neg.xlsx")

    with SessionContext.scope_user(_user(UserRole.CONSULTA, "u.consulta")):
        assert len(svc.query_logs(AuditLogFilterDTO())) >= 7
        with pytest.raises(PermissionDeniedError):
            svc.export_audit_csv(file_path=tmp_path / "neg_c.csv")
        with pytest.raises(PermissionDeniedError):
            svc.export_audit_xlsx(file_path=tmp_path / "neg_c.xlsx")


# ---------------------------------------------------------------------------
# 4. Atrito J10-01: Período invertido silencioso e filtro de Operador rígido
# ---------------------------------------------------------------------------


def test_j10_01_periodo_invertido_avisa_e_operador_aceita_busca_parcial(db_session, tmp_path, monkeypatch):
    """J10-01: período invertido avisa e interrompe consulta/exportação; operador parcial sem acento, completer e Enter."""
    _qapp()
    data = _seed_multi_module_activity()
    repo = AuditRepository(session=db_session)
    repo.log(
        action=AuditAction.CREATE,
        entity_name="Product",
        entity_id="prod-joao",
        user="joão.técnico",
        details={"name": "Andiroba"},
    )
    db_session.commit()

    warnings: list[tuple[str, str]] = []
    save_calls: list[tuple] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, t, m, *a, **k: warnings.append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *a, **k: save_calls.append(a) or (str(tmp_path / "nao_deve.csv"), "")),
    )

    with SessionContext.scope_user(data["admin"]):
        view = AuditLogView()
        try:
            view.refresh()
            initial_rows = view.table.rowCount()
            assert initial_rows >= 8

            # 1) Data inicial > final -> avisa, preserva campos e interrompe consulta e exportação
            today = QDate.currentDate()
            past = today.addDays(-10)
            view.date_from.setDate(today)
            view.date_to.setDate(past)
            view.btn_apply.click()
            assert len(warnings) == 1
            assert view.date_from.date() == today and view.date_to.date() == past
            assert view.table.rowCount() == initial_rows

            view.btn_export_csv.click()
            assert len(warnings) == 2 and not save_calls

            # 2) Filtro parcial sem caixa ('MARIA' -> 'maria.gestora') e sem acento ('joao' -> 'joão.técnico') via Enter
            view.btn_clear.click()
            assert view.input_user.completer() is not None
            assert "joão.técnico" in view._user_suggestions_model.stringList()
            assert "maria.gestora" in view._user_suggestions_model.stringList()

            view.input_user.setText("MARIA")
            view.input_user.returnPressed.emit()
            assert view.table.rowCount() >= 3
            assert all(view.table.item(r, 1).text() == "maria.gestora" for r in range(view.table.rowCount()))

            view.input_user.setText("joao")
            view.input_user.returnPressed.emit()
            assert view.table.rowCount() == 1
            assert view.table.item(0, 1).text() == "joão.técnico"
        finally:
            _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 5. Atrito J10-02: Grade em 500, exportação 0 / 501 / 10.000 / 10.001 e nome sugerido
# ---------------------------------------------------------------------------


def _bulk_insert_audit_rows(db_session, count: int, username: str, user_id: str) -> None:
    now_utc = datetime.now(UTC)
    rows = [
        {
            "id": str(uuid4()),
            "timestamp": now_utc - timedelta(seconds=idx),
            "user": username,
            "user_id": user_id,
            "action": AuditAction.CREATE.value,
            "entity_name": "Product",
            "entity_id": f"prod-{idx:05d}",
            "details_json": f'{{"name": "Produto {idx}"}}',
        }
        for idx in range(count)
    ]
    db_session.execute(insert(AuditLogModel), rows)
    db_session.commit()


def test_j10_02_exportacao_nao_trunca_em_500_e_sugere_nome_com_periodo(db_session, tmp_path, monkeypatch):
    """J10-02: grade limitada a 500 com aviso; exportação cobre 0, 501, 10.000 e recusa 10.001."""
    _qapp()
    admin = _user(UserRole.ADMINISTRADOR, "admin.lote")
    repo = AuditRepository(session=db_session)
    svc = AuditService(audit_repo=repo)

    infos: list[tuple[str, str]] = []
    warnings: list[tuple[str, str]] = []
    suggested: list[str] = []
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

    with SessionContext.scope_user(admin):
        view = AuditLogView(audit_service=svc)
        try:
            # 1) 0 resultados -> informa antes de abrir o seletor de arquivo
            view.refresh()
            monkeypatch.setattr(
                QFileDialog,
                "getSaveFileName",
                staticmethod(lambda _p, _t, name, *_a, **_k: suggested.append(name) or ("", "")),
            )
            view.btn_export_csv.click()
            assert not suggested
            assert infos and "nenhum registro" in infos[-1][1].lower()

            # 2) 501 resultados -> grade em 500 com aviso no rodapé; CSV e XLSX com todos os 501
            _bulk_insert_audit_rows(db_session, 501, admin.username, admin.id)
            view.refresh()
            assert view.table.rowCount() == 500
            assert "500" in view.lbl_count.text() and "501" in view.lbl_count.text()

            csv_501 = tmp_path / "aud_501.csv"
            xlsx_501 = tmp_path / "aud_501.xlsx"
            start_iso = view.date_from.date().toString("yyyy-MM-dd")
            end_iso = view.date_to.date().toString("yyyy-MM-dd")

            monkeypatch.setattr(
                QFileDialog,
                "getSaveFileName",
                staticmethod(lambda _p, _t, name, *_a, **_k: suggested.append(name) or (str(csv_501), "")),
            )
            view.btn_export_csv.click()
            assert Path(suggested[-1]).name == f"Auditoria_{start_iso}_a_{end_iso}.csv"
            with open(csv_501, encoding="utf-8-sig", newline="") as fp:
                csv_rows = list(csv.reader(fp, delimiter=";"))
            assert len(csv_rows) - 1 == 501

            monkeypatch.setattr(
                QFileDialog,
                "getSaveFileName",
                staticmethod(lambda _p, _t, name, *_a, **_k: suggested.append(name) or (str(xlsx_501), "")),
            )
            view.btn_export_xlsx.click()
            assert Path(suggested[-1]).name == f"Auditoria_{start_iso}_a_{end_iso}.xlsx"
            wb = openpyxl.load_workbook(xlsx_501, read_only=True)
            try:
                assert wb.active.max_row - 1 == 501
            finally:
                wb.close()

            # 3) Exatamente 10.000 resultados -> exporta todos os 10.000 (CSV e XLSX)
            _bulk_insert_audit_rows(db_session, 10_000 - 501, admin.username, admin.id)
            csv_10k = tmp_path / "aud_10000.csv"
            xlsx_10k = tmp_path / "aud_10000.xlsx"
            monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(csv_10k), "")))
            view.btn_export_csv.click()
            with open(csv_10k, encoding="utf-8-sig", newline="") as fp:
                assert sum(1 for _ in csv.reader(fp, delimiter=";")) - 1 == 10_000

            monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(xlsx_10k), "")))
            view.btn_export_xlsx.click()
            wb = openpyxl.load_workbook(xlsx_10k, read_only=True)
            try:
                assert wb.active.max_row - 1 == 10_000
            finally:
                wb.close()

            # 4) 10.001 resultados -> bloqueia na tela antes do QFileDialog e também no serviço
            _bulk_insert_audit_rows(db_session, 1, admin.username, admin.id)
            over_calls: list[tuple] = []
            monkeypatch.setattr(
                QFileDialog,
                "getSaveFileName",
                staticmethod(lambda *a, **k: over_calls.append(a) or (str(tmp_path / "over.csv"), "")),
            )
            view.btn_export_csv.click()
            assert not over_calls
            assert warnings and "10.000" in warnings[-1][1] and "restrinja" in warnings[-1][1].lower()
            with pytest.raises(ValidationError, match=r"10\.000"):
                svc.export_audit_csv(file_path=tmp_path / "svc_over.csv")
            with pytest.raises(ValidationError, match=r"10\.000"):
                svc.export_audit_xlsx(file_path=tmp_path / "svc_over.xlsx")
        finally:
            _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 6. Atrito J10-03: Detalhes em português, seção recolhível, cópia e mascaramento
# ---------------------------------------------------------------------------


def test_j10_03_detalhes_rapidos_combo_acao_e_dialogo_em_ptbr(db_session, tmp_path, monkeypatch):
    """J10-03: rótulos unificados, resumo pt-BR, seção recolhível, cópia e mascaramento particular completo."""
    _qapp()
    data = _seed_multi_module_activity()

    with SessionContext.scope_user(data["admin"]):
        view = AuditLogView()
        try:
            view.refresh()

            # 1) Combo de ações usa os mesmos rótulos pt-BR da tabela e do diálogo (sem inglês)
            action_labels = [view.combo_action.itemText(i) for i in range(view.combo_action.count())]
            assert "Login" not in action_labels and "Logout" not in action_labels
            assert "Acesso ao Sistema" in action_labels and "Saída do Sistema" in action_labels

            # 2) Coluna 'Detalhes Rápidos' mostra resumo legível em pt-BR (sem JSON cru)
            idx_member = view.combo_entity.findData("Member")
            view.combo_entity.setCurrentIndex(idx_member)
            view.btn_apply.click()
            assert view.table.rowCount() >= 2
            snippets = [view.table.item(r, 5).text() for r in range(view.table.rowCount())]
            assert all(not s.startswith("{") and '"community"' not in s for s in snippets)
            assert any("Nome: Raimundo Nonato" in s and "Comunidade:" in s for s in snippets)
            assert any("Situação: Ativo" in s for s in snippets)

            # 3) Diálogo de detalhes: tabela sem classe em inglês, local+UTC, seção recolhível e Copiar detalhes
            log = view.table.item(0, 0).data(Qt.ItemDataRole.UserRole)
            dlg = AuditDetailsDialog(log=log, parent=view)
            try:
                dlg.show()
                _qapp().processEvents()
                meta_tbl = dlg.findChild(QTableWidget)
                meta_map = {meta_tbl.item(r, 0).text(): meta_tbl.item(r, 1).text() for r in range(meta_tbl.rowCount())}
                assert "Data e Hora (horário local)" in meta_map
                assert "Data e Hora (UTC)" in meta_map
                assert meta_map["Entidade do Sistema"] == "Cooperado"
                assert "(Member)" not in meta_map["Entidade do Sistema"]
                assert "(CREATE)" not in meta_map["Ação Realizada"] and "(UPDATE)" not in meta_map["Ação Realizada"]
                assert not dlg.technical_box.isVisibleTo(dlg)
                assert dlg.btn_close.accessibleName().strip()

                dlg.btn_toggle_technical.click()
                _qapp().processEvents()
                assert dlg.technical_box.isVisibleTo(dlg)
                assert "Member" in dlg.text_details.toPlainText()

                dlg.btn_copy_details.click()
                copied = QApplication.clipboard().text()
                assert "Cooperado" in copied and "Raimundo Nonato" in copied
                assert dlg.lbl_copy_feedback.isVisibleTo(dlg)
            finally:
                _cleanup_widget(dlg)
        finally:
            _cleanup_widget(view)

    # 4) Mascaramento de venda particular nos detalhes, na seção recolhível, na cópia, no CSV e no XLSX
    without_private = set(ROLE_PERMISSIONS[UserRole.GESTOR]) - {Permission.PRIVATE_MEMBER_READ}
    monkeypatch.setitem(ROLE_PERMISSIONS, UserRole.GESTOR, without_private)
    gestor_sem_privado = _user(UserRole.GESTOR, "gestor.sem.privado")
    with SessionContext.scope_user(gestor_sem_privado):
        view = AuditLogView()
        try:
            view.refresh()
            private_row = next(
                r
                for r in range(view.table.rowCount())
                if view.table.item(r, 0).data(Qt.ItemDataRole.UserRole).entity_id == data["private_op"].id
            )
            assert "Ocultos:" in view.table.item(private_row, 5).text()
            assert "137.45" not in view.table.item(private_row, 5).text()

            priv_log = view.table.item(private_row, 0).data(Qt.ItemDataRole.UserRole)
            dlg = AuditDetailsDialog(log=priv_log, parent=view)
            try:
                dlg.show()
                _qapp().processEvents()
                assert "Ocultos:" in dlg.text_summary.toPlainText()
                assert "137.45" not in dlg.text_summary.toPlainText()
                assert "PRIVATE_MEMBER" not in dlg.text_summary.toPlainText()

                # Mesmo abrindo 'Mostrar detalhes técnicos' e clicando 'Copiar detalhes', nada vaza
                dlg.btn_toggle_technical.click()
                _qapp().processEvents()
                tech_text = dlg.text_details.toPlainText()
                assert "Ocultos:" in tech_text and "137.45" not in tech_text and "PRIVATE_MEMBER" not in tech_text

                dlg.btn_copy_details.click()
                copied_priv = QApplication.clipboard().text()
                assert "Ocultos:" in copied_priv and "137.45" not in copied_priv and "PRIVATE_MEMBER" not in copied_priv
            finally:
                _cleanup_widget(dlg)

            # CSV e XLSX exportados também mantêm o mascaramento
            csv_priv = tmp_path / "priv_mask.csv"
            xlsx_priv = tmp_path / "priv_mask.xlsx"
            monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok))
            monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(csv_priv), "")))
            view.btn_export_csv.click()
            csv_body = csv_priv.read_text(encoding="utf-8-sig")
            assert "137.45" not in csv_body and "PRIVATE_MEMBER" not in csv_body and "600.00" in csv_body

            monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(xlsx_priv), "")))
            view.btn_export_xlsx.click()
            wb = openpyxl.load_workbook(xlsx_priv)
            try:
                values = [str(c.value) for row in wb.active.iter_rows() for c in row if c.value]
                assert not any("137.45" in v or "PRIVATE_MEMBER" in v for v in values)
                assert any("600.00" in v for v in values)
            finally:
                wb.close()
        finally:
            _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 7. Atrito J10-04: Ordenação cronológica entre meses e anos preservando pt-BR
# ---------------------------------------------------------------------------


def test_j10_04_ordenacao_data_hora_e_cronologica_nao_alfabetica(db_session):
    """J10-04: ordenação crescente e decrescente por Data/Hora segue ordem cronológica entre meses e anos."""
    _qapp()
    admin = _user(UserRole.ADMINISTRADOR, "admin.ordem")
    repo = AuditRepository(session=db_session)

    ts_nov = datetime(2026, 11, 20, 15, 0, 0, tzinfo=UTC)
    ts_dec = datetime(2026, 12, 5, 15, 0, 0, tzinfo=UTC)
    ts_jan = datetime(2027, 1, 2, 15, 0, 0, tzinfo=UTC)

    for entity_id, ts in (("nov-20", ts_nov), ("dec-05", ts_dec), ("jan-02", ts_jan)):
        log = repo.log(action=AuditAction.CREATE, entity_name="Member", entity_id=entity_id, user=admin.username)
        db_session.execute(update(AuditLogModel).where(AuditLogModel.id == log.id).values(timestamp=ts))
    db_session.commit()

    with SessionContext.scope_user(admin):
        view = AuditLogView(audit_service=AuditService(audit_repo=repo))
        try:
            view.date_from.setDate(QDate(2026, 11, 1))
            view.date_to.setDate(QDate(2027, 1, 31))
            view.refresh()

            # Crescente: 20/11/2026 -> 05/12/2026 -> 02/01/2027
            view.table.sortItems(0, Qt.SortOrder.AscendingOrder)
            asc_ids = [view.table.item(r, 4).text() for r in range(3)]
            assert asc_ids == ["nov-20", "dec-05", "jan-02"]
            assert view.table.item(0, 0).text().startswith("20/11/2026")
            assert view.table.item(2, 0).text().startswith("02/01/2027")

            # Decrescente: 02/01/2027 -> 05/12/2026 -> 20/11/2026
            view.table.sortItems(0, Qt.SortOrder.DescendingOrder)
            desc_ids = [view.table.item(r, 4).text() for r in range(3)]
            assert desc_ids == ["jan-02", "dec-05", "nov-20"]
        finally:
            _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 8. Atrito J10-05: Acessibilidade, set_action_state, concordância e estado vazio
# ---------------------------------------------------------------------------


def test_j10_05_acessibilidade_set_action_state_concordancia_e_estado_vazio(db_session):
    """J10-05: btn_details com accessibleName/set_action_state, tooltips em exportação e rodapé concordante."""
    _qapp()
    admin = _user(UserRole.ADMINISTRADOR, "admin.rodape")
    repo = AuditRepository(session=db_session)

    with SessionContext.scope_user(admin):
        view = AuditLogView(audit_service=AuditService(audit_repo=repo))
        try:
            view.refresh()
            assert view.btn_details.accessibleName().strip()
            assert not view.btn_details.isEnabled()
            assert view.btn_details.toolTip().strip()
            assert "nenhum registro" in view.lbl_count.text().lower()

            # 1 registro -> singular correto e btn_details habilita ao selecionar linha
            repo.log(action=AuditAction.CREATE, entity_name="Product", entity_id="p-unico", user=admin.username)
            view.refresh()
            assert "1 registro encontrado" in view.lbl_count.text()
            assert "1 registros" not in view.lbl_count.text()
            assert not view.btn_details.isEnabled()
            view.table.selectRow(0)
            _qapp().processEvents()
            assert view.btn_details.isEnabled()
        finally:
            _cleanup_widget(view)

    # Perfil CONSULTA: exportação desabilitada explica o motivo via set_action_state
    with SessionContext.scope_user(_user(UserRole.CONSULTA, "consulta.rodape")):
        view = AuditLogView(audit_service=AuditService(audit_repo=repo))
        try:
            view.refresh()
            assert not view.btn_export_csv.isEnabled()
            assert not view.btn_export_xlsx.isEnabled()
            assert view.btn_export_csv.toolTip().strip()
            assert view.btn_export_xlsx.toolTip().strip()
        finally:
            _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 9. Atrito J10-06: Perda de AUDIT_READ limpa grade; recusa só de EXPORT preserva grade; warning vs critical
# ---------------------------------------------------------------------------


def test_j10_06_recusa_permissao_usa_warning_sem_erro_cru_e_limpa_tabela(db_session, tmp_path, monkeypatch):
    """J10-06: perda de AUDIT_READ limpa dados/seleções; recusa só de EXPORT preserva grade; I/O usa critical."""
    _qapp()
    data = _seed_multi_module_activity()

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

    view = AuditLogView()
    try:
        # 1) ADMINISTRADOR carrega e seleciona uma linha
        with SessionContext.scope_user(data["admin"]):
            view.refresh()
            assert view.table.rowCount() >= 7
            view.table.selectRow(0)
            _qapp().processEvents()
            assert view.btn_details.isEnabled()

        # 2) Troca para TECNICO (sem AUDIT_READ): avisa com warning, limpa grade/seleção/sugestões e desabilita ações
        with SessionContext.scope_user(_user(UserRole.TECNICO, "tecnico.j10")):
            view.refresh()
            assert len(warnings) == 1 and not criticals
            assert "PermissionDeniedError" not in warnings[-1][1]
            assert view.table.rowCount() == 0
            assert view.current_logs == []
            assert view._user_suggestions_model.stringList() == []
            assert not view.btn_details.isEnabled()
            assert not view.btn_export_csv.isEnabled()
            assert not view.btn_export_xlsx.isEnabled()

        # 3) Perfil CONSULTA (tem AUDIT_READ, sem AUDIT_EXPORT): tentativa de exportar avisa e PRESERVA a grade
        with SessionContext.scope_user(_user(UserRole.CONSULTA, "consulta.j10")):
            view.refresh()
            rows_before = view.table.rowCount()
            assert rows_before >= 7
            view._export_csv()
            assert len(warnings) == 2 and not criticals
            assert view.table.rowCount() == rows_before

        # 4) Falha de I/O inesperada na exportação -> QMessageBox.critical sem texto técnico cru
        with SessionContext.scope_user(data["admin"]):
            view.refresh()
            monkeypatch.setattr(
                QFileDialog,
                "getSaveFileName",
                staticmethod(lambda *a, **k: (str(tmp_path / "io_fail.csv"), "")),
            )
            monkeypatch.setattr(
                view.audit_service,
                "export_audit_csv",
                lambda *_a, **_k: (_ for _ in ()).throw(OSError("errno=28 No space left on device")),
            )
            view.btn_export_csv.click()
            assert len(criticals) == 1
            assert "errno=28" not in criticals[-1][1]
    finally:
        _cleanup_widget(view)
