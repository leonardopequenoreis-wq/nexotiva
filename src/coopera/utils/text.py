# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Texto digitado ou colado: caracteres invisíveis e tamanho (A1 e A7, 26/12/2026)."""

import re
from dataclasses import fields

MAX_DESCRIPTION_LENGTH = 255

# O que o XML não aceita. Uma planilha é XML por dentro: um só destes na descrição impedia o arquivo inteiro.
# Vêm junto ao colar de outro programa; a quebra de linha manual do Word, por exemplo, é o \x0b.
_NOT_IN_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def clean_text(text: str) -> str:
    """Troca cada caractere invisível por um espaço. Tabulação e quebra de linha ficam."""
    return _NOT_IN_XML.sub(" ", text)


class TypedText:
    """Base dos DTOs de entrada: limpa os textos que a pessoa digitou ou colou.

    A limpeza fica na entrada, e não na gravação: um registro recebido de outra estação precisa continuar
    igual ao original. A senha não é tocada, porque trocar um caractere dela impediria o login.
    """

    def __post_init__(self) -> None:
        for item in fields(self):  # type: ignore[arg-type]
            value = getattr(self, item.name)
            # ``type is str``: as opções (TransactionType e outras) também são str, e virariam texto comum.
            if type(value) is str and "password" not in item.name:
                object.__setattr__(self, item.name, clean_text(value))
