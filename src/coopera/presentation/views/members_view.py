# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Visão completa do módulo de gestão de Cooperados."""

import logging
from datetime import date

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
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

from coopera.application.dtos import MemberDTO
from coopera.application.member_account_service import MemberAccountService
from coopera.application.member_service import MemberService
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import Permission
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.screen_feedback import (
    finish_correction,
    reads_screen,
    refresh_after_save,
    try_save,
)
from coopera.presentation.components.table_utils import (
    SortableTableItem,
    code_sort_key,
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.dialogs.member_account_dialog import MemberAccountDialog
from coopera.presentation.dialogs.member_dialog import MemberDialog
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_count, plural

logger = logging.getLogger(__name__)


class MembersView(QWidget):
    """Tela de listagem, busca, cadastro, edição e inativação de cooperados rurais."""

    def __init__(
        self,
        member_service: MemberService,
        parent=None,
        *,
        member_account_service: MemberAccountService | None = None,
    ):
        super().__init__(parent)
        self.member_service = member_service
        self.member_account_service = member_account_service
        self.current_members: list[MemberDTO] = []
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._on_search_changed)
        self._init_ui()
        guard_consult_mode(self.btn_new, self.btn_edit, self.btn_toggle_active)

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(12)

        # Linha 1: Campo de Busca e Filtro (preserva espaço amplo em 980x620)
        search_bar = QHBoxLayout()
        search_bar.setSpacing(12)

        self.search_input = QLineEdit()
        self.search_input.setAccessibleName("Pesquisar cooperados por nome, comunidade, código ou CPF")
        self.search_input.setPlaceholderText("Pesquisar por nome, comunidade, código ou CPF...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._schedule_search)
        self.search_input.returnPressed.connect(self._execute_search_now)
        search_bar.addWidget(self.search_input, 1)

        self.active_only_check = QCheckBox("Apenas ativos")
        self.active_only_check.setAccessibleName("Filtrar apenas cooperados ativos")
        self.active_only_check.stateChanged.connect(self._execute_search_now)
        search_bar.addWidget(self.active_only_check)
        layout.addLayout(search_bar)

        # Linha 2: Botões de Ação
        actions_bar = WrappingBar()
        actions_bar.setSpacing(10)

        self.btn_new = QPushButton("+ Novo Cooperado")
        self.btn_new.setObjectName("primaryBtn")
        self.btn_new.clicked.connect(self.open_new_member_dialog)

        self.btn_edit = QPushButton("Editar")
        self.btn_edit.setObjectName("secondaryBtn")
        self.btn_edit.clicked.connect(self.open_edit_member_dialog)

        self.btn_toggle_active = QPushButton("Ativar / Inativar")
        self.btn_toggle_active.setObjectName("secondaryBtn")
        self.btn_toggle_active.clicked.connect(self.toggle_member_status)

        self.btn_member_account = QPushButton("Conta Individual", self)
        self.btn_member_account.setObjectName("secondaryBtn")
        self.btn_member_account.setAccessibleName("Abrir conta operacional individual do cooperado selecionado")
        self.btn_member_account.setEnabled(False)
        self.btn_member_account.setVisible(self.member_account_service is not None)
        self.btn_member_account.clicked.connect(self.open_member_account_dialog)

        self.btn_refresh = QPushButton("Atualizar")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh)

        actions_bar.addWidget(self.btn_new)
        actions_bar.addWidget(self.btn_edit)
        actions_bar.addWidget(self.btn_toggle_active)
        actions_bar.addWidget(self.btn_member_account)
        actions_bar.addStretch(1)
        actions_bar.addWidget(self.btn_refresh)
        layout.addLayout(actions_bar)

        # Tabela de Cooperados (sem esmagamento de "Nome do Cooperado" em 980x620)
        self.table = QTableWidget(0, 7)
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de cooperados")
        self.table.setHorizontalHeaderLabels([
            "Código",
            "Nome do Cooperado",
            "CPF",
            "Telefone",
            "Comunidade / Localidade",
            "Data Ingresso",
            "Situação",
        ])
        configure_responsive_table(
            self.table,
            {0: 84, 1: 205, 2: 118, 3: 118, 4: 175, 5: 108, 6: 82},
            fit_content_cols=(0, 2, 5, 6),
            stretch_col=1,
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)  # o padrão do Qt abre do maior para o menor
        self.table.verticalHeader().setVisible(False)
        self.table.setToolTip("Dica: dê duplo clique em um cooperado para abrir a Conta Individual.")
        self.table.doubleClicked.connect(self._on_table_double_clicked)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)

        layout.addWidget(self.table)

        # Barra de Status no rodapé da tabela
        self.status_bar = QLabel("Carregando cooperados...")
        self.status_bar.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.status_bar)

    def reset_session(self) -> None:
        """Limpa pesquisa, filtros, seleção e registros ao encerrar ou trocar sessão."""
        if self._search_timer.isActive():
            self._search_timer.stop()
        self.search_input.blockSignals(True)
        self.active_only_check.blockSignals(True)
        try:
            self.search_input.clear()
            self.active_only_check.setChecked(False)
        finally:
            self.search_input.blockSignals(False)
            self.active_only_check.blockSignals(False)
        self.current_members = []
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.status_bar.setText("Nenhum cooperado carregado.")
        self._update_buttons_state()

    def _schedule_search(self) -> None:
        """Agenda a busca após curta pausa na digitação para evitar consultas por tecla."""
        self._search_timer.start()

    def _execute_search_now(self) -> None:
        """Executa a busca imediatamente (ex.: Enter ou alteração de filtro)."""
        if self._search_timer.isActive():
            self._search_timer.stop()
        self._on_search_changed()

    def clear_unread(self) -> None:
        self.current_members = []
        self.status_bar.setText("Cooperados não carregados.")
        self._update_buttons_state()

    @reads_screen
    def _on_search_changed(self) -> None:
        if not SessionContext.is_authenticated() or not SessionContext.has_permission(Permission.MEMBER_READ):
            self.current_members = []
            self.table.clearSelection()
            self.table.setRowCount(0)
            self.status_bar.setText("Seu perfil não tem permissão para consultar cooperados.")
            self._update_buttons_state()
            return
        query = self.search_input.text().strip()
        active_only = self.active_only_check.isChecked()
        self.current_members = self.member_service.search_members(query, active_only=active_only)
        self._populate_table()

    @reads_screen
    def refresh(self) -> None:
        """Recarrega a lista de cooperados do banco SQLite preservando a seleção atual."""
        self._execute_search_now()

    def _populate_table(self) -> None:
        selected_member = self._get_selected_member()
        selected_id = selected_member.id if selected_member is not None else None

        self.table.setUpdatesEnabled(False)
        self.table.setSortingEnabled(False)
        try:
            self.table.setRowCount(0)
            self.table.setRowCount(len(self.current_members))
            for row, m in enumerate(self.current_members):
                item_code = SortableTableItem(m.internal_code or "-", code_sort_key(m.internal_code))
                item_code.setData(Qt.ItemDataRole.UserRole, m)
                item_name = QTableWidgetItem(m.name)
                item_cpf = QTableWidgetItem(m.formatted_cpf or "-")
                item_phone = QTableWidgetItem(m.formatted_phone or "-")
                item_comm = QTableWidgetItem(m.community or "-")
                item_date = SortableTableItem(
                    m.formatted_admission_date or "-", m.admission_date or date.min
                )
                item_status = QTableWidgetItem(m.status_label)

                if m.is_active:
                    item_status.setForeground(QColor(palette.income_green))
                else:
                    item_status.setForeground(QColor(palette.text_muted))

                self.table.setItem(row, 0, item_code)
                self.table.setItem(row, 1, item_name)
                self.table.setItem(row, 2, item_cpf)
                self.table.setItem(row, 3, item_phone)
                self.table.setItem(row, 4, item_comm)
                self.table.setItem(row, 5, item_date)
                self.table.setItem(row, 6, item_status)
        finally:
            self.table.setSortingEnabled(True)
            self.table.setUpdatesEnabled(True)
        finalize_table_display(self.table)

        if selected_id is not None:
            for row in range(self.table.rowCount()):
                item = self.table.item(row, 0)
                member = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
                if isinstance(member, MemberDTO) and member.id == selected_id:
                    self.table.selectRow(row)
                    break

        total = len(self.current_members)
        active_count = sum(1 for m in self.current_members if m.is_active)
        has_filter = bool(self.search_input.text().strip()) or self.active_only_check.isChecked()
        if total == 0 and has_filter:
            self.status_bar.setText("Nenhum cooperado encontrado para essa busca.")
        elif total == 0:
            self.status_bar.setText("Nenhum cooperado cadastrado ainda.")
        else:
            self.status_bar.setText(
                f"Exibindo {format_count(total)} {plural(total, 'cooperado', 'cooperados')} "
                f"({format_count(active_count)} {plural(active_count, 'ativo', 'ativos')})."
            )
        self._update_buttons_state()

    def _get_selected_member(self) -> MemberDTO | None:
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            return None
        row_idx = selected_rows[0].row()
        item = self.table.item(row_idx, 0)
        if item is not None:
            data = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(data, MemberDTO):
                return data
        return None

    def _on_selection_changed(self) -> None:
        self._update_buttons_state()

    def _can_read_member_account(self) -> bool:
        return (
            self.member_account_service is not None
            and SessionContext.has_permission(Permission.MEMBER_READ)
            and SessionContext.has_permission(Permission.FINANCE_READ)
        )

    def _on_table_double_clicked(self) -> None:
        """Abre edição se permitido ou a Conta Individual em leitura (DP-04/DP-05)."""
        if self.btn_edit.isEnabled():
            self.open_edit_member_dialog()
        elif self._can_read_member_account():
            self.open_member_account_dialog()

    def _update_buttons_state(self) -> None:
        selected = self._get_selected_member() is not None
        can_write = SessionContext.has_permission(Permission.MEMBER_WRITE)
        set_action_state(
            self.btn_new,
            can_write,
            "Seu perfil não tem permissão para cadastrar cooperados.",
        )
        write_reason = (
            "Seu perfil não tem permissão para alterar cooperados."
            if not can_write
            else "Selecione um cooperado na tabela primeiro."
        )
        set_action_state(self.btn_edit, selected and can_write, write_reason)
        set_action_state(self.btn_toggle_active, selected and can_write, write_reason)
        can_read_account = self._can_read_member_account()
        acct_reason = (
            "Seu perfil não tem permissão para consultar dados financeiros da conta individual."
            if not can_read_account
            else "Selecione um cooperado na tabela primeiro."
        )
        set_action_state(self.btn_member_account, selected and can_read_account, acct_reason)

    def _load_known_communities(self) -> list[str]:
        list_fn = getattr(self.member_service, "list_communities", None)
        if not callable(list_fn):
            return []
        try:
            values = list_fn()
        except Exception:
            return []
        return [v for v in values if isinstance(v, str)] if isinstance(values, list) else []

    def open_member_account_dialog(self) -> None:
        """Abre a conta operacional individual consolidada do cooperado selecionado."""
        if not self._can_read_member_account():
            return
        selected = self._get_selected_member()
        if not selected:
            QMessageBox.information(self, "Aviso", "Selecione um cooperado na tabela para consultar a conta.")
            return
        dlg = MemberAccountDialog(self.member_account_service, selected, parent=self)
        dlg.exec()

    def open_new_member_dialog(self) -> None:
        """Abre modal para cadastrar novo cooperado (preserva entradas se houver erro de validação)."""
        if not SessionContext.has_permission(Permission.MEMBER_WRITE):
            return
        dialog = MemberDialog(
            parent=self, communities=self._load_known_communities(), namesakes=self.member_service.list_namesakes
        )
        while dialog.exec():
            dto = dialog.get_create_dto()
            if try_save(self, self.member_service.create_member, dto, refused="Erro de Validação"):
                QMessageBox.information(self, "Sucesso", f"Cooperado '{dto.name}' cadastrado com sucesso!")
                refresh_after_save(self, self.refresh)
                break

    def open_edit_member_dialog(self) -> None:
        """Abre modal para editar cooperado selecionado (preserva entradas se houver erro)."""
        if not SessionContext.has_permission(Permission.MEMBER_WRITE):
            return
        selected = self._get_selected_member()
        if not selected:
            QMessageBox.information(self, "Aviso", "Selecione um cooperado na tabela para editar.")
            return

        dialog = MemberDialog(
            member=selected, parent=self, communities=self._load_known_communities(),
            namesakes=lambda name: self.member_service.list_namesakes(name, exclude_id=selected.id),
        )
        while dialog.exec():
            dto = dialog.get_update_dto()
            if selected.is_active and not dto.is_active and not self._confirm_deactivation(selected):
                continue
            saved = try_save(
                self, self.member_service.update_member, dto, refused="Erro ao Atualizar", expected_version=selected.version
            )
            if saved:
                QMessageBox.information(self, "Sucesso", "Dados do cooperado atualizados!")
            if finish_correction(self, saved, self.refresh):
                break

    def _confirm_deactivation(self, member: MemberDTO) -> bool:
        """Pede a confirmação dizendo o que ainda está guardado ou em aberto no nome do cooperado (D3)."""
        message = f"Deseja inativar o cooperado '{member.name}'?\n\n"
        if self.member_account_service is not None:
            try:
                lines = self.member_account_service.open_matters(member.id).lines
            except Exception:
                logger.exception("Falha ao ler o que o cooperado tem em aberto")
                lines = ("Não foi possível ler o que ele tem em aberto. Confira a conta dele antes.",)
            if lines:
                message += "Atenção:\n" + "\n".join(f"• {line}" for line in lines) + "\n\n"
        message += "O histórico de produção e financeiro será preservado, e ele pode ser reativado depois."
        answer = QMessageBox.question(
            self,
            "Confirmar Inativação",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def toggle_member_status(self) -> None:
        """Alterna a situação do cooperado selecionado entre Ativo e Inativo."""
        if not SessionContext.has_permission(Permission.MEMBER_WRITE):
            return
        selected = self._get_selected_member()
        if not selected:
            return

        if selected.is_active:
            if not self._confirm_deactivation(selected):
                return
            saved = try_save(
                self, self.member_service.deactivate_member, selected.id,
                refused="Não Permitido", expected_version=selected.version,
            )
            finish_correction(self, saved, self.refresh)
        else:
            confirm = QMessageBox.question(
                self,
                "Confirmar Reativação",
                f"Deseja reativar o cooperado '{selected.name}'?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
            saved = try_save(
                self, self.member_service.activate_member, selected.id,
                refused="Não Permitido", expected_version=selected.version,
            )
            finish_correction(self, saved, self.refresh)
