# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Painel de Autorizações Comerciais de Custódia (I3 — §5.3 / CND02)."""

from __future__ import annotations

from collections import Counter
from datetime import date
from uuid import uuid4

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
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
    QWidget,
)

from coopera.application import code_labels
from coopera.application.custody_authorization_service import CustodyAuthorizationService
from coopera.application.dtos import (
    CustodyAuthorizationCreateDTO,
    CustodyAuthorizationDTO,
    MemberDTO,
    PriceFixationCreateDTO,
    ProductDTO,
    ReleaseElsewhereDTO,
)
from coopera.application.member_service import MemberService
from coopera.application.price_fixation_service import PriceFixationService
from coopera.application.product_service import ProductService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import CustodyAuthorizationStatus, Permission, PriceFixationStatus
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.correction import in_lines
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import (
    keep_rows_visible,
    make_dialog_scrollable,
)
from coopera.presentation.components.screen_feedback import plain_reason, report_failure
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import (
    format_currency,
    format_member_display,
    format_quantity,
    plural,
)
from coopera.utils.validators import parse_decimal, parse_quantity


class CustodyAuthorizationDialog(QDialog):
    """Diálogo para autorizar liberação comercial de saldo em custódia."""

    def __init__(
        self,
        custody_service: CustodyAuthorizationService,
        members: list[MemberDTO],
        products: list[ProductDTO],
        parent=None,
    ):
        super().__init__(parent)
        self.custody_service = custody_service
        self.members = members
        self.products = products
        self.created_authorization: CustodyAuthorizationDTO | None = None
        self.setWindowTitle("Autorizar Liberação de Custódia")
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        hint = QLabel(
            # U4 (Inc 222): texto em linguagem do dia a dia, no lugar de "saldo físico total invariante".
            "Passa parte do produto guardado em nome do cooperado (custódia) para o estoque da "
            "cooperativa, que pode ser vendido. O total no armazém não muda, e a liberação fica "
            "registrada com o documento informado. Se a quantidade passar do que está em custódia, "
            "o sistema avisa quanto há disponível."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)

        self.member_combo = QComboBox()
        self.member_combo.setAccessibleName("Cooperado titular da custódia")
        for m in self.members:
            self.member_combo.addItem(format_member_display(m.name, m.internal_code), m.id)
        form.addRow("Cooperado*:", self.member_combo)

        self.product_combo = QComboBox()
        self.product_combo.setAccessibleName("Produto em custódia a liberar")
        for p in self.products:
            self.product_combo.addItem(f"{p.name} ({p.default_unit})", p)
        form.addRow("Produto*:", self.product_combo)

        self.qty_input = QLineEdit()
        self.qty_input.setAccessibleName("Quantidade a liberar da custódia")
        self.qty_input.setPlaceholderText("Ex.: 50,000")
        form.addRow("Quantidade*:", self.qty_input)

        self.date_edit = DateField(QDate.currentDate())
        self.date_edit.setAccessibleName("Data da autorização comercial")
        form.addRow("Data*:", self.date_edit)

        self.doc_input = QLineEdit()
        self.doc_input.setAccessibleName("Documento de referência da autorização")
        self.doc_input.setPlaceholderText("Ex.: Termo de Autorização nº 05/2026")
        form.addRow("Documento Ref.*:", self.doc_input)

        self.notes_input = QLineEdit()
        self.notes_input.setAccessibleName("Observações da autorização de custódia")
        self.notes_input.setPlaceholderText("Observações opcionais...")
        form.addRow("Observações:", self.notes_input)

        layout.addLayout(form)

        btn_bar = QHBoxLayout()
        btn_bar.addStretch(1)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.clicked.connect(self.reject)
        btn_bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Autorizar Liberação")

        self.btn_save.setAutoDefault(False)
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.clicked.connect(self._on_save)
        btn_bar.addWidget(self.btn_save)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            btn_bar,
            preferred_width=480,
            min_width=380,
            min_height=280,
            body_margins=(16, 16, 16, 12),
            footer_margins=(16, 10, 16, 14),
        )

    def _on_save(self) -> None:
        member_id = self.member_combo.currentData()
        prod = self.product_combo.currentData()
        if not member_id or not isinstance(prod, ProductDTO):
            QMessageBox.warning(self, "Dados Incompletos", "Selecione cooperado e produto válidos.")
            return
        if not dates_are_valid(self, self.date_edit):
            return
        watch = SaveWatch()
        try:
            qty = parse_quantity(self.qty_input.text().strip())
            qd = self.date_edit.date()
            dto = CustodyAuthorizationCreateDTO(
                command_id=f"ui-cauth-{uuid4()}",
                member_id=member_id,
                product_id=prod.id,
                quantity=qty,
                unit=prod.default_unit,
                authorization_date=date(qd.year(), qd.month(), qd.day()),
                document_reference=self.doc_input.text().strip(),
                notes=self.notes_input.text().strip() or None,
            )
            self.created_authorization = self.custody_service.authorize_release(dto)
            self.accept()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except ValueError as exc:
            QMessageBox.warning(self, "Confira a quantidade", str(exc))
            self.qty_input.setFocus()
        except Exception:
            if report_failure(self, watch):
                self.accept()


