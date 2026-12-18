"""UI controls and typed configuration builders for MetaLens' extended operations.

This module is deliberately a presentation/configuration adapter. Metadata
interpretation, compatibility checks, planning, invocation construction, and
verification remain in the existing backend service modules.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from metalens.advanced_removal import (
    AdvancedRemoveAllConfig,
    AdvancedRemoveAllPlan,
    build_advanced_remove_all_plan,
)
from metalens.core_metadata_operations import (
    COPY_CATEGORIES,
    DATE_FIELDS,
    DateShiftConfig as CoreDateShiftConfig,
    FIELD_DEFINITIONS,
    FieldDefinition,
    KeywordAction,
    KeywordConfig,
    MetadataCopyConfig,
    TextFieldEdit,
    TextFieldsConfig,
    WriteMode,
    core_operation,
    validate_core_metadata_operation,
)
from metalens.file_operations import (
    AmbiguousTimezonePolicy,
    build_directory_organization_plan,
    build_rename_plan,
    CollisionPolicy,
    DirectoryOrganizationConfig,
    MissingValuePolicy,
    RenameTemplateConfig,
)
from metalens.gpx import GpxError, parse_gpx_file
from metalens.icc_profiles import (
    IccProfileError,
    inspect_embedded_icc_profile,
    load_icc_profile_file,
)
from metalens.metadata import parse_metadata_json
from metalens.operations import (
    ChangePlan,
    FileTarget,
    GpxGeotagConfig,
    ICCProfileConfig,
    ICCProfileSourceKind,
    ManualGpsConfig,
    Operation,
    OperationType,
    ORIENTATION_LABELS,
    OrientationConfig,
    SAFE_REMOVAL_GROUPS,
    ScrubGpsConfig,
)

@dataclass
class _FieldControl:
    enabled: QCheckBox
    mode: QComboBox
    editor: QWidget
    standards: dict[str, QCheckBox]
    definition: FieldDefinition

@dataclass(frozen=True)
class ExtendedWorkflowConfig:
    """Validated configuration collected from the extended-operation tabs."""

    operations: tuple[Operation, ...]
    advanced_remove_all: AdvancedRemoveAllPlan | None
    path_plan: ChangePlan | None
    destination_root: Path | None

def _scrollable(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(widget)
    return area

def _read_metadata(path: Path, exiftool_path: str | None) -> dict[str, object]:
    """Read one source file with the application's configured ExifTool binary."""
    if not exiftool_path:
        raise ValueError("ExifTool is required to read metadata from this source file.")
    source = path.expanduser().resolve(strict=True)
    if not source.is_file():
        raise ValueError("Choose an existing regular source file.")
    try:
        result = subprocess.run(
            [exiftool_path, "-json", "-G1", "-s", "--", str(source)],
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"Could not read source metadata: {error}") from error
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(detail or "ExifTool could not read the source file.")
    records = parse_metadata_json(result.stdout)
    if len(records) != 1:
        raise ValueError("ExifTool did not return exactly one metadata record.")
    return records[0].tags

