# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo de Inventário Físico Guiado (F16) sobre o saldo próprio (`OWN`)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from functools import partial
from uuid import uuid4

from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from coopera.application.dtos import (
    PhysicalCountItemDTO,
    PhysicalCountResultDTO,
    StockBalanceDTO,
)
from coopera.application.inventory_service import InventoryService
from coopera.application.save_watch import SaveWatch
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import install_responsive_dialog_fit
from coopera.presentation.components.screen_feedback import report_failure
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_quantity
from coopera.utils.validators import parse_quantity


class _CountField(QLineEdit):
    """Campo já preenchido com o saldo: ao entrar nele, o que se digita substitui, e não emenda."""

    def focusInEvent(self, event) -> None:  # noqa: N802
        super().focusInEvent(event)
        if event.reason() == Qt.FocusReason.MouseFocusReason:
            # O clique ainda vai posicionar o cursor e desfazer a seleção: espera ele terminar.
            QTimer.singleShot(0, self.selectAll)


class PhysicalCountDialog(QDialog):
    """Guia a conferência física de estoque próprio e gera ajustes auditados."""

    def __init__(
        self,
        inventory_service: InventoryService,
        positions: list[StockBalanceDTO],
        parent=None,
    ):
        super().__init__(parent)
        self.inventory_service = inventory_service
        self.positions = positions
        self.result_dto: PhysicalCountResultDTO | None = None
        self._count_inputs: list[QLineEdit] = []
        self._expected = [p.own_balance for p in positions]
        self.setWindowTitle("Inventário Físico Guiado (Contagem de Estoque Próprio)")
        self.resize(820, 520)
        self.setMinimumSize(540, 360)
        self._init_ui()
        install_responsive_dialog_fit(
            self,
            preferred_width=820,
            preferred_height=520,
            min_width=540,
            min_height=360,
        )

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(10)

        hint = QLabel(
            "Informe a quantidade física conferida para cada produto (regime Próprio). "
            "Saldos em Custódia permanecem segregados e não são alterados por esta contagem."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(hint)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)
        lbl_date = QLabel("Data da Contagem:")
        lbl_date.setStyleSheet(f"font-weight: 600; color: {palette.text_primary};")
        top_bar.addWidget(lbl_date)

        self.date_edit = DateField(QDate.currentDate())
        self.date_edit.setAccessibleName("Data da contagem física")
        last = self.inventory_service.last_count_day()
        self.date_edit.setMaximumDate(max(QDate.currentDate(), QDate(last.year, last.month, last.day)))
        self.date_edit.setToolTip("O saldo mostrado é o do fim do dia escolhido.")
        self.date_edit.dateChanged.connect(self._load_balances_of_date)
        lbl_date.setBuddy(self.date_edit)
        top_bar.addWidget(self.date_edit)

        lbl_reason = QLabel("Motivo / Justificativa:")
        lbl_reason.setStyleSheet(f"font-weight: 600; color: {palette.text_primary};")
        top_bar.addWidget(lbl_reason)

        self.reason_input = QLineEdit()
        self.reason_input.setAccessibleName("Motivo ou justificativa da contagem física")
        self.reason_input.setPlaceholderText("Obrigatório se houver divergência (ex.: Conferência mensal de galpão)")
        lbl_reason.setBuddy(self.reason_input)
        top_bar.addWidget(self.reason_input, 1)
        layout.addLayout(top_bar)

        self.table = QTableWidget(len(self.positions), 5)
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de contagem física de produtos")
        self.table.setHorizontalHeaderLabels([
            "Produto",
            "Saldo na Data",
            "Reservado",
            "Qtd. Contada",
            "Divergência",
        ])
        configure_responsive_table(
            self.table,
            {0: 210, 1: 120, 2: 110, 3: 130, 4: 130},
            fit_content_cols=(1, 2, 4),
            stretch_col=0,
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)

        for row, pos in enumerate(self.positions):
            p_it = QTableWidgetItem(f"{pos.product_name} ({pos.product_unit})")
            p_it.setData(Qt.ItemDataRole.UserRole, pos)
            exp_it = QTableWidgetItem(format_quantity(pos.own_balance))
            exp_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            res_it = QTableWidgetItem(format_quantity(pos.reserved_balance))
            res_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            inp = _CountField(format_quantity(pos.own_balance))
            inp.setAccessibleName(f"Quantidade contada para {pos.product_name}")
            inp.setAlignment(Qt.AlignmentFlag.AlignRight)
            inp.textChanged.connect(lambda _text, r=row: self._update_variance(r))
            inp.returnPressed.connect(partial(self._focus_after_row, row))
            self._count_inputs.append(inp)

            var_it = QTableWidgetItem(format_quantity(0))
            var_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            self.table.setItem(row, 0, p_it)
            self.table.setItem(row, 1, exp_it)
            self.table.setItem(row, 2, res_it)
            self.table.setCellWidget(row, 3, inp)
            self.table.setItem(row, 4, var_it)

        if self.date_edit.maximumDate() > self.date_edit.date():
            self._load_balances_of_date()  # o saldo de hoje não inclui o que tem data de amanhã (X-07)
        finalize_table_display(self.table)
        layout.addWidget(self.table, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_cancel)

        self.btn_apply = QPushButton("Aplicar Contagem")

        self.btn_apply.setAutoDefault(False)
        self.btn_apply.setObjectName("primaryBtn")
        self.btn_apply.setAccessibleName("Aplicar contagem física e gravar ajustes")
        self.btn_apply.clicked.connect(self._on_apply)
        footer.addWidget(self.btn_apply)
        layout.addLayout(footer)

    def _focus_after_row(self, row: int) -> None:
        """Enter na contagem segue para o próximo produto; no último, para o motivo."""
        following = self._count_inputs[row + 1] if row + 1 < len(self._count_inputs) else self.reason_input
        following.setFocus(Qt.FocusReason.TabFocusReason)
        following.selectAll()

    def _load_balances_of_date(self) -> None:
        """Troca o saldo de comparação pelo da data escolhida; o que já foi digitado fica (E4)."""
        try:
            balances = self.inventory_service.own_balances_on(self.date_edit.date().toPython())
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
            return
        for row, pos in enumerate(self.positions):
            before, now = self._expected[row], balances.get(pos.product_id, self._expected[row])
            self._expected[row] = now
            self.table.item(row, 1).setText(format_quantity(now))
            field = self._count_inputs[row]
            # Quem digita um valor igual ao saldo do outro dia também contou: ``isModified`` separa os dois.
            if not field.isModified() and field.text().strip() == format_quantity(before):
                field.setText(format_quantity(now))
            self._update_variance(row)

    def _update_variance(self, row: int) -> None:
        var_it = self.table.item(row, 4)
        if var_it is None:
            return
        try:
            counted = parse_quantity(self._count_inputs[row].text().strip())
            diff = (counted - self._expected[row]).quantize(Decimal("0.001"))
            sign = "+" if diff > Decimal("0.000") else ""
            var_it.setText(f"{sign}{format_quantity(diff)}")
            if diff > Decimal("0.000"):
                var_it.setForeground(QColor(palette.income_green))
            elif diff < Decimal("0.000"):
                var_it.setForeground(QColor(palette.expense_red))
            else:
                var_it.setForeground(QColor(palette.text_secondary))
        except Exception:
            var_it.setText("Inválido")
            var_it.setForeground(QColor(palette.expense_red))

    def _confirms(self, items: list[PhysicalCountItemDTO]) -> bool:
        """Mostra o que vai mudar no estoque antes de gravar. Sem diferença, não pergunta."""
        lines = []
        for row, (pos, item) in enumerate(zip(self.positions, items, strict=True)):
            before, counted = self._expected[row], item.counted_quantity
            if counted != before:
                diff = counted - before
                lines.append(
                    f"• {pos.product_name}: de {format_quantity(before, pos.product_unit)} para "
                    f"{format_quantity(counted, pos.product_unit)} "
                    f"({'+' if diff > 0 else '−'}{format_quantity(abs(diff), pos.product_unit)})"
                )
        if not lines:
            return True
        more = f"\n… e mais {len(lines) - 12}." if len(lines) > 12 else ""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Confira a contagem")
        box.setText("O estoque vai mudar assim:\n\n" + "\n".join(lines[:12]) + more + "\n\nAs quantidades estão certas?")
        apply_button = box.addButton("Aplicar", QMessageBox.ButtonRole.AcceptRole)
        back_button = box.addButton("Voltar", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(back_button)
        box.setEscapeButton(back_button)
        box.exec()
        return box.clickedButton() is apply_button

    def _on_apply(self) -> None:
        if not dates_are_valid(self, self.date_edit):
            return
        watch = SaveWatch()
        try:
            items: list[PhysicalCountItemDTO] = []
            for row, pos in enumerate(self.positions):
                try:
                    counted = parse_quantity(self._count_inputs[row].text())
                except ValueError as exc:
                    self._count_inputs[row].setFocus()
                    raise ValueError(f"{pos.product_name}: {exc}") from exc
                items.append(
                    PhysicalCountItemDTO(product_id=pos.product_id, counted_quantity=counted)
                )
            if not self._confirms(items):
                return
            qd = self.date_edit.date()
            self.result_dto = self.inventory_service.apply_physical_count(
                command_id=f"ui-pcount-{uuid4()}",
                items=items,
                count_date=date(qd.year(), qd.month(), qd.day()),
                reason=self.reason_input.text().strip(),
            )
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except ValueError as exc:
            QMessageBox.warning(self, "Confira as quantidades", str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()
