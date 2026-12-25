# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo modal de configuração dos dados institucionais da cooperativa (PySide6)."""

from __future__ import annotations

import logging
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from coopera.application.cooperative_profile_service import CooperativeProfileService
from coopera.application.cooperative_service import (
    VALID_BRAZILIAN_UFS,
    CooperativeDTO,
    CooperativeService,
    CooperativeUpdateDTO,
)
from coopera.application.dtos import CooperativeFeatureProfileDTO
from coopera.application.save_watch import SaveWatch
from coopera.domain.exceptions import CooperaDomainError, StaleRecordError
from coopera.presentation.components.action_state import guard_consult_mode
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.components.screen_feedback import NOT_SAVED, plain_reason, report_failure
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_count, plural

logger = logging.getLogger(__name__)


class CooperativeSettingsDialog(QDialog):
    """Permite que administradores personalizem nome, CNPJ, cidade/UF e contatos da cooperativa."""

    def __init__(
        self,
        cooperative_service: CooperativeService,
        parent: QWidget | None = None,
        *,
        profile_service: CooperativeProfileService | None = None,
    ):
        super().__init__(parent)
        self.cooperative_service = cooperative_service
        self.profile_service = profile_service
        self.saved_cooperative: CooperativeDTO | None = None
        self.outdated = False  # os dados mudaram enquanto a janela estava aberta
        self._shown_version: int | None = None
        self._shown_data: CooperativeUpdateDTO | None = None
        self._shown_profile = CooperativeFeatureProfileDTO()

        self.setWindowTitle("Dados Institucionais da Cooperativa")
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")
        self._init_ui()
        guard_consult_mode(self.btn_save, *([self.btn_apply_template] if self.profile_service is not None else []))
        self._load_current_data()

    def _init_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        title = QLabel("Configuração da Cooperativa")
        title.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.primary_dark};")
        subtitle = QLabel(
            "Personalize os dados institucionais exibidos no sistema, relatórios PDF e manifestos de backup."
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet(f"font-size: 12px; color: {palette.text_secondary};")
        layout.addWidget(title)
        layout.addWidget(subtitle)

        form = QFormLayout()
        form.setSpacing(10)

        self.input_trade_name = QLineEdit()
        self.input_trade_name.setAccessibleName("Nome Fantasia da Cooperativa")
        self.input_trade_name.setPlaceholderText("Ex: Cooperativa Agroextrativista Vale Verde")
        form.addRow("Nome Fantasia *:", self.input_trade_name)

        self.input_legal_name = QLineEdit()
        self.input_legal_name.setAccessibleName("Razão Social da Cooperativa")
        self.input_legal_name.setPlaceholderText("Ex: Cooperativa de Produtores Rurais Ltda.")
        form.addRow("Razão Social:", self.input_legal_name)

        self.input_cnpj = QLineEdit()
        self.input_cnpj.setAccessibleName("CNPJ da Cooperativa")
        self.input_cnpj.setPlaceholderText("00.000.000/0001-00 (opcional)")
        form.addRow("CNPJ:", self.input_cnpj)

        loc_row = QHBoxLayout()
        self.input_city = QLineEdit()
        self.input_city.setAccessibleName("Município da Cooperativa")
        self.input_city.setPlaceholderText("Município")
        self.combo_state = QComboBox()
        self.combo_state.setAccessibleName("Unidade Federativa (UF)")
        self.combo_state.addItem("— UF —", "")
        for uf in sorted(VALID_BRAZILIAN_UFS):
            self.combo_state.addItem(uf, uf)
        self.combo_state.setFixedWidth(96)
        loc_row.addWidget(self.input_city, 1)
        loc_row.addWidget(self.combo_state)
        form.addRow("Cidade / UF:", loc_row)

        self.input_address = QLineEdit()
        self.input_address.setAccessibleName("Endereço da Cooperativa")
        self.input_address.setPlaceholderText("Endereço da sede ou entreposto")
        form.addRow("Endereço:", self.input_address)

        self.input_phone = QLineEdit()
        self.input_phone.setAccessibleName("Telefone da Cooperativa")
        self.input_phone.setPlaceholderText("(00) 90000-0000")
        form.addRow("Telefone:", self.input_phone)

        self.input_email = QLineEdit()
        self.input_email.setAccessibleName("E-mail da Cooperativa")
        self.input_email.setPlaceholderText("contato@cooperativa.org.br")
        form.addRow("E-mail:", self.input_email)

        self.input_notes = QTextEdit()
        self.input_notes.setAccessibleName("Observações Institucionais da Cooperativa")
        self.input_notes.setTabChangesFocus(True)
        self.input_notes.setMaximumHeight(72)
        self.input_notes.setPlaceholderText("Observações institucionais (opcional)")
        form.addRow("Observações:", self.input_notes)

        layout.addLayout(form)

        if self.profile_service is not None:
            prof_box = QGroupBox("Módulos e modelo de catálogo (opcional)")
            prof_v = QVBoxLayout(prof_box)
            prof_v.setSpacing(6)

            mod_row1 = QHBoxLayout()
            self.chk_mod_docs = QCheckBox("Documentos")
            self.chk_mod_recon = QCheckBox("Conciliação")
            self.chk_mod_contracts = QCheckBox("Contratos && Oferta")
            mod_row1.addWidget(self.chk_mod_docs)
            mod_row1.addWidget(self.chk_mod_recon)
            mod_row1.addWidget(self.chk_mod_contracts)
            prof_v.addLayout(mod_row1)

            mod_row2 = QHBoxLayout()
            self.chk_mod_logistics = QCheckBox("Coleta && Expedição")
            self.chk_mod_quality = QCheckBox("Qualidade")
            self.chk_mod_fixation = QCheckBox("Fixação de Preço")
            mod_row2.addWidget(self.chk_mod_logistics)
            mod_row2.addWidget(self.chk_mod_quality)
            mod_row2.addWidget(self.chk_mod_fixation)
            prof_v.addLayout(mod_row2)

            tpl_row = QHBoxLayout()
            self.combo_catalog_template = QComboBox()
            self.combo_catalog_template.setAccessibleName("Modelo opcional de catálogo por cadeia produtiva")
            for k, lbl, cnt in self.profile_service.list_catalog_templates():
                self.combo_catalog_template.addItem(f"{lbl} ({cnt} itens)", k)
            self.btn_apply_template = QPushButton("Aplicar modelo")
            self.btn_apply_template.setObjectName("secondaryBtn")
            self.btn_apply_template.setAutoDefault(False)
            self.btn_apply_template.clicked.connect(self._on_apply_template)
            tpl_row.addWidget(self.combo_catalog_template, 1)
            tpl_row.addWidget(self.btn_apply_template)
            prof_v.addLayout(tpl_row)

            layout.addWidget(prof_box)

        # Botões
        btn_row = QHBoxLayout()
        btn_row.addStretch()

        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Salvar Dados")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(True)
        self.btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(self.btn_save)

        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            btn_row,
            preferred_width=560,
            min_width=420,
            min_height=340,
            body_margins=(20, 16, 20, 14),
            footer_margins=(20, 10, 20, 14),
        )

    def _load_current_data(self) -> None:
        coop = self.cooperative_service.get_current()
        self._shown_version = coop.version
        self.input_trade_name.setText(coop.trade_name or "")
        self.input_legal_name.setText(coop.legal_name or "")
        self.input_cnpj.setText(coop.cnpj or "")
        self.input_city.setText(coop.city or "")
        idx = self.combo_state.findData((coop.state or "").upper())
        self.combo_state.setCurrentIndex(max(idx, 0))
        self.input_address.setText(coop.address or "")
        self.input_phone.setText(coop.phone or "")
        self.input_email.setText(coop.email or "")
        self.input_notes.setPlainText(coop.notes or "")
        self._shown_data = self._typed_data()
        if self.profile_service is not None:
            prof = self._shown_profile = self.profile_service.get_profile()
            self.chk_mod_docs.setChecked(prof.enable_documents)
            self.chk_mod_recon.setChecked(prof.enable_bank_reconciliation)
            self.chk_mod_contracts.setChecked(prof.enable_contracts_supply)
            self.chk_mod_logistics.setChecked(prof.enable_logistics)
            self.chk_mod_quality.setChecked(prof.enable_quality_inspection)
            self.chk_mod_fixation.setChecked(prof.enable_custody_fixation)

    def _on_apply_template(self) -> None:
        if self.profile_service is None:
            return
        key = self.combo_catalog_template.currentData()
        watch = SaveWatch()
        try:
            preview_fn = getattr(self.profile_service, "preview_catalog_template", None)
            if callable(preview_fn):
                label, to_create, existing = preview_fn(key)
            else:
                templates = {k: (lbl, cnt) for k, lbl, cnt in self.profile_service.list_catalog_templates()}
                label, to_create = templates.get(key, (self.combo_catalog_template.currentText(), 0))
                existing = 0

            if to_create == 0:
                QMessageBox.information(
                    self,
                    "Modelo de Catálogo",
                    f"Todos os {format_count(existing)} {plural(existing, 'produto', 'produtos')} do modelo '{label}' "
                    "já estão cadastrados na cooperativa.\n\n"
                    "Nenhum produto será acrescentado e os cadastros atuais permanecem sem alteração.",
                )
                return

            if existing > 0:
                confirm_text = (
                    f"Deseja aplicar o modelo '{label}'?\n\n"
                    f"Serão acrescentados {format_count(to_create)} {plural(to_create, 'produto novo', 'produtos novos')} "
                    "ao catálogo.\n"
                    f"{format_count(existing)} {plural(existing, 'produto já cadastrado', 'produtos já cadastrados')} "
                    f"com o mesmo nome (inclusive inativos) "
                    f"{plural(existing, 'será mantido', 'serão mantidos')} sem alteração e sem duplicar, "
                    "assim como os demais produtos da cooperativa."
                )
            else:
                confirm_text = (
                    f"Deseja aplicar o modelo '{label}'?\n\n"
                    f"Serão acrescentados {format_count(to_create)} {plural(to_create, 'produto novo', 'produtos novos')} "
                    "ao catálogo.\n"
                    "Os produtos já cadastrados na cooperativa não serão alterados nem apagados."
                )

            answer = QMessageBox.question(
                self,
                "Confirmar Modelo de Catálogo",
                confirm_text,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

            res = self.profile_service.apply_catalog_template(key)
            QMessageBox.information(
                self,
                "Modelo de Catálogo Aplicado",
                f"Modelo: {res.template_label}\n"
                f"Produtos criados: {res.created_count}\n"
                f"Já existentes (mantidos): {res.skipped_existing}",
            )
        except CooperaDomainError as exc:
            QMessageBox.warning(self, "Modelo de Catálogo", str(exc))
        except Exception:
            report_failure(self, watch)

    def _typed_data(self) -> CooperativeUpdateDTO:
        return CooperativeUpdateDTO(
            trade_name=self.input_trade_name.text(),
            legal_name=self.input_legal_name.text(),
            cnpj=self.input_cnpj.text(),
            address=self.input_address.text(),
            city=self.input_city.text(),
            state=str(self.combo_state.currentData() or ""),
            phone=self.input_phone.text(),
            email=self.input_email.text(),
            notes=self.input_notes.toPlainText(),
        )

    def _chosen_modules(self) -> CooperativeFeatureProfileDTO:
        return replace(
            self._shown_profile,
            enable_documents=self.chk_mod_docs.isChecked(),
            enable_bank_reconciliation=self.chk_mod_recon.isChecked(),
            enable_contracts_supply=self.chk_mod_contracts.isChecked(),
            enable_logistics=self.chk_mod_logistics.isChecked(),
            enable_quality_inspection=self.chk_mod_quality.isChecked(),
            enable_custody_fixation=self.chk_mod_fixation.isChecked(),
        )

    def save_changes(self) -> None:
        """Grava só o que a pessoa mudou: os dados, os módulos ou os dois.

        Regravar o que não mudou recusaria, sem motivo, quem está com a outra metade aberta.
        """
        typed = self._typed_data()
        if typed != self._shown_data:
            saved = self.cooperative_service.update_cooperative(typed, expected_version=self._shown_version)
            self.saved_cooperative = saved
            # Se os módulos falharem, salvar de novo parte daqui.
            self._shown_version, self._shown_data = saved.version, typed
        if self.profile_service is not None:
            chosen = self._chosen_modules()
            if chosen != self._shown_profile:
                self._shown_profile = self.profile_service.save_profile(
                    chosen, expected_version=self._shown_profile.version
                )

    def _on_save(self) -> None:
        watch = SaveWatch()
        try:
            self.save_changes()
            self.accept()
        except StaleRecordError:
            self._show_what_changed(partly_saved=watch.saved())
        except Exception as exc:
            if watch.saved():  # são duas gravações: os dados e, depois, os módulos
                QMessageBox.warning(
                    self,
                    "Gravado em parte",
                    "Os dados da cooperativa foram gravados, mas a escolha dos módulos não.\n\n"
                    f"{plain_reason(exc, 'Clique em salvar de novo.')}",
                )
                return
            QMessageBox.warning(
                self, "Validação", f"Não foi possível salvar os dados da cooperativa.\n\n{plain_reason(exc, NOT_SAVED)}"
            )

    def _show_what_changed(self, *, partly_saved: bool) -> None:
        """Outra pessoa gravou com esta janela aberta: diz o que valeu e mostra os dados de agora."""
        self.outdated = True
        since = "depois que esta janela foi aberta, talvez por outra pessoa"
        if partly_saved:
            message = f"Os dados da cooperativa foram gravados, mas a escolha dos módulos não: ela foi alterada {since}."
        else:
            message = f"Os dados da cooperativa foram alterados {since}. Nada foi gravado."
        try:
            self._load_current_data()
        except Exception:
            logger.exception("Falha ao reler os dados da cooperativa depois da recusa.")
            QMessageBox.warning(
                self, "Dados alterados", f"{message}\n\nNão foi possível ler os dados atuais. Abra a janela de novo para conferir."
            )
            self.reject()
            return
        QMessageBox.warning(
            self,
            "Dados alterados",
            f"{message}\n\nA janela mostra agora os dados atuais: confira e, se ainda for preciso, faça de novo.",
        )
