# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ligar a proteção das cópias de segurança ou trocar a frase-senha (decisões B2, B3 e B5).

Três passos: entender o risco de perder a folha, passar a frase para o papel e digitá-la de volta a
partir do papel. A proteção só liga no fim, com a frase redigitada abrindo uma cópia de teste.
"""

from __future__ import annotations

import logging
from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from coopera.application.backup_encryption_service import BackupEncryptionService, PendingProtection
from coopera.domain.exceptions import CooperaDomainError
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.recovery_sheet import (
    build_recovery_sheet,
    has_printer,
    print_recovery_sheet,
)
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.components.screen_feedback import file_reason
from coopera.presentation.styles.palette import palette

logger = logging.getLogger(__name__)

_UNEXPECTED = "Algo inesperado impediu a mudança. A proteção das cópias não foi alterada. Tente de novo."


def notice_box(name: str, text: str, *, danger: bool = False) -> tuple[QFrame, QLabel]:
    """Caixa de aviso no padrão dos outros diálogos."""
    background, border, color = (
        ("#FEF2F2", "#DC2626", "#991B1B") if danger else (palette.warning_bg, palette.warning_amber, "#78350F")
    )
    box = QFrame()
    box.setObjectName(name)
    box.setStyleSheet(
        f"QFrame#{name} {{ background-color: {background}; border-left: 4px solid {border}; "
        "border-radius: 6px; padding: 10px; }"
    )
    inner = QVBoxLayout(box)
    inner.setContentsMargins(8, 6, 8, 6)
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setWordWrap(True)
    label.setStyleSheet(f"font-size: 13px; color: {color}; background: transparent; border: none;")
    inner.addWidget(label)
    return box, label


def body_label(text: str) -> QLabel:
    """Parágrafo do diálogo."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setWordWrap(True)
    label.setStyleSheet(f"font-size: 13px; color: {palette.text_primary}; background: transparent;")
    return label


def phrase_input(accessible_name: str) -> QLineEdit:
    """Campo da frase-senha. Fica visível: a pessoa copia de um papel e precisa conferir."""
    field = QLineEdit()
    field.setAccessibleName(accessible_name)
    field.setPlaceholderText("Digite as 7 palavras da folha, com um espaço entre elas")
    field.setMaxLength(256)
    field.setStyleSheet(
        f"QLineEdit {{ border: 1px solid {palette.border_control}; border-radius: 6px; padding: 9px 10px; "
        f"font-size: 15px; background-color: {palette.bg_card}; color: {palette.text_primary}; }}"
        f"QLineEdit:focus {{ border: 2px solid {palette.border_focus}; }}"
    )
    return field


