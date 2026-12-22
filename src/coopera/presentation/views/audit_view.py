# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Tela de consulta avançada e exportação da trilha de auditoria (COOPERA v0.7)."""

from __future__ import annotations

import logging
from datetime import UTC, date
from pathlib import Path

from PySide6.QtCore import QDate, QStringListModel, Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coopera.application.audit_service import MAX_AUDIT_EXPORT_ROWS, AuditService
from coopera.application.books_check_service import BooksCheckService
from coopera.application.dtos import (
    AUDIT_ACTION_LABELS,
    AuditLogDTO,
    AuditLogFilterDTO,
    audit_entity_label,
)
from coopera.application.session_context import SessionContext
from coopera.application.sync.refusal_messages import plain_error_text
from coopera.domain.exceptions import (
    CooperaDomainError,
    PermissionDeniedError,
    UnauthenticatedError,
)
from coopera.domain.value_objects import AuditAction, Permission
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.export_paths import default_export_path
from coopera.presentation.components.readable_tooltip import as_wrapped_tooltip
from coopera.presentation.components.searchable_combo import (
    _AccentInsensitiveComboCompleter,
    _AccentInsensitiveComboProxyModel,
)
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.dialogs.audit_details_dialog import (
    AuditDetailsDialog,
    format_audit_details_summary,
)
from coopera.presentation.dialogs.books_check_dialog import BooksCheckDialog
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import plural

logger = logging.getLogger(__name__)

AUDIT_TABLE_LIMIT = 500
_SORT_ROLE = Qt.ItemDataRole.UserRole + 1


class _ChronologicalTableItem(QTableWidgetItem):
    """Item da coluna Data/Hora que exibe em pt-BR mas ordena pelo carimbo cronológico UTC."""

    def __init__(self, display_text: str, sort_key: float) -> None:
        super().__init__(display_text)
        self.setData(_SORT_ROLE, sort_key)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        left = self.data(_SORT_ROLE)
        right = other.data(_SORT_ROLE)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            return left < right
        return super().__lt__(other)


