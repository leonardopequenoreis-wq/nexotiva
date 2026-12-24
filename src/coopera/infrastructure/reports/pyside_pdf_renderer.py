# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Adapter de renderização de relatórios em PDF baseado no motor gráfico Qt (PySide6)."""

import html
import os
import re
from pathlib import Path

from PySide6.QtCore import QMarginsF, QRectF, QSizeF, Qt, QUrl
from PySide6.QtGui import (
    QImage,
    QPageLayout,
    QPageSize,
    QPainter,
    QPdfWriter,
    QTextBlock,
    QTextCursor,
    QTextDocument,
    QTextFormat,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

from coopera.application.ports.pdf_renderer import KEEP_TOGETHER_ANCHOR, PdfRendererProtocol
from coopera.config import config
from coopera.presentation.components.brand_logo import get_brand_asset_path
from coopera.utils.atomic_io import replace_export_file, safe_create_temp_file

_TITLE_RE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _extract_html_title(html_content: str) -> str:
    match = _TITLE_RE.search(html_content or "")
    if match:
        cleaned = html.unescape(match.group(1)).strip()
        if cleaned:
            return cleaned
    return f"Relatório {config.app_name}"


def _render_brand_logo_image() -> QImage | None:
    logo_path = get_brand_asset_path("horizontal")
    if not logo_path.is_file():
        return None
    renderer = QSvgRenderer(str(logo_path))
    if not renderer.isValid():
        return None
    width, height = 472, 120
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(0, 0, width, height))
    painter.end()
    return image


def _keep_together_block(doc: QTextDocument) -> QTextBlock | None:
    """Primeiro bloco marcado com ``KEEP_TOGETHER_ANCHOR``: dele até o fim, tudo fica na mesma página."""
    block = doc.begin()
    while block.isValid():
        if any(KEEP_TOGETHER_ANCHOR in f.format.anchorNames() for f in block.textFormats()):
            return block
        block = block.next()
    return None


def _keep_last_block_on_one_page(doc: QTextDocument, writer: QPdfWriter) -> None:
    """Passa as assinaturas inteiras para a página seguinte quando elas partiriam no meio (R12).

    O Qt ignora ``page-break-inside: avoid``. Por isso o documento é medido antes, do mesmo jeito
    que ``QTextDocument.print_`` o mede: tamanho da página do PDF e margem de 2 cm.
    """
    if _keep_together_block(doc) is None:
        return
    # Filha do documento: a cópia pede a ele os recursos, e a recusa de SafeTextDocument vale para ela também.
    probe = doc.clone(doc)
    try:
        layout = probe.documentLayout()
        layout.setPaintDevice(writer)
        frame = probe.rootFrame().frameFormat()
        # Na resolução da tela: o layout do Qt converte a margem para a do PDF sozinho.
        screen = QApplication.primaryScreen()  # sem monitor ligado, o Windows pode não informar nenhuma tela
        frame.setMargin(int(2 / 2.54 * (screen.logicalDotsPerInchY() if screen else 96)))
        probe.rootFrame().setFrameFormat(frame)
        height = writer.height()
        probe.setPageSize(QSizeF(writer.width(), height))
        block = _keep_together_block(probe)
        pages = set()
        while block is not None and block.isValid():
            # Linha a linha: um parágrafo de duas linhas também pode partir.
            top, lines = layout.blockBoundingRect(block).top(), block.layout()
            pages.update(int((top + lines.lineAt(i).y()) // height) for i in range(lines.lineCount()))
            block = block.next()
    finally:
        probe.deleteLater()
    if len(pages) > 1:
        cursor = QTextCursor(_keep_together_block(doc))
        fmt = cursor.blockFormat()
        fmt.setPageBreakPolicy(QTextFormat.PageBreakFlag.PageBreak_AlwaysBefore)
        cursor.setBlockFormat(fmt)


class SafeTextDocument(QTextDocument):
    """Documento que só usa recursos registrados com ``addResource`` (S12, Inc 157).

    Qualquer outro endereço citado no HTML (arquivo local, http, caminho de rede/UNC) é ignorado:
    um relatório nunca deve ler arquivo do computador nem abrir conexão para montar o PDF.

    Para imagem, a resposta é um ponto transparente, e não "nada": sem resposta, o próprio Qt abre o
    arquivo pelo nome ao desenhar, e a foto saía no PDF (B-E01, 23/12/2026).
    """

    def loadResource(self, type_: int, name: QUrl):  # noqa: N802 - nome da API do Qt
        if type_ == QTextDocument.ResourceType.ImageResource.value:
            blank = QImage(1, 1, QImage.Format.Format_ARGB32_Premultiplied)
            blank.fill(Qt.GlobalColor.transparent)
            return blank
        return None


class PySidePdfRenderer(PdfRendererProtocol):
    """Implementa renderização nativa de PDF em formato A4 utilizando o Qt."""

    def render_html_to_pdf(
        self,
        html_content: str,
        output_path: str | Path,
        *,
        title: str | None = None,
        creator: str | None = None,
    ) -> Path:
        """Renderiza conteúdo HTML estilizado em arquivo PDF nativo A4 com metadados e logotipo."""
        _ = QApplication.instance() or QApplication([])

        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        doc = SafeTextDocument()
        render_html = html_content
        logo_img = _render_brand_logo_image()
        if logo_img is not None:
            doc.addResource(
                QTextDocument.ResourceType.ImageResource,
                QUrl("nexotiva-logo"),
                logo_img,
            )
            if "<!-- NEXOTIVA_LOGO -->" in render_html:
                safe_app_name = html.escape(config.app_name, quote=True)
                logo_tag = (
                    f'<div style="margin-bottom: 3px;">'
                    f'<img src="nexotiva-logo" width="118" height="30" alt="{safe_app_name}" />'
                    f"</div>"
                )
                render_html = render_html.replace("<!-- NEXOTIVA_LOGO -->", logo_tag, 1)
        # R12: sem isto, a coluna estreita punha "R$" numa linha e o valor na outra.
        doc.setHtml(render_html.replace("R$ ", "R$&nbsp;"))

        resolved_title = (title or _extract_html_title(html_content)).strip()
        resolved_creator = (
            creator or f"{config.app_name} — {config.app_subtitle} (v{config.version})"
        ).strip()

        fd, tmp_name = safe_create_temp_file(path.parent, prefix=".coopera_pdf_", suffix=".tmp")
        os.close(fd)
        try:
            writer = QPdfWriter(tmp_name)
            writer.setTitle(resolved_title)
            writer.setCreator(resolved_creator)
            writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
            layout = QPageLayout(
                QPageSize(QPageSize.PageSizeId.A4),
                QPageLayout.Orientation.Portrait,
                QMarginsF(12, 12, 12, 12),
            )
            writer.setPageLayout(layout)

            _keep_last_block_on_one_page(doc, writer)
            doc.print_(writer)
            del writer
            replace_export_file(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return path