class ExtendedOperationsPanel(QWidget):
    """Tabbed editor for backend capabilities beyond the original basic batch UI."""

    def __init__(
        self,
        targets: list[FileTarget],
        *,
        exiftool_path: str | None = None,
        targets_provider: Callable[[], list[FileTarget]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.targets = list(targets)
        self.exiftool_path = exiftool_path
        self.targets_provider = targets_provider
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        heading = QLabel("Extended metadata operations")
        heading.setObjectName("subTitle")
        root.addWidget(heading)
        hint = QLabel(
            "Configure optional operations here. Every selected operation is added to the same "
            "four-step preview, confirmation, and results workflow."
        )
        hint.setWordWrap(True)
        hint.setProperty("role", "muted")
        root.addWidget(hint)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self._build_core_tab()
        self._build_location_tab()
        self._build_icc_tab()
        self._build_privacy_tab()
        self._build_organization_tab()

    # ------------------------------------------------------------------ layout
    @staticmethod
    def _section(title: str, description: str = "") -> tuple[QGroupBox, QVBoxLayout]:
        box = QGroupBox(title)
        layout = QVBoxLayout(box)
        if description:
            label = QLabel(description)
            label.setWordWrap(True)
            label.setProperty("role", "muted")
            layout.addWidget(label)
        return box, layout

    @staticmethod
    def _combo(values: tuple[tuple[str, object], ...]) -> QComboBox:
        combo = QComboBox()
        for label, value in values:
            combo.addItem(label, value)
        return combo

    @staticmethod
    def _choose_file(
        edit: QLineEdit,
        parent: QWidget,
        title: str,
        filters: str = "All files (*)",
    ) -> None:
        path, _ = QFileDialog.getOpenFileName(parent, title, edit.text(), filters)
        if path:
            edit.setText(path)

    @staticmethod
    def _file_row(edit: QLineEdit, button: QPushButton) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(edit, 1)
        layout.addWidget(button)
        return row

    # --------------------------------------------------------------- core editor
    def _build_core_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.field_controls: dict[str, _FieldControl] = {}
        text_box, text_layout = self._section(
            "Text metadata fields",
            "Select fields to edit. Supported standards and formats are checked by the planner for each file. "
            "Some logical fields share real tags; MetaLens warns about overlaps before preview.",
        )
        for definition in FIELD_DEFINITIONS.values():
            field_box = QWidget()
            field_layout = QVBoxLayout(field_box)
            field_layout.setContentsMargins(0, 4, 0, 4)
            top = QHBoxLayout()
            enabled = QCheckBox(definition.label)
            enabled.setToolTip(definition.description)
            mode = self._combo((
                ("Replace", WriteMode.REPLACE),
                ("Fill empty", WriteMode.FILL_EMPTY),
                ("Clear", "clear"),
            ))
            mode.setToolTip("Replace existing values, fill only empty tags, or clear selected tags.")
            top.addWidget(enabled)
            top.addStretch(1)
            top.addWidget(QLabel("Mode"))
            top.addWidget(mode)
            field_layout.addLayout(top)
            if definition.allow_multiline:
                editor: QWidget = QPlainTextEdit()
                editor.setMinimumHeight(54)
                editor.setMaximumHeight(94)
                editor.setPlaceholderText("Enter text; line breaks are supported for this field.")
                editor.setAccessibleName(f"{definition.label} value")
            else:
                editor = QLineEdit()
                editor.setPlaceholderText(f"Enter {definition.label.lower()}…")
                editor.setAccessibleName(f"{definition.label} value")
            field_layout.addWidget(editor)
            standards_row = QWidget()
            standards_layout = QHBoxLayout(standards_row)
            standards_layout.setContentsMargins(22, 0, 0, 0)
            standards_layout.addWidget(QLabel("Standards:"))
            standards: dict[str, QCheckBox] = {}
            for standard in dict.fromkeys(tag.standard for tag in definition.tags):
                check = QCheckBox(standard.upper())
                check.setChecked(True)
                check.setToolTip(f"Write the {standard.upper()} tag mapping for this field.")
                standards[standard] = check
                standards_layout.addWidget(check)
            standards_layout.addStretch(1)
            field_layout.addWidget(standards_row)
            for widget in (mode, editor, standards_row):
                widget.setEnabled(False)
            enabled.toggled.connect(mode.setEnabled)
            enabled.toggled.connect(standards_row.setEnabled)
            enabled.toggled.connect(editor.setEnabled)
            enabled.toggled.connect(self._refresh_overlap_warning)
            mode.currentIndexChanged.connect(
                lambda _index, e=editor, m=mode: e.setVisible(m.currentData() != "clear")
            )
            mode.currentIndexChanged.connect(self._refresh_overlap_warning)
            for check in standards.values():
                check.toggled.connect(self._refresh_overlap_warning)
            self.field_controls[definition.key] = _FieldControl(
                enabled=enabled,
                mode=mode,
                editor=editor,
                standards=standards,
                definition=definition,
            )
            text_layout.addWidget(field_box)
        self.overlap_warning = QLabel()
        self.overlap_warning.setWordWrap(True)
        self.overlap_warning.setProperty("role", "warning")
        text_layout.addWidget(self.overlap_warning)
        layout.addWidget(text_box)

        keyword_box, keyword_layout = self._section(
            "Keywords",
            "Manage IPTC Keywords and XMP dc:Subject independently. Use commas or new lines between values.",
        )
        self.keywords_enabled = QCheckBox("Enable keyword operation")
        keyword_layout.addWidget(self.keywords_enabled)
        keyword_form = QFormLayout()
        self.keyword_action = self._combo((
            ("Replace", KeywordAction.REPLACE),
            ("Append", KeywordAction.APPEND),
            ("Remove selected keywords", KeywordAction.REMOVE),
        ))
        keyword_form.addRow("Action", self.keyword_action)
        self.keyword_values = QPlainTextEdit()
        self.keyword_values.setPlaceholderText("keyword one, keyword two\nkeyword three")
        self.keyword_values.setMaximumHeight(72)
        keyword_form.addRow("Keywords", self.keyword_values)
        standards_row = QWidget()
        standards_layout = QHBoxLayout(standards_row)
        standards_layout.setContentsMargins(0, 0, 0, 0)
        self.keyword_iptc = QCheckBox("IPTC")
        self.keyword_iptc.setChecked(True)
        self.keyword_xmp = QCheckBox("XMP")
        self.keyword_xmp.setChecked(True)
        standards_layout.addWidget(self.keyword_iptc)
        standards_layout.addWidget(self.keyword_xmp)
        standards_layout.addStretch(1)
        keyword_form.addRow("Standards", standards_row)
        keyword_layout.addLayout(keyword_form)
        for widget in (self.keyword_action, self.keyword_values, standards_row):
            widget.setEnabled(False)
        self.keywords_enabled.toggled.connect(self.keyword_action.setEnabled)
        self.keywords_enabled.toggled.connect(self.keyword_values.setEnabled)
        self.keywords_enabled.toggled.connect(standards_row.setEnabled)
        layout.addWidget(keyword_box)

        date_box, date_layout = self._section(
            "Date and time adjustments",
            "Apply a signed wall-clock adjustment to selected date tags. Positive values move later; negative values move earlier.",
        )
        self.dates_enabled = QCheckBox("Enable date/time adjustment")
        date_layout.addWidget(self.dates_enabled)
        self.date_checks: dict[str, QCheckBox] = {}
        date_grid = QWidget()
        date_grid_layout = QVBoxLayout(date_grid)
        date_grid_layout.setContentsMargins(20, 0, 0, 0)
        for name, definition in DATE_FIELDS.items():
            check = QCheckBox(f"{name} — {definition.standard.upper()}")
            self.date_checks[name] = check
            date_grid_layout.addWidget(check)
        self.date_days = QSpinBox()
        self.date_days.setRange(-3650, 3650)
        self.date_hours = QSpinBox()
        self.date_hours.setRange(-87600, 87600)
        self.date_minutes = QSpinBox()
        self.date_minutes.setRange(-525600, 525600)
        self.date_seconds = QSpinBox()
        self.date_seconds.setRange(-31536000, 31536000)
        date_form = QFormLayout()
        date_form.addRow("Days", self.date_days)
        date_form.addRow("Hours", self.date_hours)
        date_form.addRow("Minutes", self.date_minutes)
        date_form.addRow("Seconds", self.date_seconds)
        date_grid_layout.addLayout(date_form)
        self.preserve_file_modify = QCheckBox("Preserve the file-system modification time")
        self.preserve_file_modify.setChecked(True)
        date_grid_layout.addWidget(self.preserve_file_modify)
        date_layout.addWidget(date_grid)
        self.dates_enabled.toggled.connect(date_grid.setEnabled)
        date_grid.setEnabled(False)
        layout.addWidget(date_box)

        copy_box, copy_layout = self._section(
            "Selective metadata copying",
            "Copy supported categories or exact additional tags from a source file. GPS is excluded unless explicitly opted in.",
        )
        self.copy_enabled = QCheckBox("Enable selective metadata copy")
        copy_layout.addWidget(self.copy_enabled)
        self.copy_source = QLineEdit()
        self.copy_source.setPlaceholderText("Choose a source image or document…")
        browse_source = QPushButton("Browse…")
        browse_source.clicked.connect(lambda: self._choose_file(self.copy_source, self, "Choose metadata source"))
        copy_form = QFormLayout()
        copy_form.addRow("Source file", self._file_row(self.copy_source, browse_source))
        self.copy_categories: dict[str, QCheckBox] = {}
        categories = QWidget()
        categories_layout = QVBoxLayout(categories)
        categories_layout.setContentsMargins(0, 0, 0, 0)
        for key in COPY_CATEGORIES:
            label = key.replace("_", " ").title()
            check = QCheckBox(label + (" (GPS data)" if key == "gps" else ""))
            self.copy_categories[key] = check
            categories_layout.addWidget(check)
        copy_form.addRow("Categories", categories)
        self.copy_extra_tags = QLineEdit()
        self.copy_extra_tags.setPlaceholderText("e.g. EXIF:LensModel, XMP-dc:Source")
        copy_form.addRow("Additional tags", self.copy_extra_tags)
        self.copy_include_gps = QCheckBox("I explicitly want to copy GPS data")
        copy_form.addRow("GPS opt-in", self.copy_include_gps)
        self.copy_overwrite = QCheckBox("Overwrite values already present in destination files")
        copy_form.addRow("Destination values", self.copy_overwrite)
        self.copy_group = QWidget()
        self.copy_group.setLayout(copy_form)
        self.copy_group.setEnabled(False)
        self.copy_enabled.toggled.connect(self.copy_group.setEnabled)
        copy_layout.addWidget(self.copy_group)
        layout.addWidget(copy_box)
        layout.addStretch(1)
        self.tabs.addTab(_scrollable(page), "Basic metadata")

    def _refresh_overlap_warning(self, *_args: object) -> None:
        selected: dict[str, list[str]] = {}
        for key, controls in self.field_controls.items():
            if not controls.enabled.isChecked():
                continue
            definition = controls.definition
            standards = {
                name for name, check in controls.standards.items() if check.isChecked()
            }
            tags = [tag.tag for tag in definition.tags if tag.standard in standards]
            for tag in tags:
                selected.setdefault(tag, []).append(definition.label)
        overlaps = [
            f"{tag} is shared by {', '.join(labels)}"
            for tag, labels in selected.items()
            if len(labels) > 1
        ]
        self.overlap_warning.setText(
            "Overlapping logical fields: " + "; ".join(overlaps)
            + ". Select only one logical field for each shared underlying tag before previewing."
            if overlaps else ""
        )

    # ----------------------------------------------------------- GPS/location
    def _build_location_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        gps_box, gps_layout = self._section(
            "GPS assignment",
            "Choose one source. Signed decimal coordinates are accepted: negative latitude is south and negative longitude is west. Altitude is in meters relative to sea level.",
        )
        self.gps_mode = self._combo((
            ("No GPS assignment", "none"),
            ("Assign coordinates manually", "manual"),
            ("Match images to a GPX track", "gpx"),
        ))
        gps_layout.addWidget(self.gps_mode)
        self.manual_gps_group = QWidget()
        manual_form = QFormLayout(self.manual_gps_group)
        self.latitude = QDoubleSpinBox()
        self.latitude.setRange(-90.0, 90.0)
        self.latitude.setDecimals(8)
        self.latitude.setSingleStep(0.0001)
        self.latitude.setSuffix("°")
        self.longitude = QDoubleSpinBox()
        self.longitude.setRange(-180.0, 180.0)
        self.longitude.setDecimals(8)
        self.longitude.setSingleStep(0.0001)
        self.longitude.setSuffix("°")
        self.altitude_enabled = QCheckBox("Set altitude")
        self.altitude = QDoubleSpinBox()
        self.altitude.setRange(-12000.0, 100000.0)
        self.altitude.setDecimals(2)
        self.altitude.setSuffix(" m")
        self.altitude.setEnabled(False)
        self.altitude_enabled.toggled.connect(self.altitude.setEnabled)
        manual_form.addRow("Latitude", self.latitude)
        manual_form.addRow("Longitude", self.longitude)
        manual_form.addRow(self.altitude_enabled, self.altitude)
        self.manual_gps_group.setVisible(False)
        gps_layout.addWidget(self.manual_gps_group)
        self.gpx_group = QWidget()
        gpx_form = QFormLayout(self.gpx_group)
        self.gpx_path = QLineEdit()
        self.gpx_path.setPlaceholderText("Choose a .gpx track file…")
        gpx_browse = QPushButton("Browse…")
        gpx_browse.clicked.connect(lambda: self._choose_file(self.gpx_path, self, "Choose GPX track", "GPX files (*.gpx);;All files (*)"))
        gpx_form.addRow("GPX track", self._file_row(self.gpx_path, gpx_browse))
        self.gpx_offset = QDoubleSpinBox()
        self.gpx_offset.setRange(-864000.0, 864000.0)
        self.gpx_offset.setDecimals(3)
        self.gpx_offset.setSuffix(" seconds")
        gpx_form.addRow("Camera/GPS time offset", self.gpx_offset)
        self.gpx_group.setVisible(False)
        gps_layout.addWidget(self.gpx_group)
        self.gpx_info = QLabel("Choose a GPX file to see its name and matching results in the preview.")
        self.gpx_info.setWordWrap(True)
        self.gpx_info.setProperty("role", "muted")
        gps_layout.addWidget(self.gpx_info)
        self.gps_mode.currentIndexChanged.connect(self._update_gps_mode)
        self.gpx_path.textChanged.connect(self._update_gpx_label)
        layout.addWidget(gps_box)

        orientation_box, orientation_layout = self._section(
            "EXIF orientation",
            "Changes only the stored orientation value. It does not rotate or re-encode image pixels.",
        )
        self.orientation_enabled = QCheckBox("Set EXIF orientation")
        orientation_layout.addWidget(self.orientation_enabled)
        self.orientation = QComboBox()
        for value, label in ORIENTATION_LABELS.items():
            self.orientation.addItem(f"{value}. {label}", value)
        self.orientation.setEnabled(False)
        self.orientation_enabled.toggled.connect(self.orientation.setEnabled)
        orientation_layout.addWidget(self.orientation)
        layout.addWidget(orientation_box)
        layout.addStretch(1)
        self.tabs.addTab(_scrollable(page), "GPS & orientation")

    def _update_gps_mode(self, *_args: object) -> None:
        mode = self.gps_mode.currentData()
        self.manual_gps_group.setVisible(mode == "manual")
        self.gpx_group.setVisible(mode == "gpx")
        self.gpx_info.setVisible(mode == "gpx")

    def _update_gpx_label(self, path: str) -> None:
        self.gpx_info.setText(
            f"Selected GPX: {Path(path).name}\n{Path(path)}"
            if path.strip() else "Choose a GPX file to see its name and matching results in the preview."
        )

    # ------------------------------------------------------------ ICC profiles
    def _build_icc_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        box, box_layout = self._section(
            "Embedded ICC profile",
            "Inspect a file's embedded profile, import a validated ICC/ICM profile, or copy a profile from another image. "
            "Supported target formats are JPEG, TIFF, and PNG.",
        )
        self.icc_mode = self._combo((
            ("No ICC change", "none"),
            ("Import an ICC/ICM profile", "import"),
            ("Copy profile from another image", "copy"),
        ))
        box_layout.addWidget(self.icc_mode)
        self.icc_import_group = QWidget()
        import_form = QFormLayout(self.icc_import_group)
        self.icc_import_path = QLineEdit()
        self.icc_import_path.setPlaceholderText("Choose an .icc or .icm profile…")
        import_browse = QPushButton("Browse…")
        import_browse.clicked.connect(lambda: self._choose_file(self.icc_import_path, self, "Choose ICC profile", "ICC profiles (*.icc *.icm);;All files (*)"))
        import_form.addRow("Profile file", self._file_row(self.icc_import_path, import_browse))
        self.icc_copy_group = QWidget()
        copy_form = QFormLayout(self.icc_copy_group)
        self.icc_copy_path = QLineEdit()
        self.icc_copy_path.setPlaceholderText("Choose a source image with an embedded profile…")
        copy_browse = QPushButton("Browse…")
        copy_browse.clicked.connect(lambda: self._choose_file(self.icc_copy_path, self, "Choose source image"))
        copy_form.addRow("Source image", self._file_row(self.icc_copy_path, copy_browse))
        self.icc_import_group.setVisible(False)
        self.icc_copy_group.setVisible(False)
        box_layout.addWidget(self.icc_import_group)
        box_layout.addWidget(self.icc_copy_group)
        self.icc_details = QLabel("No profile selected.")
        self.icc_details.setWordWrap(True)
        box_layout.addWidget(self.icc_details)
        inspect_button = QPushButton("Inspect embedded profiles in selected files")
        inspect_button.clicked.connect(self._inspect_target_profiles)
        box_layout.addWidget(inspect_button)
        self.icc_mode.currentIndexChanged.connect(self._update_icc_mode)
        self.icc_import_path.textChanged.connect(lambda _text: self.icc_details.setText("Profile will be validated before the preview is created."))
        self.icc_copy_path.textChanged.connect(lambda _text: self.icc_details.setText("Source image profile will be inspected before the preview is created."))
        layout.addWidget(box)
        layout.addStretch(1)
        self.tabs.addTab(_scrollable(page), "Color profile")

    def _update_icc_mode(self, *_args: object) -> None:
        mode = self.icc_mode.currentData()
        self.icc_import_group.setVisible(mode == "import")
        self.icc_copy_group.setVisible(mode == "copy")

    def _inspect_target_profiles(self) -> None:
        targets = list(self.targets_provider()) if self.targets_provider else list(self.targets)
        if not targets:
            self.icc_details.setText("No writable files are selected.")
            return
        results: list[str] = []
        for target in targets:
            try:
                inspected = inspect_embedded_icc_profile(
                    target.path, exiftool_path=self.exiftool_path or "exiftool"
                )
            except (OSError, IccProfileError) as error:
                results.append(f"{target.path.name}: inspection failed — {error}")
                continue
            if inspected.info is None:
                results.append(f"{target.path.name}: {inspected.detail}")
            else:
                info = inspected.info
                results.append(
                    f"{target.path.name}: version {info.version}; color space {info.color_space}; "
                    f"device class {info.device_class}; connection space {info.connection_space}; "
                    f"profile ID {info.profile_id}; SHA-256 {info.sha256}"
                )
        self.icc_details.setText("\n\n".join(results))

    # ---------------------------------------------------------------- privacy
    def _build_privacy_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        selective_box, selective_layout = self._section(
            "Selective privacy removal",
            "Only selected metadata categories/tags are removed. Unticked metadata remains in the file. "
            "Unsupported or blocked selections are shown in the preview.",
        )
        self.selective_enabled = QCheckBox("Enable selective privacy removal")
        selective_layout.addWidget(self.selective_enabled)
        self.remove_gps = QCheckBox("GPS metadata — coordinates, altitude, timestamp, and map datum")
        self.remove_serial = QCheckBox("Camera and lens serial numbers")
        self.remove_iptc = QCheckBox("IPTC location — city, country, sub-location, state")
        self.remove_xmp = QCheckBox("XMP location — place names and XMP GPS fields")
        for check in (self.remove_gps, self.remove_serial, self.remove_iptc, self.remove_xmp):
            check.setChecked(False)
        self.group_toggle = QToolButton()
        self.group_toggle.setText("Show supported metadata groups")
        self.group_toggle.setCheckable(True)
        self.group_toggle.setChecked(False)
        self.group_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.group_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.group_checks: dict[str, QCheckBox] = {}
        groups_widget = QWidget()
        groups_layout = QVBoxLayout(groups_widget)
        groups_layout.setContentsMargins(20, 0, 0, 0)
        for group in sorted(SAFE_REMOVAL_GROUPS):
            check = QCheckBox(group)
            check.setToolTip(f"Remove present tags in the {group} metadata group, subject to backend safety and format checks.")
            self.group_checks[group] = check
            groups_layout.addWidget(check)
        groups_widget.setVisible(False)
        self.group_toggle.toggled.connect(groups_widget.setVisible)
        self.group_toggle.toggled.connect(
            lambda expanded: self.group_toggle.setArrowType(
                Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
            )
        )
        self.group_presence_label = QLabel(
            "Expand the supported groups to inspect tags present in the selected files."
        )
        self.group_presence_label.setWordWrap(True)
        self.group_presence_label.setProperty("role", "muted")
        self.group_presence_label.setVisible(False)
        self.group_toggle.toggled.connect(self.group_presence_label.setVisible)
        self.group_toggle.toggled.connect(self._update_group_presence)
        for check in self.group_checks.values():
            check.toggled.connect(self._update_group_presence)
        self.sensitive_tags = QPlainTextEdit()
        self.sensitive_tags.setPlaceholderText("XMP-photoshop:Credit\nIPTC:SpecialInstructions")
        self.sensitive_tags.setMaximumHeight(72)
        self.remove_icc = QCheckBox("Explicitly remove embedded ICC profiles")
        self.selective_group = QWidget()
        selective_layout_container = QVBoxLayout(self.selective_group)
        selective_layout_container.setContentsMargins(0, 0, 0, 0)
        selective_layout_container.addWidget(self.remove_gps)
        selective_layout_container.addWidget(self.remove_serial)
        selective_layout_container.addWidget(self.remove_iptc)
        selective_layout_container.addWidget(self.remove_xmp)
        selective_layout_container.addWidget(self.group_toggle)
        selective_layout_container.addWidget(groups_widget)
        selective_layout_container.addWidget(self.group_presence_label)
        selective_layout_container.addWidget(QLabel("Additional exact Group:Tag names (one per line or comma-separated):"))
        selective_layout_container.addWidget(self.sensitive_tags)
        selective_layout_container.addWidget(self.remove_icc)
        self.selective_group.setEnabled(False)
        self.selective_enabled.toggled.connect(self.selective_group.setEnabled)
        selective_layout.addWidget(self.selective_group)
        layout.addWidget(selective_box)

        advanced_box, advanced_layout = self._section(
            "Advanced remove-all metadata audit — destructive",
            "Plans the supported safe subset of visible metadata. It does not guarantee secure sanitization; "
            "RAW MakerNotes/rendering data and PDF historical metadata have limitations.",
        )
        self.advanced_enabled = QCheckBox("Use the separate advanced remove-all operation")
        advanced_layout.addWidget(self.advanced_enabled)
        destructive_warning = QLabel(
            "This can remove substantial metadata. ExifTool _original backups may retain the original sensitive data. "
            "PDF metadata removal is limited and may leave historical data recoverable. Important RAW MakerNotes and "
            "rendering/calibration fields may be preserved. This is not guaranteed secure sanitization."
        )
        destructive_warning.setWordWrap(True)
        destructive_warning.setProperty("role", "warning")
        advanced_layout.addWidget(destructive_warning)
        self.advanced_ack = QCheckBox("I understand the destructive scope and limitations described above")
        self.advanced_icc = QCheckBox("Also remove ICC profiles where supported")
        advanced_layout.addWidget(self.advanced_ack)
        advanced_layout.addWidget(self.advanced_icc)
        for widget in (destructive_warning, self.advanced_ack, self.advanced_icc):
            widget.setVisible(False)
        self.advanced_enabled.toggled.connect(destructive_warning.setVisible)
        self.advanced_enabled.toggled.connect(self.advanced_ack.setVisible)
        self.advanced_enabled.toggled.connect(self.advanced_icc.setVisible)
        layout.addWidget(advanced_box)
        layout.addStretch(1)
        self.tabs.addTab(_scrollable(page), "Privacy & removal")

    def _update_group_presence(self, *_args: object) -> None:
        """Show the actual tags found under each disclosed metadata group."""
        if not self.group_toggle.isChecked():
            return
        targets = list(self.targets_provider()) if self.targets_provider else list(self.targets)
        lines: list[str] = []
        for group, check in self.group_checks.items():
            present = sorted({
                tag
                for target in targets
                for tag, value in target.metadata.items()
                if tag.partition(":")[0] == group
                and value is not None
                and bool(str(value).strip())
            })
            state = "selected for removal" if check.isChecked() else "will remain"
            lines.append(f"{group} ({state}): " + (", ".join(present) if present else "no present tags"))
        self.group_presence_label.setText("\n".join(lines) if lines else "No metadata groups are available.")

    # ------------------------------------------------------------- file organize
    def _build_organization_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        box, box_layout = self._section(
            "Metadata-based file organization",
            "Preview-only until final confirmation. Original extensions are preserved; collisions never overwrite existing files.",
        )
        self.path_mode = self._combo((
            ("No file operation", "none"),
            ("Rename files using metadata", "rename"),
            ("Organize files into directories", "organize"),
        ))
        box_layout.addWidget(self.path_mode)
        self.path_fields = QWidget()
        self.path_form = QFormLayout(self.path_fields)
        path_form = self.path_form
        self.rename_template = QLineEdit("{capture_datetime:%Y%m%d_%H%M%S}")
        self.rename_template.setToolTip("Use capture_datetime, capture_date, capture_time, year/month/day, hour/minute/second, source_stem, or tag[Group|Name].")
        path_form.addRow("Filename template", self.rename_template)
        self.directory_template = QLineEdit("YYYY/MM/DD")
        path_form.addRow("Folder template", self.directory_template)
        self.destination_root = QLineEdit()
        self.destination_root.setPlaceholderText("Choose destination root directory…")
        root_browse = QPushButton("Browse…")
        root_browse.clicked.connect(self._choose_directory)
        self.destination_root_row = self._file_row(self.destination_root, root_browse)
        path_form.addRow("Destination root", self.destination_root_row)
        self.missing_policy = self._combo((
            ("Block files with missing metadata", MissingValuePolicy.BLOCK),
            ("Skip files with missing metadata", MissingValuePolicy.SKIP),
            ("Use a fallback value", MissingValuePolicy.FALLBACK),
        ))
        path_form.addRow("Missing metadata", self.missing_policy)
        self.fallback_value = QLineEdit()
        self.fallback_value.setPlaceholderText("Fallback value")
        path_form.addRow("Fallback", self.fallback_value)
        self.timezone_policy = self._combo((
            ("Block ambiguous timezones", AmbiguousTimezonePolicy.BLOCK),
            ("Use timestamp as recorded", AmbiguousTimezonePolicy.USE_AS_RECORDED),
            ("Assume UTC", AmbiguousTimezonePolicy.ASSUME_UTC),
            ("Assume a fixed UTC offset", AmbiguousTimezonePolicy.ASSUME_FIXED_OFFSET),
        ))
        path_form.addRow("Ambiguous timezone", self.timezone_policy)
        self.fixed_offset = QSpinBox()
        self.fixed_offset.setRange(-840, 840)
        self.fixed_offset.setSuffix(" minutes from UTC")
        path_form.addRow("Fixed UTC offset", self.fixed_offset)
        self.collision_policy = self._combo((
            ("Automatically add a suffix", CollisionPolicy.AUTO_SUFFIX),
            ("Block destination collisions", CollisionPolicy.BLOCK),
        ))
        path_form.addRow("Destination collisions", self.collision_policy)
        self.path_mode.currentIndexChanged.connect(self._update_path_mode)
        self.missing_policy.currentIndexChanged.connect(self._update_path_policy_visibility)
        self.timezone_policy.currentIndexChanged.connect(self._update_path_policy_visibility)
        box_layout.addWidget(self.path_fields)
        self._update_path_mode()
        self._update_path_policy_visibility()
        layout.addWidget(box)
        layout.addStretch(1)
        self.tabs.addTab(_scrollable(page), "File organization")

    def _choose_directory(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose destination root", self.destination_root.text())
        if path:
            self.destination_root.setText(path)

    def _update_path_mode(self, *_args: object) -> None:
        mode = self.path_mode.currentData()
        self.path_fields.setVisible(mode != "none")
        self.rename_template.setVisible(mode == "rename")
        self.directory_template.setVisible(mode == "organize")
        self.destination_root.setVisible(mode == "organize")
        # Labels are child widgets of the form layout; hiding editors alone is sufficient
        # to retain the shared form structure without maintaining duplicate rows.
        rename_label = self.path_form.labelForField(self.rename_template)
        directory_label = self.path_form.labelForField(self.directory_template)
        if rename_label is not None:
            rename_label.setVisible(mode == "rename")
        if directory_label is not None:
            directory_label.setVisible(mode == "organize")
        destination_label = self.path_form.labelForField(self.destination_root_row)
        if destination_label is not None:
            destination_label.setVisible(mode == "organize")
        self.destination_root_row.setVisible(mode == "organize")

    def _update_path_policy_visibility(self, *_args: object) -> None:
        fallback = self.missing_policy.currentData() is MissingValuePolicy.FALLBACK
        fixed = self.timezone_policy.currentData() is AmbiguousTimezonePolicy.ASSUME_FIXED_OFFSET
        self.fallback_value.setVisible(fallback)
        self.fixed_offset.setVisible(fixed)
        fallback_label = self.path_form.labelForField(self.fallback_value)
        fixed_label = self.path_form.labelForField(self.fixed_offset)
        if fallback_label is not None:
            fallback_label.setVisible(fallback)
        if fixed_label is not None:
            fixed_label.setVisible(fixed)

    # ------------------------------------------------------------- configuration
    @staticmethod
    def _editor_value(editor: QWidget) -> str:
        if isinstance(editor, QPlainTextEdit):
            return editor.toPlainText()
        if isinstance(editor, QLineEdit):
            return editor.text()
        return ""

    @staticmethod
    def _split_values(text: str) -> tuple[str, ...]:
        return tuple(
            value.strip()
            for line in text.splitlines()
            for value in line.split(",")
            if value.strip()
        )

    def _core_operations(self, targets: list[FileTarget]) -> list[Operation]:
        operations: list[Operation] = []
        edits: list[TextFieldEdit] = []
        for key, controls in self.field_controls.items():
            enabled = controls.enabled
            if not enabled.isChecked():
                continue
            standard_checks = controls.standards
            standards = tuple(name for name, check in standard_checks.items() if check.isChecked())
            if not standards:
                raise ValueError(f"Select at least one metadata standard for {controls.definition.label}.")
            raw_mode = controls.mode.currentData()
            clear = raw_mode == "clear"
            mode = WriteMode.REPLACE if clear else raw_mode
            edits.append(TextFieldEdit(
                field_key=key,
                value="" if clear else self._editor_value(controls.editor),
                mode=mode,
                standards=standards,
                clear=clear,
            ))
        if edits:
            selected_tag_owners: dict[str, str] = {}
            for edit in edits:
                definition = FIELD_DEFINITIONS[edit.field_key]
                for tag_definition in definition.tags:
                    if tag_definition.standard not in edit.standards:
                        continue
                    previous = selected_tag_owners.get(tag_definition.tag)
                    if previous is not None and previous != definition.label:
                        raise ValueError(
                            f"{previous} and {definition.label} both map to "
                            f"{tag_definition.tag}. Select only one logical field for this tag."
                        )
                    selected_tag_owners[tag_definition.tag] = definition.label
            operations.append(core_operation(TextFieldsConfig(tuple(edits))))
        if self.keywords_enabled.isChecked():
            standards = tuple(
                name for name, checked in (
                    ("iptc", self.keyword_iptc), ("xmp", self.keyword_xmp)
                ) if checked.isChecked()
            )
            operations.append(core_operation(KeywordConfig(
                action=self.keyword_action.currentData(),
                keywords=self._split_values(self.keyword_values.toPlainText()),
                standards=standards,
            )))
        if self.dates_enabled.isChecked():
            fields = tuple(name for name, check in self.date_checks.items() if check.isChecked())
            operations.append(core_operation(CoreDateShiftConfig(
                fields=fields,
                days=self.date_days.value(),
                hours=self.date_hours.value(),
                minutes=self.date_minutes.value(),
                seconds=self.date_seconds.value(),
                preserve_file_modify_date=self.preserve_file_modify.isChecked(),
            )))
        if self.copy_enabled.isChecked():
            source = Path(self.copy_source.text().strip()).expanduser()
            if not self.copy_source.text().strip():
                raise ValueError("Choose a source file for selective metadata copying.")
            source_metadata = _read_metadata(source, self.exiftool_path)
            categories = tuple(key for key, check in self.copy_categories.items() if check.isChecked())
            operations.append(core_operation(MetadataCopyConfig(
                source_path=source.resolve(strict=True),
                source_metadata=source_metadata,
                categories=categories,
                extra_tags=self._split_values(self.copy_extra_tags.text()),
                include_gps=self.copy_include_gps.isChecked(),
                overwrite_existing=self.copy_overwrite.isChecked(),
            )))
        for operation in operations:
            errors = validate_core_metadata_operation(operation, targets)
            if errors:
                raise ValueError("\n".join(errors))
        return operations

    def _location_operations(self) -> list[Operation]:
        operations: list[Operation] = []
        mode = self.gps_mode.currentData()
        if mode == "manual":
            altitude = self.altitude.value() if self.altitude_enabled.isChecked() else None
            operations.append(Operation(
                OperationType.SET_GPS,
                manual_gps=ManualGpsConfig(self.latitude.value(), self.longitude.value(), altitude),
            ))
        elif mode == "gpx":
            value = self.gpx_path.text().strip()
            if not value:
                raise ValueError("Choose a GPX track file before previewing geotagging.")
            path = Path(value).expanduser().resolve(strict=True)
            if not path.is_file() or path.suffix.casefold() != ".gpx":
                raise ValueError("Choose an existing .gpx track file.")
            try:
                parse_gpx_file(path)
            except GpxError as error:
                raise ValueError(f"The selected GPX track is invalid: {error}") from error
            operations.append(Operation(
                OperationType.GEOTAG_GPX,
                gpx_geotag=GpxGeotagConfig(path, self.gpx_offset.value()),
            ))
        if self.orientation_enabled.isChecked():
            operations.append(Operation(
                OperationType.SET_ORIENTATION,
                orientation=OrientationConfig(int(self.orientation.currentData())),
            ))
        return operations

    def _icc_operations(self) -> list[Operation]:
        mode = self.icc_mode.currentData()
        if mode == "none":
            return []
        if mode == "import":
            value = self.icc_import_path.text().strip()
            if not value:
                raise ValueError("Choose an ICC/ICM profile to import.")
            path = Path(value).expanduser().resolve(strict=True)
            try:
                _data, info = load_icc_profile_file(path)
            except IccProfileError as error:
                raise ValueError(str(error)) from error
            self.icc_details.setText(
                f"Validated profile: version {info.version}; color space {info.color_space}; "
                f"device class {info.device_class}; connection space {info.connection_space}; "
                f"profile ID {info.profile_id}; SHA-256 {info.sha256}."
            )
            config = ICCProfileConfig(
                source_path=path,
                source_kind=ICCProfileSourceKind.IMPORT_FILE,
                profile_sha256=info.sha256,
            )
        else:
            value = self.icc_copy_path.text().strip()
            if not value:
                raise ValueError("Choose an image containing the ICC profile to copy.")
            path = Path(value).expanduser().resolve(strict=True)
            try:
                inspected = inspect_embedded_icc_profile(
                    path, exiftool_path=self.exiftool_path or "exiftool"
                )
            except (OSError, IccProfileError) as error:
                raise ValueError(f"Could not inspect the ICC source: {error}") from error
            if not inspected.present or inspected.info is None:
                raise ValueError(inspected.detail)
            info = inspected.info
            metadata: dict[str, object] = {
                    "ICC_Profile": "present",
                    "ICC-header:ColorSpace": info.color_space,
            }
            self.icc_details.setText(
                f"Validated source profile: version {info.version}; color space {info.color_space}; "
                f"device class {info.device_class}; connection space {info.connection_space}; "
                f"profile ID {info.profile_id}; SHA-256 {info.sha256}."
            )
            config = ICCProfileConfig(
                source_path=path,
                source_kind=ICCProfileSourceKind.COPY_FROM_FILE,
                source_metadata=metadata,
                profile_sha256=info.sha256,
            )
        return [Operation(OperationType.SET_ICC_PROFILE, icc_profile=config)]

    def _privacy_operations(
        self, targets: list[FileTarget]
    ) -> tuple[list[Operation], AdvancedRemoveAllConfig | None]:
        operations: list[Operation] = []
        advanced_config = None
        if self.advanced_enabled.isChecked():
            if not self.advanced_ack.isChecked():
                raise ValueError("Acknowledge the destructive remove-all warning before creating its audit preview.")
            if self.selective_enabled.isChecked():
                raise ValueError("Use either selective removal or advanced remove-all, not both in the same batch.")
            advanced_config = AdvancedRemoveAllConfig(
                acknowledged=True,
                remove_icc_profile=self.advanced_icc.isChecked(),
            )
            return operations, advanced_config
        if self.selective_enabled.isChecked():
            tags = self._split_values(self.sensitive_tags.toPlainText())
            groups = tuple(group for group, check in self.group_checks.items() if check.isChecked())
            present_tags = sorted({
                tag
                for target in targets
                for tag, value in target.metadata.items()
                if value is not None and str(value).strip()
                and tag.partition(":")[0] in groups
            })
            self.group_presence_label.setText(
                "Present tags in selected files: "
                + (", ".join(present_tags) if present_tags else "none found in the selected files.")
            )
            cfg = ScrubGpsConfig(
                remove_gps=self.remove_gps.isChecked(),
                remove_camera_serial=self.remove_serial.isChecked(),
                remove_iptc_location=self.remove_iptc.isChecked(),
                remove_xmp_location=self.remove_xmp.isChecked(),
                sensitive_tags=tags,
                metadata_groups=groups,
                remove_icc_profile=self.remove_icc.isChecked(),
            )
            if not any((
                cfg.remove_gps, cfg.remove_camera_serial, cfg.remove_iptc_location,
                cfg.remove_xmp_location, cfg.sensitive_tags, cfg.metadata_groups,
                cfg.remove_icc_profile,
            )):
                raise ValueError("Select at least one privacy category, group, or exact tag to remove.")
            operations.append(Operation(OperationType.SCRUB_GPS, scrub_gps=cfg))
        return operations, advanced_config

    def _path_plan(
        self, targets: list[FileTarget]
    ) -> tuple[ChangePlan | None, Path | None]:
        mode = self.path_mode.currentData()
        if mode == "none":
            return None, None
        raw_policy = self.missing_policy.currentData()
        if not isinstance(raw_policy, MissingValuePolicy):
            raise ValueError("Select a valid missing-metadata policy.")
        policy = raw_policy

        raw_timezone_policy = self.timezone_policy.currentData()
        if not isinstance(raw_timezone_policy, AmbiguousTimezonePolicy):
            raise ValueError("Select a valid timezone policy.")
        timezone_policy = raw_timezone_policy

        raw_collision = self.collision_policy.currentData()
        if not isinstance(raw_collision, CollisionPolicy):
            raise ValueError("Select a valid collision policy.")
        collision = raw_collision

        fallback = (
            self.fallback_value.text()
            if policy is MissingValuePolicy.FALLBACK
            else None
        )

        if policy is MissingValuePolicy.FALLBACK and not (fallback or "").strip():
            raise ValueError(
                "Enter a fallback value because the missing-metadata policy is set to Fallback."
            )

        fixed_offset: int | None = (
            self.fixed_offset.value()
            if timezone_policy is AmbiguousTimezonePolicy.ASSUME_FIXED_OFFSET
            else None
        )

        if mode == "rename":
            config = RenameTemplateConfig(
                filename_template=self.rename_template.text(),
                missing_value_policy=policy,
                fallback_value=fallback,
                ambiguous_timezone_policy=timezone_policy,
                fixed_timezone_offset_minutes=fixed_offset,
                collision_policy=collision,
            )
            return build_rename_plan(targets, config), None

        root_text = self.destination_root.text().strip()
        if not root_text:
            raise ValueError("Choose a destination root directory for file organization.")

        root = Path(root_text).expanduser().resolve(strict=False)

        config = DirectoryOrganizationConfig(
            destination_root=root,
            folder_template=self.directory_template.text(),
            missing_value_policy=policy,
            fallback_value=fallback,
            ambiguous_timezone_policy=timezone_policy,
            fixed_timezone_offset_minutes=fixed_offset,
            collision_policy=collision,
        )

        return build_directory_organization_plan(targets, config), root

    def collect_configuration(self, targets: list[FileTarget]) -> ExtendedWorkflowConfig:
        """Build typed configs, invoking existing validation/planners only."""
        operations = [
            *self._core_operations(targets),
            *self._location_operations(),
            *self._icc_operations(),
        ]
        privacy_operations, advanced_config = self._privacy_operations(targets)
        operations.extend(privacy_operations)
        path_plan, destination_root = self._path_plan(targets)
        advanced_preview = None
        if advanced_config is not None:
            if operations:
                raise ValueError(
                    "Advanced remove-all is a separate destructive operation. Disable other metadata edits/removal before using it."
                )
            advanced_preview = build_advanced_remove_all_plan(targets, advanced_config)
        return ExtendedWorkflowConfig(
            operations=tuple(operations),
            advanced_remove_all=advanced_preview,
            path_plan=path_plan,
            destination_root=destination_root,
        )
