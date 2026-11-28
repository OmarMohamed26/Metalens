"""Smoke tests for the initial application window."""

from PySide6.QtWidgets import QLabel
from pytestqt.qtbot import QtBot

from metalens.app import MainWindow


def test_main_window_displays_project_placeholder(qtbot: QtBot) -> None:
    window = MainWindow()
    qtbot.addWidget(window)
    label = window.centralWidget()

    assert window.windowTitle() == "Metalens"
    assert isinstance(label, QLabel)
    assert label.text() == "ExifTool metadata viewer is ready."
