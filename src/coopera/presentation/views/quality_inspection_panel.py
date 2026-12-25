# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Painel de Inspeção de Qualidade / Classificação Opcional (Trilha C — CND07 / F13)."""

from __future__ import annotations

import logging
from collections import Counter
from datetime import date
from decimal import Decimal

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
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
    ProductDTO,
    QualityDeliveryDTO,
    QualityInspectionCreateDTO,
    QualityInspectionDTO,
)
from coopera.application.member_service import MemberService
from coopera.application.product_service import ProductService
from coopera.application.quality_inspection_service import QualityInspectionService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError, ValidationError
from coopera.domain.value_objects import Permission, QualityVerdict
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.correction import in_lines
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import (
    keep_rows_visible,
    make_dialog_scrollable,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import (
    reads_screen,
    report_failure,
    warn_not_read,
)
from coopera.presentation.components.searchable_combo import (
    configure_searchable_combo,
    resolve_combo_data,
)
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_date, format_quantity
from coopera.utils.validators import parse_percent

logger = logging.getLogger(__name__)
_VERDICT_LABELS = code_labels.QUALITY_VERDICT_LABELS


def _tell_what_is_left(parent: QWidget, service: QualityInspectionService, inspection: QualityInspectionDTO) -> None:
    """O laudo reprovado bloqueia dali em diante; o que já foi feito, ou é feito em outro lugar, a pessoa resolve."""
    try:
        said = service.what_the_rejection_leaves(inspection.id)
    except Exception:  # o laudo já está gravado: a falha aqui não pode parecer que ele não foi
        logger.exception("Falha ao conferir o que o laudo reprovado não alcança.")
        unchecked = (
            "O laudo foi gravado, mas não foi possível conferir se já há liberação ou preço deste produto. "
            "Confira em Estoque, na aba Custódia."
        )
        said = [unchecked]
    if said:
        QMessageBox.information(parent, "Laudo Registrado", "\n\n".join(said))


class DeliveryCombo(QComboBox):
    """De qual entrega é o laudo. O laudo reprovado precisa dizer; é por aí que ele bloqueia a liberação e o preço."""

    OWN_STOCK = "OWN_STOCK"

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(24)
        configure_searchable_combo(self, placeholder="Digite o nome ou a data", accessible_name="Entrega do laudo de qualidade")

    def load(self, deliveries: list[QualityDeliveryDTO]) -> None:
        texts = [
            f"{format_date(d.occurred_on)} · {d.member_label} · {format_quantity(d.quantity, d.unit)}"
            + (" · a conferir" if d.is_pending else "")
            for d in deliveries
        ]
        repeated = {text for text, times in Counter(texts).items() if times > 1}
        self.clear()
        self.addItem("— Selecione a entrega —", None)
        self.addItem("Produto da cooperativa, sem entrega", self.OWN_STOCK)
        for delivery, text in zip(deliveries, texts, strict=True):
            self.addItem(f"{text} · nº {delivery.id[:8].upper()}" if text in repeated else text, delivery.id)
        self.setCurrentIndex(0)

    def choice(self) -> tuple[str | None, bool]:
        """Entrega escolhida e se o produto é da cooperativa. Texto que não está na lista não vale."""
        data, matched = resolve_combo_data(self)
        if not matched:
            raise ValidationError("A entrega digitada não está na lista. Escolha uma da lista.")
        return (None, True) if data == self.OWN_STOCK else (data, False)


class RejectedDeliveryDialog(QDialog):
    """Pergunta de qual entrega é o laudo que vai ser reprovado, quando ele ainda não diz."""

    def __init__(self, product_name: str, deliveries: list[QualityDeliveryDTO], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Reprovar Laudo")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(in_lines(
            f"De qual entrega de {product_name} é este laudo? A liberação e o preço dela ficam bloqueados enquanto ele "
            "estiver reprovado.", 60)))
        self.combo_d = DeliveryCombo(self)
        self.combo_d.load(deliveries)
        layout.addWidget(self.combo_d)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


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

        self.combo_d = DeliveryCombo(self)
        self.combo_p.currentIndexChanged.connect(self._product_changed)
        self._load_deliveries()
        form.addRow("Entrega:", self.combo_d)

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

    def _load_deliveries(self) -> None:
        self.combo_d.load(self.quality_service.list_deliveries(self.combo_p.currentData()))

    def _product_changed(self) -> None:
        self.combo_d.load([])  # a entrega do produto anterior não pode ficar na lista
        try:
            self._load_deliveries()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            warn_not_read(self, "as entregas deste produto")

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
            receiving_id, own_stock = self.combo_d.choice()
            saved = self.quality_service.record_inspection(
                QualityInspectionCreateDTO(
                    receiving_id=receiving_id,
                    own_stock=own_stock,
                    product_id=self.combo_p.currentData(),
                    inspection_date=date(qd.year(), qd.month(), qd.day()),
                    verdict=self.combo_v.currentData(),
                    lot_code=self.ed_lot.text(),
                    grade_or_class=self.ed_grade.text(),
                    moisture_pct=moist,
                    impurity_pct=imp,
                )
            )
            _tell_what_is_left(self, self.quality_service, saved)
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
        guard_consult_mode(self.btn_new)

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

        self.btn_reject = QPushButton("Reprovar")
        self.btn_reject.setObjectName("secondaryBtn")
        self.btn_reject.clicked.connect(lambda: self._on_set_verdict(QualityVerdict.REJECTED))
        bar.addWidget(self.btn_reject)
        layout.addLayout(bar)

        self.table = QTableWidget()
        self.table.setAccessibleName("Tabela de laudos de qualidade")
        self.table.setColumnCount(8)
        self.table.setHorizontalHeaderLabels(
            ["Data", "Produto", "Entrega", "Lote / Classe", "Umidade", "Impureza", "Responsável", "Veredito"]
        )
        configure_responsive_table(
            self.table,
            {0: 82, 1: 110, 2: 170, 3: 120, 4: 74, 5: 74, 6: 100, 7: 86},
            fit_content_cols=(0, 4, 5, 7),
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
            reject_reason = "Selecione um laudo na tabela para reprovar."
        else:
            approve_reason = (
                "Este laudo já está aprovado." if it.verdict == QualityVerdict.APPROVED.value else ""
            )
            # O reprovado sem entrega não bloqueia nada: o botão continua aceso para dizer de qual entrega ele é.
            reject_reason = (
                "Este laudo já está reprovado."
                if it.verdict == QualityVerdict.REJECTED.value and it.is_linked else ""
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
            self.table.item(idx, 0).setData(Qt.ItemDataRole.UserRole, it.id)
            self.table.setItem(idx, 1, QTableWidgetItem(it.product_name))
            if it.is_linked:
                whose = " — ".join(filter(None, [it.member_name, format_date(it.delivered_on) if it.delivered_on else ""]))
                whose = whose or "De outro coletor"
            else:
                whose = "Sem entrega: não bloqueia" if it.verdict == QualityVerdict.REJECTED.value else "—"
            self.table.setItem(idx, 2, QTableWidgetItem(whose))
            lot_cls = " · ".join(filter(None, [it.lot_code, it.grade_or_class])) or "—"
            self.table.setItem(idx, 3, QTableWidgetItem(lot_cls))
            moist = f"{it.moisture_pct:.2f}%".replace(".", ",") if it.moisture_pct is not None else "—"
            impur = f"{it.impurity_pct:.2f}%".replace(".", ",") if it.impurity_pct is not None else "—"
            self.table.setItem(idx, 4, QTableWidgetItem(moist))
            self.table.setItem(idx, 5, QTableWidgetItem(impur))
            self.table.setItem(idx, 6, QTableWidgetItem(it.inspector_name))
            v_item = QTableWidgetItem(_VERDICT_LABELS.get(it.verdict, it.verdict))
            if it.verdict == QualityVerdict.APPROVED.value:
                v_item.setForeground(QColor(palette.income_green))
            elif it.verdict == QualityVerdict.REJECTED.value:
                v_item.setForeground(QColor(palette.expense_red))
            self.table.setItem(idx, 7, v_item)
        finalize_table_display(self.table)
        self._update_buttons()

    def _on_new(self) -> None:
        try:
            products = self.product_service.list_products(include_inactive=False)
            if not products:
                QMessageBox.warning(self, "Produto Necessário", "Cadastre ao menos um produto ativo.")
                return
            dlg = QualityInspectionDialog(self.quality_service, products, parent=self)
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
            return
        except Exception:
            warn_not_read(self, "os produtos e as entregas")
            return
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _on_set_verdict(self, verdict: QualityVerdict) -> None:
        it = self._selected()
        if it is None:
            return
        watch = SaveWatch()
        try:
            receiving_id, own_stock = None, False
            if verdict == QualityVerdict.REJECTED and not it.is_linked:
                ask = RejectedDeliveryDialog(
                    it.product_name, self.quality_service.list_deliveries(it.product_id), parent=self)
                if ask.exec() != QDialog.DialogCode.Accepted:
                    return
                receiving_id, own_stock = ask.combo_d.choice()
            saved = self.quality_service.update_verdict(
                it.id, verdict, receiving_id=receiving_id, own_stock=own_stock)
            _tell_what_is_left(self, self.quality_service, saved)
            self.refresh()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            report_failure(self, watch)
