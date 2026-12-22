# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Componentes e utilitários vetoriais (SVG) da identidade visual Nexotiva."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QWidget

from coopera.presentation.styles.fonts import get_presentation_assets_dir

BRAND_VARIANTS: dict[str, str] = {
    "symbol": "nexotiva_symbol.svg",
    "horizontal": "nexotiva_logo_horizontal.svg",
    "horizontal_signature": "nexotiva_logo_horizontal_assinatura.svg",
    "vertical": "nexotiva_logo_vertical.svg",
    "negative_green": "nexotiva_logo_negativo_verde.svg",
    "monochrome": "nexotiva_logo_monocromatico.svg",
    "app_icon": "nexotiva_symbol_app_icon.svg",
    "wave": "nexotiva_onda_apoio.svg",
}


def get_brand_asset_path(variant: str) -> Path:
    """Resolve o caminho de um arquivo SVG de marca (por apelido ou nome do arquivo)."""
    filename = BRAND_VARIANTS.get(variant, variant)
    return get_presentation_assets_dir() / "brand" / filename


def get_icon_asset_path(icon_name: str) -> Path:
    """Resolve o caminho de um ícone linear SVG da barra lateral/interface."""
    filename = icon_name if icon_name.endswith(".svg") else f"{icon_name}.svg"
    return get_presentation_assets_dir() / "icons" / filename


def load_brand_icon(variant: str = "app_icon", size: int = 64) -> QIcon:
    """Carrega um ativo de marca Nexotiva como QIcon nítido em escala arbitrária."""
    path = get_brand_asset_path(variant)
    if not path.is_file():
        return QIcon()

    renderer = QSvgRenderer(str(path))
    if not renderer.isValid():
        return QIcon()

    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return QIcon(pixmap)


def sidebar_icon_path(icon_name: str) -> Path:
    """Arquivo SVG do ícone; cada item do menu tem o seu (Inc 150: antes três pares se repetiam)."""
    return get_icon_asset_path(icon_name)


def load_sidebar_icon(icon_name: str, color: str = "#E2E8F0", size: int = 18) -> QIcon:
    """Carrega um ícone linear SVG da sidebar tingido com a cor WCAG especificada."""
    pixmap = _tinted_svg_pixmap(icon_name, color, size)
    return QIcon(pixmap) if pixmap is not None else QIcon()


def load_tab_icon(icon_name: str, size: int = 15) -> QIcon:
    """Ícone de aba: verde na aba comum e branco na selecionada, que é cheia em #0F7566 (Inc 150).

    O Qt desenha a aba selecionada com o estado "On" do ícone.
    """
    from coopera.presentation.styles.tokens import ACTIVE_THEME

    c = ACTIVE_THEME.colors
    icon = QIcon()
    for color, state in ((c.primary, QIcon.State.Off), (c.selected_text, QIcon.State.On)):
        pixmap = _tinted_svg_pixmap(icon_name, color, size)
        if pixmap is not None:
            icon.addPixmap(pixmap, QIcon.Mode.Normal, state)
    return icon


def _tinted_svg_pixmap(icon_name: str, color: str, size: int) -> QPixmap | None:
    path = sidebar_icon_path(icon_name)
    if not path.is_file():
        return None

    svg_text = path.read_text(encoding="utf-8").replace("currentColor", color)
    renderer = QSvgRenderer(QByteArray(svg_text.encode("utf-8")))
    if not renderer.isValid():
        return None

    # Renderiza em 2x para nitidez HiDPI
    render_sz = max(16, size * 2)
    pixmap = QPixmap(render_sz, render_sz)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(0, 0, render_sz, render_sz))
    painter.end()
    pixmap.setDevicePixelRatio(2.0)
    return pixmap


class BrandLogo(QWidget):
    """Widget vetorial que renderiza qualquer variante oficial do logotipo Nexotiva."""

    def __init__(
        self,
        variant: str = "horizontal",
        height: int = 36,
        accessible_name: str = "Nexotiva — Gestão Cooperativa Inteligente",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._variant = variant
        self._target_height = max(16, height)
        self._renderer = QSvgRenderer(str(get_brand_asset_path(variant)))
        self.setAccessibleName(accessible_name)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._update_fixed_size()

    @property
    def variant(self) -> str:
        """Versão do logotipo em uso (ex.: ``horizontal``, ``negative_green``)."""
        return self._variant

    @property
    def is_valid(self) -> bool:
        """Indica se o SVG mestre foi carregado com sucesso pelo QSvgRenderer."""
        return self._renderer.isValid()

    def _update_fixed_size(self) -> None:
        default_sz = self._renderer.defaultSize()
        if default_sz.isValid() and default_sz.height() > 0:
            ratio = default_sz.width() / default_sz.height()
            width = max(16, round(self._target_height * ratio))
        else:
            width = self._target_height
        self.setFixedSize(QSize(width, self._target_height))

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._renderer.isValid():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self._renderer.render(painter, QRectF(0, 0, self.width(), self.height()))
        painter.end()
