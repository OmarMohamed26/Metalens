"""Application entry point and initial main window."""

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from metalens.exiftool import find_exiftool, installation_instructions


class MainWindow(QMainWindow):
    """Main window showing ExifTool availability and setup guidance."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Metalens")

        self.exiftool_path = find_exiftool()
        self.status_label = QLabel()
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.installation_button = QPushButton("How to install ExifTool")
        self.installation_button.clicked.connect(self._show_installation_help)

        if self.exiftool_path:
            self.status_label.setText(f"ExifTool found: {self.exiftool_path}")
            self.installation_button.hide()
        else:
            self.status_label.setText(
                "ExifTool was not found. Install it to enable metadata extraction."
            )

        layout = QVBoxLayout()
        layout.addWidget(self.status_label)
        layout.addWidget(self.installation_button, alignment=Qt.AlignmentFlag.AlignCenter)

        central_widget = QWidget()
        central_widget.setLayout(layout)
        self.setCentralWidget(central_widget)

    def _show_installation_help(self) -> None:
        """Explain how to install ExifTool on the current operating system."""
        QMessageBox.information(
            self,
            "Install ExifTool",
            installation_instructions(),
        )


def main() -> int:
    """Create and run the Metalens application."""
    app = QApplication.instance() or QApplication(sys.argv)
    window = MainWindow()
    window.show()
    return app.exec()
