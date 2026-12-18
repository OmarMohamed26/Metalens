"""Application entry point and metadata comparison window."""

import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QPoint, QProcess, QSettings, QSize, Qt
from PySide6.QtGui import QBrush, QFont, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QTableWidget,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from metalens.column_filter import ColumnFilterDialog
from metalens.exiftool import find_exiftool, installation_instructions
from metalens.file_operations import application_refresh_mapping
from metalens.metadata import (
    GroupingPolicy,
    MetadataFile,
    format_metadata_value,
    metadata_column_labels,
    metadata_columns,
    metadata_group,
    parse_metadata_json,
)
from metalens.metadata_io import (
    load_metadata_export,
    serialize_metadata_csv,
    serialize_metadata_json,
)
from metalens.preview import FilePreviewWidget
from metalens.settings_dialog import SettingsDialog
from metalens.table_filter import (
    FilterableHeaderView,
    MetadataValueFilterDialog,
    SortableMetadataItem,
)
from metalens.theme import (
    ThemeMode,
    application_icon,
    apply_theme,
    difference_value_brushes,
    metadata_icon,
)
from metalens.workflow import BatchWorkflowDialog


@dataclass
class MetadataGroup:
    """Files and table preferences for one related file-type category."""

    records: list[MetadataFile]
    available_columns: list[str]
    selected_columns: set[str]
    column_order: list[str | None]
    column_filters: dict[str | None, set[str]] = field(default_factory=dict)
    sort_column: str | None = None
    sort_order: Qt.SortOrder = Qt.SortOrder.AscendingOrder
    sort_active: bool = False