class AuditLogView(QWidget):
    """Visualizador gerencial da trilha de auditoria com filtros e exportação."""

    def __init__(self, audit_service: AuditService | None = None, parent=None) -> None:
        super().__init__(parent)
        self.audit_service = audit_service or AuditService()
        self.current_logs: list[AuditLogDTO] = []
        self._has_read_access = False

        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(12)

        # -------------------------------------------------------------
        # 1. Cabeçalho e Ações de Exportação
        # -------------------------------------------------------------
        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)

        header_box = QVBoxLayout()
        header_box.setSpacing(2)
        title_lbl = QLabel("Trilha de Auditoria & Conformidade")
        title_lbl.setWordWrap(True)
        title_lbl.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.text_primary};")
        subtitle_lbl = QLabel("Histórico cronológico e imutável de todas as ações executadas no sistema.")
        subtitle_lbl.setWordWrap(True)
        subtitle_lbl.setStyleSheet(f"font-size: 12px; color: {palette.text_secondary};")
        header_box.addWidget(title_lbl)
        header_box.addWidget(subtitle_lbl)
        top_bar.addLayout(header_box, 1)

        self.books_check_service = BooksCheckService()
        self.btn_check = QPushButton("Conferir Números")
        self.btn_check.setObjectName("secondaryBtn")
        self.btn_check.setAccessibleName("Conferir os números gravados")
        self.btn_check.clicked.connect(self._check_books)
        top_bar.addWidget(self.btn_check)

        # Botões de Exportação
        self.btn_export_csv = QPushButton("Exportar CSV")
        self.btn_export_csv.setObjectName("secondaryBtn")
        self.btn_export_csv.setAccessibleName("Exportar trilha de auditoria em CSV")
        self.btn_export_csv.clicked.connect(self._export_csv)
        top_bar.addWidget(self.btn_export_csv)

        self.btn_export_xlsx = QPushButton("Exportar Excel (XLSX)")
        self.btn_export_xlsx.setObjectName("primaryBtn")
        self.btn_export_xlsx.setAccessibleName("Exportar trilha de auditoria em Excel XLSX")
        self.btn_export_xlsx.clicked.connect(self._export_xlsx)
        top_bar.addWidget(self.btn_export_xlsx)

        layout.addLayout(top_bar)

        # -------------------------------------------------------------
        # 2. Painel de Filtros Avançados (2 linhas para caber em 980x620)
        # -------------------------------------------------------------
        filter_card = QFrame()
        filter_card.setObjectName("auditFilterCard")
        filter_card.setStyleSheet(
            f"QFrame#auditFilterCard {{ background-color: {palette.bg_card}; "
            f"border: 1px solid {palette.border}; border-radius: 8px; }}"
        )
        filter_vbox = QVBoxLayout(filter_card)
        filter_vbox.setSpacing(8)
        filter_vbox.setContentsMargins(12, 10, 12, 10)

        row1 = QHBoxLayout()
        row1.setSpacing(8)

        lbl_periodo = QLabel("Período:")
        lbl_periodo.setStyleSheet("font-weight: bold; font-size: 12px; background: transparent;")
        row1.addWidget(lbl_periodo)

        self.date_from = QDateEdit()
        self.date_from.setAccessibleName("Data inicial da auditoria")
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("dd/MM/yyyy")
        self.date_from.setDate(QDate.currentDate().addDays(-30))
        lbl_periodo.setBuddy(self.date_from)
        row1.addWidget(self.date_from)

        lbl_ate = QLabel("até")
        lbl_ate.setStyleSheet("font-size: 12px; background: transparent;")
        row1.addWidget(lbl_ate)

        self.date_to = QDateEdit()
        self.date_to.setAccessibleName("Data final da auditoria")
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("dd/MM/yyyy")
        self.date_to.setDate(QDate.currentDate())
        lbl_ate.setBuddy(self.date_to)
        row1.addWidget(self.date_to)

        self.combo_action = QComboBox()
        self.combo_action.setAccessibleName("Filtrar auditoria por ação")
        self.combo_action.addItem("Todas as Ações", None)
        for act_enum, act_label in AUDIT_ACTION_LABELS.items():
            self.combo_action.addItem(act_label, act_enum)
        row1.addWidget(self.combo_action, 1)
        filter_vbox.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)

        self.combo_entity = QComboBox()
        self.combo_entity.setAccessibleName("Filtrar auditoria por entidade")
        self.combo_entity.addItem("Todas as Entidades", None)
        row2.addWidget(self.combo_entity, 1)

        self.input_user = QLineEdit()
        self.input_user.setAccessibleName("Filtrar auditoria por operador")
        self.input_user.setPlaceholderText("Operador (busca parcial)...")
        self.input_user.setClearButtonEnabled(True)
        self.input_user.returnPressed.connect(self.refresh)
        self._user_suggestions_model = QStringListModel(self)
        self._user_suggestions_proxy = _AccentInsensitiveComboProxyModel(self)
        self._user_suggestions_proxy.setSourceModel(self._user_suggestions_model)
        self._user_completer = _AccentInsensitiveComboCompleter(self._user_suggestions_proxy, self.input_user)
        self.input_user.setCompleter(self._user_completer)
        row2.addWidget(self.input_user, 1)

        self.btn_apply = QPushButton("Filtrar")
        self.btn_apply.setObjectName("primaryBtn")
        self.btn_apply.setAccessibleName("Aplicar filtros de auditoria")
        self.btn_apply.clicked.connect(self.refresh)
        row2.addWidget(self.btn_apply)

        self.btn_clear = QPushButton("Limpar")
        self.btn_clear.setObjectName("secondaryBtn")
        self.btn_clear.setAccessibleName("Limpar filtros de auditoria")
        self.btn_clear.clicked.connect(self._clear_filters)
        row2.addWidget(self.btn_clear)
        filter_vbox.addLayout(row2)

        layout.addWidget(filter_card)

        # -------------------------------------------------------------
        # 3. Tabela de Registros (Detalhes Rápidos nunca esmagado)
        # -------------------------------------------------------------
        self.table = QTableWidget()
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela da trilha de auditoria")
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([
            "Data/Hora (horário local)",
            "Operador",
            "Ação",
            "Entidade",
            "Identificador",
            "Detalhes Rápidos",
        ])
        configure_responsive_table(
            self.table,
            {0: 138, 1: 112, 2: 122, 3: 122, 4: 130, 5: 200},
            # A entidade se ajusta ao nome inteiro (ex.: "Ativação da Sincronização").
            fit_content_cols=(0, 2, 3),
            stretch_col=5,
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.itemSelectionChanged.connect(self._update_action_states)
        self.table.doubleClicked.connect(self._open_details)
        layout.addWidget(self.table)

        # -------------------------------------------------------------
        # 4. Rodapé Informativo e Ações da Seleção
        # -------------------------------------------------------------
        footer_bar = QHBoxLayout()

        self.lbl_count = QLabel("Carregando registros...")
        self.lbl_count.setWordWrap(True)
        self.lbl_count.setStyleSheet(f"font-size: 12px; color: {palette.text_secondary};")
        footer_bar.addWidget(self.lbl_count, 1)

        self.btn_details = QPushButton("Ver Detalhes do Evento")
        self.btn_details.setObjectName("secondaryBtn")
        self.btn_details.setAccessibleName("Ver detalhes do evento selecionado")
        self.btn_details.clicked.connect(self._open_details)
        footer_bar.addWidget(self.btn_details)

        layout.addLayout(footer_bar)
        self._update_action_states()

    @staticmethod
    def _filter_input_style() -> str:
        return (
            f"border: 1px solid {palette.border_control}; border-radius: 6px; padding: 5px 8px; "
            "font-size: 12px; background: #FFFFFF;"
        )

    def _selected_log(self) -> AuditLogDTO | None:
        selected_rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        row = selected_rows[0].row() if selected_rows else -1
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _update_action_states(self) -> None:
        can_read = self._has_read_access
        has_selection = self._selected_log() is not None
        if not can_read:
            details_reason = "Seu perfil não tem permissão para consultar a trilha de auditoria."
        elif not self.current_logs:
            details_reason = "Nenhum registro de auditoria disponível para visualizar detalhes."
        else:
            details_reason = "Selecione um registro na tabela para visualizar os detalhes."
        set_action_state(self.btn_details, can_read and has_selection, as_wrapped_tooltip(details_reason))

        can_check = can_read and SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ)
        set_action_state(
            self.btn_check, can_check, "" if can_check else "Só o Administrador e o Gestor conferem os números."
        )
        can_export = can_read and SessionContext.has_permission(Permission.AUDIT_EXPORT)
        export_reason = (
            "Seu perfil não tem permissão para consultar ou exportar a trilha de auditoria."
            if not can_read
            else "Seu perfil permite consultar a trilha de auditoria, mas não exportar arquivos."
        )
        wrapped_export = as_wrapped_tooltip(export_reason)
        set_action_state(self.btn_export_csv, can_export, wrapped_export)
        set_action_state(self.btn_export_xlsx, can_export, wrapped_export)

    def reset_session(self) -> None:
        """Limpa filtros, seleções, sugestões e tabela ao encerrar ou trocar sessão."""
        self.date_from.setDate(QDate.currentDate().addDays(-30))
        self.date_to.setDate(QDate.currentDate())
        self.combo_action.setCurrentIndex(0)
        self.input_user.clear()
        self._clear_for_restricted_access()
        self.lbl_count.setText("Nenhum registro carregado.")

    def _clear_for_restricted_access(self) -> None:
        """Limpa grade, seleções e sugestões ao perder AUDIT_READ (J10-06)."""
        self._has_read_access = False
        self.current_logs = []
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.combo_entity.clear()
        self.combo_entity.addItem("Todas as Entidades", None)
        self._user_suggestions_model.setStringList([])
        self.lbl_count.setText("Sem permissão para consultar a trilha de auditoria.")
        self._update_action_states()

    def _update_distinct_entities(self) -> None:
        current_choice = self.combo_entity.currentData()
        entities = self.audit_service.get_distinct_entities()
        self.combo_entity.clear()
        self.combo_entity.addItem("Todas as Entidades", None)
        # Texto em português; o dado continua o nome gravado, usado no filtro.
        for ent in sorted(entities, key=lambda name: audit_entity_label(name).casefold()):
            self.combo_entity.addItem(audit_entity_label(ent), ent)
        idx = self.combo_entity.findData(current_choice) if current_choice is not None else -1
        if idx >= 0:
            self.combo_entity.setCurrentIndex(idx)

    def _update_distinct_users(self) -> None:
        users = self.audit_service.get_distinct_users()
        self._user_suggestions_model.setStringList(users)

    def _validate_period(self) -> tuple[date, date] | None:
        q_date_from = self.date_from.date()
        q_date_to = self.date_to.date()
        start_d = date(q_date_from.year(), q_date_from.month(), q_date_from.day())
        end_d = date(q_date_to.year(), q_date_to.month(), q_date_to.day())
        if start_d > end_d:
            QMessageBox.warning(
                self,
                "Período Inválido",
                "A data inicial não pode ser posterior à data final. Ajuste o período e tente novamente.",
            )
            return None
        return start_d, end_d

    def _get_filter_dto(self, *, limit: int = AUDIT_TABLE_LIMIT) -> AuditLogFilterDTO:
        q_date_from = self.date_from.date()
        q_date_to = self.date_to.date()
        start_d = date(q_date_from.year(), q_date_from.month(), q_date_from.day())
        end_d = date(q_date_to.year(), q_date_to.month(), q_date_to.day())

        raw_act = self.combo_action.currentData()
        act = AuditAction(raw_act) if raw_act is not None else None
        ent = self.combo_entity.currentData()
        usr = self.input_user.text().strip() or None

        return AuditLogFilterDTO(
            start_date=start_d,
            end_date=end_d,
            action=act,
            entity_name=ent,
            user=usr,
            limit=limit,
            offset=0,
        )

    def refresh(self) -> None:
        """Carrega e renderiza os logs conforme filtros aplicados."""
        if self._validate_period() is None:
            return

        filter_dto = self._get_filter_dto(limit=AUDIT_TABLE_LIMIT)
        try:
            self._update_distinct_entities()
            self._update_distinct_users()
            # Recompõe filtro caso a lista de entidades tenha atualizado o índice selecionado
            filter_dto = self._get_filter_dto(limit=AUDIT_TABLE_LIMIT)
            self.current_logs = self.audit_service.query_logs(filter_dto)
            total_count = self.audit_service.count_logs(filter_dto)
        except (PermissionDeniedError, UnauthenticatedError) as exc:
            logger.warning("Acesso negado ao consultar trilha de auditoria: %s", exc)
            self._clear_for_restricted_access()
            QMessageBox.warning(
                self,
                "Acesso Restrito",
                "Seu perfil não tem permissão para consultar a trilha de auditoria.",
            )
            return
        except CooperaDomainError as exc:
            logger.warning("Consulta de auditoria recusada: %s", exc)
            QMessageBox.warning(
                self,
                "Consulta de Auditoria",
                plain_error_text(exc, action="consultar a trilha de auditoria"),
            )
            return
        except Exception as exc:
            logger.warning("Erro inesperado ao consultar auditoria: %s", exc)
            QMessageBox.critical(
                self,
                "Erro ao Consultar Auditoria",
                "Não foi possível consultar a trilha de auditoria. Tente novamente.",
            )
            return

        self._has_read_access = True

        self.table.setUpdatesEnabled(False)
        self.table.setSortingEnabled(False)
        try:
            self.table.clearSelection()
            self.table.setRowCount(0)
            self.table.setRowCount(len(self.current_logs))
            for row, log in enumerate(self.current_logs):
                ts_utc = (
                    log.timestamp.replace(tzinfo=UTC)
                    if log.timestamp.tzinfo is None
                    else log.timestamp.astimezone(UTC)
                )
                item_ts = _ChronologicalTableItem(log.formatted_timestamp, ts_utc.timestamp())
                item_ts.setData(Qt.ItemDataRole.UserRole, log)
                item_ts.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

                item_user = QTableWidgetItem(log.user)
                item_user.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

                item_act = QTableWidgetItem(log.action_label)
                item_act.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

                # Estilo sutil por ação
                if log.action in (AuditAction.DELETE, AuditAction.LOGIN_FAILED):
                    item_act.setForeground(Qt.GlobalColor.red)
                elif log.action in (AuditAction.CREATE, AuditAction.BACKUP_CREATED):
                    item_act.setForeground(Qt.GlobalColor.darkGreen)

                item_ent = QTableWidgetItem(log.entity_label)
                item_ent.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

                item_id = QTableWidgetItem(log.entity_id[:16] + "..." if len(log.entity_id) > 16 else log.entity_id)
                item_id.setToolTip(log.entity_id)
                item_id.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

                readable_full = format_audit_details_summary(log.details_json, max_chars=240)
                snippet = format_audit_details_summary(log.details_json, max_chars=96)
                item_det = QTableWidgetItem(snippet)
                item_det.setToolTip(as_wrapped_tooltip(readable_full))
                item_det.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

                self.table.setItem(row, 0, item_ts)
                self.table.setItem(row, 1, item_user)
                self.table.setItem(row, 2, item_act)
                self.table.setItem(row, 3, item_ent)
                self.table.setItem(row, 4, item_id)
                self.table.setItem(row, 5, item_det)
        finally:
            self.table.setSortingEnabled(True)
            self.table.setUpdatesEnabled(True)
        finalize_table_display(self.table)

        shown = len(self.current_logs)
        if total_count == 0:
            self.lbl_count.setText("Nenhum registro de auditoria encontrado para os filtros aplicados.")
        elif total_count > shown:
            self.lbl_count.setText(
                f"Mostrando os {shown} registros mais recentes de {total_count} encontrados no período. "
                "Refine os filtros ou exporte para ver o resultado completo."
            )
        else:
            self.lbl_count.setText(
                f"Exibindo {shown} {plural(shown, 'registro encontrado', 'registros encontrados')} no período."
            )
        self._update_action_states()

    def _clear_filters(self) -> None:
        self.date_from.setDate(QDate.currentDate().addDays(-30))
        self.date_to.setDate(QDate.currentDate())
        self.combo_action.setCurrentIndex(0)
        self.combo_entity.setCurrentIndex(0)
        self.input_user.clear()
        self.refresh()

    def _check_books(self) -> None:
        """Refaz as contas gravadas e mostra o que não fecha. Não altera nada."""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result = self.books_check_service.run()
        except CooperaDomainError as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Conferência não realizada", str(e))
            return
        except Exception:
            QApplication.restoreOverrideCursor()
            logger.exception("Falha ao conferir os números gravados")
            QMessageBox.critical(self, "Conferência não realizada", "Não foi possível ler os registros. Tente de novo.")
            return
        QApplication.restoreOverrideCursor()
        BooksCheckDialog(result, self).exec()

    def _open_details(self) -> None:
        log = self._selected_log()
        if log is None:
            QMessageBox.information(self, "Aviso", "Selecione um registro na tabela para visualizar os detalhes.")
            return

        dialog = AuditDetailsDialog(log=log, parent=self)
        dialog.exec()

    def _prepare_export(self, *, extension: str) -> tuple[AuditLogFilterDTO, str] | None:
        """Valida período, permissão, quantidade (0 e >10.000) e devolve filtro e nome sugerido."""
        period = self._validate_period()
        if period is None:
            return None
        start_d, end_d = period

        if not SessionContext.has_permission(Permission.AUDIT_EXPORT):
            if not SessionContext.has_permission(Permission.AUDIT_READ):
                self._clear_for_restricted_access()
            else:
                self._update_action_states()
            QMessageBox.warning(
                self,
                "Permissão Insuficiente",
                "Seu perfil não tem permissão para exportar a trilha de auditoria.",
            )
            return None

        export_filter = self._get_filter_dto(limit=MAX_AUDIT_EXPORT_ROWS)
        try:
            total = self.audit_service.count_logs(export_filter)
        except (PermissionDeniedError, UnauthenticatedError) as exc:
            logger.warning("Permissão negada ao contar auditoria para exportação: %s", exc)
            self._clear_for_restricted_access()
            QMessageBox.warning(
                self,
                "Acesso Restrito",
                "Seu perfil não tem permissão para consultar ou exportar a trilha de auditoria.",
            )
            return None
        except CooperaDomainError as exc:
            logger.warning("Pré-validação de exportação de auditoria recusada: %s", exc)
            QMessageBox.warning(
                self,
                "Exportação Não Realizada",
                plain_error_text(exc, action="exportar a trilha de auditoria"),
            )
            return None
        except Exception as exc:
            logger.warning("Erro inesperado ao preparar exportação de auditoria: %s", exc)
            QMessageBox.critical(
                self,
                "Erro na Exportação",
                "Não foi possível preparar a exportação da trilha de auditoria. Tente novamente.",
            )
            return None

        if total == 0:
            QMessageBox.information(
                self,
                "Exportar Auditoria",
                "Nenhum registro encontrado para os filtros aplicados.",
            )
            return None

        if total > MAX_AUDIT_EXPORT_ROWS:
            QMessageBox.warning(
                self,
                "Exportação Acima do Limite",
                f"Foram encontrados {total} registros, acima do limite de {MAX_AUDIT_EXPORT_ROWS} por exportação.\n\n"
                "Restrinja o período ou os filtros antes de exportar.",
            )
            return None

        suggested = str(Path.home() / f"Auditoria_{start_d.isoformat()}_a_{end_d.isoformat()}.{extension}")
        return export_filter, suggested

    def _handle_export_error(self, exc: Exception) -> None:
        logger.warning("Falha na exportação da auditoria: %s", exc)
        if isinstance(exc, (PermissionDeniedError, UnauthenticatedError)):
            if not SessionContext.has_permission(Permission.AUDIT_READ):
                self._clear_for_restricted_access()
            else:
                self._update_action_states()
            QMessageBox.warning(
                self,
                "Permissão Insuficiente",
                "Seu perfil não tem permissão para exportar a trilha de auditoria.",
            )
            return
        if isinstance(exc, CooperaDomainError):
            QMessageBox.warning(
                self,
                "Exportação Não Realizada",
                plain_error_text(exc, action="exportar a trilha de auditoria"),
            )
            return
        QMessageBox.critical(
            self,
            "Erro na Exportação",
            "Não foi possível gravar o arquivo de auditoria. Confira a pasta de destino e tente novamente.",
        )

    def _export_csv(self) -> None:
        prepared = self._prepare_export(extension="csv")
        if prepared is None:
            return
        export_filter, suggested_name = prepared

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Salvar Trilha de Auditoria em CSV",
            default_export_path(suggested_name),
            "Arquivos CSV (*.csv)",
        )
        if not file_path:
            return

        try:
            saved_path = self.audit_service.export_audit_csv(export_filter, file_path)
            QMessageBox.information(
                self,
                "Exportação Concluída",
                f"Trilha de auditoria exportada com sucesso em CSV:\n{saved_path}",
            )
        except Exception as exc:
            self._handle_export_error(exc)

    def _export_xlsx(self) -> None:
        prepared = self._prepare_export(extension="xlsx")
        if prepared is None:
            return
        export_filter, suggested_name = prepared

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Salvar Trilha de Auditoria em Planilha Excel",
            default_export_path(suggested_name),
            "Planilhas Excel (*.xlsx)",
        )
        if not file_path:
            return

        try:
            saved_path = self.audit_service.export_audit_xlsx(export_filter, file_path)
            QMessageBox.information(
                self,
                "Exportação Concluída",
                f"Trilha de auditoria exportada com sucesso em Excel:\n{saved_path}",
            )
        except Exception as exc:
            self._handle_export_error(exc)
