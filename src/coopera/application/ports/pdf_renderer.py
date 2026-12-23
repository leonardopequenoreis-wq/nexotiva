# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Porta abstrata (protocolo) para renderização de relatórios em PDF do COOPERA."""

from pathlib import Path
from typing import Protocol, runtime_checkable

# Âncora no primeiro parágrafo de um bloco final (assinaturas) que não pode partir entre duas páginas.
KEEP_TOGETHER_ANCHOR = "manter-junto"
KEEP_TOGETHER_HTML = f'<p style="margin: 0;"><a name="{KEEP_TOGETHER_ANCHOR}">&nbsp;</a><br/>&nbsp;</p>'


@runtime_checkable
class PdfRendererProtocol(Protocol):
    """Contrato que qualquer engine de renderização de PDF deve implementar."""

    def render_html_to_pdf(self, html_content: str, output_path: str | Path) -> Path:
        """Renderiza conteúdo HTML estilizado em arquivo PDF nativo no caminho especificado."""
        ...
