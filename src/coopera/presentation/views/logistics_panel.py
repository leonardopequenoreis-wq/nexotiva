# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Painel de Pontos de Coleta Comunitários e Programação Logística (Trilha B — CND09 / F26)."""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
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

from coopera.application import code_labels
from coopera.application.dtos import (
    CollectionPointCreateDTO,
    CollectionPointDTO,
    CollectionScheduleCreateDTO,
    CollectionScheduleDTO,
    MemberDTO,
    ProductDTO,
)
from coopera.application.logistics_service import LogisticsService
from coopera.application.member_service import MemberService
from coopera.application.product_service import ProductService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import (
    LogisticsDirection,
    LogisticsScheduleStatus,
    Permission,
)
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.correction import ask_reason
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import (
    install_responsive_dialog_fit,
    keep_rows_visible,
    make_dialog_scrollable,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import (
    reads_screen,
    refresh_after_save,
    report_failure,
    try_save,
)
from coopera.presentation.components.searchable_combo import (
    configure_searchable_combo,
    resolve_combo_data,
)
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_date, format_quantity
from coopera.utils.validators import parse_quantity

_DIR_LABELS = code_labels.LOGISTICS_DIRECTION_LABELS
_SCHED_LABELS = code_labels.LOGISTICS_STATUS_LABELS


def can_generate_receiving(sc: CollectionScheduleDTO) -> bool:
    """Coleta concluída, com produto e volume efetivo, ainda sem recebimento (A05, Inc 128)."""
    return (
        sc.direction == LogisticsDirection.COLLECTION.value
        and sc.status == LogisticsScheduleStatus.COMPLETED.value
        and bool(sc.product_id)
        and sc.actual_quantity is not None
        and sc.actual_quantity > 0
        and not sc.receiving_id
    )


class GenerateReceivingDialog(QDialog):
    """Gera a proposta de recebimento (pendente de conferência) de uma coleta concluída."""

    def __init__(
        self,
        logistics_service: LogisticsService,
        member_service: MemberService,
        schedule: CollectionScheduleDTO,
        *,
        default_member_id: str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.logistics_service = logistics_service
        self.schedule = schedule
        self.updated_schedule: CollectionScheduleDTO | None = None
        self.setWindowTitle("Gerar Recebimento da Coleta")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        qty = format_quantity(schedule.actual_quantity, schedule.unit) if schedule.actual_quantity else "—"
        self.summary_label = QLabel(
            f"{schedule.product_name or 'Produto'}: {qty} coletados em {format_date(schedule.collected_on or schedule.scheduled_date)} "
            f"no ponto {schedule.collection_point_name}.\n"
            "O recebimento fica pendente de conferência, como os demais."
        )
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)
        form = QFormLayout()
        self.member_combo = QComboBox()
        self.member_combo.addItem("Escolha o cooperado...", None)
        for m in member_service.list_members(include_inactive=False):
            self.member_combo.addItem(m.label, m.id)
        configure_searchable_combo(
            self.member_combo,
            placeholder="Digite para buscar cooperado...",
            accessible_name="Cooperado dono da produção coletada",
        )
        if default_member_id:
            idx = self.member_combo.findData(default_member_id)
            if idx >= 0:
                self.member_combo.setCurrentIndex(idx)
        else:
            self.member_combo.setCurrentIndex(0)
        form.addRow("Cooperado*:", self.member_combo)
        self.notes_input = QLineEdit()
        self.notes_input.setAccessibleName("Observações do recebimento")
        self.notes_input.setPlaceholderText("Opcional")
        form.addRow("Observações:", self.notes_input)
        layout.addLayout(form)
        bar = QHBoxLayout()
        bar.addStretch(1)
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.setDefault(False)
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(self.reject)
        bar.addWidget(btn_cancel)
        self.btn_save = QPushButton("Gerar Recebimento")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(False)
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        layout.addLayout(bar)
        install_responsive_dialog_fit(self, preferred_width=480, min_width=380, min_height=220)

    def _on_save(self) -> None:
        member_id, matched = resolve_combo_data(self.member_combo)
        if not matched or not member_id:
            QMessageBox.warning(self, "Atenção", "Escolha o cooperado dono da produção coletada.")
            return
        watch = SaveWatch()
        try:
            self.updated_schedule = self.logistics_service.create_receiving_from_collection(
                self.schedule.id, member_id=member_id, notes=self.notes_input.text().strip()
            )
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class NewCollectionPointDialog(QDialog):
    """Cadastro de ponto de coleta comunitário preservando dados em erro (Inc 193)."""

    def __init__(
        self,
        logistics_service: LogisticsService,
        members: list[MemberDTO],
        parent=None,
    ):
        super().__init__(parent)
        self.logistics_service = logistics_service
        self.created_point: CollectionPointDTO | None = None
        self.setWindowTitle("Novo Ponto de Coleta Comunitário")

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        form = QFormLayout()

        self.ed_name = QLineEdit()
        self.ed_name.setAccessibleName("Nome do ponto de coleta")
        self.ed_name.setPlaceholderText("Ex.: Porto Comunitário Rio Claro")
        form.addRow("Nome do ponto:", self.ed_name)

        self.ed_comm = QLineEdit()
        self.ed_comm.setAccessibleName("Comunidade do ponto de coleta")
        self.ed_comm.setPlaceholderText("Ex.: Comunidade Rio Claro")
        form.addRow("Comunidade:", self.ed_comm)

        self.combo_member = QComboBox()
        self.combo_member.addItem("Informar nome livre...", None)
        for m in members:
            self.combo_member.addItem(m.label, m.id)
        configure_searchable_combo(
            self.combo_member,
            placeholder="Digite para buscar cooperado...",
            accessible_name="Representante cooperado do ponto de coleta",
        )
        self.combo_member.setCurrentIndex(0)
        form.addRow("Representante (cooperado):", self.combo_member)

        self.ed_resp = QLineEdit()
        self.ed_resp.setAccessibleName("Nome livre do responsável pelo ponto de coleta")
        self.ed_resp.setPlaceholderText("Opcional se escolheu cooperado acima")
        form.addRow("Responsável (nome livre):", self.ed_resp)

        self.ed_contact = QLineEdit()
        self.ed_contact.setAccessibleName("Contato do ponto de coleta")
        self.ed_contact.setPlaceholderText("Telefone / rádio / referência")
        form.addRow("Contato:", self.ed_contact)

        layout.addLayout(form)

        bar = QHBoxLayout()
        bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setDefault(False)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Salvar")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(False)
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            bar,
            preferred_width=470,
            min_width=380,
            min_height=260,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )

    def _on_save(self) -> None:
        member_id, matched = resolve_combo_data(self.combo_member)
        if not matched:
            QMessageBox.warning(
                self,
                "Atenção",
                "Selecione um cooperado da lista ou escolha 'Informar nome livre...'.",
            )
            return
        watch = SaveWatch()
        try:
            self.created_point = self.logistics_service.create_collection_point(
                CollectionPointCreateDTO(
                    name=self.ed_name.text(),
                    community=self.ed_comm.text(),
                    responsible_member_id=member_id,
                    responsible_name=self.ed_resp.text(),
                    contact_info=self.ed_contact.text(),
                )
            )
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class NewScheduleDialog(QDialog):
    """Agendamento de coleta ou expedição validando antes de fechar (Inc 193)."""

    def __init__(
        self,
        logistics_service: LogisticsService,
        points: list[CollectionPointDTO],
        products: list[ProductDTO],
        parent=None,
    ):
        super().__init__(parent)
        self.logistics_service = logistics_service
        self.created_schedule: CollectionScheduleDTO | None = None
        self.setWindowTitle("Agendar Coleta ou Expedição")

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        form = QFormLayout()

        self.combo_pt = QComboBox()
        self.combo_pt.setAccessibleName("Ponto de coleta")
        for pt in points:
            self.combo_pt.addItem(f"{pt.name} ({pt.community})", pt.id)
        form.addRow("Ponto de coleta:", self.combo_pt)

        self.combo_dir = QComboBox()
        self.combo_dir.setAccessibleName("Tipo de programação logística")
        self.combo_dir.addItem("Coleta (produtores → cooperativa)", LogisticsDirection.COLLECTION.value)
        self.combo_dir.addItem("Expedição (cooperativa → comprador)", LogisticsDirection.DISPATCH.value)
        form.addRow("Tipo:", self.combo_dir)

        self.dt_sched = DateField(QDate.currentDate().addDays(1))
        self.dt_sched.setAccessibleName("Data prevista da coleta ou expedição")
        form.addRow("Data prevista:", self.dt_sched)

        self.combo_prod = QComboBox()
        self.combo_prod.setAccessibleName("Produto da coleta ou expedição")
        self.combo_prod.addItem("Carga mista / diversos", (None, "kg"))
        for p in products:
            self.combo_prod.addItem(f"{p.name} ({p.default_unit})", (p.id, p.default_unit))
        form.addRow("Produto:", self.combo_prod)

        self.ed_qty = QLineEdit()
        self.ed_qty.setAccessibleName("Volume previsto")
        self.ed_qty.setPlaceholderText("Ex.: 250,0")
        form.addRow("Volume previsto:", self.ed_qty)

        self.ed_veh = QLineEdit()
        self.ed_veh.setAccessibleName("Meio de transporte")
        self.ed_veh.setPlaceholderText("Ex.: Barco 2t / Caminhonete")
        form.addRow("Transporte:", self.ed_veh)

        layout.addLayout(form)

        bar = QHBoxLayout()
        bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setDefault(False)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Salvar")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(False)
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            bar,
            preferred_width=470,
            min_width=380,
            min_height=280,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )

    def _on_save(self) -> None:
        raw_qty = self.ed_qty.text().strip()
        if not raw_qty:
            QMessageBox.warning(self, "Atenção", "Informe o volume previsto (ex.: 250,0).")
            return
        try:
            qty = parse_quantity(raw_qty)
        except ValueError as exc:
            QMessageBox.warning(self, "Atenção", f"{exc}\n\nInforme um volume previsto válido (ex.: 250,0).")
            return

        prod_data = self.combo_prod.currentData()
        pid, unit = prod_data if isinstance(prod_data, tuple) and len(prod_data) == 2 else (None, "kg")
        if not dates_are_valid(self, self.dt_sched):
            return
        qd = self.dt_sched.date()

        watch = SaveWatch()
        try:
            self.created_schedule = self.logistics_service.create_schedule(
                CollectionScheduleCreateDTO(
                    collection_point_id=self.combo_pt.currentData(),
                    scheduled_date=date(qd.year(), qd.month(), qd.day()),
                    planned_quantity=qty,
                    unit=unit,
                    direction=self.combo_dir.currentData(),
                    product_id=pid,
                    vehicle_or_transport=self.ed_veh.text(),
                )
            )
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class CompleteScheduleDialog(QDialog):
    """Diálogo compacto para concluir coleta/expedição com volume efetivo (Inc 193)."""

    def __init__(
        self,
        logistics_service: LogisticsService,
        schedule: CollectionScheduleDTO,
        parent=None,
    ):
        super().__init__(parent)
        self.logistics_service = logistics_service
        self.schedule = schedule
        self.updated_schedule: CollectionScheduleDTO | None = None
        self.setWindowTitle("Concluir Coleta / Expedição")
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        planned_txt = format_quantity(schedule.planned_quantity, schedule.unit)
        self.info_label = QLabel(
            f"{_DIR_LABELS.get(schedule.direction, schedule.direction)} — "
            f"{schedule.product_name or 'Carga mista'} ({schedule.collection_point_name})\n"
            f"Volume previsto: {planned_txt}."
        )
        self.info_label.setWordWrap(True)
        layout.addWidget(self.info_label)

        form = QFormLayout()
        self.ed_qty = QLineEdit(format_quantity(schedule.planned_quantity))
        self.ed_qty.setAccessibleName(f"Volume efetivo em {schedule.unit}")
        self.ed_qty.setPlaceholderText("Ex.: 150,0")
        form.addRow(f"Volume efetivo ({schedule.unit}):", self.ed_qty)
        layout.addLayout(form)

        bar = QHBoxLayout()
        bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setDefault(False)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Salvar")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(False)
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        bar.addWidget(self.btn_save)
        layout.addLayout(bar)
        install_responsive_dialog_fit(self, preferred_width=440, min_width=360, min_height=200)

    def _on_save(self) -> None:
        raw_qty = self.ed_qty.text().strip()
        if not raw_qty:
            QMessageBox.warning(self, "Atenção", "Informe o volume efetivo realizado.")
            return
        try:
            qty = parse_quantity(raw_qty)
        except ValueError as exc:
            QMessageBox.warning(self, "Atenção", f"{exc}\n\nInforme um volume efetivo válido (ex.: 150,0).")
            return
        watch = SaveWatch()
        try:
            self.updated_schedule = self.logistics_service.complete_schedule(self.schedule.id, qty)
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class LogisticsPanel(QWidget):
    """Aba Coleta & Expedição dentro de ReceivingView (CND09 + F26)."""

    def __init__(
        self,
        logistics_service: LogisticsService,
        member_service: MemberService,
        product_service: ProductService,
        parent=None,
    ):
        super().__init__(parent)
        self.logistics_service = logistics_service
        self.member_service = member_service
        self.product_service = product_service
        self._points: list[CollectionPointDTO] = []
        self._schedules: list[CollectionScheduleDTO] = []
        self._init_ui()
        guard_consult_mode(self.btn_new_point, self.btn_new_sched, self.btn_gen_receiving)

    def _init_ui(self) -> None:
        layout = scrollable_page_layout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        bar = WrappingBar()
        bar.setSpacing(8)
        bar.addWidget(QLabel("Programação:"))
        self.status_combo = QComboBox()
        self.status_combo.setAccessibleName("Filtrar agenda logística por situação")
        self.status_combo.addItem("Agendadas", LogisticsScheduleStatus.SCHEDULED.value)
        self.status_combo.addItem("Todas", None)
        self.status_combo.addItem("Concluídas", LogisticsScheduleStatus.COMPLETED.value)
        self.status_combo.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.status_combo)
        bar.addStretch()

        self.btn_new_point = QPushButton("+ Ponto de Coleta")
        self.btn_new_point.setObjectName("secondaryBtn")
        self.btn_new_point.clicked.connect(self._on_new_point)
        bar.addWidget(self.btn_new_point)

        self.btn_new_sched = QPushButton("+ Agendar Coleta/Expedição")
        self.btn_new_sched.setObjectName("primaryBtn")
        self.btn_new_sched.clicked.connect(self._on_new_schedule)
        bar.addWidget(self.btn_new_sched)

        self.btn_complete = QPushButton("Concluir")
        self.btn_complete.setObjectName("secondaryBtn")
        self.btn_complete.clicked.connect(self._on_complete)
        bar.addWidget(self.btn_complete)

        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.clicked.connect(self._on_cancel)
        bar.addWidget(self.btn_cancel)

        self.btn_gen_receiving = QPushButton("Gerar Recebimento")
        self.btn_gen_receiving.setObjectName("secondaryBtn")
        self.btn_gen_receiving.setAccessibleName("Gerar recebimento da coleta concluída selecionada")
        self.btn_gen_receiving.setToolTip(
            "Cria o recebimento (pendente de conferência) com o produto, o volume efetivo\n"
            "e a data da coleta. Cada coleta gera um recebimento só."
        )
        self.btn_gen_receiving.clicked.connect(self._on_generate_receiving)
        bar.addWidget(self.btn_gen_receiving)
        layout.addLayout(bar)

        self.table_schedules = QTableWidget()
        self.table_schedules.setAccessibleName("Tabela de programação de coletas e expedições")
        self.table_schedules.setColumnCount(8)
        self.table_schedules.setHorizontalHeaderLabels(
            ["Data", "Tipo", "Ponto / Comunidade", "Produto", "Previsto", "Efetivo", "Situação", "Recebimento"]
        )
        configure_responsive_table(
            self.table_schedules,
            {0: 82, 1: 72, 2: 165, 3: 115, 4: 86, 5: 86, 6: 82, 7: 92},
            fit_content_cols=(0, 1, 4, 5, 6, 7),
            stretch_col=2,
        )
        self.table_schedules.setAlternatingRowColors(True)
        self.table_schedules.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_schedules.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_schedules.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table_schedules.verticalHeader().setVisible(False)
        self.table_schedules.itemSelectionChanged.connect(self._update_buttons)
        keep_rows_visible(self.table_schedules, 3)
        layout.addWidget(self.table_schedules, 2)

        # Inc 138: o filtro padrão ("Agendadas") esconde as concluídas; avisa as que esperam recebimento.
        self.pending_receiving_label = QLabel()
        self.pending_receiving_label.setWordWrap(True)
        self.pending_receiving_label.setStyleSheet(f"color: {palette.text_primary}; font-size: 12px;")
        self.pending_receiving_label.setTextFormat(Qt.TextFormat.RichText)
        self.pending_receiving_label.linkActivated.connect(lambda _link: self.show_completed_waiting())
        self.pending_receiving_label.setHidden(True)
        layout.addWidget(self.pending_receiving_label)

        lbl_pts = QLabel("Pontos de Coleta Comunitários e Responsáveis Locais")
        lbl_pts.setStyleSheet(f"font-weight: 600; color: {palette.text_primary}; font-size: 12px;")
        layout.addWidget(lbl_pts)

        self.table_points = QTableWidget()
        self.table_points.setAccessibleName("Tabela de pontos de coleta comunitários")
        self.table_points.setColumnCount(4)
        self.table_points.setHorizontalHeaderLabels(
            ["Ponto de Coleta", "Comunidade", "Responsável Local", "Contato"]
        )
        configure_responsive_table(
            self.table_points,
            {0: 170, 1: 140, 2: 150, 3: 120},
            stretch_col=0,
        )
        self.table_points.setAlternatingRowColors(True)
        self.table_points.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_points.verticalHeader().setVisible(False)
        keep_rows_visible(self.table_points, 2)
        layout.addWidget(self.table_points, 1)

    def _can_write(self) -> bool:
        return SessionContext.has_any_permission(
            Permission.PRODUCTION_WRITE, Permission.INVENTORY_WRITE, Permission.SALES_WRITE
        )

    def selected_schedule(self) -> CollectionScheduleDTO | None:
        return self._selected_schedule()

    def default_member_for(self, sc: CollectionScheduleDTO | None) -> str | None:
        """Cooperado responsável pelo ponto de coleta, sugerido no recebimento."""
        if sc is None:
            return None
        point = next((pt for pt in self._points if pt.id == sc.collection_point_id), None)
        return point.responsible_member_id if point else None

    def _selected_schedule(self) -> CollectionScheduleDTO | None:
        row = self.table_schedules.currentRow()
        if 0 <= row < len(self._schedules):
            return self._schedules[row]
        return None

    def _update_buttons(self) -> None:
        can_w = self._can_write()
        set_action_state(
            self.btn_new_point,
            can_w,
            "" if can_w else "Seu perfil não tem permissão para cadastrar pontos de coleta.",
        )

        has_points = bool(self._points)
        can_sched = can_w and has_points
        if not can_w:
            sched_reason = "Seu perfil não tem permissão para agendar coletas ou expedições."
        elif not has_points:
            sched_reason = "Cadastre ao menos um ponto de coleta antes de agendar uma coleta ou expedição."
        else:
            sched_reason = ""
        set_action_state(self.btn_new_sched, can_sched, sched_reason)

        sc = self._selected_schedule()
        is_open = sc is not None and sc.status in {
            LogisticsScheduleStatus.SCHEDULED.value,
            LogisticsScheduleStatus.IN_PROGRESS.value,
        }
        if not can_w:
            complete_reason = "Seu perfil não tem permissão para concluir programações logísticas."
            cancel_reason = "Seu perfil não tem permissão para cancelar programações logísticas."
        elif sc is None:
            complete_reason = "Selecione uma programação agendada na tabela para concluir."
            cancel_reason = "Selecione uma programação agendada na tabela para cancelar."
        elif not is_open:
            complete_reason = "A programação selecionada já foi concluída ou cancelada."
            cancel_reason = "A programação selecionada já foi concluída ou cancelada."
        else:
            complete_reason = ""
            cancel_reason = ""
        set_action_state(self.btn_complete, can_w and is_open, complete_reason)
        set_action_state(self.btn_cancel, can_w and is_open, cancel_reason)

        can_submit = SessionContext.has_permission(Permission.RECEIVING_SUBMIT)
        can_gen = can_w and can_submit and sc is not None and can_generate_receiving(sc)
        if not (can_w and can_submit):
            gen_reason = "Seu perfil não tem permissão para gerar recebimentos a partir de coletas."
        elif sc is None:
            gen_reason = "Selecione uma coleta concluída na tabela para gerar o recebimento."
        elif sc.receiving_id:
            gen_reason = "Esta coleta já teve seu recebimento gerado."
        elif sc.direction != LogisticsDirection.COLLECTION.value:
            gen_reason = "Somente programações do tipo Coleta podem gerar recebimento."
        elif sc.status != LogisticsScheduleStatus.COMPLETED.value:
            gen_reason = "Conclua a coleta com volume efetivo antes de gerar o recebimento."
        elif not sc.product_id:
            gen_reason = "Informe um produto específico na coleta para gerar o recebimento."
        else:
            gen_reason = ""
        set_action_state(self.btn_gen_receiving, can_gen, gen_reason)

    @reads_screen
    def refresh(self) -> None:
        if not SessionContext.has_any_permission(
            Permission.PRODUCTION_READ, Permission.INVENTORY_READ, Permission.SALES_READ
        ):
            self._points = []
            self._schedules = []
            self.table_points.setRowCount(0)
            self.table_schedules.setRowCount(0)
            self._update_buttons()
            return

        self._points = self.logistics_service.list_collection_points(active_only=True)
        members = {}
        if any(pt.responsible_member_id for pt in self._points) and SessionContext.has_permission(Permission.MEMBER_READ):
            members = self.member_service.member_labels()
        self.table_points.setRowCount(len(self._points))
        for idx, pt in enumerate(self._points):
            self.table_points.setItem(idx, 0, QTableWidgetItem(pt.name))
            self.table_points.item(idx, 0).setData(Qt.ItemDataRole.UserRole, pt.id)
            self.table_points.setItem(idx, 1, QTableWidgetItem(pt.community))
            self.table_points.setItem(idx, 2, QTableWidgetItem(
                members.get(pt.responsible_member_id or "", pt.responsible_display)
            ))
            self.table_points.setItem(idx, 3, QTableWidgetItem(pt.contact_info or "—"))
        finalize_table_display(self.table_points)

        st = self.status_combo.currentData()
        self._schedules = self.logistics_service.list_schedules(status=st)
        self.table_schedules.setRowCount(len(self._schedules))
        for idx, sc in enumerate(self._schedules):
            self.table_schedules.setItem(idx, 0, QTableWidgetItem(format_date(sc.scheduled_date)))
            self.table_schedules.item(idx, 0).setData(Qt.ItemDataRole.UserRole, sc.id)
            self.table_schedules.setItem(idx, 1, QTableWidgetItem(_DIR_LABELS.get(sc.direction, sc.direction)))
            self.table_schedules.setItem(
                idx, 2, QTableWidgetItem(f"{sc.collection_point_name} ({sc.community})")
            )
            self.table_schedules.setItem(idx, 3, QTableWidgetItem(sc.product_name or "Diversos"))
            self.table_schedules.setItem(
                idx, 4, QTableWidgetItem(format_quantity(sc.planned_quantity, sc.unit))
            )
            act_txt = format_quantity(sc.actual_quantity, sc.unit) if sc.actual_quantity is not None else "—"
            self.table_schedules.setItem(idx, 5, QTableWidgetItem(act_txt))
            self.table_schedules.setItem(idx, 6, QTableWidgetItem(_SCHED_LABELS.get(sc.status, sc.status)))
            rec_txt = "Gerado" if sc.receiving_id else ("A gerar" if can_generate_receiving(sc) else "—")
            self.table_schedules.setItem(idx, 7, QTableWidgetItem(rec_txt))
        finalize_table_display(self.table_schedules)
        self._update_pending_receiving_notice()
        self._update_buttons()

    def _update_pending_receiving_notice(self) -> None:
        """Avisa só quando o filtro esconde as concluídas e o usuário pode gerar o recebimento."""
        st = self.status_combo.currentData()
        hides_completed = st not in (None, LogisticsScheduleStatus.COMPLETED.value)
        can_generate = self._can_write() and SessionContext.has_permission(Permission.RECEIVING_SUBMIT)
        if not (hides_completed and can_generate):
            self.pending_receiving_label.setHidden(True)
            return
        completed = self.logistics_service.list_schedules(status=LogisticsScheduleStatus.COMPLETED.value)
        n = sum(1 for sc in completed if can_generate_receiving(sc))
        if n == 0:
            self.pending_receiving_label.setHidden(True)
            return
        what = "1 coleta concluída aguarda" if n == 1 else f"{n} coletas concluídas aguardam"
        self.pending_receiving_label.setText(
            f"{what} o recebimento (coluna Recebimento: \"A gerar\"). "
            '<a href="concluidas">Mostrar as Concluídas</a>'
        )
        self.pending_receiving_label.setHidden(False)

    def show_completed_waiting(self) -> None:
        """Troca o filtro para "Concluídas", onde fica o botão "Gerar Recebimento"."""
        idx = self.status_combo.findData(LogisticsScheduleStatus.COMPLETED.value)
        if idx >= 0:
            self.status_combo.setCurrentIndex(idx)

    def _on_new_point(self) -> None:
        members = self.member_service.list_members(include_inactive=False)
        dlg = NewCollectionPointDialog(self.logistics_service, members, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _on_new_schedule(self) -> None:
        if not self._points:
            return
        products = self.product_service.list_products(include_inactive=False)
        dlg = NewScheduleDialog(self.logistics_service, self._points, products, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _on_complete(self) -> None:
        sc = self._selected_schedule()
        if sc is None:
            return
        dlg = CompleteScheduleDialog(self.logistics_service, sc, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _on_generate_receiving(self) -> None:
        sc = self._selected_schedule()
        if sc is None or not can_generate_receiving(sc):
            return
        dlg = GenerateReceivingDialog(
            self.logistics_service, self.member_service, sc,
            default_member_id=self.default_member_for(sc), parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _on_cancel(self) -> None:
        sc = self._selected_schedule()
        if sc is None:
            return
        reason = ask_reason(
            self,
            "Cancelar Programação",
            "A coleta programada deixa de valer. O registro continua guardado, com o motivo.",
            action="Cancelar a coleta",
        )
        if reason is None:
            return
        if try_save(self, self.logistics_service.cancel_schedule, sc.id, reason):
            refresh_after_save(self, self.refresh)
