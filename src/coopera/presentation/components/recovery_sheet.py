# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Folha de recuperação das cópias de segurança, impressa em duas vias (decisão B5, 22/12/2026).

A folha vai direto para a impressora. O programa não gera um PDF dela: a frase-senha gravada num
arquivo do computador acabaria copiada junto com as cópias que ela deveria proteger.
"""

from __future__ import annotations

import html
from datetime import date

from PySide6.QtCore import QMarginsF, QSizeF
from PySide6.QtGui import QPageLayout, QPageSize, QTextDocument
from PySide6.QtPrintSupport import QPrintDialog, QPrinter, QPrinterInfo
from PySide6.QtWidgets import QDialog, QWidget

from coopera.utils.formatting import format_date

COPIES = (
    ("Via 1 de 2", "Guarde na cooperativa, em lugar trancado, longe do computador."),
    ("Via 2 de 2", "Guarde em outro endereço, com outra pessoa de confiança da diretoria."),
)


def _page_html(phrase: str, sheet_code: str, cooperative: str, created_on: date, copy: tuple[str, str]) -> str:
    words = phrase.split()
    cells = "".join(
        f'<tr><td width="12%" align="right" valign="middle" style="font-size:15pt; color:#475569; padding:5px 10px;">{i}.</td>'
        f'<td valign="middle" style="font-size:20pt; font-weight:bold; padding:5px 10px;">{html.escape(word)}</td></tr>'
        for i, word in enumerate(words, start=1)
    )
    number, where = copy
    owner = html.escape(cooperative) if cooperative.strip() else "Cooperativa"
    return (
        f'<p style="font-size:10pt; color:#475569;">{number} — {where}</p>'
        '<p style="font-size:20pt; font-weight:bold;">Folha de recuperação das cópias de segurança</p>'
        f'<p style="font-size:12pt;">{owner}<br>Criada em {format_date(created_on)}</p>'
        f'<p style="font-size:16pt;">Código da folha: <b>{html.escape(sheet_code)}</b></p>'
        '<p style="font-size:12pt; margin-bottom:8px;"><b>Frase-senha</b> (nesta ordem, com um espaço entre as palavras):</p>'
        f'<table width="100%" border="1" cellspacing="0" cellpadding="0" style="border-color:#94A3B8;">{cells}</table>'
        '<p style="font-size:12pt;"><b>Para que serve</b><br>'
        "Se o computador quebrar, for roubado ou trocado, instale o Nexotiva em outro, escolha a cópia de "
        "segurança e digite estas palavras quando o programa pedir esta folha pelo código.</p>"
        '<p style="font-size:12pt;"><b>Cuidados</b></p><ul style="font-size:12pt;">'
        "<li>Sem esta folha e sem o computador original, <b>ninguém</b> recupera as cópias, nem quem fez o programa.</li>"
        "<li>Não guarde junto do pendrive das cópias. Não fotografe nem mande por mensagem.</li>"
        "<li>Se a frase for trocada, guarde esta folha enquanto existirem cópias feitas com ela.</li></ul>"
    )


def build_recovery_sheet(phrase: str, sheet_code: str, cooperative: str, created_on: date) -> QTextDocument:
    """Monta as duas vias num documento só, uma por página."""
    pages = [_page_html(phrase, sheet_code, cooperative, created_on, copy) for copy in COPIES]
    document = QTextDocument()
    document.setHtml(
        '<html><body style="font-family:Montserrat, Arial, sans-serif; color:#0F172A;">'
        f'<div>{pages[0]}</div><div style="page-break-before:always;">{pages[1]}</div></body></html>'
    )
    return document


def paint_recovery_sheet(document: QTextDocument, printer: QPrinter) -> None:
    """Desenha a folha em A4 na impressora escolhida."""
    printer.setPageLayout(
        QPageLayout(
            QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait,
            QMarginsF(18, 16, 18, 16), QPageLayout.Unit.Millimeter,
        )
    )
    document.documentLayout().setPaintDevice(printer)
    document.setPageSize(QSizeF(printer.pageRect(QPrinter.Unit.DevicePixel).size()))
    document.print_(printer)


def has_printer() -> bool:
    """Diz se o Windows tem alguma impressora instalada."""
    return bool(QPrinterInfo.availablePrinterNames())


def print_recovery_sheet(document: QTextDocument, parent: QWidget | None = None) -> bool:
    """Abre a janela de impressão. Devolve ``True`` só se a folha foi enviada à impressora."""
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setDocName("Folha de recuperação Nexotiva")  # aparece na fila da impressora: sem a frase
    dialog = QPrintDialog(printer, parent)
    dialog.setWindowTitle("Imprimir a folha de recuperação")
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return False
    paint_recovery_sheet(document, printer)
    return printer.printerState() not in (QPrinter.PrinterState.Error, QPrinter.PrinterState.Aborted)
