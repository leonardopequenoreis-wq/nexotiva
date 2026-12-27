# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Tela de gerenciamento de cópias de segurança (Backup) e restauração segura (COOPERA v0.6)."""

from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coopera.application.backup_service import BackupService
from coopera.application.dtos import BackupMetadataDTO, UserDTO
from coopera.application.restore_coordinator import RestoreCoordinator
from coopera.application.session_context import SessionContext
from coopera.domain.backup_exceptions import BackupKeyUnavailableError, RecoveryPhraseRequiredError
from coopera.domain.exceptions import (
    AccountLockedError,
    CooperaDomainError,
    InvalidCredentialsError,
    PermissionDeniedError,
    UnauthenticatedError,
)
from coopera.domain.value_objects import Permission
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.background_task import (
    NonClosableProgressDialog,
    run_in_background,
)
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.components.password_visibility import forget_passwords
from coopera.presentation.components.responsive_layout import (
    CompactTableWidget,
    keep_rows_visible,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import file_reason, plain_reason
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.dialogs.backup_protection_dialog import BackupProtectionDialog
from coopera.presentation.dialogs.confirm_restore_dialog import ConfirmRestoreDialog
from coopera.presentation.dialogs.recovery_phrase_dialog import RecoveryPhraseDialog
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_count, format_date, plural
from coopera.utils.storage_failure import storage_failure


def format_backup_success_message(dto: BackupMetadataDTO, *, quick: bool = False) -> str:
    """Formata mensagem padronizada de sucesso para cópia manual ou Backup Rápido (Decisão 5)."""
    lead = (
        "Cópia de segurança automática criada com sucesso:"
        if quick
        else "Cópia de segurança gerada com sucesso:"
    )
    members_noun = plural(dto.members_count, "cooperado", "cooperados")
    return (
        f"{lead}\n{dto.file_name}\n\n"
        f"Tamanho: {dto.formatted_size}\n"
        f"Local: {dto.file_path}\n"
        f"Conteúdo: {dto.members_count} {members_noun}"
        + (f"\nProtegida pela folha de recuperação {dto.recovery_sheet_code}" if dto.recovery_sheet_code else "")
    )


class BackupWorker(QThread):
    """Worker assíncrono para criação de backup com callback de progresso."""
    progress_changed = Signal(int, int)
    finished_success = Signal(object)
    finished_error = Signal(str)

    def __init__(
        self,
        backup_service: BackupService,
        destination_dir: Path | None = None,
        user: UserDTO | None = None,
    ):
        super().__init__()
        self.backup_service = backup_service
        self.destination_dir = destination_dir
        self.user = user
        self.last_error_is_domain = False

    def run(self) -> None:
        self.last_error_is_domain = False
        try:
            if not self.user:
                self.last_error_is_domain = True
                raise UnauthenticatedError(
                    "Operação rejeitada: nenhum operador autenticado para a tarefa de backup."
                )

            def on_progress(remaining: int, total: int) -> None:
                self.progress_changed.emit(remaining, total)

            with SessionContext.scope_user(self.user):
                dto = self.backup_service.create_backup(
                    destination_dir=self.destination_dir,
                    progress_callback=on_progress,
                )
            self.finished_success.emit(dto)
        except Exception as exc:
            # Esperado: recusa nossa, pasta, pendrive ou disco. O resto é falha do programa.
            self.last_error_is_domain = isinstance(exc, CooperaDomainError | OSError) or storage_failure(exc) is not None
            self.finished_error.emit(file_reason(
                exc,
                "A cópia não foi feita, e os seus dados continuam como estavam. Confira a pasta ou o pendrive e "
                "tente de novo.",
            ))


class RestoreWorker(QThread):
    """Worker assíncrono para orquestração da restauração transacional."""
    finished_success = Signal(object)
    finished_error = Signal(str)
    invalid_password = Signal(str)
    account_locked = Signal(str)  # C-14 (Inc 182): a conta foi bloqueada e a sessão encerrada

    def __init__(
        self,
        restore_coordinator: RestoreCoordinator,
        backup_file_path: Path,
        user: UserDTO | None = None,
        *,
        allow_unverified_origin: bool = False,
        expected_db_sha256: str | None = None,
        expected_archive_sha256: str | None = None,
        operator_password: str | None = None,
        recovery_phrase: str | None = None,
    ):
        super().__init__()
        self.operator_password = operator_password
        self.recovery_phrase = recovery_phrase
        self.restore_coordinator = restore_coordinator
        self.backup_file_path = backup_file_path
        self.user = user
        self.allow_unverified_origin = allow_unverified_origin
        self.expected_db_sha256 = expected_db_sha256
        self.expected_archive_sha256 = expected_archive_sha256
        self.last_error_is_domain = False
        self.last_error_cleared_session = False
        self.last_error_rollback_failed = False

    def run(self) -> None:
        self.last_error_is_domain = False
        self.last_error_cleared_session = False
        self.last_error_rollback_failed = False
        try:
            if not self.user:
                self.last_error_is_domain = True
                raise UnauthenticatedError(
                    "Operação rejeitada: nenhum operador autenticado para a tarefa de restauração."
                )

            with SessionContext.scope_user(self.user):
                try:
                    result = self.restore_coordinator.restore_backup(
                        self.backup_file_path,
                        allow_unverified_origin=self.allow_unverified_origin,
                        expected_db_sha256=self.expected_db_sha256,
                        expected_archive_sha256=self.expected_archive_sha256,
                        operator_password=self.operator_password,
                        recovery_phrase=self.recovery_phrase,
                    )
                except AccountLockedError as exc:
                    self.last_error_is_domain = True
                    self.last_error_cleared_session = True
                    self.account_locked.emit(str(exc))
                    return
                except InvalidCredentialsError as exc:
                    self.last_error_is_domain = True
                    self.last_error_cleared_session = not SessionContext.is_authenticated()
                    self.invalid_password.emit(str(exc))
                    return
                except Exception as exc:
                    err_text = str(exc)
                    self.last_error_rollback_failed = "rollback de emergência" in err_text.lower()
                    self.last_error_is_domain = (
                        isinstance(exc, (CooperaDomainError, PermissionError, OSError))
                        and not self.last_error_rollback_failed
                    )
                    self.last_error_cleared_session = not SessionContext.is_authenticated()
                    self.finished_error.emit(err_text)
                    return
            self.finished_success.emit(result)
        except Exception as exc:
            self.finished_error.emit(str(exc))
        finally:
            # S-26 (24/12/2026): a tela guarda o objeto da tarefa; a senha e a frase não ficam junto.
            self.operator_password = self.recovery_phrase = None


class BackupView(QWidget):
    """Tela de controle de backups físicos e restauração com validação de segurança."""

    restore_completed = Signal()
    session_locked = Signal()  # C-14 (Inc 182): a janela principal encerra a sessão e volta ao login
    session_reauth_required = Signal()  # J8-00: rollback concluído encerrou a sessão; volta ao login

    def __init__(
        self,
        backup_service: BackupService,
        restore_coordinator: RestoreCoordinator,
        parent=None,
    ):
        super().__init__(parent)
        self.backup_service = backup_service
        self.restore_coordinator = restore_coordinator
        self.worker: QThread | None = None
        self._session_epoch = 0
        self._worker_session_epoch: int | None = None
        self._restore_modal: QProgressDialog | None = None
        self._active_restore_dialog: ConfirmRestoreDialog | None = None
        self._pending_restore_context: dict | None = None
        self._init_ui()

    def reset_session(self) -> None:
        """Invalida resultados tardios de workers e limpa tabela/avisos ao encerrar sessão."""
        self._session_epoch += 1
        self._close_restore_modal()
        self._reset_progress_bar()
        self._clear_pending_restore()
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.backup_health_label.setText("")
        self.footer_label.setText("")
        self._apply_permission_states(busy=False)

    def _init_ui(self) -> None:
        main_layout = scrollable_page_layout(self)
        main_layout.setContentsMargins(16, 14, 16, 16)
        main_layout.setSpacing(12)

        # Barra de Descrição Superior (seletor #objectName evita vazamento de estilo — E4-15)
        desc_box = QFrame()
        desc_box.setObjectName("backupDescBox")
        desc_box.setStyleSheet(
            f"QFrame#backupDescBox {{ background-color: {palette.primary_light}; "
            f"border-left: 4px solid {palette.primary}; border-radius: 6px; padding: 10px; }}"
        )
        desc_layout = QVBoxLayout(desc_box)
        desc_layout.setContentsMargins(10, 4, 10, 4)
        desc_title = QLabel("Cópias de Segurança e Restauração")
        desc_title.setStyleSheet(
            f"font-size: 15px; font-weight: bold; color: {palette.primary_dark}; "
            "background: transparent; border: none;"
        )
        desc_text = QLabel(
            "Guarde uma cópia dos dados (.coopera-backup) no computador ou em um pendrive. "
            "Ao restaurar, o sistema confere o arquivo e cria uma cópia de emergência dos dados atuais."
        )
        desc_text.setStyleSheet(
            f"font-size: 12px; color: {palette.text_secondary}; background: transparent; border: none;"
        )
        desc_text.setWordWrap(True)
        desc_layout.addWidget(desc_title)
        desc_layout.addWidget(desc_text)
        self.backup_health_label = QLabel("")
        self.backup_health_label.setWordWrap(True)
        self.backup_health_label.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {palette.primary_dark}; "
            "background: transparent; border: none; margin-top: 2px;"
        )
        desc_layout.addWidget(self.backup_health_label)
        main_layout.addWidget(desc_box)

        # Painel de Ações Rápidas
        actions_box = QHBoxLayout()
        actions_box.setSpacing(12)

        # Card de Criação (seletor #backupCreateCard — E4-15)
        card_create = QFrame()
        card_create.setObjectName("backupCreateCard")
        card_create.setStyleSheet(
            f"QFrame#backupCreateCard {{ background-color: #FFFFFF; border: 1px solid {palette.border}; "
            f"border-top: 4px solid {palette.primary}; border-radius: 8px; padding: 12px; }}"
        )
        c_layout = QVBoxLayout(card_create)
        c_layout.setSpacing(8)
        c_hdr = QHBoxLayout()
        c_hdr.setSpacing(6)
        c_ico = QLabel()
        c_ico.setStyleSheet("background: transparent; border: none;")
        c_ico.setPixmap(load_sidebar_icon("backup", color=palette.primary, size=18).pixmap(18, 18))
        c_title = QLabel("Criar Cópia de Segurança")
        c_title.setStyleSheet("font-size: 14px; font-weight: bold; color: #0F172A; background: transparent; border: none;")
        c_hdr.addWidget(c_ico)
        c_hdr.addWidget(c_title, 1)
        c_layout.addLayout(c_hdr)
        c_desc = QLabel("Gera um pacote .coopera-backup com o estado atual de cooperados, produção, finanças e custos.")
        c_desc.setStyleSheet("font-size: 12px; color: #475569; background: transparent; border: none;")
        c_desc.setWordWrap(True)
        c_layout.addWidget(c_desc)

        btn_box_c = QVBoxLayout()
        btn_box_c.setSpacing(6)
        btn_row_top = WrappingBar()
        btn_row_top.setSpacing(6)
        self.btn_create_local = QPushButton("Criar na Pasta Padrão")
        self.btn_create_local.setObjectName("primaryBtn")
        self.btn_create_local.setAccessibleName("Criar cópia de segurança manual na pasta padrão")
        self.btn_create_local.setToolTip(
            "Gera imediatamente uma nova cópia manual na pasta padrão,\n"
            "preservada sem remoção automática."
        )
        self.btn_create_local.clicked.connect(self._create_local_backup)
        btn_row_top.addWidget(self.btn_create_local, 1)

        self.btn_quick_backup = QPushButton("Backup Rápido")
        self.btn_quick_backup.setObjectName("secondaryBtn")
        self.btn_quick_backup.setAccessibleName("Executar backup rápido automático com retenção")
        self.btn_quick_backup.setToolTip(
            "Cria uma cópia automática somente quando a última tiver 7 dias ou mais,\n"
            "mantendo até 5 cópias automáticas."
        )
        self.btn_quick_backup.clicked.connect(self._run_quick_backup)
        btn_row_top.addWidget(self.btn_quick_backup)
        btn_box_c.addLayout(btn_row_top)

        self.btn_create_custom = QPushButton("Escolher Destino / Pendrive...")
        self.btn_create_custom.setObjectName("secondaryBtn")
        self.btn_create_custom.setAccessibleName("Escolher pasta ou pendrive para criar cópia de segurança")
        self.btn_create_custom.setToolTip("Salva uma cópia manual em outra pasta ou em um pendrive.")
        self.btn_create_custom.clicked.connect(self._create_external_backup)
        btn_box_c.addWidget(self.btn_create_custom)
        c_layout.addLayout(btn_box_c)

        # Um pouco mais largo que o vizinho: com 980 px de janela os dois botões cabem na mesma linha.
        actions_box.addWidget(card_create, 6)

        # Card de Restauração (seletor #backupRestoreCard — E4-15)
        card_restore = QFrame()
        card_restore.setObjectName("backupRestoreCard")
        card_restore.setStyleSheet(
            f"QFrame#backupRestoreCard {{ background-color: #FFFFFF; border: 1px solid {palette.border}; "
            f"border-top: 4px solid {palette.warning_amber}; border-radius: 8px; padding: 12px; }}"
        )
        r_layout = QVBoxLayout(card_restore)
        r_layout.setSpacing(8)
        r_hdr = QHBoxLayout()
        r_hdr.setSpacing(6)
        r_ico = QLabel()
        r_ico.setStyleSheet("background: transparent; border: none;")
        r_ico.setPixmap(load_sidebar_icon("sync", color=palette.warning_amber, size=18).pixmap(18, 18))
        r_title = QLabel("Restaurar a Partir de Arquivo")
        r_title.setStyleSheet("font-size: 14px; font-weight: bold; color: #0F172A; background: transparent; border: none;")
        r_hdr.addWidget(r_ico)
        r_hdr.addWidget(r_title, 1)
        r_layout.addLayout(r_hdr)
        r_desc = QLabel(
            "Substitui os dados atuais por uma cópia de segurança após conferência completa de integridade."
        )
        r_desc.setStyleSheet("font-size: 12px; color: #475569; background: transparent; border: none;")
        r_desc.setWordWrap(True)
        r_layout.addWidget(r_desc)
        r_layout.addStretch()

        self.btn_select_restore = QPushButton("Selecionar Arquivo .coopera-backup...")
        self.btn_select_restore.setAccessibleName("Selecionar arquivo de cópia de segurança para restaurar")
        self.btn_select_restore.setStyleSheet(
            f"QPushButton {{ background-color: {palette.warning_bg}; color: {palette.warning_amber}; "
            f"border: 1px solid {palette.warning_amber}; border-radius: 6px; padding: 8px 14px; "
            "font-weight: bold; font-size: 12px; }"
            f"QPushButton:hover {{ background-color: {palette.warning_border}; color: {palette.text_primary}; }}"
            f"QPushButton:focus {{ border: 2px solid {palette.border_focus}; }}"
        )
        self.btn_select_restore.clicked.connect(self._select_and_restore_file)
        r_layout.addWidget(self.btn_select_restore)

        actions_box.addWidget(card_restore, 5)
        main_layout.addLayout(actions_box)

        main_layout.addWidget(self._build_protection_bar())

        # Barra de Progresso
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        self.progress_bar.setStyleSheet(
            f"QProgressBar {{ border: 1px solid {palette.border_control}; border-radius: 5px; text-align: center; height: 16px; }}"
            f"QProgressBar::chunk {{ background-color: {palette.brand_surface}; border-radius: 4px; }}"
        )
        main_layout.addWidget(self.progress_bar)

        # Tabela com Cópias de Segurança Locais
        list_group = QGroupBox("Cópias de Segurança Disponíveis no Computador")
        list_group.setStyleSheet(
            f"QGroupBox {{ font-weight: bold; font-size: 13px; color: {palette.text_primary}; "
            f"border: 1px solid {palette.border_control}; border-radius: 8px; margin-top: 10px; padding-top: 14px; }}"
            "QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0 5px; }"
        )
        group_layout = QVBoxLayout(list_group)

        self.table = CompactTableWidget()
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de cópias de segurança")
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([
            "Nome do Arquivo", "Data de Criação", "Tamanho", "Cooperados", "Produções", "Ações"
        ])
        configure_responsive_table(
            self.table,
            {0: 190, 1: 130, 2: 88, 3: 105, 4: 100, 5: 96},
            fit_content_cols=(1, 2, 3, 4),
            stretch_col=0,
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_selected_restore_state)
        self.table.activated.connect(self._restore_selected_backup)
        keep_rows_visible(self.table, 2)
        group_layout.addWidget(self.table)

        footer_bar = QHBoxLayout()
        footer_bar.setSpacing(8)
        self.footer_label = QLabel("")
        self.footer_label.setWordWrap(True)
        self.footer_label.setStyleSheet(
            f"font-size: 12px; color: {palette.text_secondary}; background: transparent; margin-top: 4px;"
        )
        footer_bar.addWidget(self.footer_label, 1)

        self.btn_restore_selected = QPushButton("Restaurar Cópia Selecionada")
        self.btn_restore_selected.setAccessibleName(
            "Restaurar cópia de segurança selecionada na lista"
        )
        self.btn_restore_selected.setStyleSheet(
            f"QPushButton {{ background-color: {palette.warning_bg}; color: {palette.warning_amber}; "
            f"border: 1px solid {palette.warning_amber}; border-radius: 6px; padding: 6px 12px; "
            "font-weight: bold; font-size: 12px; }"
            f"QPushButton:hover {{ background-color: {palette.warning_border}; color: {palette.text_primary}; }}"
            f"QPushButton:disabled {{ background-color: #F1F5F9; color: #94A3B8; border-color: #CBD5E1; }}"
            f"QPushButton:focus {{ border: 2px solid {palette.border_focus}; }}"
        )
        self.btn_restore_selected.clicked.connect(self._restore_selected_backup)
        footer_bar.addWidget(self.btn_restore_selected)
        group_layout.addLayout(footer_bar)

        main_layout.addWidget(list_group)
        self._apply_permission_states(busy=False)

    # ------------------------------------------------------------------
    # Proteção por frase-senha (etapa 3, 22/12/2026)
    # ------------------------------------------------------------------
    def _build_protection_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("backupProtectionBar")
        self.protection_bar = bar
        row = QHBoxLayout(bar)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(10)
        self.protection_label = QLabel("")
        self.protection_label.setTextFormat(Qt.TextFormat.PlainText)
        self.protection_label.setWordWrap(True)
        row.addWidget(self.protection_label, 1)
        self.btn_protect = QPushButton("Proteger com Frase-senha...")
        self.btn_protect.setObjectName("secondaryBtn")
        self.btn_protect.clicked.connect(self._open_protection_dialog)
        row.addWidget(self.btn_protect)
        self.btn_unprotect = QPushButton("Desligar")
        self.btn_unprotect.setObjectName("secondaryBtn")
        self.btn_unprotect.setAccessibleName("Desligar a proteção das cópias de segurança")
        self.btn_unprotect.clicked.connect(self._disable_protection)
        row.addWidget(self.btn_unprotect)
        self._protection_on = False
        self._protection_broken = False
        return bar

    def _update_protection_bar(self) -> None:
        """Mostra se as cópias novas saem protegidas e por qual folha."""
        self._protection_on = self._protection_broken = False
        if not SessionContext.has_any_permission(Permission.BACKUP_CREATE, Permission.BACKUP_RESTORE):
            self.protection_bar.setVisible(False)
            return
        self.protection_bar.setVisible(True)
        try:
            status = self.backup_service.encryption.get_status()
            self._protection_on = status.is_enabled
            text = (
                f"Cópias protegidas pela folha de recuperação {status.sheet_code}. "
                "Em outro computador, só abrem com a frase-senha dessa folha."
                if status.is_enabled
                else "Cópias sem proteção: quem encontrar o pendrive consegue ler os dados da cooperativa."
            )
        except BackupKeyUnavailableError as exc:
            self._protection_broken = True
            text = str(exc)
        good = self._protection_on
        background, border, color = (
            (palette.primary_light, palette.primary, palette.primary_dark)
            if good else (palette.warning_bg, palette.warning_amber, "#78350F")
        )
        self.protection_bar.setStyleSheet(
            f"QFrame#backupProtectionBar {{ background-color: {background}; "
            f"border-left: 4px solid {border}; border-radius: 6px; }}"
        )
        self.protection_label.setText(text)
        self.protection_label.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {color}; background: transparent; border: none;"
        )
        change = self._protection_on or self._protection_broken
        self.btn_protect.setText("Trocar Frase-senha..." if change else "Proteger com Frase-senha...")
        self.btn_protect.setAccessibleName(
            "Trocar a frase-senha das cópias de segurança" if change
            else "Proteger as cópias de segurança com frase-senha"
        )
        self.btn_unprotect.setVisible(change)

    def _open_protection_dialog(self) -> bool:
        """Abre o assistente. Devolve ``True`` se a proteção ficou ligada com a folha nova."""
        dialog = BackupProtectionDialog(
            self.backup_service.encryption, self.backup_service.cooperative_display_name(), self,
            changing=self._protection_on or self._protection_broken,
        )
        accepted = dialog.exec() == BackupProtectionDialog.DialogCode.Accepted
        sheet_code = dialog.sheet_code
        dialog.deleteLater()
        self.refresh()
        if accepted:
            QMessageBox.information(
                self,
                "Cópias Protegidas",
                f"As próximas cópias ficam protegidas pela folha {sheet_code}.\n\n"
                "Agora faça uma cópia nova no pendrive. As cópias antigas não mudaram: recolha os pendrives "
                "que ainda as têm.",
            )
        return accepted

    def _disable_protection(self) -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Desligar a Proteção")
        box.setText("As próximas cópias poderão ser lidas por quem encontrar o pendrive. Desligar mesmo assim?")
        box.setInformativeText("As cópias já protegidas continuam pedindo a frase-senha. Guarde as folhas.")
        confirm = box.addButton("Desligar Proteção", QMessageBox.ButtonRole.DestructiveRole)
        keep = box.addButton("Manter Ligada", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(keep)
        box.setEscapeButton(keep)
        box.exec()
        if box.clickedButton() is not confirm:
            return
        try:
            self.backup_service.encryption.disable()
        except (CooperaDomainError, OSError) as exc:
            QMessageBox.warning(self, "Proteção Não Alterada", file_reason(exc, "A proteção não foi alterada. Tente de novo."))
        self.refresh()

    def _confirm_readable_copy(self) -> bool:
        """Antes de gravar fora do computador sem proteção, avisa e oferece ligar (decisão B2)."""
        self._update_protection_bar()
        if self._protection_on or self._protection_broken:
            return True  # com a chave ilegível, a própria criação recusa e explica
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Cópia Sem Proteção")
        box.setText("Esta cópia pode ser lida por quem encontrar o pendrive.")
        box.setInformativeText("Ela leva CPF, contatos, produção e caixa da cooperativa. Quer protegê-la antes?")
        protect = box.addButton("Proteger Antes...", QMessageBox.ButtonRole.ActionRole)
        proceed = box.addButton("Gravar Sem Proteção", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(protect)
        box.setEscapeButton(cancel)
        box.exec()
        if box.clickedButton() is proceed:
            return True
        return box.clickedButton() is protect and self._open_protection_dialog()

    def _selected_backup_path(self) -> Path | None:
        selected_rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not selected_rows:
            return None
        item = self.table.item(selected_rows[0].row(), 0)
        if item is None:
            return None
        raw = item.data(Qt.ItemDataRole.UserRole)
        return Path(raw) if raw else None

    def _update_selected_restore_state(self) -> None:
        is_busy = self.worker is not None and self.worker.isRunning()
        if is_busy:
            set_action_state(
                self.btn_restore_selected,
                False,
                reason="Aguarde a conclusão da operação em andamento.",
            )
            return
        can_restore = SessionContext.has_permission(Permission.BACKUP_RESTORE)
        if not can_restore:
            set_action_state(
                self.btn_restore_selected,
                False,
                reason="Apenas perfis com permissão para restaurar cópias de segurança podem usar esta ação.",
            )
            return
        if self.table.rowCount() == 0:
            set_action_state(
                self.btn_restore_selected,
                False,
                reason="Nenhuma cópia de segurança disponível na lista para restaurar.",
            )
            return
        selected_path = self._selected_backup_path()
        if selected_path is None:
            set_action_state(
                self.btn_restore_selected,
                False,
                reason="Selecione uma cópia de segurança na lista para restaurar.",
            )
            return
        set_action_state(self.btn_restore_selected, True)
        self.btn_restore_selected.setToolTip(
            "Restaura os dados a partir da cópia selecionada após conferência de integridade e confirmação."
        )

    def _restore_selected_backup(self) -> None:
        if not self.btn_restore_selected.isEnabled():
            return
        selected_path = self._selected_backup_path()
        if selected_path is not None:
            self._prompt_and_restore(selected_path)

    def _apply_permission_states(self, *, busy: bool = False) -> None:
        """Atualiza habilitação e explicações dos botões conforme permissões e estado ocupado (J8-03)."""
        if busy:
            busy_reason = "Aguarde a conclusão da operação em andamento."
            set_action_state(self.btn_create_local, False, reason=busy_reason)
            set_action_state(self.btn_create_custom, False, reason=busy_reason)
            set_action_state(self.btn_quick_backup, False, reason=busy_reason)
            set_action_state(self.btn_select_restore, False, reason=busy_reason)
            set_action_state(self.btn_restore_selected, False, reason=busy_reason)
            set_action_state(self.btn_protect, False, reason=busy_reason)
            set_action_state(self.btn_unprotect, False, reason=busy_reason)
            for row in range(self.table.rowCount()):
                widget = self.table.cellWidget(row, 5)
                if isinstance(widget, QPushButton):
                    set_action_state(widget, False, reason=busy_reason)
            return

        can_create = SessionContext.has_permission(Permission.BACKUP_CREATE)
        can_restore = SessionContext.has_permission(Permission.BACKUP_RESTORE)
        create_reason = "Apenas perfis com permissão para criar cópias de segurança podem usar esta ação."
        restore_reason = "Apenas perfis com permissão para restaurar cópias de segurança podem usar esta ação."

        protect_reason = "Apenas o Administrador pode mudar a proteção das cópias de segurança."
        set_action_state(self.btn_protect, can_create and can_restore, reason=protect_reason)
        set_action_state(self.btn_unprotect, can_create and can_restore, reason=protect_reason)
        set_action_state(self.btn_create_local, can_create, reason=create_reason)
        if can_create:
            self.btn_create_local.setToolTip(
                "Gera imediatamente uma nova cópia manual na pasta padrão,\n"
                "preservada sem remoção automática."
            )
        set_action_state(self.btn_create_custom, can_create, reason=create_reason)
        if can_create:
            self.btn_create_custom.setToolTip("Salva uma cópia manual em outra pasta ou em um pendrive.")
        set_action_state(self.btn_quick_backup, can_create, reason=create_reason)
        if can_create:
            self.btn_quick_backup.setToolTip(
                "Cria uma cópia automática somente quando a última tiver 7 dias ou mais,\n"
                "mantendo até 5 cópias automáticas."
            )
        set_action_state(self.btn_select_restore, can_restore, reason=restore_reason)
        for row in range(self.table.rowCount()):
            widget = self.table.cellWidget(row, 5)
            if isinstance(widget, QPushButton):
                set_action_state(widget, can_restore, reason=restore_reason)
        self._update_selected_restore_state()

    def refresh(self) -> None:
        """Recarrega a listagem de arquivos de backup da pasta padrão."""
        self._update_protection_bar()
        can_access = SessionContext.has_any_permission(
            Permission.BACKUP_CREATE,
            Permission.BACKUP_RESTORE,
        )
        if not can_access:
            self.table.setRowCount(0)
            self.backup_health_label.setText(
                "Situação: seu perfil não possui permissão para consultar ou gerenciar cópias de segurança."
            )
            self.backup_health_label.setStyleSheet(
                "font-size: 12px; font-weight: 600; color: #92400E; "
                "background: transparent; border: none; margin-top: 2px;"
            )
            self.footer_label.setText("Nenhuma cópia de segurança exibida para o perfil atual.")
            self._apply_permission_states(busy=False)
            return

        health = self._update_backup_health_label()
        backups = self.backup_service.list_available_backups()
        self.table.setRowCount(len(backups))

        for row, bkp in enumerate(backups):
            name_item = QTableWidgetItem(bkp.file_name)
            name_item.setData(Qt.ItemDataRole.UserRole, str(bkp.file_path))
            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, QTableWidgetItem(bkp.created_at_local))
            self.table.setItem(row, 2, QTableWidgetItem(bkp.formatted_size))
            self.table.setItem(
                row,
                3,
                QTableWidgetItem(
                    f"Protegida (folha {bkp.recovery_sheet_code})" if bkp.is_locked
                    else f"{format_count(bkp.members_count)} {plural(bkp.members_count, 'cooperado', 'cooperados')}"
                ),
            )
            self.table.setItem(
                row,
                4,
                QTableWidgetItem(
                    "—" if bkp.is_locked
                    else f"{format_count(bkp.productions_count)} {plural(bkp.productions_count, 'colheita', 'colheitas')}"
                ),
            )

            btn_rst = QPushButton("Restaurar")
            btn_rst.setAccessibleName(f"Restaurar cópia de segurança {bkp.file_name}")
            btn_rst.setStyleSheet(
                f"QPushButton {{ background-color: {palette.warning_bg}; color: {palette.warning_amber}; "
                f"border: 1px solid {palette.warning_amber}; border-radius: 4px; "
                "padding: 4px 8px; font-weight: bold; font-size: 12px; }"
                f"QPushButton:focus {{ border: 2px solid {palette.border_focus}; }}"
            )
            file_path = Path(bkp.file_path)
            btn_rst.clicked.connect(lambda _, p=file_path: self._prompt_and_restore(p))
            self.table.setCellWidget(row, 5, btn_rst)

        if not backups:
            footer_parts = ["Nenhuma cópia de segurança válida encontrada na pasta padrão."]
        else:
            count_noun = plural(len(backups), "cópia de segurança disponível", "cópias de segurança disponíveis")
            footer_parts = [f"{len(backups)} {count_noun} na pasta padrão."]
        invalid_count = getattr(health, "invalid_backups_count", 0)
        if invalid_count > 0:
            inv_noun = plural(invalid_count, "arquivo inválido ignorado", "arquivos inválidos ignorados")
            footer_parts.append(f"{invalid_count} {inv_noun}.")
        self.footer_label.setText(" · ".join(footer_parts))

        finalize_table_display(self.table)
        is_busy = self.worker is not None and self.worker.isRunning()
        self._apply_permission_states(busy=is_busy)

    def _update_backup_health_label(self):
        health = BackupService.inspect_backup_health()
        others = health.other_copies_count
        if not health.has_backup:
            self.backup_health_label.setText(
                "Situação: nenhuma cópia reconhecida dos dados atuais deste computador. O que está na lista pode ser "
                "de outro computador, ou de antes de uma restauração ou adesão — recomenda-se fazer uma cópia."
                if others else "Situação: nenhuma cópia de segurança válida encontrada na pasta padrão."
            )
            self.backup_health_label.setStyleSheet(
                "font-size: 12px; font-weight: 600; color: #92400E; "
                "background: transparent; border: none; margin-top: 2px;"
            )
        elif health.is_stale:
            d = health.days_since_last_backup or 0
            day_noun = plural(d, "dia", "dias")
            last_str = format_date(health.last_backup_date) if health.last_backup_date else "-"
            self.backup_health_label.setText(
                f"Situação: última cópia{' dos dados atuais deste computador' if others else ''} há {d} {day_noun} "
                f"(em {last_str}) — recomenda-se atualizar."
            )
            self.backup_health_label.setStyleSheet(
                "font-size: 12px; font-weight: 600; color: #92400E; "
                "background: transparent; border: none; margin-top: 2px;"
            )
        else:
            last_str = format_date(health.last_backup_date) if health.last_backup_date else "-"
            self.backup_health_label.setText(
                f"Situação: cópia de segurança em dia (última cópia em {last_str})."
            )
            self.backup_health_label.setStyleSheet(
                f"font-size: 12px; font-weight: 600; color: {palette.primary_dark}; "
                "background: transparent; border: none; margin-top: 2px;"
            )
        return health

    def _set_buttons_enabled(self, enabled: bool) -> None:
        self._apply_permission_states(busy=not enabled)

    def _run_quick_backup(self) -> None:
        try:
            meta = run_in_background(
                self,
                "Cópia de segurança",
                "Fazendo a cópia de segurança. Aguarde...",
                self.backup_service.create_auto_backup_if_stale,
            )
            if meta is None:
                QMessageBox.information(
                    self,
                    "Backup em Dia",
                    "As cópias locais já estão em dia (menos de 7 dias). "
                    "Use 'Criar na Pasta Padrão' se quiser gerar uma nova cópia manual agora.",
                )
            else:
                QMessageBox.information(
                    self,
                    "Backup Rápido Concluído",
                    format_backup_success_message(meta, quick=True),
                )
            self.refresh()
        except (CooperaDomainError, PermissionError, OSError) as exc:
            QMessageBox.warning(
                self,
                "Backup Rápido Não Concluído",
                file_reason(exc, "A cópia de segurança não foi feita. Seus dados continuam como estavam. Tente de novo."),
            )
        except Exception as exc:
            QMessageBox.critical(
                self,
                "Erro no Backup Rápido",
                plain_reason(exc, "A cópia de segurança não foi feita. Seus dados continuam como estavam. Tente de novo."),
            )

    def _create_local_backup(self) -> None:
        self._start_backup_process(None)

    def _create_external_backup(self) -> None:
        selected_dir = QFileDialog.getExistingDirectory(
            self, "Selecione a Pasta ou Pendrive para Gravar a Cópia de Segurança"
        )
        if not selected_dir or not self._confirm_readable_copy():
            return
        self._start_backup_process(Path(selected_dir))

    def _start_backup_process(self, dest_dir: Path | None) -> None:
        current_user = SessionContext.get_current_user()
        self._set_buttons_enabled(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)

        self._worker_session_epoch = self._session_epoch
        self.worker = BackupWorker(self.backup_service, dest_dir, user=current_user)
        self.worker.progress_changed.connect(self._on_backup_progress)
        self.worker.finished_success.connect(self._on_backup_success)
        self.worker.finished_error.connect(self._on_backup_error)
        self.worker.start()

    def _is_stale_worker_callback(self) -> bool:
        return (
            self._worker_session_epoch is not None
            and self._worker_session_epoch != self._session_epoch
        )

    def _on_backup_progress(self, remaining: int, total: int) -> None:
        if self._is_stale_worker_callback():
            return
        if total > 0:
            done = total - remaining
            pct = int((done / total) * 100)
            self.progress_bar.setValue(pct)

    def _on_backup_success(self, dto: BackupMetadataDTO) -> None:
        if self._is_stale_worker_callback():
            return
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        self._set_buttons_enabled(True)
        self.refresh()
        QMessageBox.information(
            self,
            "Cópia Criada com Sucesso",
            format_backup_success_message(dto, quick=False),
        )

    def _on_backup_error(self, err_msg: str) -> None:
        if self._is_stale_worker_callback():
            return
        is_domain = bool(getattr(self.worker, "last_error_is_domain", False))
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        self._set_buttons_enabled(True)
        if is_domain:
            QMessageBox.warning(self, "Cópia Não Criada", err_msg)
        else:
            QMessageBox.critical(
                self,
                "Falha no Backup",
                err_msg,
            )

    def _select_and_restore_file(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Selecionar Arquivo de Cópia de Segurança",
            "",
            "Cópias de Segurança Nexotiva (*.coopera-backup);;Todos os Arquivos (*.*)",
        )
        if not file_path:
            return
        self._prompt_and_restore(Path(file_path))

    def is_restore_in_progress(self) -> bool:
        """Indica se há uma restauração física em andamento em segundo plano."""
        return isinstance(self.worker, RestoreWorker) and self.worker.isRunning()

    def is_backup_in_progress(self) -> bool:
        """Indica se uma cópia manual está sendo gravada em segundo plano."""
        return isinstance(self.worker, BackupWorker) and self.worker.isRunning()

    def _clear_pending_restore(self) -> None:
        if self._active_restore_dialog is not None:
            self._active_restore_dialog.deleteLater()
            self._active_restore_dialog = None
        self._pending_restore_context = None

    def _prompt_and_restore(self, file_path: Path) -> None:
        recovery_phrase: str | None = None
        try:
            try:
                candidate = self.restore_coordinator.inspect_restore_candidate(file_path)
            except RecoveryPhraseRequiredError as locked:
                opened = self._ask_recovery_phrase(locked.sheet_code, file_path)
                if opened is None:
                    return
                candidate, recovery_phrase = opened
            metadata, expected_archive_sha256 = candidate.metadata, candidate.archive_sha256
        except PermissionDeniedError as exc:
            QMessageBox.warning(self, "Acesso Negado", str(exc))
            return
        except (CooperaDomainError, PermissionError, OSError) as exc:
            QMessageBox.warning(
                self,
                "Cópia de Segurança Não Aceita",
                file_reason(exc, "Não foi possível ler o arquivo escolhido. Nada foi restaurado. Escolha outra cópia."),
            )
            return
        except Exception as exc:
            QMessageBox.critical(
                self,
                "Falha ao Ler Cópia de Segurança",
                plain_reason(exc, "Não foi possível ler o arquivo escolhido. Nada foi restaurado. Escolha outra cópia."),
            )
            return

        origin_verified = self.restore_coordinator.verify_backup_origin(metadata)
        expected_db_sha256 = str(metadata.get("database", {}).get("sha256", "")).strip() or None
        self._clear_pending_restore()
        dialog = ConfirmRestoreDialog(
            metadata, file_path.name, self, origin_verified=origin_verified, accounts=candidate.accounts,
            consult_mode=candidate.consult_mode,
        )
        self._active_restore_dialog = dialog
        self._pending_restore_context = {
            "file_path": file_path,
            "expected_db_sha256": expected_db_sha256,
            "expected_archive_sha256": expected_archive_sha256,
            "recovery_phrase": recovery_phrase,
        }
        self._run_confirm_dialog_and_start()

    def _ask_recovery_phrase(self, sheet_code: str, file_path: Path) -> tuple | None:
        """Pede a frase da folha até a cópia abrir. ``None`` se a pessoa desistir."""
        dialog = RecoveryPhraseDialog(
            sheet_code,
            file_path.name,
            lambda phrase: self.restore_coordinator.inspect_restore_candidate(file_path, recovery_phrase=phrase),
            self,
        )
        accepted = dialog.exec() == RecoveryPhraseDialog.DialogCode.Accepted
        opened, phrase, failure = dialog.opened, dialog.phrase, dialog.failure
        dialog.deleteLater()
        if failure is not None:
            raise failure
        return (opened, phrase) if accepted else None

    def _run_confirm_dialog_and_start(self) -> None:
        dialog = self._active_restore_dialog
        ctx = self._pending_restore_context
        if dialog is None or ctx is None:
            return
        if dialog.exec() == ConfirmRestoreDialog.DialogCode.Accepted:
            password = dialog.operator_password
            forget_passwords(dialog)
            self._start_restore_process(
                ctx["file_path"],
                allow_unverified_origin=dialog.allow_unverified_origin,
                expected_db_sha256=ctx["expected_db_sha256"],
                expected_archive_sha256=ctx["expected_archive_sha256"],
                operator_password=password,
                recovery_phrase=ctx["recovery_phrase"],
            )
        else:
            self._clear_pending_restore()

    def _close_restore_modal(self) -> None:
        if self._restore_modal is not None:
            self._restore_modal.allow_close = True
            self._restore_modal.close()
            self._restore_modal.deleteLater()
            self._restore_modal = None

    def _reset_progress_bar(self) -> None:
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)

    def _start_restore_process(
        self,
        file_path: Path,
        *,
        allow_unverified_origin: bool = False,
        expected_db_sha256: str | None = None,
        expected_archive_sha256: str | None = None,
        operator_password: str | None = None,
        recovery_phrase: str | None = None,
    ) -> None:
        current_user = SessionContext.get_current_user()
        self._set_buttons_enabled(False)
        self.progress_bar.setRange(0, 0)  # Modo indeterminado
        self.progress_bar.setVisible(True)

        modal = NonClosableProgressDialog(
            "Restaurando e validando a cópia de segurança...\nAguarde sem fechar o sistema.",
            None,
            0,
            0,
            self,
        )
        modal.setWindowTitle("Restauração em Andamento")
        modal.setWindowModality(Qt.WindowModality.ApplicationModal)
        modal.setCancelButton(None)
        modal.setMinimumDuration(0)
        modal.setAutoClose(False)
        modal.setAutoReset(False)
        modal.show()
        self._restore_modal = modal

        self._worker_session_epoch = self._session_epoch
        self.worker = RestoreWorker(
            self.restore_coordinator,
            file_path,
            user=current_user,
            allow_unverified_origin=allow_unverified_origin,
            expected_db_sha256=expected_db_sha256,
            expected_archive_sha256=expected_archive_sha256,
            operator_password=operator_password,
            recovery_phrase=recovery_phrase,
        )
        self.worker.finished_success.connect(self._on_restore_success)
        self.worker.finished_error.connect(self._on_restore_error)
        self.worker.invalid_password.connect(self._on_restore_invalid_password)
        self.worker.account_locked.connect(self._on_restore_locked)
        self.worker.start()

    def _on_restore_success(self, result) -> None:
        if self._is_stale_worker_callback():
            return
        self._close_restore_modal()
        self._reset_progress_bar()
        self._clear_pending_restore()
        # J8-00: o coordenador já encerrou a sessão; não consultar serviços autenticados aqui.
        SessionContext.clear()
        self._apply_permission_states(busy=False)
        QMessageBox.information(
            self,
            "Restauração Concluída",
            f"{result.message}\n\n"
            f"Data da cópia: {result.backup_date}\n"
            f"Cópia de emergência salva em:\n{result.safety_snapshot_path}\n\n"
            "Por motivos de segurança e integridade de credenciais, sua sessão será encerrada agora "
            "para que você faça login novamente na base restaurada.",
        )
        self.restore_completed.emit()

    def _on_restore_invalid_password(self, err_msg: str) -> None:
        if self._is_stale_worker_callback():
            return
        self._close_restore_modal()
        self._reset_progress_bar()
        self._apply_permission_states(busy=False)
        QMessageBox.warning(
            self,
            "Senha Incorreta",
            err_msg,
        )
        if (
            SessionContext.is_authenticated()
            and self._active_restore_dialog is not None
            and self._pending_restore_context is not None
        ):
            self._active_restore_dialog.prepare_password_retry()
            self._run_confirm_dialog_and_start()
        else:
            self._clear_pending_restore()

    def _on_restore_locked(self, err_msg: str) -> None:
        if self._is_stale_worker_callback():
            return
        self._close_restore_modal()
        self._reset_progress_bar()
        self._clear_pending_restore()
        SessionContext.clear()
        self._apply_permission_states(busy=False)
        QMessageBox.critical(
            self,
            "Acesso Bloqueado",
            f"{err_msg}\nA sessão foi encerrada. Entre de novo depois do tempo indicado.",
        )
        self.session_locked.emit()

    def _on_restore_error(self, err_msg: str) -> None:
        if self._is_stale_worker_callback():
            return
        worker = self.worker
        is_domain = bool(getattr(worker, "last_error_is_domain", False))
        session_cleared = bool(getattr(worker, "last_error_cleared_session", False))
        rollback_failed = bool(getattr(worker, "last_error_rollback_failed", False))

        self._close_restore_modal()
        self._reset_progress_bar()
        self._clear_pending_restore()

        if session_cleared:
            SessionContext.clear()

        # J8-00: não chamar refresh() se a sessão foi encerrada (rollback concluído) ou se o rollback falhou.
        if not session_cleared and not rollback_failed and SessionContext.is_authenticated():
            try:
                self.refresh()
            except UnauthenticatedError:
                session_cleared = True
                SessionContext.clear()
                self._apply_permission_states(busy=False)
        else:
            self._apply_permission_states(busy=False)

        if is_domain and not rollback_failed:
            QMessageBox.warning(
                self,
                "Restauração Não Concluída",
                err_msg,
            )
        else:
            QMessageBox.critical(
                self,
                "Falha na Restauração",
                err_msg,
            )

        if session_cleared:
            self.session_reauth_required.emit()
