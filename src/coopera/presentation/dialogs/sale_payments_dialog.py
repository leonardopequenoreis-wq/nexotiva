# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo "Baixas da venda": livro de baixas, estorno e conferência de duplicidade (Inc 209).

Decisões de 16/12/2026: o estorno é só de GESTOR ou ADMINISTRADOR, com motivo obrigatório (D4);
duplicidade e recebido a mais ficam marcados para conferência e nunca são descartados sozinhos (D3).
"""

from __future__ import annotations

from decimal import Decimal
from typing import ClassVar

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from coopera.application import code_labels
from coopera.application.dtos import (
    LegacyAttestationEvidenceDTO,
    SaleDTO,
    SalePaymentEntryDTO,
    SalePaymentLedgerDTO,
)
from coopera.application.sale_service import SaleService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import Permission
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.readable_tooltip import plain_tooltip
from coopera.presentation.components.screen_feedback import report_failure, warn_not_read
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_count, format_currency, plural
from coopera.utils.validators import parse_decimal

NO_REVIEW_PROFILE = "Só Gestor ou Administrador pode estornar ou conferir baixas."


def can_review_payments() -> bool:
    """Estorno e conferência exigem as permissões de resolver conflitos (GESTOR e ADMINISTRADOR)."""
    return SessionContext.has_permission(Permission.SALES_WRITE) and SessionContext.has_permission(
        Permission.SYNC_RESOLVE_CONFLICT
    )


def _station(device_id: str) -> str:
    """Código curto da estação: os 8 primeiros caracteres do UUID; um nome curto sai inteiro."""
    return device_id if len(device_id) <= 12 else device_id[:8]


class ReasonDialog(QDialog):
    """Pede o motivo obrigatório (e, no estorno, o comprovante opcional)."""

    def __init__(self, title: str, explanation: str, *, with_receipt: bool, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        text = QLabel(explanation)
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setWordWrap(True)
        layout.addWidget(text)
        form = QFormLayout()
        self.reason_input = QLineEdit()
        self.reason_input.setAccessibleName("Motivo")
        self.reason_input.setMaxLength(500)
        self.reason_input.setPlaceholderText("Ex.: comprovante mostra um só Pix de R$ 600,00")
        form.addRow("Motivo*:", self.reason_input)
        self.receipt_input = QLineEdit()
        self.receipt_input.setAccessibleName("Referência do comprovante")
        self.receipt_input.setMaxLength(100)
        self.receipt_input.setPlaceholderText("Opcional: número do Pix, recibo ou extrato")
        if with_receipt:
            form.addRow("Comprovante:", self.receipt_input)
        else:
            self.receipt_input.setVisible(False)
        layout.addLayout(form)
        buttons = QHBoxLayout()
        buttons.addStretch()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(self.reject)
        self.btn_confirm = QPushButton("Confirmar")
        self.btn_confirm.setObjectName("primaryBtn")
        self.btn_confirm.setAutoDefault(False)
        self.btn_confirm.clicked.connect(self._confirm)
        buttons.addWidget(btn_cancel)
        buttons.addWidget(self.btn_confirm)
        layout.addLayout(buttons)

    def _confirm(self) -> None:
        if not self.reason_input.text().strip():
            QMessageBox.warning(self, "Motivo obrigatório", "Informe o motivo antes de confirmar.")
            self.reason_input.setFocus()
            return
        self.accept()

    @property
    def reason(self) -> str:
        return self.reason_input.text().strip()

    @property
    def receipt(self) -> str | None:
        return self.receipt_input.text().strip() or None


class AttestLegacyBalanceDialog(QDialog):
    """Atestar o total recebido de uma venda parcial antiga (Inc 210, decisão D5).

    Mostra as evidências (total, entradas de caixa que citam a venda e auditoria das baixas antigas)
    e pede o total recebido até hoje, a origem e o motivo.
    """

    def __init__(self, evidence: LegacyAttestationEvidenceDTO, parent=None):
        super().__init__(parent)
        self.evidence = evidence
        self.setWindowTitle("Atestar saldo de parcelas antigas")
        layout = QVBoxLayout(self)
        intro = QLabel(
            f"Venda de {evidence.buyer_name}, total {format_currency(evidence.total_amount)}. As parcelas "
            "foram registradas antes do livro de baixas e o sistema não sabe quanto já foi recebido. "
            "Confira as evidências e informe o total recebido até hoje."
        )
        intro.setTextFormat(Qt.TextFormat.PlainText)  # R5-04: nome do comprador
        intro.setWordWrap(True)
        layout.addWidget(intro)
        cash = "\n".join(e.formatted for e in evidence.cash_entries) or "Nenhuma entrada de caixa cita esta venda."
        self.lbl_cash = QLabel(
            f"Entradas de caixa que citam a venda (soma {format_currency(evidence.cash_total)}; a soma pode "
            f"incluir baixas já estornadas, confira antes de informar):\n{cash}"
        )
        self.lbl_cash.setTextFormat(Qt.TextFormat.PlainText)  # R5-04: descrições do caixa
        self.lbl_cash.setWordWrap(True)
        layout.addWidget(self.lbl_cash)
        audit = "\n".join(evidence.audit_lines) or "Nenhum registro de baixa antiga na auditoria."
        self.lbl_audit = QLabel(f"Auditoria das baixas antigas:\n{audit}")
        self.lbl_audit.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_audit.setWordWrap(True)
        layout.addWidget(self.lbl_audit)
        self.lbl_ledger = QLabel(
            f"Baixas do livro ainda válidas: {format_currency(evidence.ledger_paid)}. Elas já fazem parte "
            "do total recebido até hoje e não serão somadas de novo."
        )
        self.lbl_ledger.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_ledger.setWordWrap(True)
        self.lbl_ledger.setVisible(evidence.ledger_paid > 0)
        layout.addWidget(self.lbl_ledger)

        form = QFormLayout()
        # Inc 216 (revisão dos PRs #15/#17): sem valor sugerido. A soma do caixa não é saldo confirmado
        # (pode incluir baixas estornadas e não inclui baixas sem caixa); o gestor informa o total.
        self.amount_input = QLineEdit()
        self.amount_input.setAccessibleName("Total recebido até hoje em reais")
        form.addRow("Total recebido até hoje (R$)*:", self.amount_input)
        self.origin_combo = QComboBox()
        self.origin_combo.setAccessibleName("Origem do valor atestado")
        for code, text in code_labels.ATTESTATION_ORIGIN_LABELS.items():
            self.origin_combo.addItem(text, code)
        form.addRow("Origem*:", self.origin_combo)
        self.reason_input = QLineEdit()
        self.reason_input.setAccessibleName("Motivo do atestado")
        self.reason_input.setMaxLength(400)
        self.reason_input.setPlaceholderText("Ex.: extrato do Banco do Brasil confere as duas parcelas")
        form.addRow("Motivo*:", self.reason_input)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        buttons.addStretch()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(self.reject)
        self.btn_confirm = QPushButton("Atestar saldo")
        self.btn_confirm.setObjectName("primaryBtn")
        self.btn_confirm.setAutoDefault(False)
        self.btn_confirm.clicked.connect(self._confirm)
        buttons.addWidget(btn_cancel)
        buttons.addWidget(self.btn_confirm)
        layout.addLayout(buttons)

    def _confirm(self) -> None:
        try:
            parse_decimal(self.amount_input.text().strip())
        except ValueError as exc:
            QMessageBox.warning(self, "Valor inválido", f"{exc}\n\nInforme o total recebido (ex.: 500,00).")
            self.amount_input.setFocus()
            return
        if not self.reason_input.text().strip():
            QMessageBox.warning(self, "Motivo obrigatório", "Informe o motivo antes de atestar.")
            self.reason_input.setFocus()
            return
        self.accept()

    @property
    def amount(self) -> str:
        return self.amount_input.text().strip()

    @property
    def origin(self) -> str:
        return self.origin_combo.currentData()

    @property
    def reason(self) -> str:
        return self.reason_input.text().strip()


class SalePaymentsDialog(QDialog):
    """Mostra as baixas da venda e permite estornar ou conferir uma possível duplicidade."""

    COLUMNS: ClassVar[list[str]] = ["Data", "Valor", "Forma", "Registrada por", "Estação", "Situação", "Motivo do estorno"]

    def __init__(self, sale_service: SaleService, sale: SaleDTO, parent=None):
        super().__init__(parent)
        self.sale_service = sale_service
        self.sale = sale
        self.ledger: SalePaymentLedgerDTO | None = None
        self.changed = False
        self.setWindowTitle(f"Baixas da venda — {sale.buyer_name}")
        self.resize(820, 420)
        self._init_ui()
        guard_consult_mode(self.btn_reverse, self.btn_compensate, self.btn_attest, self.btn_distinct)
        self.reload()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        self.lbl_summary = QLabel()
        self.lbl_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_summary.setWordWrap(True)
        layout.addWidget(self.lbl_summary)
        self.lbl_alert = QLabel()
        self.lbl_alert.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_alert.setWordWrap(True)
        self.lbl_alert.setStyleSheet(f"color: {palette.expense_red}; font-weight: 600;")
        layout.addWidget(self.lbl_alert)

        self.table = QTableWidget()
        self.table.setAccessibleName("Tabela de baixas da venda")
        self.table.setColumnCount(len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        configure_responsive_table(
            self.table,
            {0: 78, 1: 90, 2: 90, 3: 110, 4: 90, 5: 120, 6: 160},
            fit_content_cols=(0, 1, 2, 4, 5),
            stretch_col=6,
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.table)

        self.lbl_empty = QLabel("Nenhuma baixa registrada no livro desta venda.")
        layout.addWidget(self.lbl_empty)

        buttons = QHBoxLayout()
        self.btn_reverse = QPushButton("Estornar baixa")
        self.btn_reverse.setObjectName("dangerBtn")
        self.btn_reverse.setAccessibleName("Estornar a baixa selecionada")
        self.btn_reverse.clicked.connect(self._reverse_selected)
        buttons.addWidget(self.btn_reverse)
        self.btn_distinct = QPushButton("Conferido: são diferentes")
        self.btn_distinct.setObjectName("secondaryBtn")
        self.btn_distinct.setAccessibleName("Marcar a possível duplicidade como pagamentos diferentes")
        self.btn_distinct.clicked.connect(self._confirm_distinct_selected)
        buttons.addWidget(self.btn_distinct)
        # Decisão D3 (21/12/2026): só aparece quando há estorno duplicado com saída de caixa.
        self.btn_compensate = QPushButton("Compensar estorno duplicado")
        self.btn_compensate.setObjectName("secondaryBtn")
        self.btn_compensate.setAccessibleName("Lançar no caixa a entrada que compensa o estorno duplicado")
        self.btn_compensate.clicked.connect(self._compensate_selected)
        buttons.addWidget(self.btn_compensate)
        self.btn_attest = QPushButton("Atestar saldo antigo")
        self.btn_attest.setObjectName("secondaryBtn")
        self.btn_attest.setAccessibleName("Atestar o total recebido das parcelas antigas")
        self.btn_attest.clicked.connect(self._attest_legacy_balance)
        buttons.addWidget(self.btn_attest)
        buttons.addStretch()
        btn_close = QPushButton("Fechar")
        btn_close.setObjectName("secondaryBtn")
        btn_close.setAutoDefault(False)
        btn_close.clicked.connect(self.accept)
        buttons.addWidget(btn_close)
        layout.addLayout(buttons)

    def reload(self) -> None:
        try:
            self.ledger = self.sale_service.get_payment_ledger(self.sale.id)
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc, "Baixas da venda"), str(exc))
            self.ledger = None
        self._populate()

    def _populate(self) -> None:
        ledger = self.ledger
        entries = ledger.entries if ledger else []
        if ledger is not None:
            if ledger.received_unknown:
                # Inc 216: parcelas antigas sem saldo confirmado; nada de total como dívida integral.
                summary = (
                    f"Total da venda: {format_currency(ledger.total_amount)} · "
                    "Recebido: a conferir · Saldo: a conferir"
                )
            else:
                summary = (
                    f"Total da venda: {format_currency(ledger.total_amount)} · "
                    f"Recebido: {format_currency(ledger.received_amount)} · "
                    f"Saldo: {format_currency(max(ledger.remaining_amount, Decimal('0.00')))}"
                )
            if ledger.legacy_base:
                summary += f" · Inclui {format_currency(ledger.legacy_base)} recebidos antes do livro de baixas"
            self.lbl_summary.setText(summary)
        alert = ledger.payment_alert if ledger else None
        self.lbl_alert.setText(alert or "")
        self.lbl_alert.setVisible(bool(alert))
        self.table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            values = [
                entry.formatted_date,
                entry.formatted_amount,
                entry.method_label,
                entry.recorded_by,
                f"Estação {_station(entry.station)}" if entry.station else "—",
                entry.situation_label,
                entry.reversal_reason or "",
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, entry)
                if col == 1:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if col == 5:
                    tips = [entry.notes] if entry.kind != "PAYMENT" and entry.notes else []
                    if entry.reversed:
                        item.setForeground(QColor(palette.text_secondary))
                        tips.append(f"Estornada por {entry.reversed_by}. Comprovante: {entry.reversal_receipt or '—'}")
                    elif entry.duplicate_of:
                        item.setForeground(QColor(palette.expense_red))
                    # Inc 216: origem e motivo do atestado, que a outra estação não vê na auditoria.
                    if tips:
                        item.setToolTip(plain_tooltip("\n".join(tips)))
                self.table.setItem(row, col, item)
        self.lbl_empty.setVisible(not entries)
        finalize_table_display(self.table)
        self._update_buttons()

    def _selected_entry(self) -> SalePaymentEntryDTO | None:
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        data = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return data if isinstance(data, SalePaymentEntryDTO) else None

    def _update_buttons(self) -> None:
        entry = self._selected_entry()
        if not can_review_payments():
            reverse_reason = distinct_reason = NO_REVIEW_PROFILE
        elif entry is None:
            reverse_reason = distinct_reason = "Selecione uma baixa na tabela."
        else:
            reverse_reason = "Esta baixa já foi estornada." if entry.reversed else ""
            distinct_reason = "" if entry.duplicate_of else "Esta baixa não está marcada como possível duplicidade."
        set_action_state(self.btn_reverse, not reverse_reason, reverse_reason)
        set_action_state(self.btn_distinct, not distinct_reason, distinct_reason)
        duplicated = self.ledger is not None and any(e.pending_duplicate_reversals for e in self.ledger.entries)
        if not can_review_payments():
            compensate_reason = NO_REVIEW_PROFILE
        elif entry is None:
            compensate_reason = "Selecione a baixa estornada mais de uma vez."
        elif not entry.pending_duplicate_reversals:
            compensate_reason = "Esta baixa não tem estorno duplicado a compensar no caixa."
        else:
            compensate_reason = ""
        set_action_state(self.btn_compensate, not compensate_reason, compensate_reason)
        self.btn_compensate.setVisible(duplicated)
        legacy = self.ledger is not None and "LEGACY_UNVERIFIED" in self.ledger.review_flags
        if not can_review_payments():
            attest_reason = NO_REVIEW_PROFILE
        elif not legacy:
            attest_reason = "Esta venda não tem parcelas antigas sem saldo confirmado."
        else:
            attest_reason = ""
        set_action_state(self.btn_attest, not attest_reason, attest_reason)
        self.btn_attest.setVisible(legacy)

    def _attest_legacy_balance(self) -> None:
        if not can_review_payments():
            return
        try:
            evidence = self.sale_service.get_legacy_attestation_evidence(self.sale.id)
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc, "Saldo antigo"), str(exc))
            return
        except Exception:
            warn_not_read(self, "o que a venda tem gravado sobre o saldo antigo")
            return
        dlg = AttestLegacyBalanceDialog(evidence, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        watch = SaveWatch()
        try:
            self.ledger = self.sale_service.attest_legacy_balance(
                self.sale.id, amount=dlg.amount, origin=dlg.origin, reason=dlg.reason
            )
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc, "Saldo não atestado"), str(exc))
            return
        except Exception:
            self.changed = report_failure(self, watch) or self.changed
            return
        self.changed = True
        self._populate()
        QMessageBox.information(
            self, "Saldo atestado", "O total recebido foi atestado. A venda volta a aceitar pagamentos."
        )

    def _entry_text(self, entry: SalePaymentEntryDTO) -> str:
        return f"{entry.formatted_amount} em {entry.formatted_date} ({entry.method_label}, {entry.recorded_by})"

    def _reverse_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None or entry.reversed or not can_review_payments():
            return
        cash = (
            " Como ela entrou no caixa, será lançada junto uma saída \"Estorno de recebimento\" de mesmo valor."
            if entry.recorded_in_finance
            else ""
        )
        dlg = ReasonDialog(
            "Estornar baixa",
            f"Estornar a baixa de {self._entry_text(entry)}? Ela deixa de contar no recebido, mas "
            f"continua no histórico.{cash}",
            with_receipt=True,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        watch = SaveWatch()
        try:
            self.ledger = self.sale_service.reverse_sale_payment(
                entry.id, reason=dlg.reason, receipt_reference=dlg.receipt
            )
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc, "Estorno não registrado"), str(exc))
            return
        except Exception:
            self.changed = report_failure(self, watch) or self.changed
            return
        self.changed = True
        self._populate()
        QMessageBox.information(self, "Estorno registrado", "A baixa foi estornada e o motivo ficou na auditoria.")

    def _compensate_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None or not entry.pending_duplicate_reversals or not can_review_payments():
            return
        count = entry.pending_duplicate_reversals
        total = format_currency(entry.amount * count)
        dlg = ReasonDialog(
            "Compensar estorno duplicado",
            f"A baixa de {self._entry_text(entry)} foi estornada em mais de uma estação, e o caixa recebeu "
            f"{count + 1} saídas \"Estorno de recebimento\". Lançar {format_count(count)} "
            f"{plural(count, 'entrada', 'entradas')} \"Compensação de estorno duplicado\", somando "
            f"{total}, para o caixa ficar com uma saída só?",
            with_receipt=False,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        watch = SaveWatch()
        try:
            self.ledger = self.sale_service.compensate_duplicate_reversal(entry.id, reason=dlg.reason)
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc, "Compensação não registrada"), str(exc))
            return
        except Exception:
            self.changed = report_failure(self, watch) or self.changed
            return
        self.changed = True
        self._populate()
        QMessageBox.information(
            self, "Compensação registrada", "A entrada foi lançada no caixa e o motivo ficou na auditoria."
        )

    def _choose_counterpart(self, entry: SalePaymentEntryDTO) -> str | None:
        """Outra baixa da conferência (Inc 216, revisão do PR #14).

        Com uma só candidata, é ela. Com várias, o gestor escolhe, vendo a estação de cada uma; antes
        a primeira por identificador era imposta e o par desejado não podia ser conferido.
        """
        if len(entry.duplicate_of) == 1:
            return entry.duplicate_of[0]
        by_id = {e.id: e for e in (self.ledger.entries if self.ledger else [])}
        options = [
            (f"{n}. {self._entry_text(by_id[oid])} — Estação {_station(by_id[oid].station)}" if oid in by_id else f"{n}. {oid}",
             oid)
            for n, oid in enumerate(entry.duplicate_of, start=1)
        ]
        text, ok = QInputDialog.getItem(
            self, "Conferir possível duplicidade", "Com qual baixa comparar?", [t for t, _ in options], 0, False
        )
        if not ok:
            return None
        return next(oid for t, oid in options if t == text)

    def _confirm_distinct_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None or not entry.duplicate_of or not can_review_payments():
            return
        other_id = self._choose_counterpart(entry)
        if other_id is None:
            return
        other = next((e for e in (self.ledger.entries if self.ledger else []) if e.id == other_id), None)
        other_text = self._entry_text(other) if other else "a outra baixa"
        dlg = ReasonDialog(
            "Conferir possível duplicidade",
            f"Confirmar que {self._entry_text(entry)} e {other_text} são pagamentos diferentes? "
            "As duas continuam contando no recebido.",
            with_receipt=False,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        watch = SaveWatch()
        try:
            self.ledger = self.sale_service.confirm_distinct_payments(entry.id, other_id, reason=dlg.reason)
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc, "Conferência não registrada"), str(exc))
            return
        except Exception:
            self.changed = report_failure(self, watch) or self.changed
            return
        self.changed = True
        self._populate()
