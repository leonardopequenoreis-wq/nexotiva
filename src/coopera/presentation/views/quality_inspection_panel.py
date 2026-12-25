# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Painel de Inspeção de Qualidade / Classificação Opcional (Trilha C — CND07 / F13)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from PySide6.QtCore import QDate
from PySide6.QtGui import QColor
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
from coopera.application.dtos import ProductDTO, QualityInspectionCreateDTO, QualityInspectionDTO
from coopera.application.member_service import MemberService
from coopera.application.product_service import ProductService
from coopera.application.quality_inspection_service import QualityInspectionService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import Permission, QualityVerdict
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import (
    keep_rows_visible,
    make_dialog_scrollable,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import reads_screen, report_failure
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_date
from coopera.utils.validators import parse_percent

_VERDICT_LABELS = code_labels.QUALITY_VERDICT_LABELS


def _tell_who_fixes_the_price(parent: QWidget, service: QualityInspectionService, verdict: str) -> None:
    """O laudo fica nesta estação, e com mais de uma o preço é fixado na Sede (25/12/2026)."""
    principal = service.principal_station() if verdict == QualityVerdict.REJECTED else None
    if principal is not None:
        QMessageBox.information(
            parent, "Laudo Registrado",
            f"«{principal}» fixa o preço e não vê este laudo.\n\nSe o produto já foi liberado, avise lá antes que o preço "
            "seja fixado.",
        )


class QualityInspectionDialog(QDialog):
    """Diálogo de registro de laudo de qualidade com validação antes de salvar."""

    def __init__(
        self,
        quality_service: QualityInspectionService,
        products: list[ProductDTO],
        parent=None,
    ):
        super().__init__(parent)
        self.quality_service = quality_service
        self.setWindowTitle("Registrar Laudo de Qualidade")

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(8)

        self.combo_p = QComboBox()
        self.combo_p.setAccessibleName("Produto do laudo de qualidade")
        for p in products:
            self.combo_p.addItem(p.name, p.id)
        form.addRow("Produto:", self.combo_p)

        self.dt_insp = DateField(QDate.currentDate())
        self.dt_insp.setAccessibleName("Data da inspeção de qualidade")
        form.addRow("Data:", self.dt_insp)

        self.ed_lot = QLineEdit()
        self.ed_lot.setAccessibleName("Código do lote")
        self.ed_lot.setPlaceholderText("Código do lote (opcional)")
        form.addRow("Lote:", self.ed_lot)

        self.ed_grade = QLineEdit()
        self.ed_grade.setAccessibleName("Classificação do produto")
        self.ed_grade.setPlaceholderText("Ex.: Tipo A / Fino / Padrão 1")
        form.addRow("Classificação:", self.ed_grade)

        self.ed_moist = QLineEdit()
        self.ed_moist.setAccessibleName("Umidade em percentual")
        self.ed_moist.setPlaceholderText("Opcional (0 a 100)")
        form.addRow("Umidade (%):", self.ed_moist)

        self.ed_imp = QLineEdit()
        self.ed_imp.setAccessibleName("Impureza em percentual")
        self.ed_imp.setPlaceholderText("Opcional (0 a 100)")
        form.addRow("Impureza (%):", self.ed_imp)

        self.combo_v = QComboBox()
        self.combo_v.setAccessibleName("Veredito do laudo de qualidade")
        for k, lbl in _VERDICT_LABELS.items():
            self.combo_v.addItem(lbl, k)
        form.addRow("Veredito:", self.combo_v)

        layout.addLayout(form)

        btn_bar = QHBoxLayout()
        btn_bar.addStretch(1)

        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        btn_bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Salvar")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(True)
        self.btn_save.clicked.connect(self._on_save)
        btn_bar.addWidget(self.btn_save)

        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            btn_bar,
            preferred_width=460,
            min_width=380,
            min_height=280,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )

    def _parse_percentage(self, field: QLineEdit, label: str) -> tuple[bool, Decimal | None]:
        raw = field.text().strip()
        if not raw:
            return True, None
        try:
            value = parse_percent(raw)
        except ValueError as exc:
            QMessageBox.warning(
                self,
                "Entrada Inválida",
                f"{exc}\n\nInforme um percentual de {label} válido entre 0 e 100 (ex.: 11,50) ou deixe em branco.",
            )
            field.setFocus()
            return False, None
        if value < Decimal("0.00") or value > Decimal("100.00"):
            QMessageBox.warning(
                self,
                "Entrada Inválida",
                f"O percentual de {label} deve estar entre 0,00 e 100,00.",
            )
            field.setFocus()
            return False, None
        return True, value

    def _on_save(self) -> None:
        ok_moist, moist = self._parse_percentage(self.ed_moist, "umidade")
        if not ok_moist:
            return
        ok_imp, imp = self._parse_percentage(self.ed_imp, "impureza")
        if not ok_imp:
            return

        if not dates_are_valid(self, self.dt_insp):
            return
        qd = self.dt_insp.date()
        watch = SaveWatch()
        try:
            self.quality_service.record_inspection(
                QualityInspectionCreateDTO(
                    product_id=self.combo_p.currentData(),
                    inspection_date=date(qd.year(), qd.month(), qd.day()),
                    verdict=self.combo_v.currentData(),
                    lot_code=self.ed_lot.text(),
                    grade_or_class=self.ed_grade.text(),
                    moisture_pct=moist,
                    impurity_pct=imp,
                )
            )
            _tell_who_fixes_the_price(self, self.quality_service, self.combo_v.currentData())
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


