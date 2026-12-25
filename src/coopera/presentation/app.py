# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inicializador da aplicação gráfica Qt."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMessageBox, QSplashScreen

from coopera.application.backup_workspace import remove_interrupted_work
from coopera.application.bootstrap import (
    build_application_services,
    check_schema_compatibility,
    initialize_database_schema,
    is_first_installation,
    shutdown_database,
)
from coopera.config import config
from coopera.domain.exceptions import DatabaseSchemaCompatibilityError
from coopera.presentation.components.brand_logo import load_brand_icon
from coopera.presentation.components.readable_tooltip import install_readable_tooltips
from coopera.presentation.components.screen_feedback import plain_reason
from coopera.presentation.components.wheel_guard import install_wheel_guard
from coopera.presentation.gc_bridge import MainThreadGarbageCollector
from coopera.presentation.i18n import install_portuguese_translations
from coopera.presentation.main_window import MainWindow
from coopera.presentation.qt_log_bridge import install_qt_message_logging
from coopera.presentation.styles.fonts import load_nexotiva_fonts
from coopera.presentation.styles.palette import palette
from coopera.presentation.styles.theme import get_application_stylesheet


def create_app() -> QApplication:
    """Cria e configura a instância do QApplication com identidade Nexotiva."""
    # Habilita renderização nítida em monitores High-DPI no Windows
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    # Botões padrão do Qt ("Sim", "Não", "Cancelar"…) em português.
    install_portuguese_translations(app)
    load_nexotiva_fonts()
    app.setApplicationName(config.app_name)
    app.setApplicationDisplayName(f"{config.app_name} — {config.app_subtitle}")
    app.setOrganizationName(config.app_name)
    app_icon = load_brand_icon("app_icon", size=64)
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)
    app.setStyleSheet(get_application_stylesheet())
    install_readable_tooltips(app)
    install_wheel_guard(app)
    return app


def run_desktop_app() -> int:
    """Ponto de entrada para execução da aplicação desktop."""
    app = create_app()
    # Resíduo do C-11: avisos nativos do Qt (timers em outra thread etc.) vão para o log técnico.
    install_qt_message_logging()
    # R5-01: a coleta de lixo do Python passa a rodar só na thread principal, nunca nas QThread
    # de cópia de segurança e de restauração.
    garbage_collector = MainThreadGarbageCollector()
    garbage_collector.install()
    try:
        return _run_desktop_app(app)
    finally:
        garbage_collector.uninstall()


def _show_opening_notice(app: QApplication) -> QSplashScreen:
    """Mostra a marca e "Abrindo…" enquanto as telas são montadas, antes do login."""
    canvas = QPixmap(420, 190)
    canvas.fill(QColor(palette.bg_card))
    logo = load_brand_icon("app_icon", size=64)
    if not logo.isNull():
        painter = QPainter(canvas)
        logo.paint(painter, QRect(178, 32, 64, 64))
        painter.end()
    splash = QSplashScreen(canvas)
    splash.setAccessibleName(f"Abrindo {config.app_name}")
    splash.showMessage(
        f"Abrindo {config.app_name}…\n\n",
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
        QColor(palette.text_primary),
    )
    splash.show()
    app.processEvents()
    return splash


@contextmanager
def _theme_applied_at_the_end(app: QApplication) -> Iterator[None]:
    """Suspende o tema durante a montagem das telas e o aplica uma única vez no fim.

    Com o tema ativo, o Qt recalcula o estilo de cada componente a cada encaixe em um layout; era
    mais de um terço do tempo de abertura.
    """
    theme = app.styleSheet()
    app.setStyleSheet("")
    try:
        yield
    finally:
        app.setStyleSheet(theme)


def _run_desktop_app(app: QApplication) -> int:
    # Primeira instalação: somente quando o arquivo físico SQLite ainda não existir
    if is_first_installation():
        reply = QMessageBox.question(
            None,
            f"Primeira Instalação da {config.app_name}",
            "Nenhum banco de dados local foi encontrado para este usuário.\n\n"
            f"Deseja inicializar a base de dados da {config.app_name} agora?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return 0
        try:
            initialize_database_schema()
        except Exception as exc:
            QMessageBox.critical(
                None,
                "Falha na Inicialização do Banco de Dados",
                "Não foi possível inicializar a base de dados.\n\n"
                + plain_reason(
                    exc,
                    "Confira se há espaço no disco e se a sua pasta de dados permite gravação. "
                    "Depois abra o programa de novo.",
                ),
            )
            return 1

    # Portão de compatibilidade estrito do schema de produção via Alembic (Read-Only)
    try:
        check_schema_compatibility()
    except DatabaseSchemaCompatibilityError as exc:
        QMessageBox.critical(
            None,
            "Incompatibilidade de Esquema do Banco de Dados",
            str(exc),
        )
        return 1

    # U0 (Inc 222): seja pelo login cancelado ou pelo fechamento da janela, o banco é fechado com
    # checkpoint; antes os dados da sessão ficavam só no arquivo -wal.
    try:
        splash = _show_opening_notice(app)
        try:
            services = build_application_services()
            remove_interrupted_work(config.database_path, config.data_dir / "backups")
            with _theme_applied_at_the_end(app):
                window = MainWindow(services=services)
        finally:
            splash.close()
        if not window.authenticate_and_initialize():
            return 0
        window.confirm_close = True  # U13 (Inc 224): fechar pelo X pergunta antes
        window.show()
        return app.exec()
    finally:
        shutdown_database()