class CustodyAuthorizationsPanel(QWidget):
    """Aba de Autorizações Comerciais de Custódia no módulo de Estoque."""

    def __init__(
        self,
        custody_service: CustodyAuthorizationService,
        member_service: MemberService,
        product_service: ProductService,
        on_stock_changed=None,
        parent=None,
        *,
        price_fixation_service: PriceFixationService | None = None,
    ):
        super().__init__(parent)
        self.custody_service = custody_service
        self.member_service = member_service
        self.product_service = product_service
        self.price_fixation_service = price_fixation_service
        self._on_stock_changed = on_stock_changed
        self.current_rows: list[CustodyAuthorizationDTO | ReleaseElsewhereDTO] = []
        self._principal: str | None = None  # nome da Sede, quando esta estação é um posto
        self._own_prices = 0  # fixados neste posto antes de 25/12/2026, que a Sede não vê
        self._member_labels: dict[str, str] = {}
        self._namesake_labels: dict[str, str] = {}  # com CPF escondido ou comunidade, para separar nomes iguais
        self._product_labels: dict[str, str] = {}
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        action_bar = WrappingBar()
        action_bar.setSpacing(8)

        self.btn_new_auth = QPushButton("+ Autorizar Liberação")
        self.btn_new_auth.setObjectName("primaryBtn")
        self.btn_new_auth.setAccessibleName("Autorizar liberação de estoque em custódia")
        self.btn_new_auth.clicked.connect(self.open_new_dialog)
        action_bar.addWidget(self.btn_new_auth)

        self.btn_revoke = QPushButton("Revogar Autorização")
        self.btn_revoke.setObjectName("dangerBtn")
        self.btn_revoke.setAccessibleName("Revogar autorização comercial selecionada")
        self.btn_revoke.setEnabled(False)
        self.btn_revoke.clicked.connect(self.revoke_selected)
        action_bar.addWidget(self.btn_revoke)

        self.btn_fix_price = QPushButton("Fixar Preço", self)
        self.btn_fix_price.setObjectName("secondaryBtn")
        self.btn_fix_price.setAccessibleName("Registrar fixação posterior de preço da autorização")
        self.btn_fix_price.setEnabled(False)
        self.btn_fix_price.setVisible(self.price_fixation_service is not None)
        self.btn_fix_price.clicked.connect(self._fix_price_selected)
        action_bar.addWidget(self.btn_fix_price)

        action_bar.addStretch(1)

        self.btn_refresh = QPushButton("Atualizar")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh)
        action_bar.addWidget(self.btn_refresh)
        layout.addLayout(action_bar)

        self.table = QTableWidget(0, 6)
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de autorizações comerciais de custódia")
        self.table.setHorizontalHeaderLabels([
            "Data",
            "Cooperado",
            "Produto",
            "Quantidade",
            "Documento Ref.",
            "Situação",
        ])
        configure_responsive_table(
            self.table,
            {0: 94, 1: 170, 2: 155, 3: 112, 4: 185, 5: 94},
            fit_content_cols=(0, 3, 5),
            stretch_col=4,
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_actions)
        keep_rows_visible(self.table, 4)
        layout.addWidget(self.table, 1)

        self.status_bar = QLabel("Nenhuma autorização carregada.")
        self.status_bar.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.status_bar)

    def _can_write(self) -> bool:
        return SessionContext.has_permission(Permission.INVENTORY_WRITE) and SessionContext.has_permission(
            Permission.SALES_WRITE
        )

    def _selected_auth(self) -> CustodyAuthorizationDTO | ReleaseElsewhereDTO | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        it = self.table.item(row, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def _update_actions(self) -> None:
        can_w = self._can_write()
        no_profile = "Seu perfil de acesso não permite alterar autorizações de custódia."
        set_action_state(self.btn_new_auth, can_w, no_profile)

        sel = self._selected_auth()
        if not can_w:
            revoke_reason = no_profile
            fix_reason = no_profile
        elif sel is None:
            revoke_reason = "Selecione uma autorização na tabela para revogar."
            fix_reason = "Selecione uma autorização na tabela para fixar o preço."
        elif isinstance(sel, ReleaseElsewhereDTO):
            revoke_reason = "Esta liberação foi feita em outra estação e só pode ser revogada nela."
            fix_reason = ""
        elif sel.status != CustodyAuthorizationStatus.ACTIVE:
            revoke_reason = "Somente autorizações ativas podem ser revogadas."
            fix_reason = "Somente autorizações ativas permitem fixação posterior de preço."
        else:
            revoke_reason = ""
            fix_reason = "" if self.price_fixation_service is not None else "Serviço de fixação indisponível."
        if can_w and self._principal is not None:
            fix_reason = f"O preço é fixado em «{self._principal}», a estação principal."
        set_action_state(self.btn_revoke, not revoke_reason, revoke_reason)
        set_action_state(self.btn_fix_price, not fix_reason, fix_reason)

    def _fix_price_selected(self) -> None:
        sel = self._selected_auth()
        if sel is None or self.price_fixation_service is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Fixação Posterior de Preço")
        dlg.resize(400, 220)
        form = QFormLayout(dlg)
        elsewhere = isinstance(sel, ReleaseElsewhereDTO)
        ed_member = QComboBox()
        ed_member.setAccessibleName("Cooperado dono do produto")
        if elsewhere:
            form.addRow(QLabel(in_lines(
                "Esta liberação foi feita em outra estação. Os laudos de qualidade e os preços registrados lá não "
                "aparecem aqui. Confirme com ela que o produto não foi reprovado e ainda não tem preço.", 60)))
            # O nome escrito na liberação pode ser de mais de um cooperado, ou de ninguém depois de uma troca de nome.
            for member_id in sel.member_ids or self._member_labels:
                ed_member.addItem(self._namesake_labels.get(member_id, member_id), member_id)
            if ed_member.count() == 1:
                form.addRow("Cooperado:", QLabel(self._member_labels.get(ed_member.currentData(), sel.owner_name)))
            else:
                ed_member.insertItem(0, "Escolha o cooperado", None)
                ed_member.setCurrentIndex(0)
                form.addRow(QLabel(in_lines(
                    f"O nome escrito nela, «{sel.owner_name}», não identifica um só cooperado. Confira com a outra "
                    "estação antes de escolher.", 60)))
                form.addRow("Cooperado:", ed_member)
        ed_qty = QLineEdit(str(sel.quantity).replace(".", ","))
        form.addRow(f"Quantidade a fixar ({sel.unit}):", ed_qty)
        ed_qty.setAccessibleName("Quantidade a fixar")
        ed_price = QLineEdit()
        ed_price.setAccessibleName("Preço unitário fixado")
        ed_price.setPlaceholderText("Ex.: 32,50")
        form.addRow("Preço unitário fixado (R$):", ed_price)
        ed_ref = QLineEdit(sel.document_reference or "")
        ed_ref.setAccessibleName("Documento ou referência da fixação")
        form.addRow("Documento / Ref.:", ed_ref)
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.rejected.connect(dlg.reject)
        form.addRow(btns)
        command_id = str(uuid4())  # o mesmo em toda tentativa: repetir não fixa duas vezes

        def _save() -> None:
            """Grava antes de fechar; toda recusa é explicada e mantém o que foi digitado (A6)."""
            member_id = ed_member.currentData() if elsewhere else sel.member_id
            if member_id is None:
                QMessageBox.warning(dlg, "Escolha o cooperado", "Escolha de quem é o produto liberado.")
                ed_member.setFocus()
                return
            who = ed_member.currentText()
            if elsewhere and sum(ed_member.itemText(n) == who for n in range(ed_member.count())) > 1:
                QMessageBox.warning(
                    dlg, "Cadastros iguais",
                    f"Há mais de um cadastro «{who}», e não dá para saber qual é qual.\n\nPreencha o código interno deles em "
                    "Cooperados e tente de novo.",
                )
                return
            field = ed_qty
            try:
                quantity = parse_quantity(ed_qty.text())
                field = ed_price
                price = parse_decimal(ed_price.text())
            except ValueError as exc:
                QMessageBox.warning(dlg, "Confira os números", f"{field.accessibleName()}: {exc}")
                field.setFocus()
                field.selectAll()
                return
            if elsewhere and len(sel.member_ids) != 1 and QMessageBox.question(
                dlg, "Confirme o cooperado",
                f"O pagamento será para «{who}», e a liberação sai da custódia dele.\n\nVocê confirmou com a outra "
                "estação que o produto é desta pessoa?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
            watch = SaveWatch()
            try:
                fix = self.price_fixation_service.create_fixation(
                    PriceFixationCreateDTO(
                        command_id=command_id,
                        member_id=member_id,
                        product_id=sel.product_id,
                        custody_authorization_id=sel.id,
                        receiving_id=None if elsewhere else sel.receiving_id,
                        fixation_date=date.today(),
                        fixed_quantity=quantity,
                        unit=sel.unit,
                        unit_price=price,
                        reference_document=ed_ref.text(),
                        create_payable_title=True,
                    )
                )
            except CooperaDomainError as exc:
                QMessageBox.warning(dlg, domain_error_title(exc), str(exc))
                return
            except Exception:
                if report_failure(dlg, watch):
                    dlg.accept()  # gravado: só o aviso depois dele falhou
                return
            dlg.accept()
            QMessageBox.information(
                self,
                "Preço Fixado",
                f"Fixação registrada com valor bruto de {format_currency(fix.gross_amount)} "
                "e título a pagar gerado no módulo Financeiro.",
            )

        btns.accepted.connect(_save)
        dlg.exec()

    def _clear_data(self, status_text: str = "Nenhuma autorização carregada.") -> None:
        self.current_rows = []
        self._principal = None
        self._member_labels = {}
        self._namesake_labels = {}
        self._product_labels = {}
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.status_bar.setText(status_text)
        self._update_actions()

    def reset_session(self) -> None:
        """Limpa tabela e caches de autorizações ao encerrar ou trocar sessão."""
        self._clear_data("Nenhuma autorização carregada.")

    def refresh(self) -> None:
        if not SessionContext.has_any_permission(Permission.INVENTORY_READ, Permission.SALES_READ):
            self._clear_data("Seu perfil de acesso não permite consultar autorizações de custódia.")
            return
        try:
            members = self.member_service.list_members(include_inactive=True)
            names = Counter(m.name.strip().casefold() for m in members)
            self._member_labels = {
                m.id: format_member_display(
                    m.name, m.internal_code, m.cpf, m.community, is_homonym=names[m.name.strip().casefold()] > 1
                )
                for m in members
            }
            self._namesake_labels = {
                m.id: format_member_display(m.name, m.internal_code, m.cpf, m.community, is_homonym=True)
                for m in members
            }
            self._product_labels = {
                p.id: p.name for p in self.product_service.list_products(include_inactive=True)
            }
            service = self.price_fixation_service
            self._principal = service.fixed_only_at() if service is not None else None
            self._own_prices = (
                len(service.list_fixations(status=PriceFixationStatus.CONFIRMED.value)) if self._principal else 0
            )
            # Só onde o preço é fixado: no posto, o que a Sede liberou não abre nenhuma ação.
            elsewhere = self.custody_service.list_releases_elsewhere() if service and self._principal is None else []
            self.current_rows = sorted(
                [*self.custody_service.list_authorizations(), *elsewhere],
                key=lambda row: row.authorization_date, reverse=True,
            )
        except Exception as exc:  # o motivo da regra aparece; falha técnica vai para o log (R40)
            self._clear_data(
                plain_reason(exc, "Não foi possível carregar as autorizações de custódia no momento.")
            )
            return

        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(self.current_rows))
            for row, a in enumerate(self.current_rows):
                d_it = QTableWidgetItem(a.authorization_date.strftime("%d/%m/%Y"))
                d_it.setData(Qt.ItemDataRole.UserRole, a)
                elsewhere = isinstance(a, ReleaseElsewhereDTO)
                if not elsewhere:
                    who = self._member_labels.get(a.member_id, a.member_id)
                elif len(a.member_ids) == 1:
                    who = self._member_labels.get(a.member_ids[0], a.owner_name)
                else:
                    who = f"{a.owner_name} (a confirmar)"
                m_it = QTableWidgetItem(who)
                p_it = QTableWidgetItem(self._product_labels.get(a.product_id, a.product_id))
                q_it = QTableWidgetItem(format_quantity(a.quantity, a.unit))
                q_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                doc_it = QTableWidgetItem(a.document_reference)
                st_it = QTableWidgetItem(
                    "Outra estação" if elsewhere
                    else code_labels.label(code_labels.CUSTODY_AUTHORIZATION_STATUS_LABELS, a.status)
                )
                if elsewhere:
                    st_it.setToolTip("Liberação ativa, registrada em outra estação.")
                st_it.setForeground(
                    QColor(
                        palette.income_green
                        if elsewhere or a.status == CustodyAuthorizationStatus.ACTIVE
                        else palette.text_muted
                    )
                )
                self.table.setItem(row, 0, d_it)
                self.table.setItem(row, 1, m_it)
                self.table.setItem(row, 2, p_it)
                self.table.setItem(row, 3, q_it)
                self.table.setItem(row, 4, doc_it)
                self.table.setItem(row, 5, st_it)
        finally:
            self.table.setUpdatesEnabled(True)
            finalize_table_display(self.table)

        n = len(self.current_rows)
        text = f"{n} {plural(n, 'autorização registrada', 'autorizações registradas')}."
        away = sum(isinstance(a, ReleaseElsewhereDTO) for a in self.current_rows)
        if away:
            text += f" {away} {plural(away, 'foi feita', 'foram feitas')} em outra estação."
        if self._principal is not None:
            text += f" O preço é fixado em «{self._principal}», a estação principal."
            if self._own_prices:
                text += (
                    f" {self._own_prices} {plural(self._own_prices, 'preço fixado aqui não aparece', 'preços fixados aqui não aparecem')} "
                    "lá: avise antes que seja fixado de novo."
                )
        self.status_bar.setText(text)
        self._update_actions()

    def open_new_dialog(self) -> None:
        if not self._can_write():
            return
        members = self.member_service.list_members(include_inactive=False)
        products = self.product_service.list_products(include_inactive=False)
        if not members or not products:
            QMessageBox.information(
                self,
                "Cadastros Necessários",
                "Cadastre cooperados e produtos ativos antes de autorizar custódia.",
            )
            return
        dlg = CustodyAuthorizationDialog(self.custody_service, members, products, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
            if callable(self._on_stock_changed):
                self._on_stock_changed()

    def revoke_selected(self) -> None:
        sel = self._selected_auth()
        if sel is None or not self._can_write():
            return
        reason, ok = QInputDialog.getText(
            self,
            "Revogar Autorização de Custódia",
            in_lines((
                f"Esta estação não vê os preços fixados em «{self._principal}». Antes de revogar, confira lá se este "
                "produto já tem preço.\n\n" if self._principal is not None else ""
            ) + "Informe o motivo da revogação:"),
        )
        if not ok or not reason.strip():
            return
        watch = SaveWatch()
        try:
            self.custody_service.revoke_authorization(sel.id, reason=reason.strip())
            self.refresh()
            if callable(self._on_stock_changed):
                self._on_stock_changed()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
        except Exception:
            report_failure(self, watch)