class QualityInspectionPanel(QWidget):
    """Aba Qualidade dentro de ReceivingView (F13)."""

    def __init__(
        self,
        quality_service: QualityInspectionService,
        product_service: ProductService,
        member_service: MemberService,
        parent=None,
    ):
        super().__init__(parent)
        self.quality_service = quality_service
        self.product_service = product_service
        self.member_service = member_service
        self._items: list[QualityInspectionDTO] = []
        self._init_ui()

    def _init_ui(self) -> None:
        layout = scrollable_page_layout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(QLabel("Veredito:"))
        self.verdict_combo = QComboBox()
        self.verdict_combo.setAccessibleName("Filtrar laudos de qualidade por veredito")
        self.verdict_combo.addItem("Todos", None)
        for k, lbl in _VERDICT_LABELS.items():
            self.verdict_combo.addItem(lbl, k)
        self.verdict_combo.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.verdict_combo)
        bar.addStretch()

        self.btn_new = QPushButton("+ Registrar Laudo")
        self.btn_new.setObjectName("primaryBtn")
        self.btn_new.clicked.connect(self._on_new)
        bar.addWidget(self.btn_new)

        self.btn_approve = QPushButton("Aprovar")
        self.btn_approve.setObjectName("secondaryBtn")
        self.btn_approve.clicked.connect(lambda: self._on_set_verdict(QualityVerdict.APPROVED))
        bar.addWidget(self.btn_approve)

        self.btn_reject = QPushButton("Rejeitar")
        self.btn_reject.setObjectName("secondaryBtn")
        self.btn_reject.clicked.connect(lambda: self._on_set_verdict(QualityVerdict.REJECTED))
        bar.addWidget(self.btn_reject)
        layout.addLayout(bar)

        self.table = QTableWidget()
        self.table.setAccessibleName("Tabela de laudos de qualidade")
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels(
            ["Data", "Produto", "Lote / Classe", "Umidade", "Impureza", "Responsável", "Veredito"]
        )
        configure_responsive_table(
            self.table,
            {0: 82, 1: 135, 2: 145, 3: 74, 4: 74, 5: 110, 6: 86},
            fit_content_cols=(0, 3, 4, 6),
            stretch_col=2,
        )
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        keep_rows_visible(self.table, 4)
        layout.addWidget(self.table)

    def _can_write(self) -> bool:
        return SessionContext.has_any_permission(Permission.PRODUCTION_WRITE, Permission.INVENTORY_WRITE)

    def _selected(self) -> QualityInspectionDTO | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._items):
            return self._items[row]
        return None

    def _update_buttons(self) -> None:
        can_w = self._can_write()
        no_profile = "Seu perfil de acesso não permite esta ação."
        set_action_state(self.btn_new, can_w, no_profile)
        it = self._selected()
        if not can_w:
            approve_reason = no_profile
            reject_reason = no_profile
        elif it is None:
            approve_reason = "Selecione um laudo na tabela para aprovar."
            reject_reason = "Selecione um laudo na tabela para rejeitar."
        else:
            approve_reason = (
                "Este laudo já está aprovado." if it.verdict == QualityVerdict.APPROVED.value else ""
            )
            reject_reason = (
                "Este laudo já está rejeitado." if it.verdict == QualityVerdict.REJECTED.value else ""
            )
        set_action_state(self.btn_approve, not approve_reason, approve_reason)
        set_action_state(self.btn_reject, not reject_reason, reject_reason)

    @reads_screen
    def refresh(self) -> None:
        if not SessionContext.has_any_permission(
            Permission.PRODUCTION_READ, Permission.INVENTORY_READ, Permission.REPORT_VIEW
        ):
            self._items = []
            self.table.setRowCount(0)
            self._update_buttons()
            return
        v_filter = self.verdict_combo.currentData()
        self._items = self.quality_service.list_inspections(verdict=v_filter)
        self.table.setRowCount(len(self._items))
        for idx, it in enumerate(self._items):
            self.table.setItem(idx, 0, QTableWidgetItem(format_date(it.inspection_date)))
            self.table.setItem(idx, 1, QTableWidgetItem(it.product_name))
            lot_cls = " · ".join(filter(None, [it.lot_code, it.grade_or_class])) or "—"
            self.table.setItem(idx, 2, QTableWidgetItem(lot_cls))
            moist = f"{it.moisture_pct:.2f}%".replace(".", ",") if it.moisture_pct is not None else "—"
            impur = f"{it.impurity_pct:.2f}%".replace(".", ",") if it.impurity_pct is not None else "—"
            self.table.setItem(idx, 3, QTableWidgetItem(moist))
            self.table.setItem(idx, 4, QTableWidgetItem(impur))
            self.table.setItem(idx, 5, QTableWidgetItem(it.inspector_name))
            v_item = QTableWidgetItem(_VERDICT_LABELS.get(it.verdict, it.verdict))
            if it.verdict == QualityVerdict.APPROVED.value:
                v_item.setForeground(QColor(palette.income_green))
            elif it.verdict == QualityVerdict.REJECTED.value:
                v_item.setForeground(QColor(palette.expense_red))
            self.table.setItem(idx, 6, v_item)
        finalize_table_display(self.table)
        self._update_buttons()

    def _on_new(self) -> None:
        products = self.product_service.list_products(include_inactive=False)
        if not products:
            QMessageBox.warning(self, "Produto Necessário", "Cadastre ao menos um produto ativo.")
            return
        dlg = QualityInspectionDialog(self.quality_service, products, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _on_set_verdict(self, verdict: QualityVerdict) -> None:
        it = self._selected()
        if it is None:
            return
        watch = SaveWatch()
        try:
            self.quality_service.update_verdict(it.id, verdict)
            _tell_who_fixes_the_price(self, self.quality_service, verdict)
            self.refresh()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            report_failure(self, watch)