class BackupProtectionDialog(QDialog):
    """Assistente de três passos para proteger as cópias de segurança."""

    def __init__(
        self,
        encryption: BackupEncryptionService,
        cooperative_name: str,
        parent: QWidget | None = None,
        *,
        changing: bool = False,
    ) -> None:
        super().__init__(parent)
        self._encryption = encryption
        self._cooperative_name = cooperative_name
        self._pending: PendingProtection | None = None
        self.sheet_code: str | None = None

        title = "Trocar a Frase-senha das Cópias" if changing else "Proteger as Cópias de Segurança"
        self.setWindowTitle(title)
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(12)
        heading = QLabel(title)
        heading.setStyleSheet(
            f"font-size: 16px; font-weight: bold; color: {palette.primary_dark}; background: transparent;"
        )
        layout.addWidget(heading)
        self.step_label = QLabel("")
        self.step_label.setStyleSheet(f"font-size: 12px; color: {palette.text_secondary}; background: transparent;")
        layout.addWidget(self.step_label)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_intro(changing))
        self.pages.addWidget(self._build_phrase())
        self.pages.addWidget(self._build_retype(changing))
        self.pages.setObjectName("protectionPages")
        self.pages.setStyleSheet(
            "QStackedWidget#protectionPages, QStackedWidget#protectionPages > QWidget { background: transparent; }"
        )
        layout.addWidget(self.pages, 1)

        buttons = QHBoxLayout()
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        buttons.addWidget(self.btn_cancel)
        buttons.addStretch()
        self.btn_back = QPushButton("Voltar")
        self.btn_back.setObjectName("secondaryBtn")
        self.btn_back.setAutoDefault(False)
        self.btn_back.clicked.connect(self._go_back)
        buttons.addWidget(self.btn_back)
        self.btn_next = QPushButton("")
        self.btn_next.setObjectName("primaryBtn")
        self.btn_next.setDefault(True)
        self.btn_next.clicked.connect(self._go_next)
        buttons.addWidget(self.btn_next)

        self.scroll_area = make_dialog_scrollable(
            self, layout, buttons, preferred_width=620, preferred_height=600, min_width=440, min_height=320,
        )
        self._changing = changing
        self._show_page(0)

    # ------------------------------------------------------------------ páginas
    def _build_intro(self, changing: bool) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(12)
        if changing:
            box.addWidget(body_label(
                "O programa vai sortear uma frase-senha nova e uma folha nova. Troque quando alguém que "
                "conhece a frase deixar a diretoria, ou se a folha sumir."
            ))
            old, _label = notice_box(
                "oldCopiesBox",
                "<b>A troca vale só para as cópias novas.</b> As que já existem continuam abrindo com a frase "
                "antiga. Depois da troca, faça uma cópia nova, recolha os pendrives antigos e guarde a folha "
                "antiga enquanto alguma cópia depender dela.",
            )
            box.addWidget(old)
        else:
            box.addWidget(body_label(
                "Hoje, quem encontrar o pendrive consegue ler CPF, contatos, produção e caixa da cooperativa. "
                "Com a proteção, a cópia só abre neste computador ou com uma <b>frase-senha de 7 palavras</b>, "
                "que o programa sorteia e você imprime."
            ))
            box.addWidget(body_label("As cópias que já existem não mudam: continuam sem proteção."))
        lost, _label = notice_box(
            "lostSheetBox",
            "<b>Se a folha se perder e este computador quebrar, ninguém recupera as cópias.</b> "
            "Nem quem fez o programa. Por isso são duas folhas, guardadas em lugares diferentes.",
            danger=True,
        )
        box.addWidget(lost)
        self.chk_understood = QCheckBox("Entendi: sem a folha e sem este computador, as cópias se perdem.")
        self.chk_understood.setStyleSheet(
            f"font-size: 13px; font-weight: bold; color: {palette.text_primary}; background: transparent;"
        )
        self.chk_understood.toggled.connect(self._update_buttons)
        box.addWidget(self.chk_understood)
        box.addStretch()
        return page

    def _build_phrase(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(12)
        self.lbl_sheet_code = body_label("")
        box.addWidget(self.lbl_sheet_code)

        words = QFrame()
        words.setObjectName("phraseBox")
        words.setStyleSheet(
            f"QFrame#phraseBox {{ background-color: {palette.primary_light}; "
            f"border: 1px solid {palette.primary}; border-radius: 8px; }}"
        )
        self._words_grid = QGridLayout(words)
        self._words_grid.setContentsMargins(18, 12, 18, 12)
        self._words_grid.setHorizontalSpacing(28)
        self._words_grid.setVerticalSpacing(6)
        self.phrase_box = words
        box.addWidget(words)

        self.btn_print = QPushButton("Imprimir as Duas Folhas...")
        self.btn_print.setObjectName("secondaryBtn")
        self.btn_print.setAutoDefault(False)
        self.btn_print.setAccessibleName("Imprimir as duas vias da folha de recuperação")
        self.btn_print.clicked.connect(self._print_sheet)
        box.addWidget(self.btn_print)
        box.addWidget(body_label(
            "Sem impressora, copie à mão em <b>duas</b> folhas: o código da folha e as 7 palavras, na ordem. "
            "Não fotografe, não mande por mensagem e não salve num arquivo."
        ))
        self.chk_on_paper = QCheckBox("As duas folhas estão no papel e eu conferi as palavras.")
        self.chk_on_paper.setStyleSheet(
            f"font-size: 13px; font-weight: bold; color: {palette.text_primary}; background: transparent;"
        )
        self.chk_on_paper.toggled.connect(self._update_buttons)
        box.addWidget(self.chk_on_paper)
        box.addStretch()
        return page

    def _build_retype(self, changing: bool) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(12)
        self.lbl_retype = body_label("")
        box.addWidget(self.lbl_retype)
        self.input_phrase = phrase_input("Frase-senha digitada a partir da folha")
        self.input_phrase.textChanged.connect(self._on_typed)
        box.addWidget(self.input_phrase)
        self.lbl_error = QLabel("")
        self.lbl_error.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setStyleSheet(
            f"font-size: 13px; font-weight: bold; color: {palette.expense_red}; background: transparent;"
        )
        self.lbl_error.setVisible(False)
        box.addWidget(self.lbl_error)
        box.addWidget(body_label("Maiúsculas, acentos e espaços a mais não fazem diferença."))
        box.addStretch()
        return page

    # ------------------------------------------------------------------ navegação
    def _show_page(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        titles = ("Entenda antes de começar", "Passe a frase-senha para o papel", "Confira digitando a partir da folha")
        self.step_label.setText(f"Passo {index + 1} de 3 — {titles[index]}")
        final = "Trocar Frase-senha" if self._changing else "Ligar Proteção"
        self.btn_next.setText(("Sortear Frase-senha", "Continuar", final)[index])
        self.btn_back.setVisible(index == 2)
        self.scroll_area.verticalScrollBar().setValue(0)
        self._update_buttons()

    def _update_buttons(self, *_args) -> None:
        index = self.pages.currentIndex()
        ready, reason = (
            (self.chk_understood.isChecked(), "Marque que entendeu o risco de perder a folha."),
            (self.chk_on_paper.isChecked(), "Passe a frase para as duas folhas e marque que conferiu."),
            (bool(self.input_phrase.text().strip()), "Digite a frase-senha que está na folha."),
        )[index]
        set_action_state(self.btn_next, ready, reason=reason)

    def _go_back(self) -> None:
        self.input_phrase.clear()
        self._show_page(1)

    def _go_next(self) -> None:
        index = self.pages.currentIndex()
        if index == 0:
            self._draw_phrase()
        elif index == 1:
            assert self._pending is not None  # noqa: S101 - a página 2 só abre com a frase sorteada
            self.lbl_retype.setText(
                f"Pegue uma das folhas de código <b>{self._pending.sheet_code}</b> e digite as 7 palavras. "
                "Isso prova que a folha está certa antes de as cópias dependerem dela."
            )
            self._show_page(2)
            self.input_phrase.setFocus()
        else:
            self._finish()

    def _draw_phrase(self) -> None:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._pending = self._encryption.prepare()
        except (CooperaDomainError, OSError) as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Proteção Não Alterada", file_reason(exc, "A proteção não foi alterada. Tente de novo."))
            return
        except Exception:
            QApplication.restoreOverrideCursor()
            logger.exception("Falha ao sortear a frase-senha das cópias de segurança")
            QMessageBox.critical(self, "Proteção Não Alterada", _UNEXPECTED)
            return
        QApplication.restoreOverrideCursor()
        self.lbl_sheet_code.setText(f"Código da folha: <b>{self._pending.sheet_code}</b>")
        self._clear_words()
        words = self._pending.phrase.split()
        rows = (len(words) + 1) // 2
        for i, word in enumerate(words):
            label = QLabel(f"{i + 1}.  {word}")
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setStyleSheet(
                f"font-size: 18px; font-weight: bold; color: {palette.primary_dark}; background: transparent;"
            )
            self._words_grid.addWidget(label, i % rows, i // rows)
        self.phrase_box.setAccessibleName("Frase-senha: " + ", ".join(words))
        self._show_page(1)

    def _clear_words(self) -> None:
        while (item := self._words_grid.takeAt(0)) is not None:
            if (widget := item.widget()) is not None:
                widget.deleteLater()

    def _print_sheet(self) -> None:
        if self._pending is None:
            return
        if not has_printer():
            QMessageBox.information(
                self, "Nenhuma Impressora",
                "Este computador não tem impressora instalada. Copie à mão, em duas folhas, o código e as 7 palavras.",
            )
            return
        sheet = build_recovery_sheet(
            self._pending.phrase, self._pending.sheet_code, self._cooperative_name, date.today()
        )
        if print_recovery_sheet(sheet, self):
            QMessageBox.information(
                self, "Folhas Enviadas",
                "As duas folhas foram enviadas à impressora. Confira se saíram legíveis antes de continuar.",
            )

    def _on_typed(self) -> None:
        self.lbl_error.setVisible(False)
        self._update_buttons()

    def _show_error(self, text: str) -> None:
        self.lbl_error.setText(text)
        self.lbl_error.setVisible(True)
        self.input_phrase.setFocus()

    def _finish(self) -> None:
        if self._pending is None or not self.input_phrase.text().strip():
            return
        typed = self.input_phrase.text()
        problem = self._encryption.typing_problem(typed)
        if problem:
            self._show_error(problem)
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            status = self._encryption.confirm(self._pending, typed)
        except (CooperaDomainError, OSError) as exc:
            QApplication.restoreOverrideCursor()
            self._show_error(file_reason(exc, "A proteção não foi alterada. Tente de novo."))
            return
        except Exception:
            QApplication.restoreOverrideCursor()
            logger.exception("Falha ao ligar a proteção das cópias de segurança")
            self._show_error(_UNEXPECTED)
            return
        QApplication.restoreOverrideCursor()
        self.sheet_code = status.sheet_code
        self.accept()

    def done(self, result: int) -> None:
        """Ao fechar, a frase sai da tela e da memória do diálogo."""
        self._pending = None
        self._clear_words()
        self.phrase_box.setAccessibleName("")
        self.input_phrase.clear()
        super().done(result)
