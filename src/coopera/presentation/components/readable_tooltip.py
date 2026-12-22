# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Balões de ajuda (tooltips) legíveis em qualquer tela (A2/B6, 7/12/2026).

O Qt pinta o balão com os estilos do widget que o abriu e dos pais dele. Como várias telas usam
estilos sem seletor (por exemplo ``background: transparent; color: ...``), o balão herdava essas
regras e saía com texto escuro sobre fundo preto. Em vez de reescrever o estilo de cada tela, um
filtro único na aplicação dá ao balão, sempre que ele aparece, um estilo próprio com as cores do
tema; o estilo próprio de um widget vence o que ele herda.

Textos longos de ajuda devem passar por :func:`as_wrapped_tooltip`: o Qt só quebra linha em
balões de texto formatado, e sem isso o balão vira uma linha mais larga que a janela.
"""

from __future__ import annotations

import html

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import Qt as QtGuiNamespace
from PySide6.QtWidgets import QApplication, QWidget

from coopera.presentation.styles.tokens import ACTIVE_THEME, ThemeSpec

_TIP_CLASS = "QTipLabel"
_RESTYLE_EVENTS = (QEvent.Type.Show, QEvent.Type.StyleChange)


def tooltip_stylesheet(theme: ThemeSpec = ACTIVE_THEME) -> str:
    """Estilo do balão: fundo do cartão, texto principal e borda do tema ativo.

    Sem seletor de propósito: com ``QLabel { ... }`` o balão continuava preto (conferido em
    7/12/2026); só as regras sem seletor, aplicadas ao próprio balão, vencem as herdadas.
    """
    c = theme.colors
    t = theme.typography
    return (
        f"color: {c.text_primary}; background: {c.bg_card}; "
        f"border: 1px solid {c.border}; padding: 6px; "
        f"font-family: {t.tabular_family}; font-size: {t.size_base}px;"
    )


def as_wrapped_tooltip(text: str) -> str:
    """Devolve o texto como balão formatado, para o Qt quebrar a linha na largura da janela."""
    return f"<qt>{html.escape(text, quote=False)}</qt>"


def plain_tooltip(text: str) -> str:
    """Garante que o balão mostre ``text`` como texto simples (R5-04, 21/12/2026).

    O balão do Qt decide sozinho se o texto é formatado (``Qt.mightBeRichText``): um nome, uma
    observação ou um motivo com ``<b>`` ou ``<span style=...>``, digitado aqui ou vindo de outra
    estação, aparecia com cores e negrito numa tela de conferência. Quando o Qt trataria o texto
    como formatado, ele é escapado (as quebras de linha viram ``<br>``); senão, volta igual, e o Qt
    já o mostra como texto simples.
    """
    if not QtGuiNamespace.mightBeRichText(text):
        return text
    escaped = html.escape(text, quote=False).replace("\n", "<br>")
    return f"<qt>{escaped}</qt>"


class _ReadableToolTipFilter(QObject):
    def __init__(self, parent: QObject, stylesheet: str) -> None:
        super().__init__(parent)
        self._stylesheet = stylesheet

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - API do Qt
        # Show: balão novo. StyleChange: o Qt troca o estilo do balão reaproveitado a cada exibição.
        if (
            event.type() in _RESTYLE_EVENTS
            and isinstance(watched, QWidget)
            and watched.metaObject().className() == _TIP_CLASS
            and watched.styleSheet() != self._stylesheet
        ):
            watched.setStyleSheet(self._stylesheet)
            watched.adjustSize()
        return False


def install_readable_tooltips(app: QApplication, theme: ThemeSpec = ACTIVE_THEME) -> None:
    """Instala o filtro uma vez por aplicação (chamadas repetidas não duplicam)."""
    if app.findChild(_ReadableToolTipFilter) is not None:
        return
    app.installEventFilter(_ReadableToolTipFilter(app, tooltip_stylesheet(theme)))
