"""Camada de apresentação (PySide6) do COOPERA."""

from coopera.presentation.app import create_app, run_desktop_app
from coopera.presentation.main_window import MainWindow

__all__ = ["MainWindow", "create_app", "run_desktop_app"]
