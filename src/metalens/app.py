"""Application entry point and initial main window."""

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QMainWindow


class MainWindow(QMainWindow):
    """Main window shown when Metalens starts."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Metalens")

        message = QLabel("ExifTool metadata viewer is ready.")
        message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCentralWidget(message)


def main() -> int:
    """Create and run the Metalens application."""
    app = QApplication.instance() or QApplication(sys.argv)
    window = MainWindow()
    window.show()
    return app.exec()
