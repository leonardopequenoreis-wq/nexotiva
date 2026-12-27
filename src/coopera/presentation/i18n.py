# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Tradução dos textos próprios do Qt para português do Brasil.

Botões padrão ("Yes", "No", "Cancel", "Save"…), menus de contexto de campos de
texto e janelas genéricas vêm do próprio Qt, em inglês, até que a tradução
``qtbase_pt_BR.qm`` seja carregada. O arquivo acompanha o PySide6 e é copiado
para o executável (``_internal/PySide6/translations``).

Se o arquivo não for encontrado, o programa continua funcionando com os textos
do Qt em inglês e registra um aviso: a falta da tradução não deve impedir o
uso do sistema.
"""

from __future__ import annotations

import logging
from pathlib import Path

import PySide6
from PySide6.QtCore import QCoreApplication, QLibraryInfo, QLocale, QTranslator

logger = logging.getLogger(__name__)

_CATALOG = "qtbase"
_ATTR = "_nexotiva_pt_br_translator"


def _qt_translations_dir() -> Path:
    """Pasta de traduções informada pelo próprio Qt."""
    return Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))


def _candidate_dirs() -> list[Path]:
    """Onde procurar a tradução: a pasta do Qt e, de reserva, a do pacote PySide6."""
    return [_qt_translations_dir(), Path(PySide6.__file__).resolve().parent / "translations"]


def installed_translator(app: QCoreApplication) -> QTranslator | None:
    """O tradutor instalado por este módulo, se houver."""
    return getattr(app, _ATTR, None)


def install_portuguese_translations(app: QCoreApplication) -> bool:
    """Carrega ``qtbase_pt_BR`` no aplicativo. Retorna ``True`` se a tradução está ativa.

    Chamar de novo não instala um segundo tradutor.
    """
    locale = QLocale(QLocale.Language.Portuguese, QLocale.Country.Brazil)
    # A6 (26/12/2026): os meses e dias do calendário seguem o idioma padrão, e não a tradução. Num Windows em
    # inglês, apareciam em inglês.
    QLocale.setDefault(locale)
    if installed_translator(app) is not None:
        return True
    for directory in _candidate_dirs():
        translator = QTranslator(app)
        if translator.load(locale, _CATALOG, "_", str(directory)) and app.installTranslator(translator):
            setattr(app, _ATTR, translator)
            return True
        translator.deleteLater()
    logger.warning(
        "Tradução %s_pt_BR do Qt não encontrada; botões padrão ficarão em inglês.", _CATALOG
    )
    return False


def remove_portuguese_translations(app: QCoreApplication) -> None:
    """Desfaz :func:`install_portuguese_translations` (usado nos testes)."""
    QLocale.setDefault(QLocale.system())
    translator = installed_translator(app)
    if translator is not None:
        app.removeTranslator(translator)
        setattr(app, _ATTR, None)
