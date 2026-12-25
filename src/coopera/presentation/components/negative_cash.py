# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Pergunta única antes de uma saída que deixa o caixa negativo (achado 18)."""

from PySide6.QtWidgets import QMessageBox, QWidget

from coopera.application.dtos import NegativeCashDTO
from coopera.utils.formatting import format_currency, format_date


def accepts_negative_cash(parent: QWidget, notice: NegativeCashDTO | None, *, go_on: str) -> bool:
    """Mostra quanto há, quanto sai e quanto fica. Só o botão ``go_on`` segue; fechar a janela é voltar."""
    if notice is None:
        return True
    day = format_date(notice.day)
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("Caixa negativo")
    box.setText(
        "O caixa já está negativo, e esta saída aumenta a falta."
        if notice.before < 0 else "Esta saída deixa o caixa negativo."
    )
    later = "" if notice.day == notice.paid_on else (
        f"A saída é de {format_date(notice.paid_on)}, e o dinheiro falta em {day}.\n\n"
    )
    box.setInformativeText(
        f"{later}"
        f"Caixa em {day}: {format_currency(notice.before)}\n"
        f"Esta saída: {format_currency(notice.amount)}\n"
        f"Caixa depois da saída: {format_currency(notice.after)}\n\n"
        "A conta usa só o que está lançado. Confira se falta lançar alguma entrada ou o saldo inicial."
    )
    keep = box.addButton(go_on, QMessageBox.ButtonRole.DestructiveRole)
    back = box.addButton("Voltar", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(back)
    box.setEscapeButton(back)
    box.exec()
    return box.clickedButton() is keep