class MainWindow(QMainWindow):
    """Select files and compare their ExifTool metadata in a table."""

    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self.setWindowTitle("Metalens")
        self.setWindowIcon(application_icon())
        self.resize(1100, 650)

        self.settings = (
            settings if settings is not None else QSettings("Metalens", "Metalens")
        )
        try:
            self.grouping_policy = GroupingPolicy(
                self.settings.value(
                    "grouping_policy",
                    GroupingPolicy.FILE_TYPE.value,
                    type=str,
                )
            )
        except ValueError:
            self.grouping_policy = GroupingPolicy.FILE_TYPE

        try:
            self.theme_mode = ThemeMode(
                self.settings.value(
                    "theme_mode",
                    ThemeMode.SYSTEM.value,
                    type=str,
                )
            )
        except ValueError:
            self.theme_mode = ThemeMode.SYSTEM
        application_instance = QApplication.instance()
        if not isinstance(application_instance, QApplication):
            raise RuntimeError("Metalens requires a QApplication instance.")
        application = application_instance
        apply_theme(application, self.theme_mode)

        self.exiftool_path = find_exiftool()
        self.metadata_groups: dict[str, MetadataGroup] = {}
        self.metadata_records: list[MetadataFile] = []
        self.active_metadata_group: str | None = None
        self.displayed_metadata_columns: list[str | None] = []
        self._records_by_id: dict[int, MetadataFile] = {}
        self._column_widths: dict[str | None, int] = {}
        self._rendering_metadata_table = False
        self._extraction_running = False

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.select_files_button = QPushButton("Choose files")
        self.select_files_button.setObjectName("primaryAction")
        self.select_files_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogOpenButton)
        )
        self.select_files_button.clicked.connect(self._choose_files)
        self.import_button = QPushButton("Import…")
        self.import_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogOpenButton)
        )
        self.import_button.setToolTip("Import metadata from a CSV or JSON file.")
        self.import_button.clicked.connect(self._import_metadata)
        self.export_button = QPushButton("Export…")
        self.export_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton)
        )
        self.export_button.setToolTip("Export the comparison to a CSV or JSON file.")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self._export_metadata)
        self.batch_edit_button = QPushButton("Review batch edits…")
        self.batch_edit_button.setEnabled(False)
        self.batch_edit_button.setToolTip(
            "Configure operations and review every proposed change before execution."
        )
        self.batch_edit_button.clicked.connect(self._open_batch_workflow)
        self.remove_selected_button = QPushButton("Remove selected")
        self.remove_selected_button.setEnabled(False)
        self.remove_selected_button.setToolTip(
            "Remove selected files from the comparison."
        )
        self.remove_selected_button.clicked.connect(self._remove_selected_files)
        self.highlight_differences_checkbox = QCheckBox("Highlight differences")
        self.highlight_differences_checkbox.setChecked(True)
        self.highlight_differences_checkbox.setEnabled(False)
        self.highlight_differences_checkbox.toggled.connect(
            self._apply_difference_highlighting
        )
        self.category_selector = QComboBox()
        self.category_selector.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents
        )
        self.category_selector.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self.category_selector.setEnabled(False)
        self.category_selector.currentIndexChanged.connect(self._on_category_changed)
        self.column_filter_button = QPushButton("Choose columns to show…")
        self.column_filter_button.setToolTip("Choose which metadata fields appear in the comparison table.")
        self.column_filter_button.setEnabled(False)
        self.column_filter_button.clicked.connect(self._show_column_filter)
        self.return_to_file_button = QPushButton("Return to first columns")
        self.return_to_file_button.setToolTip("Scroll the table back to the file names and first metadata columns.")
        self.return_to_file_button.clicked.connect(lambda: self.metadata_table.horizontalScrollBar().setValue(0))
        self.installation_button = QPushButton("How to install ExifTool")
        self.installation_button.clicked.connect(self._show_installation_help)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.hide()

        self.metadata_table = QTableWidget()
        self.metadata_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.metadata_table.setAlternatingRowColors(True)
        self.metadata_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.metadata_table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        header = FilterableHeaderView(self.metadata_table)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(False)
        self.metadata_table.setHorizontalHeader(header)
        header.filter_requested.connect(self._show_column_filter_menu)
        header.sectionClicked.connect(self._sort_clicked_column)
        self.preview_widget = FilePreviewWidget()
        self.metadata_table.itemSelectionChanged.connect(
            self._on_table_selection_changed
        )
        self.metadata_table.currentCellChanged.connect(self._on_current_cell_changed)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        header.setMinimumSectionSize(100)
        header.setResizeContentsPrecision(-1)
        header.setSectionsMovable(True)
        header.setFirstSectionMovable(False)
        header.sectionResized.connect(self._remember_column_width)
        header.sectionMoved.connect(self._remember_column_order)
        self.metadata_table.verticalHeader().hide()

        self.content_stack = QStackedWidget()
        self.empty_state_widget = self._create_empty_state()
        self.content_stack.addWidget(self.metadata_table)
        self.content_stack.addWidget(self.empty_state_widget)
        self.content_stack.setCurrentWidget(self.empty_state_widget)

        self.preview_container = QFrame()
        self.preview_container.setObjectName("previewPanel")
        self.preview_container.setFrameShape(QFrame.Shape.StyledPanel)
        preview_layout = QVBoxLayout(self.preview_container)
        preview_layout.setContentsMargins(10, 8, 10, 10)
        preview_layout.setSpacing(8)
        preview_header = QHBoxLayout()
        self.preview_title = QLabel("Preview")
        preview_title = self.preview_title
        preview_title_font = QFont(preview_title.font())
        preview_title_font.setBold(True)
        preview_title.setFont(preview_title_font)
        preview_header.addWidget(preview_title)
        preview_header.addStretch()
        self.close_preview_button = QToolButton()
        self.close_preview_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogCloseButton)
        )
        self.close_preview_button.setToolTip("Close preview")
        self.close_preview_button.setAccessibleName("Close preview")
        self.close_preview_button.setAutoRaise(True)
        self.close_preview_button.clicked.connect(self._close_preview)
        preview_header.addWidget(self.close_preview_button)
        preview_layout.addLayout(preview_header)
        preview_layout.addWidget(self.preview_widget, 1)
        self.preview_container.hide()

        self.comparison_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.comparison_splitter.addWidget(self.content_stack)
        self.comparison_splitter.addWidget(self.preview_container)
        self.comparison_splitter.setStretchFactor(0, 4)
        self.comparison_splitter.setStretchFactor(1, 1)
        self.comparison_splitter.setSizes([780, 260])

        title_label = QLabel("Metadata comparison")
        title_font = QFont(title_label.font())
        title_font.setPointSize(title_font.pointSize() + 5)
        title_font.setBold(True)
        title_label.setFont(title_font)
        title_label.setAccessibleName("Metadata comparison")
        subtitle_label = QLabel(
            "Compare files side by side, inspect differences, and export results."
        )
        subtitle_label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(title_label)
        heading.addWidget(subtitle_label)

        header = QHBoxLayout()
        header.addLayout(heading)
        header.addStretch()
        header.addWidget(self.select_files_button)
        header.addWidget(self.import_button)
        header.addWidget(self.export_button)

        controls_frame = QFrame()
        controls_frame.setObjectName("controlTray")
        controls_frame.setFrameShape(QFrame.Shape.StyledPanel)
        controls = QVBoxLayout(controls_frame)
        controls.setContentsMargins(10, 6, 10, 6)
        compare_tools = QHBoxLayout()
        compare_tools.setSpacing(18)
        highlight_box = QVBoxLayout()
        highlight_box.setSpacing(0)
        highlight_box.addWidget(self.highlight_differences_checkbox)
        self.difference_scope_label = QLabel(
            "Colors cells whose values differ between the files in this file group."
        )
        self.difference_scope_label.setWordWrap(True)
        self.difference_scope_label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        highlight_box.addWidget(self.difference_scope_label)
        compare_tools.addLayout(highlight_box, 2)
        group_box = QVBoxLayout()
        group_box.setSpacing(0)
        group_row = QHBoxLayout()
        group_row.addWidget(QLabel("File group"))
        group_row.addWidget(self.category_selector, 1)
        group_box.addLayout(group_row)
        group_help = QLabel("Files are grouped by type so tables stay comparable.")
        group_help.setWordWrap(True)
        group_help.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        group_box.addWidget(group_help)
        compare_tools.addLayout(group_box, 2)
        controls.addLayout(compare_tools)
        table_tools = QHBoxLayout()
        table_tools.setSpacing(18)
        columns_box = QVBoxLayout()
        columns_box.setSpacing(0)
        columns_row = QHBoxLayout()
        columns_row.addWidget(self.column_filter_button)
        columns_row.addWidget(self.return_to_file_button)
        columns_row.addStretch()
        columns_box.addLayout(columns_row)
        self.column_help_label = QLabel(
            "Choose which metadata fields appear as columns. Sort or filter from a column header's drop-down."
        )
        self.column_help_label.setWordWrap(True)
        self.column_help_label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        columns_box.addWidget(self.column_help_label)
        table_tools.addLayout(columns_box, 1)
        table_tools.addWidget(self.installation_button)
        controls.addLayout(table_tools)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFrameShadow(QFrame.Shadow.Sunken)

        layout = QVBoxLayout()
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        layout.addLayout(header)
        layout.addWidget(divider)
        layout.addWidget(controls_frame)
        self.difference_legend = QLabel()
        self.difference_legend.setWordWrap(True)
        self.difference_legend.setTextFormat(Qt.TextFormat.PlainText)
        self.difference_legend.setAccessibleName("Difference highlighting legend")
        self.difference_legend.hide()
        layout.addWidget(self.difference_legend)
        self.preview_hint = QLabel()
        self.preview_hint.setWordWrap(True)
        self.preview_hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        self.preview_hint.setAccessibleName("Preview hint")
        self.preview_hint.hide()
        layout.addWidget(self.preview_hint)
        layout.addWidget(self.status_label)
        layout.addWidget(self.progress_bar)

        # Persistent action area directly above the file list.
        self.action_bar = QFrame()
        self.action_bar.setObjectName("actionBar")
        self.action_bar.setFrameShape(QFrame.Shape.StyledPanel)
        action_layout = QHBoxLayout(self.action_bar)
        action_layout.setContentsMargins(12, 8, 12, 8)
        action_text = QVBoxLayout()
        action_text.setSpacing(0)
        self.selection_summary_label = QLabel("No files loaded yet")
        summary_font = QFont(self.selection_summary_label.font())
        summary_font.setBold(True)
        self.selection_summary_label.setFont(summary_font)
        self.selection_summary_label.setAccessibleName("Selection summary")
        self.batch_hint_label = QLabel(
            "Batch edit: update metadata and keywords, adjust dates or location, manage color profiles and privacy, or organize files. Preview every change before anything is written."
        )
        self.batch_hint_label.setWordWrap(True)
        self.batch_hint_label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        action_text.addWidget(self.selection_summary_label)
        action_text.addWidget(self.batch_hint_label)
        action_layout.addLayout(action_text, 1)
        action_layout.addWidget(self.remove_selected_button)
        self.batch_edit_button.setObjectName("primaryAction")
        action_layout.addWidget(self.batch_edit_button)
        layout.addWidget(self.action_bar)
        layout.addWidget(self.comparison_splitter, 1)

        compare_tab = QWidget()
        compare_tab.setLayout(layout)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabPosition(QTabWidget.TabPosition.West)
        self.tabs.setIconSize(QSize(20, 20))
        compare_icon = self.style().standardIcon(
            QStyle.StandardPixmap.SP_FileDialogDetailedView
        )
        self.tabs.addTab(
            compare_tab,
            compare_icon,
            "",
        )
        self.tabs.setTabToolTip(0, "View & Compare")
        self.tabs.setTabWhatsThis(0, "Select files and compare their metadata.")
        self.tabs.tabBar().hide()

        self.activity_bar = QWidget()
        self.activity_bar.setFixedWidth(48)
        self.activity_layout = QVBoxLayout(self.activity_bar)
        self.activity_layout.setContentsMargins(4, 8, 4, 8)
        self.activity_layout.setSpacing(4)

        self.view_button = QToolButton()
        self.view_button.setIcon(compare_icon)
        self.view_button.setIconSize(QSize(20, 20))
        self.view_button.setToolTip("View & Compare")
        self.view_button.setAccessibleName("View and compare")
        self.view_button.setCheckable(True)
        self.view_button.setChecked(True)
        self.view_button.setAutoRaise(True)
        self.view_button.clicked.connect(lambda: self.tabs.setCurrentIndex(0))
        self.activity_layout.addWidget(self.view_button)
        self.activity_layout.addStretch()

        self.settings_button = QToolButton()
        self.settings_button.setText("⚙")
        self.settings_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        settings_font = QFont(self.settings_button.font())
        settings_font.setPointSize(20)
        self.settings_button.setFont(settings_font)
        self.settings_button.setToolTip("Settings")
        self.settings_button.setAccessibleName("Settings")
        self.settings_button.setAutoRaise(True)
        self.settings_button.clicked.connect(self._open_settings)
        self.activity_layout.addWidget(self.settings_button)

        central_widget = QWidget()
        central_layout = QHBoxLayout(central_widget)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(self.activity_bar)
        central_layout.addWidget(self.tabs, 1)
        self.setCentralWidget(central_widget)

        self.process = QProcess(self)
        self.process.finished.connect(self._on_process_finished)
        self.process.errorOccurred.connect(self._on_process_error)
        application.paletteChanged.connect(self._on_application_palette_changed)
        application.styleHints().colorSchemeChanged.connect(
            self._on_system_color_scheme_changed
        )

        if self.exiftool_path:
            self.status_label.setText("Choose files to compare.")
            self.installation_button.hide()
        else:
            self.status_label.setText(
                "ExifTool was not found. Install it to inspect file metadata."
            )
            self.select_files_button.setEnabled(False)
            self.empty_choose_files_button.setEnabled(False)

    def _create_empty_state(self) -> QFrame:
        """Create a helpful landing panel for an empty comparison."""
        empty_state = QFrame()
        empty_state.setAccessibleName("No comparison loaded")
        empty_state.setAccessibleDescription(
            "Choose files to extract metadata or import an existing comparison."
        )

        content = QVBoxLayout(empty_state)
        content.setContentsMargins(32, 32, 32, 32)
        content.setSpacing(12)
        content.addStretch(3)

        icon = QLabel()
        icon.setPixmap(metadata_icon(QApplication.palette()))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        content.addWidget(icon)

        title = QLabel("Start a metadata comparison")
        title_font = QFont(title.font())
        title_font.setPointSize(title_font.pointSize() + 3)
        title_font.setBold(True)
        title.setFont(title_font)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        content.addWidget(title)

        description = QLabel(
            "Choose files to inspect with ExifTool, or import a CSV or JSON export."
        )
        description.setWordWrap(True)
        description.setAlignment(Qt.AlignmentFlag.AlignCenter)
        description.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        content.addWidget(description)

        actions = QHBoxLayout()
        actions.addStretch()
        self.empty_choose_files_button = QPushButton("Choose files")
        self.empty_choose_files_button.setObjectName("primaryAction")
        self.empty_choose_files_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogOpenButton)
        )
        self.empty_choose_files_button.setEnabled(bool(self.exiftool_path))
        self.empty_choose_files_button.clicked.connect(self._choose_files)
        actions.addWidget(self.empty_choose_files_button)
        self.empty_import_button = QPushButton("Import metadata…")
        self.empty_import_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogOpenButton)
        )
        self.empty_import_button.clicked.connect(self._import_metadata)
        actions.addWidget(self.empty_import_button)
        actions.addStretch()
        content.addLayout(actions)
        content.addStretch(4)
        return empty_state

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

        self._extraction_running = True
        self.metadata_table.clearSelection()
        self.remove_selected_button.setEnabled(False)
        self.category_selector.setEnabled(False)
        self.column_filter_button.setEnabled(False)
        self.select_files_button.setEnabled(False)
        self.empty_choose_files_button.setEnabled(False)
        self.empty_import_button.setEnabled(False)
        self.import_button.setEnabled(False)
        self.export_button.setEnabled(False)
        self.status_label.setText(f"Extracting metadata from {len(file_paths)} files…")
        self.progress_bar.show()
        self.process.setProgram(self.exiftool_path or "exiftool")
        self.process.setArguments(["-json", "-G1", "-s", *file_paths])
        self.process.start()

    def _import_metadata(self) -> None:
        """Append metadata records from one or more JSON or CSV exports."""
        if self._extraction_running:
            return
        file_paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Import metadata",
            "",
            "Metadata exports (*.json *.csv);;JSON files (*.json);;CSV files (*.csv)",
        )
        if not file_paths:
            return

        try:
            records = [
                record
                for file_path in file_paths
                for record in load_metadata_export(Path(file_path))
            ]
        except (OSError, UnicodeDecodeError, ValueError) as error:
            self.status_label.setText(f"Could not import metadata: {error}")
            return

        if not records:
            self.status_label.setText("The selected files contained no metadata.")
            return
        self._append_metadata_records(records)
        self.status_label.setText(f"Imported metadata for {len(records)} files.")

    def _export_metadata(self) -> None:
        """Export all loaded comparison records to JSON or CSV."""
        if self._extraction_running or not self.metadata_records:
            return

        file_path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export metadata comparison",
            "metadata-comparison.json",
            "JSON files (*.json);;CSV files (*.csv)",
            "JSON files (*.json)",
        )
        if not file_path:
            return

        target = Path(file_path)
        suffix = target.suffix.casefold()
        if suffix not in {".json", ".csv"}:
            suffix = ".csv" if selected_filter.startswith("CSV") else ".json"
        if target.suffix.casefold() != suffix:
            target = (
                target.with_suffix(suffix)
                if target.suffix
                else target.with_name(f"{target.name}{suffix}")
            )
        if suffix == ".json":
            content = serialize_metadata_json(self.metadata_records)
        else:
            content = serialize_metadata_csv(self.metadata_records)

        try:
            target.write_text(content, encoding="utf-8")
        except OSError as error:
            self.status_label.setText(f"Could not export metadata: {error}")
            return
        self.status_label.setText(
            f"Exported metadata for {len(self.metadata_records)} files "
            f"to {target.name}."
        )

    def _on_process_finished(
        self,
        exit_code: int,
        exit_status: QProcess.ExitStatus,
    ) -> None:
        """Display extracted metadata or a useful ExifTool failure message."""
        self._set_extraction_finished()
        error_text = (
            bytes(self.process.readAllStandardError().data())
            .decode(
                "utf-8",
                errors="replace",
            )
            .strip()
        )

        if exit_status != QProcess.ExitStatus.NormalExit:
            self.status_label.setText(f"Metadata extraction failed: {error_text}")
            return

        output = bytes(self.process.readAllStandardOutput().data())
        try:
            records = parse_metadata_json(output)
        except ValueError as error:
            self.status_label.setText(f"Metadata extraction failed: {error_text or error}")
            return

        self._append_metadata_records(records)
        message = f"Loaded metadata for {len(records)} files."
        if exit_code:
            message += f" Some files had problems: {error_text}"
        self.status_label.setText(message)

    def _on_process_error(self, error: QProcess.ProcessError) -> None:
        """Report process startup failures and restore the file picker."""
        if error == QProcess.ProcessError.FailedToStart:
            self._set_extraction_finished()
            self.status_label.setText(
                f"Could not start ExifTool: {self.process.errorString()}"
            )

    def _set_extraction_finished(self) -> None:
        """Restore controls after an extraction attempt."""
        self._extraction_running = False
        self.progress_bar.hide()
        self.select_files_button.setEnabled(bool(self.exiftool_path))
        self.empty_choose_files_button.setEnabled(bool(self.exiftool_path))
        self.empty_import_button.setEnabled(True)
        self.import_button.setEnabled(True)
        self.export_button.setEnabled(bool(self.metadata_records))
        self.category_selector.setEnabled(bool(self.metadata_groups))
        group = self.metadata_groups.get(self.active_metadata_group or "")
        self.column_filter_button.setEnabled(bool(group and group.available_columns))
        self._update_remove_selected_button()

    def _append_metadata_records(self, records: list[MetadataFile]) -> None:
        """Append new extraction results to files already in the comparison."""
        if records:
            self._populate_metadata_table([*self.metadata_records, *records])

    def _populate_metadata_table(self, records: list[MetadataFile]) -> None:
        """Group files according to the selected policy and prepare their tables."""
        self.metadata_records = list(records)
        self.batch_edit_button.setText(f"Review batch edits… ({len(records)} files)")
        self.export_button.setEnabled(bool(records))
        self.batch_edit_button.setEnabled(bool(records))
        self.highlight_differences_checkbox.setEnabled(bool(records))
        grouped_records: dict[str, list[MetadataFile]] = {}
        for record in self.metadata_records:
            group_name = metadata_group(record.path, self.grouping_policy)
            grouped_records.setdefault(group_name, []).append(record)

        previous_groups = self.metadata_groups
        self.metadata_groups = {}
        for category, group_records in grouped_records.items():
            available_columns = metadata_columns(group_records)
            available_set = set(available_columns)
            previous = previous_groups.get(category)
            previous_columns = set(previous.available_columns) if previous else set()
            previous_selection = previous.selected_columns if previous else set()
            selected_columns = (previous_selection & available_set) | (
                available_set - previous_columns
            )
            column_order: list[str | None] = (
                list(previous.column_order) if previous else [None]
            )
            for tag in available_columns:
                if tag not in column_order:
                    column_order.append(tag)
            column_filters = (
                {
                    column: set(values)
                    for column, values in previous.column_filters.items()
                    if column is None or column in available_set
                }
                if previous
                else {}
            )
            sort_column = previous.sort_column if previous else None
            sort_active = (
                previous.sort_active
                and (sort_column is None or sort_column in available_set)
                if previous
                else False
            )

            self.metadata_groups[category] = MetadataGroup(
                records=group_records,
                available_columns=available_columns,
                selected_columns=selected_columns,
                column_order=column_order,
                column_filters=column_filters,
                sort_column=sort_column,
                sort_order=(
                    previous.sort_order if previous else Qt.SortOrder.AscendingOrder
                ),
                sort_active=sort_active,
            )

        self.category_selector.blockSignals(True)
        self.category_selector.clear()
        for category, group in sorted(self.metadata_groups.items()):
            label = f"{category} ({len(group.records)})"
            self.category_selector.addItem(label, category)
            self.category_selector.setItemData(
                self.category_selector.count() - 1,
                label,
                Qt.ItemDataRole.ToolTipRole,
            )

        if self.active_metadata_group not in self.metadata_groups:
            self.active_metadata_group = (
                next(iter(sorted(self.metadata_groups)))
                if self.metadata_groups
                else None
            )
        if self.active_metadata_group is not None:
            self.category_selector.setCurrentIndex(
                self.category_selector.findData(self.active_metadata_group)
            )
            self._fit_category_selector()
        self.category_selector.blockSignals(False)
        self.category_selector.setEnabled(bool(self.metadata_groups))
        if self.active_metadata_group is not None:
            self._activate_metadata_group(self.active_metadata_group)
        else:
            self.column_filter_button.setEnabled(False)
            self._render_metadata_table()
        self._update_remove_selected_button()

    def _update_remove_selected_button(self) -> None:
        """Enable removal only when rows are selected and extraction is idle."""
        selected_rows = self.metadata_table.selectionModel().selectedRows()
        self.remove_selected_button.setEnabled(
            not self._extraction_running and bool(selected_rows)
        )
        self._update_batch_button()

    def _scoped_records(self) -> list[MetadataFile]:
        """Selected rows, otherwise the visible rows of the current group."""
        table = self.metadata_table
        rows = [i.row() for i in table.selectionModel().selectedRows()] or [
            row for row in range(table.rowCount()) if not table.isRowHidden(row)
        ]
        return [rec for row in rows if (rec := self._record_for_table_row(row)) is not None]

    def _update_batch_button(self) -> None:
        count = len(self._scoped_records())
        self.batch_edit_button.setText(f"Review batch edits… ({count} files)")
        self.batch_edit_button.setEnabled(
            bool(count and self.exiftool_path) and not self._extraction_running
        )
        selected = len(self.metadata_table.selectionModel().selectedRows())
        if not count:
            summary = "No files loaded yet. Choose files to enable batch editing."
        elif selected:
            summary = f"{selected} file(s) selected. Batch edit will start with these."
        else:
            summary = f"No rows selected. Batch edit will start with all {count} file(s) in this group."
        self.selection_summary_label.setText(summary)
        self.batch_edit_button.setAccessibleDescription(summary)

    def _read_fresh(self, records: list[MetadataFile]) -> dict[Path, MetadataFile]:
        """Read current metadata from disk; imported values are never edited."""
        paths = [
            str(rec.path) for rec in records
            if Path(rec.path).is_absolute() and Path(rec.path).is_file()
        ]
        if not paths or not self.exiftool_path:
            return {}
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            output = subprocess.run(
                [self.exiftool_path, "-json", "-G1", "-s", *paths],
                capture_output=True,
                timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
            return {Path(rec.path): rec for rec in parse_metadata_json(output)}
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return {}
        finally:
            QApplication.restoreOverrideCursor()

    def _on_table_selection_changed(self) -> None:
        """Refresh row actions and preview when table selection changes."""
        self._update_remove_selected_button()
        self._update_file_preview()

    def _on_current_cell_changed(
        self,
        _current_row: int,
        _current_column: int,
        _previous_row: int,
        _previous_column: int,
    ) -> None:
        """Refresh the preview when the current table row changes."""
        self._update_file_preview()

    def _update_file_preview(self) -> None:
        """Show the selected row in the preview panel and keep the hint in sync."""
        self._show_preview_for_selection()
        self._update_preview_hint()

    def _update_preview_hint(self) -> None:
        """Tell the user how to open, or that they are looking at, a preview."""
        if self.active_metadata_group is None or not self.metadata_records:
            self.preview_hint.hide()
            return
        self.preview_hint.show()
        if self.preview_container.isHidden():
            self.preview_hint.setText(
                "Tip: click a file row to preview it beside the table (images, video and PDFs)."
            )
        else:
            self.preview_hint.setText(
                "Previewing the selected file on the right. Use × in the preview panel to close it."
            )

    def _show_preview_for_selection(self) -> None:
        """Show the current selected row in the preview panel."""
        if self.active_metadata_group is None:
            self.preview_widget.clear_preview()
            return

        group = self.metadata_groups.get(self.active_metadata_group)
        selected_rows = self.metadata_table.selectionModel().selectedRows()
        if group is None or not selected_rows:
            self.preview_widget.clear_preview()
            self.preview_container.hide()
            return

        row = self.metadata_table.currentRow()
        if row not in {index.row() for index in selected_rows}:
            row = selected_rows[0].row()
        record = self._record_for_table_row(row)
        if record is not None:
            self.preview_title.setText(f"Preview — {Path(record.path).name}")
            self.preview_title.setToolTip(record.path)
            self.preview_widget.show_file(record.path)
            if self.preview_container.isHidden():
                self.preview_container.show()
                total_width = self.comparison_splitter.width()
                preview_width = min(360, max(240, total_width // 4))
                self.comparison_splitter.setSizes(
                    [max(1, total_width - preview_width), preview_width]
                )
        else:
            self.preview_widget.clear_preview()
            self.preview_container.hide()

    def _close_preview(self) -> None:
        """Close the preview and clear its current row selection."""
        self.metadata_table.clearSelection()
        self.preview_widget.clear_preview()
        self.preview_container.hide()

    def _on_application_palette_changed(self, _palette: QPalette) -> None:
        """Refresh value colors when the system theme changes at runtime."""
        if self.theme_mode is ThemeMode.SYSTEM:
            self._apply_difference_highlighting()

    def _on_system_color_scheme_changed(self, _scheme: Qt.ColorScheme) -> None:
        """Restore Qt's system palette when the operating-system theme changes."""
        if self.theme_mode is not ThemeMode.SYSTEM:
            return

        application = QApplication.instance()
        if not isinstance(application, QApplication):
            raise RuntimeError("Metalens requires a QApplication instance.")
        apply_theme(application, ThemeMode.SYSTEM)
        self._apply_difference_highlighting()

    def _record_for_table_row(self, row: int) -> MetadataFile | None:
        if row < 0 or None not in self.displayed_metadata_columns:
            return None
        file_column = self.displayed_metadata_columns.index(None)
        item = self.metadata_table.item(row, file_column)
        if item is None:
            return None
        record_id = item.data(Qt.ItemDataRole.UserRole)
        return (
            self._records_by_id.get(record_id) if isinstance(record_id, int) else None
        )

    def _show_column_filter_menu(
        self,
        logical_index: int,
        global_position: QPoint,
    ) -> None:
        group = self.metadata_groups.get(self.active_metadata_group or "")
        if group is None or not 0 <= logical_index < len(
            self.displayed_metadata_columns
        ):
            return

        column = self.displayed_metadata_columns[logical_index]
        header_item = self.metadata_table.horizontalHeaderItem(logical_index)
        column_label = header_item.text() if header_item is not None else "Column"
        menu = QMenu(self)
        sort_ascending = menu.addAction("Sort ascending")
        sort_descending = menu.addAction("Sort descending")
        menu.addSeparator()
        filter_values = menu.addAction("Filter by values…")
        clear_column = menu.addAction("Clear this column filter")
        clear_column.setEnabled(column in group.column_filters)
        clear_all = menu.addAction("Clear all filters")
        clear_all.setEnabled(bool(group.column_filters))

        selected_action = menu.exec(global_position)
        if selected_action is sort_ascending:
            self._sort_metadata_column(logical_index, Qt.SortOrder.AscendingOrder)
        elif selected_action is sort_descending:
            self._sort_metadata_column(logical_index, Qt.SortOrder.DescendingOrder)
        elif selected_action is filter_values:
            self._edit_column_filter(column, column_label)
        elif selected_action is clear_column:
            self._clear_column_filter(column)
        elif selected_action is clear_all:
            self._clear_all_column_filters()

    def _sort_clicked_column(self, logical_index: int) -> None:
        group = self.metadata_groups.get(self.active_metadata_group or "")
        if group is None or not 0 <= logical_index < len(
            self.displayed_metadata_columns
        ):
            return

        column = self.displayed_metadata_columns[logical_index]
        if group.sort_active and group.sort_column == column:
            order = (
                Qt.SortOrder.DescendingOrder
                if group.sort_order == Qt.SortOrder.AscendingOrder
                else Qt.SortOrder.AscendingOrder
            )
        else:
            order = Qt.SortOrder.AscendingOrder
        self._sort_metadata_column(logical_index, order)

    def _sort_metadata_column(
        self,
        logical_index: int,
        order: Qt.SortOrder,
    ) -> None:
        group = self.metadata_groups.get(self.active_metadata_group or "")
        if group is None or not 0 <= logical_index < len(
            self.displayed_metadata_columns
        ):
            return

        group.sort_column = self.displayed_metadata_columns[logical_index]
        group.sort_order = order
        group.sort_active = True
        header = self.metadata_table.horizontalHeader()
        if isinstance(header, FilterableHeaderView):
            header.set_sort_state(logical_index, order)
        self.metadata_table.sortItems(logical_index, order)
        self._refresh_active_filters(clear_selection=False)

    def _edit_column_filter(self, column: str | None, label: str) -> None:
        group = self.metadata_groups.get(self.active_metadata_group or "")
        if group is None:
            return

        values = sorted(
            {self._filter_value(record, column) for record in group.records},
            key=lambda value: (value != "", value.casefold()),
        )
        dialog = MetadataValueFilterDialog(
            label,
            values,
            group.column_filters.get(column),
            self,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            selected_values = dialog.selected_values
            if selected_values >= set(values):
                group.column_filters.pop(column, None)
            else:
                group.column_filters[column] = selected_values
            self._refresh_active_filters()

    def _clear_column_filter(self, column: str | None) -> None:
        group = self.metadata_groups.get(self.active_metadata_group or "")
        if group is not None:
            group.column_filters.pop(column, None)
            self._refresh_active_filters()

    def _clear_all_column_filters(self) -> None:
        group = self.metadata_groups.get(self.active_metadata_group or "")
        if group is not None:
            group.column_filters.clear()
            self._refresh_active_filters()

    def _refresh_active_filters(self, *, clear_selection: bool = True) -> None:
        group = self.metadata_groups.get(self.active_metadata_group or "")
        if group is None:
            return

        header = self.metadata_table.horizontalHeader()
        if isinstance(header, FilterableHeaderView):
            active_sections = {
                self.displayed_metadata_columns.index(column)
                for column in group.column_filters
                if column in self.displayed_metadata_columns
            }
            header.set_active_filters(active_sections)

        for row in range(self.metadata_table.rowCount()):
            record = self._record_for_table_row(row)
            visible = record is not None and all(
                self._filter_value(record, column) in selected_values
                for column, selected_values in group.column_filters.items()
            )
            self.metadata_table.setRowHidden(row, not visible)
        selected_rows = self.metadata_table.selectionModel().selectedRows()
        if clear_selection or any(
            self.metadata_table.isRowHidden(index.row()) for index in selected_rows
        ):
            self.metadata_table.clearSelection()
        self._update_batch_button()

    @staticmethod
    def _filter_value(record: MetadataFile, column: str | None) -> str:
        if column is None:
            return Path(record.path).name
        return format_metadata_value(record.tags.get(column))

    def _remove_selected_files(self) -> None:
        """Remove selected rows from the active group and update all tables."""
        if self._extraction_running or self.active_metadata_group is None:
            return

        group = self.metadata_groups.get(self.active_metadata_group)
        if group is None:
            return

        selected_rows = self.metadata_table.selectionModel().selectedRows()
        selected_records = {
            id(record)
            for index in selected_rows
            if (record := self._record_for_table_row(index.row())) is not None
        }
        if not selected_records:
            return

        remaining_records = [
            record
            for record in self.metadata_records
            if id(record) not in selected_records
        ]
        removed_count = len(self.metadata_records) - len(remaining_records)
        self._populate_metadata_table(remaining_records)
        self.status_label.setText(
            f"Removed {removed_count} file(s) from the comparison."
        )

    def _open_settings(self) -> None:
        """Show settings and apply the grouping policy when accepted."""
        dialog = SettingsDialog(
            self.grouping_policy,
            self,
            theme_mode=self.theme_mode,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        policy = dialog.grouping_policy
        theme_mode = dialog.theme_mode
        if policy is self.grouping_policy and theme_mode is self.theme_mode:
            return

        grouping_changed = policy is not self.grouping_policy
        if grouping_changed:
            self.grouping_policy = policy
            self.settings.setValue("grouping_policy", policy.value)
        if theme_mode is not self.theme_mode:
            self.theme_mode = theme_mode
            self.settings.setValue("theme_mode", theme_mode.value)
            application_instance = QApplication.instance()
            if not isinstance(application_instance, QApplication):
                raise RuntimeError("Metalens requires a QApplication instance.")
            application = application_instance
            apply_theme(application, theme_mode)
        if grouping_changed and self.metadata_records:
            self._populate_metadata_table(self.metadata_records)

    def _open_batch_workflow(self) -> None:
        """Open staged batch editing for the currently loaded comparison files."""
        if not self.metadata_records:
            return
        scoped = {Path(rec.path) for rec in self._scoped_records()}
        fresh = self._read_fresh(self.metadata_records)
        if not fresh:
            self.status_label.setText("Could not read these files from disk, so they cannot be edited.")
            return
        dialog = BatchWorkflowDialog(
            list(fresh.values()),
            self,
            preselected=scoped,
            exiftool_path=self.exiftool_path,
        )
        dialog.exec()
        if dialog.report is not None:
            path_mapping = application_refresh_mapping(dialog.report)
            if path_mapping:
                self.metadata_records = [
                    MetadataFile(
                        path=str(path_mapping.get(Path(record.path), Path(record.path))),
                        tags=dict(record.tags),
                    )
                    for record in self.metadata_records
                ]
            fresh = self._read_fresh(self.metadata_records)
        self._populate_metadata_table(
            [fresh.get(Path(record.path), record) for record in self.metadata_records]
        )
        stale = sum(Path(rec.path) not in fresh for rec in self.metadata_records)
        self.status_label.setText(
            f"{stale} file(s) could not be read from disk; their values may be out of date."
            if stale else "Metadata reloaded from disk."
        )

    def _on_category_changed(self, index: int) -> None:
        """Switch the table to the selected file-type group."""
        category = self.category_selector.itemData(index)
        if isinstance(category, str):
            self._activate_metadata_group(category)

    def _activate_metadata_group(self, category: str) -> None:
        """Display a group's files and enable its available column controls."""
        if category not in self.metadata_groups:
            return
        self.active_metadata_group = category
        group = self.metadata_groups[category]
        self.column_filter_button.setEnabled(bool(group.available_columns))
        self._render_metadata_table()

    def _fit_category_selector(self) -> None:
        """Size the selector to its longest actual category label."""
        metrics = self.category_selector.fontMetrics()
        widest_label = max(
            metrics.horizontalAdvance(self.category_selector.itemText(index))
            for index in range(self.category_selector.count())
        )
        current_label = metrics.horizontalAdvance(self.category_selector.currentText())
        decoration_width = max(
            0,
            self.category_selector.sizeHint().width() - current_label,
        )
        required_width = widest_label + decoration_width
        self.category_selector.setMinimumWidth(required_width)
        self.category_selector.view().setMinimumWidth(required_width)

    def _render_metadata_table(self) -> None:
        """Render the current files using the selected metadata columns."""
        group = self.metadata_groups.get(self.active_metadata_group or "")
        if group is None:
            self.content_stack.setCurrentWidget(self.empty_state_widget)
            self._records_by_id = {}
            self.preview_widget.clear_preview()
            self.preview_container.hide()
            self.metadata_table.clear()
            self.metadata_table.setRowCount(0)
            self.metadata_table.setColumnCount(0)
            self.displayed_metadata_columns = []
            header = self.metadata_table.horizontalHeader()
            if isinstance(header, FilterableHeaderView):
                header.set_active_filters(set())
                header.set_sort_state(None, Qt.SortOrder.AscendingOrder)
            self._update_remove_selected_button()
            self.difference_legend.hide()
            self._update_preview_hint()
            return

        self.content_stack.setCurrentWidget(self.metadata_table)
        self._rendering_metadata_table = True
        try:
            self._records_by_id = {id(record): record for record in group.records}
            self.preview_widget.clear_preview()
            self.preview_container.hide()
            self._reset_header_order()
            visible_tags = set(group.available_columns) & group.selected_columns
            displayed_columns = [
                tag for tag in group.column_order if tag is None or tag in visible_tags
            ]
            if None not in displayed_columns:
                displayed_columns.insert(0, None)
            for tag in group.available_columns:
                if tag in visible_tags and tag not in displayed_columns:
                    displayed_columns.append(tag)

            self.displayed_metadata_columns = displayed_columns
            columns = [tag for tag in displayed_columns if tag is not None]
            labels = metadata_column_labels(columns)
            self.metadata_table.clear()
            self.metadata_table.setRowCount(len(group.records))
            self.metadata_table.setColumnCount(len(displayed_columns))
            header_labels = []
            for tag in displayed_columns:
                if tag is None:
                    header_labels.append("File")
                else:
                    header_labels.append(labels[tag])
            self.metadata_table.setHorizontalHeaderLabels(header_labels)

            for row, record in enumerate(group.records):
                for column_index, tag in enumerate(displayed_columns):
                    if tag is None:
                        file_name = Path(record.path).name
                        item = SortableMetadataItem(
                            file_name,
                            file_name,
                            id(record),
                        )
                        item.setToolTip(record.path)
                    else:
                        if tag not in record.tags:
                            continue
                        value = format_metadata_value(record.tags[tag])
                        item = SortableMetadataItem(value, record.tags[tag])
                        item.setToolTip(value)
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.metadata_table.setItem(row, column_index, item)

            self.metadata_table.resizeColumnsToContents()
            for logical_index, column in enumerate(displayed_columns):
                width = self._column_widths.get(column)
                if width is not None:
                    self.metadata_table.setColumnWidth(logical_index, width)
            header = self.metadata_table.horizontalHeader()
            if isinstance(header, FilterableHeaderView):
                if (
                    group.sort_active
                    and group.sort_column in self.displayed_metadata_columns
                ):
                    sort_index = self.displayed_metadata_columns.index(
                        group.sort_column
                    )
                    header.set_sort_state(sort_index, group.sort_order)
                    self.metadata_table.sortItems(sort_index, group.sort_order)
                else:
                    header.set_sort_state(None, group.sort_order)
            self._apply_difference_highlighting()
            self._refresh_active_filters()
        finally:
            self._rendering_metadata_table = False
        self._update_preview_hint()

    def _apply_difference_highlighting(self, _enabled: bool = False) -> None:
        """Color metadata values so matching values share a color."""
        group = self.metadata_groups.get(self.active_metadata_group or "")
        if group is None:
            return

        application = QApplication.instance()
        if not isinstance(application, QApplication):
            raise RuntimeError("Metalens requires a QApplication instance.")

        differing_columns = 0
        compared_columns = 0
        for column_index, tag in enumerate(self.displayed_metadata_columns):
            if tag is None:
                continue

            values = [
                format_metadata_value(record.tags.get(tag)) for record in group.records
            ]
            compared_columns += 1
            if len(set(values)) > 1:
                differing_columns += 1
            value_brushes = (
                difference_value_brushes(application.palette(), values)
                if self.highlight_differences_checkbox.isChecked()
                else {}
            )

            for row in range(self.metadata_table.rowCount()):
                item = self.metadata_table.item(row, column_index)
                if item is not None:
                    record = self._record_for_table_row(row)
                    value = (
                        format_metadata_value(record.tags.get(tag))
                        if record is not None
                        else ""
                    )
                    brushes = value_brushes.get(value)
                    if brushes is None:
                        item.setBackground(QBrush())
                        item.setForeground(QBrush())
                    else:
                        background_brush, foreground_brush = brushes
                        item.setBackground(background_brush)
                        item.setForeground(foreground_brush)
        self._update_difference_legend(differing_columns, compared_columns)

    def _update_difference_legend(self, differing: int, compared: int) -> None:
        """Explain the color coding in words so color is never the only cue."""
        if not self.highlight_differences_checkbox.isChecked():
            self.difference_legend.setText(
                "Color key: highlighting is off. Turn on “Highlight differences” to color cells whose values differ."
            )
        else:
            self.difference_legend.setText(
                "Color key:  ■ Colored cell = this column differs between files; cells with the same color hold the same value.  "
                "□ No color = every file has the same value in this column.  "
                "Blank cell = that file has no such field.  "
                f"{differing} of {compared} columns differ. Every value is also shown as text."
            )
        self.difference_legend.show()

    def _reset_header_order(self) -> None:
        """Put existing sections in logical order before rebuilding the table."""
        header = self.metadata_table.horizontalHeader()
        for logical_index in range(header.count()):
            visual_index = header.visualIndex(logical_index)
            if visual_index != logical_index:
                header.moveSection(visual_index, logical_index)

    def _remember_column_order(
        self,
        _logical_index: int,
        _old_visual_index: int,
        _new_visual_index: int,
    ) -> None:
        """Preserve the visible header order when users drag columns."""
        if self._rendering_metadata_table:
            return

        active_group = self.active_metadata_group
        if active_group is None:
            return

        header = self.metadata_table.horizontalHeader()
        if header.count() != len(self.displayed_metadata_columns):
            return

        visible_order = [
            self.displayed_metadata_columns[header.logicalIndex(visual_index)]
            for visual_index in range(header.count())
        ]
        visible_columns = set(self.displayed_metadata_columns)
        hidden_order = [
            tag
            for tag in self.metadata_groups[active_group].column_order
            if tag not in visible_columns
        ]
        self.metadata_groups[active_group].column_order = visible_order + hidden_order

    def _remember_column_width(
        self,
        logical_index: int,
        _old_size: int,
        new_size: int,
    ) -> None:
        """Preserve user-adjusted widths by metadata column across groups."""
        if self._rendering_metadata_table or not 0 <= logical_index < len(
            self.displayed_metadata_columns
        ):
            return
        column = self.displayed_metadata_columns[logical_index]
        self._column_widths[column] = new_size

    def _show_column_filter(self) -> None:
        """Let the user choose which available metadata tags to display."""
        if self.active_metadata_group is None:
            return
        group = self.metadata_groups[self.active_metadata_group]
        labels = metadata_column_labels(group.available_columns)
        dialog = ColumnFilterDialog(
            labels,
            group.selected_columns,
            self,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            group.selected_columns = dialog.selected_columns
            self._render_metadata_table()

    def _show_installation_help(self) -> None:
        """Explain how to install ExifTool on the current operating system."""
        QMessageBox.information(
            self,
            "Install ExifTool",
            installation_instructions(),
        )


def _configure_application(application: QApplication) -> None:
    """Set the operating-system identity and icon for Metalens."""
    application.setApplicationName("Metalens")
    application.setApplicationDisplayName("Metalens")
    application.setOrganizationName("Metalens")
    application.setDesktopFileName("metalens")
    application.setWindowIcon(application_icon())


def main() -> int:
    """Create and run the Metalens application."""
    application = QApplication.instance()
    if application is None:
        application = QApplication(sys.argv)
    elif not isinstance(application, QApplication):
        raise RuntimeError("Metalens requires a QApplication instance.")
    _configure_application(application)
    window = MainWindow()
    window.show()
    return application.exec()
