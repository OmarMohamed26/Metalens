"""Application entry point and metadata comparison window."""

import sys
from pathlib import Path

from PySide6.QtCore import QProcess, QSize, Qt
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStyle,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from metalens.exiftool import find_exiftool, installation_instructions
from metalens.metadata import (
    MetadataFile,
    format_metadata_value,
    metadata_columns,
    metadata_column_labels,
    parse_metadata_json,
)


class MainWindow(QMainWindow):
    """Select files and compare their ExifTool metadata in a table."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Metalens")
        self.resize(1100, 650)

        self.exiftool_path = find_exiftool()
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.select_files_button = QPushButton("Choose files")
        self.select_files_button.clicked.connect(self._choose_files)
        self.installation_button = QPushButton("How to install ExifTool")
        self.installation_button.clicked.connect(self._show_installation_help)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.hide()

        self.metadata_table = QTableWidget()
        self.metadata_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.metadata_table.setAlternatingRowColors(True)
        self.metadata_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        header = self.metadata_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        header.setMinimumSectionSize(100)
        header.setResizeContentsPrecision(-1)
        header.setSectionsMovable(False)
        self.metadata_table.verticalHeader().hide()

        buttons = QHBoxLayout()
        buttons.addWidget(self.select_files_button)
        buttons.addWidget(self.installation_button)
        buttons.addStretch()

        layout = QVBoxLayout()
        layout.addWidget(self.status_label)
        layout.addLayout(buttons)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.metadata_table)

        compare_tab = QWidget()
        compare_tab.setLayout(layout)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabPosition(QTabWidget.TabPosition.West)
        self.tabs.setIconSize(QSize(20, 20))
        self.tabs.addTab(
            compare_tab,
            self.style().standardIcon(QStyle.StandardPixmap.SP_FileDialogDetailedView),
            "",
        )
        self.tabs.setTabToolTip(0, "View & Compare")
        self.tabs.setTabWhatsThis(0, "Select files and compare their metadata.")
        self.setCentralWidget(self.tabs)

        self.process = QProcess(self)
        self.process.finished.connect(self._on_process_finished)
        self.process.errorOccurred.connect(self._on_process_error)

        if self.exiftool_path:
            self.status_label.setText(
                f"ExifTool found at {self.exiftool_path}. Choose files to compare."
            )
            self.installation_button.hide()
        else:
            self.status_label.setText(
                "ExifTool was not found. Install it to inspect file metadata."
            )
            self.select_files_button.setEnabled(False)

    def _choose_files(self) -> None:
        """Ask the user for files and start asynchronous metadata extraction."""
        file_paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Choose files to compare",
            "",
            "All files (*)",
        )
        if not file_paths:
            return

        self.metadata_table.clear()
        self.metadata_table.setRowCount(0)
        self.metadata_table.setColumnCount(0)
        self.select_files_button.setEnabled(False)
        self.status_label.setText(f"Extracting metadata from {len(file_paths)} files…")
        self.progress_bar.show()
        self.process.setProgram(self.exiftool_path or "exiftool")
        self.process.setArguments(["-json", "-G1", "-s", *file_paths])
        self.process.start()

    def _on_process_finished(
        self,
        exit_code: int,
        exit_status: QProcess.ExitStatus,
    ) -> None:
        """Display extracted metadata or a useful ExifTool failure message."""
        self._set_extraction_finished()
        error_text = bytes(self.process.readAllStandardError()).decode(
            "utf-8",
            errors="replace",
        ).strip()

        if exit_status != QProcess.ExitStatus.NormalExit or exit_code != 0:
            detail = error_text or f"ExifTool exited with code {exit_code}."
            self.status_label.setText(f"Metadata extraction failed: {detail}")
            return

        output = bytes(self.process.readAllStandardOutput())
        try:
            records = parse_metadata_json(output)
        except ValueError as error:
            self.status_label.setText(f"Could not read ExifTool output: {error}")
            return

        self._populate_metadata_table(records)
        self.status_label.setText(
            f"Loaded metadata for {len(records)} files."
            if records
            else "ExifTool returned no metadata."
        )

    def _on_process_error(self, error: QProcess.ProcessError) -> None:
        """Report process startup failures and restore the file picker."""
        if error == QProcess.ProcessError.FailedToStart:
            self._set_extraction_finished()
            self.status_label.setText(
                f"Could not start ExifTool: {self.process.errorString()}"
            )

    def _set_extraction_finished(self) -> None:
        """Restore controls after an extraction attempt."""
        self.progress_bar.hide()
        self.select_files_button.setEnabled(bool(self.exiftool_path))

    def _populate_metadata_table(self, records: list[MetadataFile]) -> None:
        """Render one file per row and one metadata tag per column."""
        columns = metadata_columns(records)
        labels = metadata_column_labels(columns)
        self.metadata_table.clear()
        self.metadata_table.setRowCount(len(records))
        self.metadata_table.setColumnCount(len(columns) + 1)
        self.metadata_table.setHorizontalHeaderLabels(
            ["File", *(labels[tag] for tag in columns)]
        )

        for row, record in enumerate(records):
            file_item = QTableWidgetItem(Path(record.path).name)
            file_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            file_item.setToolTip(record.path)
            self.metadata_table.setItem(row, 0, file_item)

            for column_index, tag in enumerate(columns, start=1):
                if tag in record.tags:
                    value = format_metadata_value(record.tags[tag])
                    item = QTableWidgetItem(value)
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setToolTip(value)
                    self.metadata_table.setItem(row, column_index, item)

        self.metadata_table.resizeColumnsToContents()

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
