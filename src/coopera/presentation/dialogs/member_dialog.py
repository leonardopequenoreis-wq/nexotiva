# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo de cadastro e edição de cooperado."""

import logging
import unicodedata
from collections.abc import Callable, Sequence
from datetime import date

from PySide6.QtCore import QDate, QModelIndex, QSortFilterProxyModel, QStringListModel
from PySide6.QtWidgets import (
    QCheckBox,
    QCompleter,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from coopera.application.dtos import MemberCreateDTO, MemberDTO, MemberUpdateDTO
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.styles.palette import palette
from coopera.utils.validators import fold_search_text, validate_cpf

logger = logging.getLogger(__name__)


def _fold_community_text(value: str) -> str:
    """Remove acentos, aplica casefold e normaliza espaços para sugestão de comunidade."""
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.casefold().split())


class _AccentInsensitiveProxyModel(QSortFilterProxyModel):
    """Filtra sugestões ignorando acento e caixa sem alterar a grafia cadastrada."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._query = ""

    def set_query(self, text: str) -> None:
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self._query = _fold_community_text(text)
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self._query = _fold_community_text(text)
            self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:  # noqa: N802
        if not self._query:
            return True
        idx = self.sourceModel().index(source_row, 0, source_parent)
        return self._query in _fold_community_text(str(idx.data() or ""))


class MemberDialog(QDialog):
    """Modal para inclusão ou alteração de dados de cooperado."""

    def __init__(
        self,
        member: MemberDTO | None = None,
        parent=None,
        *,
        communities: Sequence[str] | None = None,
        namesakes: Callable[[str], Sequence[MemberDTO]] | None = None,
    ):
        super().__init__(parent)
        self.member = member
        self._namesakes = namesakes
        self._accepted_name = member.name if member else ""  # o nome que não precisa ser confirmado de novo
        self.setWindowTitle("Editar Cooperado" if member else "Novo Cooperado")
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(14)

        # Título
        header_lbl = QLabel("Ficha do Cooperado" if member else "Cadastrar Cooperado")
        header_lbl.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.primary_dark};")
        layout.addWidget(header_lbl)

        # Formulário
        form_layout = QFormLayout()
        form_layout.setSpacing(12)

        self.name_input = QLineEdit()
        self.name_input.setAccessibleName("Nome Completo do Cooperado")
        self.name_input.setPlaceholderText("Nome completo do cooperado *")
        self.name_input.textChanged.connect(self.name_input.setToolTip)

        self.code_input = QLineEdit()
        self.code_input.setAccessibleName("Identificador ou Código do Cooperado")
        self.code_input.setPlaceholderText("Ex: COOP-001 (opcional)")

        self.cpf_input = QLineEdit()
        self.cpf_input.setAccessibleName("CPF do Cooperado")
        self.cpf_input.setPlaceholderText("000.000.000-00 (opcional)")

        self.phone_input = QLineEdit()
        self.phone_input.setAccessibleName("Telefone ou WhatsApp do Cooperado")
        self.phone_input.setPlaceholderText("(00) 00000-0000 (opcional)")

        self.community_input = QLineEdit()
        self.community_input.setAccessibleName("Comunidade ou Localidade")
        self.community_input.setPlaceholderText("Ex: Comunidade Santa Maria, Lote 12")
        self._setup_community_completer(communities or ())

        self.address_input = QLineEdit()
        self.address_input.setAccessibleName("Endereço ou Referência de Acesso")
        self.address_input.setPlaceholderText("Endereço ou referência de acesso")

        # Pode ficar em branco: nem todo cooperado antigo tem a data de ingresso registrada.
        self.date_input = DateField(QDate.currentDate(), optional=True)
        self.date_input.setAccessibleName("Data de Ingresso")
        self.date_input.setToolTip("Se não souber a data de ingresso, deixe em branco.")

        self.active_check = QCheckBox("Cooperado Ativo")
        self.active_check.setAccessibleName("Cooperado Ativo")
        self.active_check.setChecked(True)

        self.notes_input = QTextEdit()
        self.notes_input.setAccessibleName("Observações do Cooperado")
        self.notes_input.setTabChangesFocus(True)
        self.notes_input.setPlaceholderText("Observações adicionais, culturas produtivas, etc.")
        self.notes_input.setMaximumHeight(80)

        form_layout.addRow("Nome Completo *:", self.name_input)
        form_layout.addRow("Identificador / Código:", self.code_input)
        form_layout.addRow("CPF:", self.cpf_input)
        form_layout.addRow("Telefone / WhatsApp:", self.phone_input)
        form_layout.addRow("Comunidade / Localidade:", self.community_input)
        form_layout.addRow("Endereço / Acesso:", self.address_input)
        form_layout.addRow("Data de Ingresso:", self.date_input)
        if member is not None:
            form_layout.addRow("Situação:", self.active_check)
        else:
            self.active_check.setVisible(False)
        form_layout.addRow("Observações:", self.notes_input)

        layout.addLayout(form_layout)

        # Se for edição, preenche campos existentes
        if member:
            self._fill_data(member)

        # Botões de Ação
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.setObjectName("secondaryBtn")
        self.cancel_btn.setAutoDefault(False)
        self.cancel_btn.setDefault(False)
        self.cancel_btn.clicked.connect(self.reject)

        self.save_btn = QPushButton("Salvar Cooperado")
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._on_save)

        btn_layout.addWidget(self.cancel_btn)
        btn_layout.addWidget(self.save_btn)

        make_dialog_scrollable(
            self,
            layout,
            btn_layout,
            preferred_width=520,
            min_width=380,
            min_height=300,
            body_margins=(24, 18, 24, 14),
            footer_margins=(24, 12, 24, 16),
        )

    def _setup_community_completer(self, communities: Sequence[str]) -> None:
        source_model = QStringListModel(list(communities), self)
        proxy_model = _AccentInsensitiveProxyModel(self)
        proxy_model.setSourceModel(source_model)

        completer = QCompleter(proxy_model, self)
        completer.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self.community_input.setCompleter(completer)
        self.community_input.textChanged.connect(proxy_model.set_query)
        self._community_proxy = proxy_model

    def _fill_data(self, m: MemberDTO) -> None:
        self.name_input.setText(m.name)
        if m.internal_code:
            self.code_input.setText(m.internal_code)
        if m.cpf:
            self.cpf_input.setText(m.formatted_cpf)
        if m.phone:
            self.phone_input.setText(m.formatted_phone)
        if m.community:
            self.community_input.setText(m.community)
        if m.address:
            self.address_input.setText(m.address)
        if m.admission_date:
            self.date_input.setDate(QDate(m.admission_date.year, m.admission_date.month, m.admission_date.day))
        else:
            self.date_input.set_blank()
        self.active_check.setChecked(m.is_active)
        if m.notes:
            self.notes_input.setPlainText(m.notes)

    def _on_save(self) -> None:
        name = self.name_input.text().strip()
        if not name:
            QMessageBox.warning(self, "Atenção", "O nome do cooperado é obrigatório.")
            self.name_input.setFocus()
            return

        cpf = self.cpf_input.text().strip()
        if cpf and not validate_cpf(cpf):
            QMessageBox.warning(
                self,
                "CPF Inválido",
                f"O CPF '{cpf}' informado não é válido.\n\n"
                "Confira se os 11 dígitos estão corretos ou deixe o campo em branco, pois o CPF é opcional.",
            )
            self.cpf_input.setFocus()
            return

        if not dates_are_valid(self, self.date_input):
            return

        if not self._confirm_namesake(name):
            return
        self.accept()

    def _confirm_namesake(self, name: str) -> bool:
        """Mostra quem já tem este nome; prosseguir é permitido, porque homônimos existem."""
        if self._namesakes is None or fold_search_text(name) == fold_search_text(self._accepted_name):
            return True
        try:
            found = list(self._namesakes(name))
        except Exception:
            logger.exception("Falha ao procurar cadastros com o mesmo nome")
            found = []  # é só um aviso: não impede o cadastro
        if not found:
            return True
        lines = "\n".join(f"• {m.label}{'' if m.is_active else ' (Inativo)'}" for m in found[:5])
        if len(found) > 5:
            lines += f"\n• e mais {len(found) - 5}"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Nome já cadastrado")
        box.setText(
            f"Já existe cadastro com o nome “{name}”:\n\n{lines}\n\n"
            "Se for a mesma pessoa, volte e use o cadastro que já existe. Se for outra, preencha a comunidade ou o "
            "código interno: é assim que as listas separam uma da outra."
        )
        go_on = box.addButton("É outra pessoa", QMessageBox.ButtonRole.AcceptRole)
        back = box.addButton("Voltar", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(back)
        box.setEscapeButton(back)
        box.exec()
        if box.clickedButton() is not go_on:
            self.name_input.setFocus()
            return False
        self._accepted_name = name
        return True

    def _admission_date(self) -> date | None:
        """Data de ingresso escrita, ou ``None`` quando o campo está em branco."""
        chosen = self.date_input.date()
        return chosen.toPython() if chosen.isValid() else None

    def get_create_dto(self) -> MemberCreateDTO:
        """Extrai DTO para criação."""
        return MemberCreateDTO(
            name=self.name_input.text().strip(),
            internal_code=self.code_input.text().strip() or None,
            cpf=self.cpf_input.text().strip() or None,
            phone=self.phone_input.text().strip() or None,
            community=self.community_input.text().strip() or None,
            address=self.address_input.text().strip() or None,
            admission_date=self._admission_date(),
            notes=self.notes_input.toPlainText().strip() or None,
        )

    def get_update_dto(self) -> MemberUpdateDTO:
        """Extrai DTO para atualização."""
        if not self.member:
            raise ValueError("Membro não definido para atualização.")
        return MemberUpdateDTO(
            id=self.member.id,
            name=self.name_input.text().strip(),
            internal_code=self.code_input.text().strip() or None,
            cpf=self.cpf_input.text().strip() or None,
            phone=self.phone_input.text().strip() or None,
            community=self.community_input.text().strip() or None,
            address=self.address_input.text().strip() or None,
            admission_date=self._admission_date(),
            notes=self.notes_input.toPlainText().strip() or None,
            is_active=self.active_check.isChecked(),
        )
