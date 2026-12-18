"""Batch edit review flow, backed by the shared change planner and executor.

Redesign notes (HCI): the dialog is a four-step wizard with a persistent stepper
at the top and a persistent navigation footer at the bottom. Every step opens with a
plain-language "what happens here" line, so guidance never depends on hover.
Raw ExifTool details live in collapsed "Technical details" areas.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from shlex import join as shell_join

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QBrush, QColor, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from metalens.advanced_removal import (
    AdvancedRemoveAllPlan,
    RemovalAudit,
    execute_advanced_remove_all,
)
from metalens.change_plan import (
    CAMERA_DEVICE_SERIAL_TAGS,
    IPTC_LOCATION_TAGS,
    XMP_LOCATION_PREFIXES,
    XMP_LOCATION_TAGS,
    build_change_plan,
    check_file_writable,
)
from metalens.core_metadata_operations import (
    build_core_metadata_invocations,
    core_metadata_warnings,
    plan_core_metadata_changes,
    validate_core_metadata_operation,
)
from metalens.exiftool_writer import execute_change_plan
from metalens.extended_workflow import ExtendedOperationsPanel
from metalens.file_operations import execute_path_changes, merge_path_changes
from metalens.metadata import MetadataFile
from metalens.operations import (
    BatchExecutionReport,
    ChangePlan,
    ChangeStatus,
    CopyrightConfig,
    ExecutionResult,
    ExecutionStatus,
    FileTarget,
    Operation,
    OperationType,
    ScrubGpsConfig,
    ShiftDateConfig,
)

STEP_LABELS = ["Select and configure", "Preview changes", "Confirm batch", "Review results"]

PAGE_HINTS = [
    "Choose which files to edit and what to do to them. Nothing is written in this step.",
    "Compare each field's current and proposed value. Nothing is written in this step.",
    "Last check before anything is written. Files are only edited after you confirm below.",
    "Here is what happened to each file, where the backups are, and how to recover.",
]

NAV_HINTS = [
    "Next: preview exactly what would change. Nothing is written yet.",
    "Going back keeps your settings. Nothing is written yet.",
    "Nothing is written until you press “Confirm and execute batch”. Going back keeps your settings.",
    "Finished. Edited files were changed in place; backups sit beside them.",
]

HELP_TEXT = [
    "Step 1 of 4 — Select and configure\n\n"
    "1. Tick the files to edit. Files without write access are greyed out and cannot be selected.\n"
    "2. Tick the operations you want.\n"
    "3. Fill in the values each operation needs.\n"
    "4. If you remove metadata, choose exactly which groups to remove. Anything you leave unticked is kept.\n"
    "5. Read the warnings, then choose “Preview staged changes”.\n\n"
    "Nothing is written to your files in this step.",
    "Step 2 of 4 — Preview changes\n\n"
    "Each row is one metadata field in one file, with its current and proposed value. "
    "By default only real changes are listed; tick “Show unchanged fields” to see the rest. "
    "Blocked rows belong to files that cannot be written.\n\n"
    "Use “Back to settings” to adjust anything, or “Review confirmation” to continue. "
    "Nothing is written in this step.",
    "Step 3 of 4 — Confirm batch\n\n"
    "Check the files, operations, and the fields that will change, be removed, or be kept. "
    "Expand a file to see its individual changes. Files are edited in place and each modified file "
    "gets an “_original” backup beside it. Tick the acknowledgement to enable the confirm button.\n\n"
    "Use “Back to preview” or “Edit settings” to change your mind. Nothing is written until you confirm.",
    "Step 4 of 4 — Review results\n\n"
    "The summary shows how many files changed, stayed the same, or failed. Each file has a short reason. "
    "Backups are exact copies from before the edit, so they can still contain metadata you removed. "
    "Open “How to recover an original” for safe, step-by-step recovery. There is no built-in undo.",
]

RECOVERY_STEPS = (
    "1. Leave both the edited file and its “_original” backup where they are for now.\n"
    "2. Copy the “_original” file into a new, empty folder (copy, do not move).\n"
    "3. In that new folder, rename the copy by removing “_original” from its name.\n"
    "4. Open the renamed copy and check it is the version you want.\n"
    "5. Only after checking, decide whether to replace the edited file. Keep both until you are sure.\n\n"
    "Good to know: if a backup already existed before this run, ExifTool kept it, so it may be older "
    "than your latest edit. Backups still contain any metadata you removed (for example GPS), so store "
    "or delete them deliberately once you have verified the edited files."
)

_LOCATION_IPTC = {"City", "Country-PrimaryLocationName", "Sub-location", "Province-State"}



def _tag_selected_for_removal(tag: str, config: ScrubGpsConfig) -> bool:
    """Return whether the selected privacy scopes would remove a planned write tag."""
    if config.remove_gps and tag.startswith(("GPS:", "Composite:GPS")):
        return True
    if config.remove_camera_serial and tag in CAMERA_DEVICE_SERIAL_TAGS:
        return True
    if config.remove_iptc_location and tag in IPTC_LOCATION_TAGS:
        return True
    if config.remove_xmp_location and (
        tag in XMP_LOCATION_TAGS
        or any(tag.startswith(prefix) for prefix in XMP_LOCATION_PREFIXES)
    ):
        return True
    if tag in config.sensitive_tags:
        return True
    tag_group = tag.partition(":")[0]
    if any(
        tag_group.casefold() == group.casefold()
        or (group == "XMP" and tag_group.startswith("XMP-"))
        for group in config.metadata_groups
    ):
        return True
    return False


def _canonical_tag(tag: str) -> str:
    """Canonicalize ExifTool aliases that address the same underlying field."""
    return {
        "EXIF:Copyright": "IFD0:Copyright",
        "EXIF:DateTimeOriginal": "ExifIFD:DateTimeOriginal",
        "EXIF:CreateDate": "ExifIFD:CreateDate",
    }.get(tag, tag)

def _short(text: str, limit: int = 48) -> str:
    """Middle-elide long names; the full text stays available in tooltips."""
    if len(text) <= limit:
        return text
    head = limit // 2 - 1
    return f"{text[:head]}…{text[-(limit - head - 1):]}"


def _split_tag(tag: str) -> tuple[str, str]:
    group, _, name = tag.rpartition(":")
    return group, name


def _is_dark() -> bool:
    return QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128


def _semantic(name: str) -> QColor:
    dark = _is_dark()
    return QColor(
        {
            "warn": "#F5B84B" if dark else "#B45309",
            "danger": "#FF8A80" if dark else "#B42318",
            "ok": "#6EE7B7" if dark else "#047857",
            "change": "#8AB4F8" if dark else "#1D4ED8",
        }[name]
    )


def _tint(name: str, alpha: float = 0.16) -> QBrush:
    base = QApplication.palette().color(QPalette.ColorRole.Base)
    tone = _semantic(name)
    mix = lambda a, b: int(a * (1 - alpha) + b * alpha)  # noqa: E731
    return QBrush(QColor(mix(base.red(), tone.red()), mix(base.green(), tone.green()), mix(base.blue(), tone.blue())))


class _Collapsible(QWidget):
    """A keyboard-operable disclosure widget used for technical details."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.button = QToolButton()
        self.button.setText(title)
        self.button.setCheckable(True)
        self.button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.button.setArrowType(Qt.ArrowType.RightArrow)
        self.button.setObjectName("disclosure")
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(20, 4, 0, 4)
        self.body.hide()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(2)
        outer.addWidget(self.button, alignment=Qt.AlignmentFlag.AlignLeft)
        outer.addWidget(self.body)
        self.button.toggled.connect(self._on_toggled)

    def _on_toggled(self, on: bool) -> None:
        self.button.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
        self.body.setVisible(on)


class _StatCard(QFrame):
    """A number plus a text label; the border colour is only reinforcement."""

    def __init__(self, caption: str, role: str = "neutral") -> None:
        super().__init__()
        self.setObjectName("statCard")
        self.setProperty("role", role)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(0)
        self.value = QLabel("0")
        self.value.setObjectName("statValue")
        self.caption = QLabel(caption)
        self.caption.setWordWrap(True)
        layout.addWidget(self.value)
        layout.addWidget(self.caption)

    def set(self, number: int, caption: str | None = None) -> None:
        self.value.setText(str(number))
        if caption is not None:
            self.caption.setText(caption)
        self.setAccessibleName(f"{self.value.text()} {self.caption.text()}")


class _Stepper(QWidget):
    """Persistent progress indicator: done, current and upcoming steps with text labels."""

    def __init__(self, labels: list[str]) -> None:
        super().__init__()
        self.labels = labels
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.cells: list[QLabel] = []
        for _ in labels:
            cell = QLabel()
            cell.setObjectName("stepCell")
            cell.setTextFormat(Qt.TextFormat.RichText)
            self.cells.append(cell)
            layout.addWidget(cell, 1)

    def set_current(self, index: int) -> None:
        for i, (cell, label) in enumerate(zip(self.cells, self.labels)):
            state = "current" if i == index else "done" if i < index else "upcoming"
            marker = {"current": "● You are here", "done": "✓ Done", "upcoming": "Up next"}[state]
            cell.setText(f"<span style='font-size:8.5pt'>Step {i + 1} · {marker}</span><br><b>{label}</b>")
            cell.setProperty("state", state)
            cell.setAccessibleName(
                f"Step {i + 1} of {len(self.labels)}: {label}, "
                + {"current": "current step", "done": "completed", "upcoming": "not started"}[state]
            )
            cell.style().unpolish(cell)
            cell.style().polish(cell)


class _BatchExecutionWorker(QObject):
    """Run a confirmed batch away from the GUI thread and return its report."""

    completed = Signal(object, object, object)

    def __init__(
        self,
        plan: ChangePlan,
        exiftool_path: str | None,
        advanced_preview: AdvancedRemoveAllPlan | None,
        destination_root: Path | None,
    ) -> None:
        super().__init__()
        self.plan = plan
        self.exiftool_path = exiftool_path
        self.advanced_preview = advanced_preview
        self.destination_root = destination_root

    @Slot()
    def run(self) -> None:
        try:
            report, audits = _execute_confirmed_batch(
                self.plan,
                exiftool_path=self.exiftool_path,
                advanced_preview=self.advanced_preview,
                destination_root=self.destination_root,
            )
        except Exception as error:  # noqa: BLE001 - forwarded to the UI for an actionable message
            self.completed.emit(None, None, error)
        else:
            self.completed.emit(report, audits, None)


def _run_metadata_writer(plan: ChangePlan, exiftool_path: str | None) -> BatchExecutionReport:
    """Keep the legacy one-argument call shape when no explicit binary is configured."""
    if exiftool_path:
        return execute_change_plan(plan, exiftool_path=exiftool_path)
    return execute_change_plan(plan)


def _combine_metadata_and_path_reports(
    metadata_report: BatchExecutionReport,
    path_report: BatchExecutionReport,
    plan: ChangePlan,
) -> BatchExecutionReport:
    """Present metadata and filesystem stages as one per-file result contract."""
    metadata_by_path = {result.file_path: result for result in metadata_report.results}
    path_by_path = {result.file_path: result for result in path_report.results}
    results: list[ExecutionResult] = []
    for target in plan.targets:
        metadata_result = metadata_by_path.get(target.path)
        path_result = path_by_path.get(target.path)
        if metadata_result is None:
            if path_result is not None:
                results.append(path_result)
            continue
        if path_result is None:
            results.append(metadata_result)
            continue

        if metadata_result.status in {
            ExecutionStatus.FAILED,
            ExecutionStatus.SKIPPED,
            ExecutionStatus.VERIFICATION_FAILED,
        }:
            # The path service has already refused to move this file. Preserve the
            # more important metadata-stage status and explain the blocked move.
            results.append(replace(
                metadata_result,
                summary=(metadata_result.summary + " Filesystem operation was skipped because "
                         "the metadata stage did not complete successfully."),
            ))
            continue

        if path_result.status is ExecutionStatus.CHANGED:
            results.append(replace(
                path_result,
                summary=f"{metadata_result.summary} {path_result.summary}".strip(),
                backup_path=metadata_result.backup_path or path_result.backup_path,
            ))
        elif path_result.status is ExecutionStatus.FAILED:
            detail = path_result.error_reason or path_result.summary
            results.append(replace(
                path_result,
                summary=(f"Metadata stage completed ({metadata_result.status.value.lower()}). "
                         f"Filesystem operation failed: {detail}"),
                error_reason=detail,
                backup_path=metadata_result.backup_path or path_result.backup_path,
            ))
        elif path_result.status is ExecutionStatus.SKIPPED and metadata_result.status is ExecutionStatus.CHANGED:
            results.append(replace(
                metadata_result,
                summary=(f"{metadata_result.summary} File organization was not performed: "
                         f"{path_result.summary}"),
            ))
        elif path_result.status is ExecutionStatus.UNCHANGED and metadata_result.status is ExecutionStatus.CHANGED:
            results.append(replace(
                metadata_result,
                summary=f"{metadata_result.summary} {path_result.summary}".strip(),
            ))
        else:
            results.append(path_result)

    changed = sum(result.status is ExecutionStatus.CHANGED for result in results)
    unchanged = sum(result.status is ExecutionStatus.UNCHANGED for result in results)
    skipped = sum(result.status is ExecutionStatus.SKIPPED for result in results)
    failed = sum(result.status is ExecutionStatus.FAILED for result in results)
    verification_failed = sum(
        result.status is ExecutionStatus.VERIFICATION_FAILED for result in results
    )
    predicted_files = {
        item.file_path for item in plan.items
        if item.status in {ChangeStatus.MODIFIED, ChangeStatus.REMOVED}
    }
    predicted_files.update(
        change.source_path for change in plan.path_changes
        if change.status is ChangeStatus.MODIFIED
    )
    return replace(
        path_report,
        attempted_count=metadata_report.attempted_count + path_report.attempted_count,
        changed_count=changed,
        unchanged_count=unchanged,
        failed_count=failed,
        predicted_change_files=len(predicted_files),
        results=results,
        command_display=plan.command_display,
        raw_stdout="\n".join(
            part for part in (metadata_report.raw_stdout, path_report.raw_stdout) if part
        ),
        raw_stderr="\n".join(
            part for part in (metadata_report.raw_stderr, path_report.raw_stderr) if part
        ),
        backup_note=(metadata_report.backup_note + " " + path_report.backup_note).strip(),
        selected_count=len(plan.targets),
        eligible_count=sum(target.is_writable for target in plan.targets),
        actionable_count=len(predicted_files),
        invocation_count=metadata_report.invocation_count + path_report.invocation_count,
        skipped_count=skipped,
        verification_failed_count=verification_failed,
        path_mappings=path_report.path_mappings,
    )


def _execute_confirmed_batch(
    plan: ChangePlan,
    *,
    exiftool_path: str | None,
    advanced_preview: AdvancedRemoveAllPlan | None,
    destination_root: Path | None,
) -> tuple[BatchExecutionReport, tuple[RemovalAudit, ...] | None]:
    """Execute metadata first, then safe path operations, after final confirmation."""
    audits = None
    metadata_report: BatchExecutionReport | None = None
    if advanced_preview is not None:
        advanced_execution = execute_advanced_remove_all(
            advanced_preview, confirmed=True, exiftool_path=exiftool_path
        )
        metadata_report = advanced_execution.report
        audits = advanced_execution.audits
    elif plan.operations:
        metadata_plan = replace(plan, path_changes=[])
        metadata_report = _run_metadata_writer(metadata_plan, exiftool_path)

    if plan.path_changes:
        path_report = execute_path_changes(
            plan,
            confirmed=True,
            metadata_report=metadata_report,
            destination_root=destination_root,
        )
        if metadata_report is None:
            return path_report, audits
        return _combine_metadata_and_path_reports(metadata_report, path_report, plan), audits

    if metadata_report is None:
        raise ValueError("The confirmed plan has no executable metadata or filesystem operations.")
    return metadata_report, audits


class BatchWorkflowDialog(QDialog):
    """Select files, configure edits, inspect the plan, confirm, and review results."""

    def __init__(
        self, records: list[MetadataFile], parent: QWidget | None = None,
        preselected: set[Path] | None = None,
        exiftool_path: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Review batch metadata edits")
        self.resize(1040, 740)
        self.setMinimumSize(780, 540)
        self.targets = [
            FileTarget(
                path=Path(str(record.path)),
                metadata=dict(record.tags),
                is_writable=check_file_writable(Path(str(record.path))),
            )
            for record in records
        ]
        self.preselected = preselected
        self.exiftool_path = exiftool_path
        self.stamps = {t.path: self._stamp(t.path) for t in self.targets}
        self.plan: ChangePlan | None = None
        self.report: BatchExecutionReport | None = None
        self._advanced_preview: AdvancedRemoveAllPlan | None = None
        self._destination_root: Path | None = None
        self._gpx_selected = False
        self._execution_thread: QThread | None = None
        self._execution_worker: _BatchExecutionWorker | None = None
        self._final_removal_audits: tuple[RemovalAudit, ...] | None = None
        self._apply_style()

        root = QVBoxLayout(self)
        root.setSpacing(10)
        # Header: stepper + always-visible Help
        header = QHBoxLayout()
        self.steps = QLabel()  # plain-text twin of the stepper, kept for assistive tech
        self.steps.hide()
        self.stepper = _Stepper(STEP_LABELS)
        header.addWidget(self.stepper, 1)
        self.help_button = QPushButton("?  Help with this step")
        self.help_button.setAccessibleName("Help for this workflow step")
        self.help_button.setAutoDefault(False)
        self.help_button.clicked.connect(self._show_help)
        header.addWidget(self.help_button, alignment=Qt.AlignmentFlag.AlignTop)
        root.addLayout(header)
        self.page_hint = QLabel()
        self.page_hint.setWordWrap(True)
        self.page_hint.setProperty("role", "muted")
        root.addWidget(self.page_hint)
        QShortcut(QKeySequence.StandardKey.HelpContents, self, activated=self._show_help)

        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)
        self._build_setup()
        self._build_preview()
        self._build_confirmation()
        self._build_results()
        root.addWidget(self._build_footer())
        self._refresh_setup()
        self._show_page(0)

    # ------------------------------------------------------------------ style
    def _apply_style(self) -> None:
        pal = QApplication.palette()
        muted = pal.color(QPalette.ColorRole.PlaceholderText).name()
        border = pal.color(QPalette.ColorRole.Mid).name()
        accent = pal.color(QPalette.ColorRole.Highlight).name()
        ok, warn, danger, change = (_semantic(n).name() for n in ("ok", "warn", "danger", "change"))
        self.setStyleSheet(
            f"""
            QLabel[role="muted"] {{ color: {muted}; }}
            QLabel[role="warning"] {{ color: {warn}; font-weight: 600; }}
            QLabel[role="error"] {{ color: {danger}; font-weight: 600; }}
            QLabel#sectionTitle {{ font-size: 13pt; font-weight: 700; }}
            QLabel#subTitle {{ font-weight: 700; }}
            QLabel#statValue {{ font-size: 18pt; font-weight: 700; }}
            QLabel#stepCell {{ padding: 6px 8px; border-bottom: 3px solid {border}; }}
            QLabel#stepCell[state="current"] {{ border-bottom: 3px solid {accent}; }}
            QLabel#stepCell[state="done"] {{ border-bottom: 3px solid {ok}; }}
            QLabel#stepCell[state="upcoming"] {{ color: {muted}; }}
            QFrame#statCard {{ border: 1px solid {border}; border-radius: 6px; }}
            QFrame#statCard[role="change"] {{ border-left: 5px solid {change}; }}
            QFrame#statCard[role="ok"] {{ border-left: 5px solid {ok}; }}
            QFrame#statCard[role="warn"] {{ border-left: 5px solid {warn}; }}
            QFrame#statCard[role="danger"] {{ border-left: 5px solid {danger}; }}
            QFrame#notice {{ border: 1px solid {warn}; border-radius: 6px; padding: 4px; }}
            QFrame#footer {{ border-top: 1px solid {border}; }}
            QToolButton#disclosure {{ border: none; font-weight: 600; padding: 2px; }}
            QPushButton#confirmAction {{
                background-color: #046C4E; color: #FFFFFF; font-weight: 700;
                padding: 7px 16px; border-radius: 5px; border: 1px solid #035740;
            }}
            QPushButton#confirmAction:disabled {{ background-color: {border}; color: {muted}; }}
            QPushButton#confirmAction:focus {{ border: 2px solid {accent}; }}
            """
        )

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _stamp(path: Path) -> tuple[int, int] | None:
        try:
            info = path.stat()
        except OSError:
            return None
        return info.st_size, info.st_mtime_ns

    @staticmethod
    def _scrolled(widget: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(widget)
        return area

    @staticmethod
    def _heading(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("subTitle")
        return label

    @staticmethod
    def _muted(text: str, indent: int = 0) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setProperty("role", "muted")
        if indent:
            label.setContentsMargins(indent, 0, 0, 4)
        return label

    @staticmethod
    def _section(number: str, title: str, description: str, divider: bool = True) -> tuple[QWidget, QVBoxLayout]:
        container = QWidget()
        outer = QVBoxLayout(container)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)
        if divider:
            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            line.setFrameShadow(QFrame.Shadow.Sunken)
            outer.addWidget(line)
        heading = QLabel(f"{number}.  {title}" if number else title)
        heading.setObjectName("sectionTitle")
        outer.addWidget(heading)
        desc = QLabel(description)
        desc.setWordWrap(True)
        desc.setProperty("role", "muted")
        outer.addWidget(desc)
        return container, outer

    def _technical_box(self, title: str) -> tuple[_Collapsible, QLineEdit, QPushButton]:
        box = _Collapsible(title)
        line = QLineEdit()
        line.setReadOnly(True)
        line.setAccessibleName("ExifTool command")
        copy = QPushButton("Copy command")
        copy.setAutoDefault(False)

        def do_copy() -> None:
            QApplication.clipboard().setText(line.text())
            copy.setText("Copied ✓")
            QTimer.singleShot(1500, lambda: copy.setText("Copy command"))

        copy.clicked.connect(do_copy)
        row = QHBoxLayout()
        row.addWidget(line, 1)
        row.addWidget(copy)
        box.body_layout.addWidget(self._muted("The exact ExifTool command Metalens runs. For technical users; you do not need it to use the app."))
        box.body_layout.addLayout(row)
        return box, line, copy

    def _check_all(self, checked: bool) -> None:
        for check in self.file_checks:
            if check.isEnabled():
                check.setChecked(checked)

    @staticmethod
    def _has_field(target: FileTarget, kind: str) -> bool:
        for tag in target.metadata:
            group, name = _split_tag(str(tag))
            if kind == "gps" and (group.upper() == "GPS" or name.startswith("GPS")):
                return True
            if kind == "serial" and "SerialNumber" in name:
                return True
            if kind == "iptc" and group.upper() == "IPTC" and name in _LOCATION_IPTC:
                return True
            if kind == "copyright" and name == "Copyright":
                return True
            if kind == "date" and name == "DateTimeOriginal":
                return True
        return False

    # ------------------------------------------------------------------ setup
    def _build_setup(self) -> None:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(2, 2, 14, 2)
        layout.setSpacing(16)

        # 1. Target files
        section, box = self._section(
            "1", "Choose target files",
            "Only files you can write to can be selected. Metalens edits files in place and keeps an “_original” backup.",
            divider=False,
        )
        picks = QHBoxLayout()
        for text, state in (("Select all", True), ("Select none", False)):
            button = QPushButton(text)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _=False, s=state: self._check_all(s))
            picks.addWidget(button)
        self.file_count_label = QLabel()
        picks.addWidget(self.file_count_label, 1)
        box.addLayout(picks)
        self.file_checks: list[QCheckBox] = []
        for target in self.targets:
            state = "Can be edited" if target.is_writable else "Cannot edit: no write access"
            check = QCheckBox(f"{_short(target.path.name, 60)}   ·   {state}")
            check.setChecked(
                target.is_writable
                and (self.preselected is None or target.path in self.preselected)
            )
            check.setEnabled(target.is_writable)
            check.setProperty("file_path", str(target.path))
            check.setToolTip(str(target.path))
            self.file_checks.append(check)
            box.addWidget(check)
            found = [
                label for kind, label in (
                    ("gps", "GPS location"), ("iptc", "IPTC place names"), ("serial", "camera serial number"),
                    ("copyright", "copyright"), ("date", "capture date"),
                ) if self._has_field(target, kind)
            ]
            box.addWidget(self._muted(
                "Contains: " + ", ".join(found) if found
                else "No location, serial, copyright or capture-date fields found in the loaded metadata.",
                indent=26,
            ))
        layout.addWidget(section)

        # 2. Operations
        section, box = self._section(
            "2", "Choose metadata operations",
            "Only ticked operations are included in the preview. You can combine several.",
        )
        self.copyright_check = QCheckBox("Set copyright")
        box.addWidget(self.copyright_check)
        box.addWidget(self._muted("Writes a copyright value to the EXIF copyright field.", indent=26))
        self.date_check = QCheckBox("Shift date and time")
        box.addWidget(self.date_check)
        box.addWidget(self._muted("Moves EXIF:DateTimeOriginal earlier or later by a fixed amount; optionally EXIF:CreateDate too. Useful when a camera clock was wrong.", indent=26))
        self.gps_check = QCheckBox("Remove GPS and selected sensitive fields")
        box.addWidget(self.gps_check)
        box.addWidget(self._muted("Deletes location and device-identifying fields. You choose exactly which in step 4.", indent=26))
        layout.addWidget(section)

        # 3. Values
        section, box = self._section(
            "3", "Enter values for the selected operations",
            "Each operation you ticked appears below with the values it needs.",
        )
        self.values_placeholder = self._muted("No operation ticked yet. Tick one in step 2 to enter its values here.")
        box.addWidget(self.values_placeholder)

        self.copyright_group = QWidget()
        copyright_form = QFormLayout(self.copyright_group)
        copyright_form.setContentsMargins(0, 0, 0, 0)
        copyright_form.addRow(self._heading("Set copyright"))
        self.copyright_value = QLineEdit()
        self.copyright_value.setPlaceholderText("e.g. © 2026 Your Name")
        copyright_form.addRow("Copyright text", self.copyright_value)
        self.overwrite_check = QCheckBox("Replace existing copyright values")
        self.overwrite_check.setChecked(False)
        copyright_form.addRow("Existing values", self.overwrite_check)
        copyright_form.addRow("", self._muted("Unticked: files that already have a copyright keep it, and only empty ones are filled. Ticked: every selected file is overwritten."))
        box.addWidget(self.copyright_group)

        self.date_group = QWidget()
        date_form = QFormLayout(self.date_group)
        date_form.setContentsMargins(0, 0, 0, 0)
        date_form.addRow(self._heading("Shift date and time"))
        self.date_hours = QSpinBox()
        self.date_hours.setRange(-999, 999)
        self.date_hours.setSuffix(" h")
        self.date_minutes = QSpinBox()
        self.date_minutes.setRange(-59, 59)
        self.date_minutes.setSuffix(" min")
        date_values = QHBoxLayout()
        date_values.addWidget(QLabel("Hours"))
        date_values.addWidget(self.date_hours)
        date_values.addWidget(QLabel("Minutes"))
        date_values.addWidget(self.date_minutes)
        date_values.addStretch()
        date_form.addRow("Adjustment", date_values)
        date_form.addRow("", self._muted("Negative values move dates earlier (subtract); positive values move them later."))
        self.create_date_check = QCheckBox("Also shift EXIF:CreateDate")
        date_form.addRow("Additional field", self.create_date_check)
        box.addWidget(self.date_group)
        layout.addWidget(section)

        # 4. Fields to remove / preserve
        section, box = self._section(
            "4", "Choose metadata fields to remove or keep",
            "Available when “Remove GPS and selected sensitive fields” is ticked. Anything you do not tick is kept.",
        )
        self.remove_placeholder = self._muted("No removal selected. Nothing will be removed.")
        box.addWidget(self.remove_placeholder)
        self.remove_group = QWidget()
        rg = QVBoxLayout(self.remove_group)
        rg.setContentsMargins(0, 0, 0, 0)
        rg.setSpacing(4)
        self.remove_gps_check = QCheckBox("GPS:* position, altitude, time and datum")
        self.remove_gps_check.setChecked(True)
        self.remove_serial_check = QCheckBox("Camera serial numbers")
        self.remove_iptc_check = QCheckBox("IPTC location text (City, Country, Sub-location and State)")
        for check, detail, warning in (
            (self.remove_gps_check,
             "Deletes every GPS tag: latitude, longitude, altitude, GPS timestamp and map datum.",
             "⚠ The photo will no longer show where it was taken."),
            (self.remove_serial_check,
             "Deletes serial numbers that identify the individual camera or lens. Make, model and other settings stay.",
             "⚠ This can’t be restored from the edited file; only the backup keeps it."),
            (self.remove_iptc_check,
             "Deletes typed place names stored as IPTC City, Country, Sub-location and State.",
             "⚠ Place names can reveal location even after GPS is removed. If left unticked they stay in the file."),
        ):
            rg.addWidget(check)
            rg.addWidget(self._muted(detail, indent=26))
            warn = QLabel(warning)
            warn.setWordWrap(True)
            warn.setProperty("role", "warning")
            warn.setContentsMargins(26, 0, 0, 6)
            rg.addWidget(warn)
        self.retained_scope_note = QLabel()
        self.retained_scope_note.setWordWrap(True)
        rg.addWidget(self.retained_scope_note)
        box.addWidget(self.remove_group)
        layout.addWidget(section)

        # 5. Warnings and compatibility
        section, box = self._section(
            "5", "Review warnings and file-type compatibility",
            "Updates as you change the options above.",
        )
        privacy = QLabel(
            "Privacy: removed fields will be absent from edited files. ExifTool backups retain the original "
            "metadata, including any removed location data."
        )
        privacy.setWordWrap(True)
        privacy.setProperty("role", "warning")
        self.privacy_note = privacy
        box.addWidget(privacy)
        self.compat_label = QLabel()
        self.compat_label.setWordWrap(True)
        self.compat_label.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.compat_label)
        box.addWidget(self._muted(
            "Metalens checks file write access and loaded metadata values, but does not pre-check whether every file "
            "format supports each operation. ExifTool may report a per-file error during execution."
        ))
        self.setup_error = QLabel()
        self.setup_error.setWordWrap(True)
        self.setup_error.setProperty("role", "error")
        self.setup_error.setAccessibleName("Configuration problem")
        box.addWidget(self.setup_error)
        layout.addWidget(section)
        self.extended_panel = ExtendedOperationsPanel(
            self.targets,
            exiftool_path=self.exiftool_path,
            targets_provider=self._selected_targets,
            parent=page,
        )
        layout.addWidget(self.extended_panel)
        layout.addStretch()

        # Show or enable value widgets only for ticked operations.
        for toggle, group, widgets in (
            (self.copyright_check, self.copyright_group, (self.copyright_value, self.overwrite_check)),
            (self.date_check, self.date_group, (self.date_hours, self.date_minutes, self.create_date_check)),
            (self.gps_check, self.remove_group, (self.remove_gps_check, self.remove_serial_check, self.remove_iptc_check)),
        ):
            group.setVisible(False)
            for widget in widgets:
                widget.setEnabled(False)
                toggle.toggled.connect(widget.setEnabled)
            toggle.toggled.connect(group.setVisible)
        for widget in (
            self.copyright_check, self.date_check, self.gps_check, self.overwrite_check, self.create_date_check,
            self.remove_gps_check, self.remove_serial_check, self.remove_iptc_check, *self.file_checks,
        ):
            widget.toggled.connect(self._refresh_setup)
        self.copyright_value.textChanged.connect(self._refresh_setup)
        outer.addWidget(self._scrolled(body), 1)
        self.pages.addWidget(page)

    def _selected_targets(self) -> list[FileTarget]:
        paths = {Path(str(c.property("file_path"))) for c in self.file_checks if c.isChecked()}
        return [t for t in self.targets if t.path in paths]

    @staticmethod
    def _names(targets: list[FileTarget], limit: int = 3) -> str:
        names = [_short(t.path.name, 36) for t in targets[:limit]]
        more = len(targets) - limit
        return ", ".join(names) + (f" and {more} more" if more > 0 else "")

    def _refresh_setup(self, *_args: object) -> None:
        """Keep the counts, compatibility notes and kept-metadata note live."""
        selected = self._selected_targets()
        total = len(selected)
        ineligible = [t for t in self.targets if not t.is_writable]
        self.file_count_label.setText(
            f"{total} of {len(self.targets)} files selected"
            + (f" · {len(ineligible)} cannot be edited" if ineligible else "")
        )
        self.values_placeholder.setVisible(
            not (self.copyright_check.isChecked() or self.date_check.isChecked())
        )
        self.remove_placeholder.setVisible(not self.gps_check.isChecked())

        lines: list[str] = []
        if ineligible:
            lines.append(f"• Ineligible (no write access, cannot be selected): {self._names(ineligible)}.")
        if not total:
            lines.append("• No files selected yet.")

        def coverage(label: str, kind: str, missing_note: str) -> None:
            have = [t for t in selected if self._has_field(t, kind)]
            lacking = [t for t in selected if t not in have]
            text = f"• {label}: {len(have)} of {total} selected files contain this field."
            if lacking:
                text += f" {missing_note} ({self._names(lacking)})."
            lines.append(text)

        if total:
            if self.copyright_check.isChecked():
                have = sum(self._has_field(t, "copyright") for t in selected)
                action = "will be replaced" if self.overwrite_check.isChecked() else "will be kept as they are"
                lines.append(f"• Set copyright: {have} of {total} selected files already have a copyright value; those {action}.")
            if self.date_check.isChecked():
                coverage("Shift date", "date", "Files without EXIF:DateTimeOriginal cannot be shifted")
            if self.gps_check.isChecked():
                if self.remove_gps_check.isChecked():
                    coverage("Remove GPS", "gps", "Nothing to remove in the others")
                if self.remove_serial_check.isChecked():
                    coverage("Remove serial numbers", "serial", "Nothing to remove in the others")
                if self.remove_iptc_check.isChecked():
                    coverage("Remove IPTC place names", "iptc", "Nothing to remove in the others")
        if not (self.copyright_check.isChecked() or self.date_check.isChecked() or self.gps_check.isChecked()):
            lines.append("• No operation ticked yet.")
        self.compat_label.setText("\n".join(lines))
        self.privacy_note.setVisible(self.gps_check.isChecked())

        kept = []
        if not self.remove_gps_check.isChecked():
            kept.append("GPS position")
        if not self.remove_serial_check.isChecked():
            kept.append("camera serial numbers")
        if not self.remove_iptc_check.isChecked():
            kept.append("IPTC City, Country, Sub-location and State")
        self.retained_scope_note.setText(
            "Kept (not ticked): " + (", ".join(kept) if kept else "none of these groups")
            + ". Unticked metadata remains. In particular, IPTC City/Country remains unless its option is selected."
        )

    def _fail(self, message: str, focus: QWidget | None = None) -> None:
        self.setup_error.setText(message)
        if focus is not None:
            focus.setFocus()

    def _make_plan(self) -> None:
        self._advanced_preview = None
        self._destination_root = None
        targets = self._selected_targets()
        if not targets:
            self._fail("Select at least one writable file.")
            return

        legacy_operations: list[Operation] = []
        if self.copyright_check.isChecked():
            value = self.copyright_value.text().strip()
            if not value:
                self._fail("Enter a copyright value, or clear Set copyright.", self.copyright_value)
                return
            legacy_operations.append(
                Operation(
                    OperationType.SET_COPYRIGHT,
                    copyright=CopyrightConfig(value, self.overwrite_check.isChecked()),
                )
            )
        if self.date_check.isChecked():
            if not (self.date_hours.value() or self.date_minutes.value()):
                self._fail("Enter a time shift, or clear Shift date and time.", self.date_hours)
                return
            legacy_operations.append(
                Operation(
                    OperationType.SHIFT_DATE,
                    shift_date=ShiftDateConfig(
                        self.date_hours.value(),
                        self.date_minutes.value(),
                        self.create_date_check.isChecked(),
                    ),
                )
            )
        if self.gps_check.isChecked():
            if not any((
                self.remove_gps_check.isChecked(),
                self.remove_serial_check.isChecked(),
                self.remove_iptc_check.isChecked(),
            )):
                self._fail("Select at least one metadata group to remove.", self.remove_gps_check)
                return
            legacy_operations.append(
                Operation(
                    OperationType.SCRUB_GPS,
                    scrub_gps=ScrubGpsConfig(
                        self.remove_gps_check.isChecked(),
                        self.remove_serial_check.isChecked(),
                        self.remove_iptc_check.isChecked(),
                    ),
                )
            )

        try:
            extended = self.extended_panel.collect_configuration(targets)
            operations = [*legacy_operations, *extended.operations]
            if extended.advanced_remove_all is not None:
                if legacy_operations:
                    raise ValueError(
                        "Advanced remove-all is separate and cannot be combined with the original basic metadata operations."
                    )
                self._advanced_preview = extended.advanced_remove_all
                plan = extended.advanced_remove_all.change_plan
            else:
                self._advanced_preview = None
                # Combine overlapping selective-removal controls into one typed operation.
                scrub_operations = [
                    operation for operation in operations
                    if operation.op_type is OperationType.SCRUB_GPS and operation.scrub_gps
                ]
                if len(scrub_operations) > 1:
                    configs = [operation.scrub_gps for operation in scrub_operations]
                    merged_scrub = ScrubGpsConfig(
                        remove_gps=any(cfg.remove_gps for cfg in configs),
                        remove_camera_serial=any(cfg.remove_camera_serial for cfg in configs),
                        remove_iptc_location=any(cfg.remove_iptc_location for cfg in configs),
                        remove_xmp_location=any(cfg.remove_xmp_location for cfg in configs),
                        sensitive_tags=tuple(dict.fromkeys(tag for cfg in configs for tag in cfg.sensitive_tags)),
                        metadata_groups=tuple(dict.fromkeys(group for cfg in configs for group in cfg.metadata_groups)),
                        remove_icc_profile=any(cfg.remove_icc_profile for cfg in configs),
                    )
                    first = operations.index(scrub_operations[0])
                    operations = [
                        operation for operation in operations
                        if not (operation.op_type is OperationType.SCRUB_GPS and operation.scrub_gps)
                    ]
                    operations.insert(first, Operation(OperationType.SCRUB_GPS, scrub_gps=merged_scrub))

                if not operations and extended.path_plan is None:
                    raise ValueError("Select at least one file operation, metadata edit, or removal action.")
                core_operations = [
                    operation for operation in operations
                    if operation.op_type is OperationType.CORE_METADATA
                ]
                standard_operations = [
                    operation for operation in operations
                    if operation.op_type is not OperationType.CORE_METADATA
                ]
                # Core metadata has a dedicated planner and invocation builder; it is
                # deliberately not routed through the general operation planner.
                plan = build_change_plan(targets, standard_operations)
                items = list(plan.items)
                invocations = {path: list(commands) for path, commands in plan.command_invocations.items()}
                warnings = list(plan.warnings)
                command_lines = [plan.command_display] if plan.command_display else []
                core_tag_owners: dict[tuple[Path, str], int] = {}
                standard_tag_owners = {
                    (item.file_path, _canonical_tag(item.tag))
                    for item in plan.items
                    if item.status in {ChangeStatus.MODIFIED, ChangeStatus.REMOVED}
                }
                scrub_configs = [
                    operation.scrub_gps for operation in standard_operations
                    if operation.op_type is OperationType.SCRUB_GPS and operation.scrub_gps
                ]
                for operation_index, operation in enumerate(core_operations):
                    errors = validate_core_metadata_operation(operation, targets)
                    if errors:
                        raise ValueError("\n".join(errors))
                    core_items = plan_core_metadata_changes(operation, targets)
                    for item in core_items:
                        if item.status not in {ChangeStatus.MODIFIED, ChangeStatus.REMOVED}:
                            continue
                        key = (item.file_path, _canonical_tag(item.tag))
                        if key in standard_tag_owners:
                            raise ValueError(
                                f"{item.tag} in {item.file_name} is also targeted by another selected operation. "
                                "Remove the overlapping edit or removal before previewing."
                            )
                        for scrub_config in scrub_configs:
                            if _tag_selected_for_removal(item.tag, scrub_config):
                                raise ValueError(
                                    f"{item.tag} in {item.file_name} is selected for both writing and privacy removal. "
                                    "Disable the conflicting operation before previewing."
                                )
                        previous_owner = core_tag_owners.get(key)
                        if previous_owner is not None and previous_owner != operation_index:
                            raise ValueError(
                                f"More than one selected core metadata operation edits {item.tag} "
                                f"in {item.file_name}. Remove the overlapping edit or metadata-copy category."
                            )
                        core_tag_owners[key] = operation_index
                    items.extend(core_items)
                    warnings.extend(core_metadata_warnings(operation, targets))
                    for target in targets:
                        invocations.setdefault(target.path, []).extend(
                            build_core_metadata_invocations(operation, target, core_items)
                        )
                for target in targets:
                    commands = invocations.get(target.path, [])
                    core_commands = commands[len(plan.command_invocations.get(target.path, [])):]
                    if core_commands:
                        command_lines.append(
                            f"{target.path.name}: " + "  |  ".join(shell_join(command) for command in core_commands)
                        )
                plan = replace(
                    plan,
                    operations=operations,
                    items=items,
                    command_invocations=invocations,
                    warnings=list(dict.fromkeys(warnings)),
                    command_display="\n".join(dict.fromkeys(line for line in command_lines if line)),
                )

            self._destination_root = extended.destination_root
            if extended.path_plan is not None:
                plan = merge_path_changes(plan, extended.path_plan)
        except (OSError, ValueError, TypeError) as error:
            self._fail(str(error))
            return

        self.plan = plan
        self._gpx_selected = any(
            operation.op_type is OperationType.GEOTAG_GPX for operation in plan.operations
        )
        self.setup_error.clear()
        self._render_plan()
        self._show_page(1)

    # ---------------------------------------------------------------- preview
    def _build_preview(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        cards = QHBoxLayout()
        self.card_changes = _StatCard("fields will change", "change")
        self.card_files = _StatCard("files affected", "ok")
        self.card_blocked = _StatCard("files blocked", "warn")
        self.card_unchanged = _StatCard("rows already match", "neutral")
        for card in (self.card_changes, self.card_files, self.card_blocked, self.card_unchanged):
            cards.addWidget(card)
        layout.addLayout(cards)
        self.preview_summary = QLabel()
        self.preview_summary.setProperty("role", "muted")
        layout.addWidget(self.preview_summary)
        self.no_change_notice = QLabel()
        self.no_change_notice.setWordWrap(True)
        self.no_change_notice.setProperty("role", "warning")
        self.no_change_notice.hide()
        layout.addWidget(self.no_change_notice)

        self.change_table = QTableWidget(0, 6)
        self.change_table.setHorizontalHeaderLabels(["File", "Field", "Current value", "Proposed value", "What happens", "Details"])
        self.change_table.setWordWrap(True)
        self.change_table.setSortingEnabled(False)
        self.change_table.setAlternatingRowColors(False)
        self.change_table.setMinimumHeight(220)
        self.change_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.change_table.verticalHeader().hide()
        self.change_table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        hdr = self.change_table.horizontalHeader()
        for col, mode, width in (
            (0, QHeaderView.ResizeMode.Interactive, 170), (1, QHeaderView.ResizeMode.Interactive, 170),
            (2, QHeaderView.ResizeMode.Stretch, 0), (3, QHeaderView.ResizeMode.Stretch, 0),
            (4, QHeaderView.ResizeMode.Interactive, 150), (5, QHeaderView.ResizeMode.Stretch, 0),
        ):
            hdr.setSectionResizeMode(col, mode)
            if width:
                hdr.resizeSection(col, width)
        hdr.sectionResized.connect(lambda *_: QTimer.singleShot(0, self.change_table.resizeRowsToContents))
        layout.addWidget(self.change_table, 1)
        self.show_unchanged = QCheckBox("Show unchanged fields")
        self.show_unchanged.setChecked(False)
        self.show_unchanged.setToolTip("Also list fields that already match or are not present.")
        self.show_unchanged.toggled.connect(self._render_plan)
        row = QHBoxLayout()
        row.addWidget(self.show_unchanged)
        row.addWidget(self._muted("Hidden by default so real changes stand out. Hover a cell to see its full text."), 1)
        layout.addLayout(row)

        summaries = QHBoxLayout()
        summaries.setSpacing(16)
        for title, attr in (
            ("What will be removed", "scope_label"),
            ("What stays untouched", "preserved_label"),
            ("Warnings and compatibility", "plan_warnings"),
        ):
            column = QVBoxLayout()
            column.addWidget(self._heading(title))
            label = QLabel()
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            setattr(self, attr, label)
            column.addWidget(label)
            column.addStretch()
            summaries.addLayout(column, 1)
        layout.addLayout(summaries)
        self.advanced_audit_box = _Collapsible("Per-file advanced remove-all audit")
        self.advanced_audit_label = QLabel()
        self.advanced_audit_label.setWordWrap(True)
        self.advanced_audit_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.advanced_audit_box.body_layout.addWidget(self.advanced_audit_label)
        self.advanced_audit_box.hide()
        layout.addWidget(self.advanced_audit_box)
        self.path_preview_label = QLabel()
        self.path_preview_label.setWordWrap(True)
        self.path_preview_label.setProperty("role", "muted")
        self.path_preview_label.hide()
        layout.addWidget(self.path_preview_label)

        self.technical_box, self.command_preview, _copy = self._technical_box("Technical details (ExifTool command)")
        self.technical_toggle = self.technical_box.button
        layout.addWidget(self.technical_box)
        self.pages.addWidget(page)

    def _preserved_text(self) -> str:
        assert self.plan is not None
        kept = [
            "All metadata not listed as scheduled for change or removal remains in place."
        ]
        for operation in self.plan.operations:
            if operation.op_type is OperationType.SCRUB_GPS and operation.scrub_gps:
                config = operation.scrub_gps
                names = []
                if not config.remove_gps:
                    names.append("GPS position")
                if not config.remove_camera_serial:
                    names.append("camera and lens serial numbers")
                if not config.remove_iptc_location:
                    names.append("IPTC location fields")
                if not config.remove_xmp_location:
                    names.append("XMP location fields")
                if not config.remove_icc_profile:
                    names.append("embedded ICC profiles")
                if names:
                    kept.append("Not selected for removal, so kept: " + ", ".join(names) + ".")
                if config.metadata_groups:
                    kept.append(
                        "Only these additional metadata groups are selected for removal: "
                        + ", ".join(config.metadata_groups) + ". Other groups remain."
                    )
                if config.sensitive_tags:
                    kept.append(
                        "Only these exact additional tags are selected: "
                        + ", ".join(config.sensitive_tags) + ". Other tags remain."
                    )
            if operation.op_type is OperationType.SET_COPYRIGHT and operation.copyright and not operation.copyright.overwrite_existing:
                kept.append("Existing copyright values are kept; only empty ones are filled.")
        if self._advanced_preview is not None:
            kept.append(
                "Advanced remove-all is limited to visible, safely addressable metadata. "
                "The per-file audit above identifies retained MakerNotes, RAW rendering fields, "
                "unsupported tags, and anything that cannot be verified."
            )
        return "\n".join(kept)

    def _render_plan(self) -> None:
        assert self.plan is not None
        plan = self.plan
        changing_items = [
            item for item in plan.items
            if item.status.value in {"MODIFIED", "REMOVED"}
        ]
        changing_paths = [
            change for change in plan.path_changes
            if change.status.value == "MODIFIED"
        ]
        unchanged_rows = sum(item.status.value == "UNCHANGED" for item in plan.items)
        unchanged_rows += sum(change.status.value == "UNCHANGED" for change in plan.path_changes)
        affected = {item.file_path for item in changing_items}
        affected.update(change.source_path for change in changing_paths)
        self.card_changes.set(plan.planned_change_count, "metadata/path changes")
        self.card_files.set(len(affected), "files affected")
        self.card_blocked.set(plan.blocked_file_count, "files blocked")
        self.card_unchanged.set(unchanged_rows, "rows already match or remain unchanged")
        self.preview_summary.setText(
            f"Targets: {len(plan.targets)} selected · {len(plan.items)} metadata rows · "
            f"{len(plan.path_changes)} path rows · {plan.planned_change_count} proposed changes · "
            f"{plan.blocked_file_count} blocked files"
        )
        no_changes = plan.planned_change_count == 0
        self.no_change_notice.setText(
            "⚠ No actionable changes are staged. No files will be written or moved. "
            "Return to settings to adjust the operation or choose different files."
        )
        self.no_change_notice.setVisible(no_changes)

        state_labels = {
            "MODIFIED": ("✎ Will change", "change"),
            "REMOVED": ("✕ Will remove", "danger"),
            "UNCHANGED": ("＝ Unchanged", None),
            "BLOCKED": ("⛔ Blocked", "warn"),
        }
        rows: list[tuple[str, str, str, str, str, str, Path, str | None]] = []
        for item in plan.items:
            if item.status.value == "UNCHANGED" and not self.show_unchanged.isChecked():
                continue
            label, tone = state_labels.get(item.status.value, (item.status.value, None))
            rows.append((
                item.file_name, item.tag, str(item.current_value) or "(empty)",
                str(item.proposed_value) or "(empty)", label, item.note,
                item.file_path, tone,
            ))
        # Path previews always show every source and destination, including blocked files.
        for change in plan.path_changes:
            label, tone = state_labels.get(change.status.value, (change.status.value, None))
            if change.status.value == "MODIFIED":
                label = "↗ Will rename/move"
            elif change.note.casefold().startswith("skipped because"):
                label, tone = "Skipped by missing-value policy", "warn"
            rows.append((
                change.source_path.name, "Destination path", str(change.source_path),
                str(change.destination_path), label, change.note,
                change.source_path, tone,
            ))
        self.change_table.setRowCount(len(rows))
        for row_index, (file_name, field, current, proposed, label, note, path, tone) in enumerate(rows):
            values = [file_name, field, current, proposed, label, note]
            for col, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                cell.setToolTip(f"{path}\n{value}" if col == 0 else str(value))
                if tone:
                    cell.setBackground(_tint(tone))
                if col == 4:
                    font = cell.font()
                    font.setBold(True)
                    cell.setFont(font)
                self.change_table.setItem(row_index, col, cell)
        self.change_table.resizeRowsToContents()

        scope = [
            f"• {item.action}: {item.group_label} ({item.present_in_count}/{item.total_files} files)"
            for item in plan.removal_scope
        ]
        self.scope_label.setText("\n".join(scope) if scope else "No metadata removal selected.")
        self.preserved_label.setText(self._preserved_text())
        self.plan_warnings.setText(
            "\n".join(f"• {warning}" for warning in plan.warnings)
            if plan.warnings else "No planner warnings."
        )
        self.command_preview.setText(plan.command_display)

        if self._advanced_preview is not None:
            audit_lines: list[str] = []
            for audit in self._advanced_preview.audits:
                audit_lines.append(str(audit.file_path))
                audit_lines.append("  Scheduled for removal: " + (", ".join(audit.scheduled_for_removal) or "none"))
                audit_lines.append("  Metadata that remains: " + (", ".join(audit.metadata_that_remains) or "none"))
                audit_lines.append("  Unsupported: " + (", ".join(audit.unsupported_tags) or "none"))
                audit_lines.append("  Cannot be verified: " + (", ".join(audit.cannot_be_verified) or "none"))
                audit_lines.extend("  Note: " + note for note in audit.notes)
            self.advanced_audit_label.setText("\n".join(audit_lines))
            self.advanced_audit_box.show()
        else:
            self.advanced_audit_label.clear()
            self.advanced_audit_box.hide()

        path_lines = []
        if plan.path_changes:
            path_lines.append("Filesystem plan (source → proposed destination):")
            path_lines.extend(
                f"{change.status.value}: {change.source_path} → {change.destination_path} — {change.note}"
                for change in plan.path_changes
            )
        if self._gpx_selected:
            gpx_items = [
                item for item in plan.items
                if item.operation_type is OperationType.GEOTAG_GPX
            ]
            matched = {
                item.file_path for item in gpx_items
                if item.tag.startswith("GPS:") and item.status.value == "MODIFIED"
            }
            unmatched = {
                item.file_path: item.note for item in gpx_items
                if item.tag == "GPX match"
            }
            missing_time = [
                path.name for path, note in unmatched.items()
                if "capture timestamp" in note.casefold() or "date" in note.casefold()
            ]
            path_lines.append(
                f"GPX matching: {len(matched)} file(s) matched; {len(unmatched)} unmatched/blocked; "
                f"{len(missing_time)} without a usable capture timestamp."
            )
            path_lines.extend(f"{path.name}: {note}" for path, note in unmatched.items())
        self.path_preview_label.setText("\n".join(path_lines))
        self.path_preview_label.setVisible(bool(path_lines))

    # ----------------------------------------------------------- confirmation
    def _build_confirmation(self) -> None:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(2, 2, 14, 2)
        layout.setSpacing(12)
        self.confirm_banner = QLabel()
        self.confirm_banner.setObjectName("sectionTitle")
        self.confirm_banner.setWordWrap(True)
        layout.addWidget(self.confirm_banner)
        cards = QHBoxLayout()
        self.confirm_card_files = _StatCard("files will be edited", "ok")
        self.confirm_card_changes = _StatCard("fields will change", "change")
        self.confirm_card_blocked = _StatCard("files blocked", "warn")
        for card in (self.confirm_card_files, self.confirm_card_changes, self.confirm_card_blocked):
            cards.addWidget(card)
        layout.addLayout(cards)

        layout.addWidget(self._heading("Operations to perform"))
        self.confirm_summary = QLabel()
        self.confirm_summary.setWordWrap(True)
        self.confirm_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.confirm_summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.confirm_summary)
        columns = QHBoxLayout()
        columns.setSpacing(16)
        for title, attr in (
            ("Will be removed", "confirm_scope"), ("Will be kept", "confirm_kept"), ("Warnings", "confirm_warnings"),
        ):
            column = QVBoxLayout()
            column.addWidget(self._heading(title))
            label = QLabel()
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            setattr(self, attr, label)
            column.addWidget(label)
            column.addStretch()
            columns.addLayout(column, 1)
        layout.addLayout(columns)

        header = QHBoxLayout()
        header.addWidget(self._heading("Target files and their changes"))
        header.addStretch()
        for text, expand in (("Expand all", True), ("Collapse all", False)):
            button = QPushButton(text)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _=False, e=expand: self.confirm_tree.expandAll() if e else self.confirm_tree.collapseAll())
            header.addWidget(button)
        layout.addLayout(header)
        self.confirm_tree = QTreeWidget()
        self.confirm_tree.setColumnCount(3)
        self.confirm_tree.setHeaderLabels(["File / field", "Current", "Proposed"])
        self.confirm_tree.setWordWrap(True)
        self.confirm_tree.setUniformRowHeights(False)
        self.confirm_tree.setMinimumHeight(180)
        self.confirm_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.confirm_tree.header().resizeSection(0, 330)
        self.confirm_tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.confirm_tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.confirm_tree)

        layout.addWidget(self._heading("Where files are saved and backed up"))
        self.confirm_backup = QLabel()
        self.confirm_backup.setWordWrap(True)
        self.confirm_backup.setTextFormat(Qt.TextFormat.PlainText)
        self.confirm_backup.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.confirm_backup)

        self.confirm_technical_box, self.confirm_command, _copy = self._technical_box("Technical details (ExifTool command)")
        self.confirm_technical_toggle = self.confirm_technical_box.button
        layout.addWidget(self.confirm_technical_box)
        layout.addStretch()
        outer.addWidget(self._scrolled(body), 1)

        self.confirm_ack = QCheckBox("I reviewed the staged changes, target files and safety information.")
        self.confirm_ack.toggled.connect(self._update_execute_enabled)
        outer.addWidget(self.confirm_ack)
        self.execution_progress = QProgressBar()
        self.execution_progress.setRange(0, 0)
        self.execution_progress.setTextVisible(False)
        self.execution_progress.hide()
        outer.addWidget(self.execution_progress)
        self.execute_error = QLabel()
        self.execute_error.setWordWrap(True)
        self.execute_error.setProperty("role", "error")
        outer.addWidget(self.execute_error)
        self.pages.addWidget(page)

    def _show_confirmation(self) -> None:
        assert self.plan is not None
        plan = self.plan
        self.confirm_tree.clear()
        if plan.planned_change_count == 0:
            self.confirm_banner.setText("Nothing to write or move")
            self.confirm_summary.setText(
                "No actionable changes are staged. No files will be written or moved. "
                "Return to settings to change the operation or choose different files."
            )
            for label in (self.confirm_scope, self.confirm_kept, self.confirm_warnings):
                label.clear()
            self.confirm_backup.setText("No files will be edited or moved, so no backups or destinations are created.")
            self.confirm_command.clear()
            for card in (self.confirm_card_files, self.confirm_card_changes, self.confirm_card_blocked):
                card.set(0)
            self.confirm_ack.setChecked(False)
            self.execute_error.clear()
            self._show_page(2)
            return

        operations: list[str] = []
        for operation in plan.operations:
            if operation.op_type is OperationType.SET_COPYRIGHT and operation.copyright:
                mode = "replace existing" if operation.copyright.overwrite_existing else "fill empty only"
                operations.append(f"• Set copyright to {operation.copyright.value!r} ({mode})")
            elif operation.op_type is OperationType.SHIFT_DATE and operation.shift_date:
                create_date = "; also EXIF:CreateDate" if operation.shift_date.include_create_date else ""
                operations.append(
                    f"• Shift EXIF:DateTimeOriginal by {operation.shift_date.hours:+d}h "
                    f"{operation.shift_date.minutes:+d}m{create_date}"
                )
            elif operation.op_type is OperationType.CORE_METADATA:
                operations.append("• Apply selected core metadata field, keyword, date, or copy edits")
            elif operation.op_type is OperationType.SCRUB_GPS and operation.scrub_gps:
                groups = []
                config = operation.scrub_gps
                if config.remove_gps:
                    groups.append("GPS metadata")
                if config.remove_camera_serial:
                    groups.append("camera/lens serial numbers")
                if config.remove_iptc_location:
                    groups.append("IPTC location")
                if config.remove_xmp_location:
                    groups.append("XMP location")
                groups.extend(config.metadata_groups)
                groups.extend(config.sensitive_tags)
                if config.remove_icc_profile:
                    groups.append("ICC profiles")
                operations.append("• Remove " + (", ".join(groups) if groups else "selected metadata"))
            elif operation.op_type is OperationType.SET_GPS:
                operations.append("• Assign the selected manual GPS coordinates")
            elif operation.op_type is OperationType.GEOTAG_GPX:
                operations.append("• Geotag matching files using the selected GPX track")
            elif operation.op_type is OperationType.SET_ORIENTATION and operation.orientation:
                operations.append(
                    f"• Set EXIF orientation to {operation.orientation.value}: "
                    f"{ORIENTATION_LABELS[operation.orientation.value]} (metadata only)"
                )
            elif operation.op_type is OperationType.SET_ICC_PROFILE and operation.icc_profile:
                verb = "Import" if operation.icc_profile.source_kind.value == "import_file" else "Copy"
                operations.append(f"• {verb} ICC profile from {operation.icc_profile.source_path}")

        if self._advanced_preview is not None:
            operations.append("• Advanced remove-all metadata audit and removal (destructive)")
        if plan.path_changes:
            label = "organize files into directories" if self._destination_root is not None else "rename files using metadata"
            operations.append(f"• {label} ({sum(change.status is ChangeStatus.MODIFIED for change in plan.path_changes)} destination changes planned)")

        changing_items = [
            item for item in plan.items
            if item.status in {ChangeStatus.MODIFIED, ChangeStatus.REMOVED}
        ]
        changing_paths = [
            change for change in plan.path_changes if change.status is ChangeStatus.MODIFIED
        ]
        affected_paths = {item.file_path for item in changing_items}
        affected_paths.update(change.source_path for change in changing_paths)
        blocked_items = [item for item in plan.items if item.status is ChangeStatus.BLOCKED]
        blocked_paths = {item.file_path for item in blocked_items}
        blocked_paths.update(
            change.source_path for change in plan.path_changes
            if change.status is ChangeStatus.BLOCKED
        )

        self.confirm_banner.setText(
            f"You are about to apply {plan.planned_change_count} metadata/path change(s) "
            f"across {len(affected_paths)} file(s)"
        )
        self.confirm_card_files.set(len(affected_paths), "files expected to change")
        self.confirm_card_changes.set(plan.planned_change_count, "metadata/path changes")
        self.confirm_card_blocked.set(len(blocked_paths), "files blocked")
        self.confirm_summary.setText(
            "\n".join(operations)
            + f"\nExpected metadata field changes: {len(changing_items)}"
            + f"\nExpected path changes: {len(changing_paths)}"
            + f"\nBlocked metadata rows: {len(blocked_items)}"
            + f"\nBlocked path operations: {sum(change.status is ChangeStatus.BLOCKED for change in plan.path_changes)}"
            + f"\nSelected files: {len(plan.targets)}"
        )
        scope = "; ".join(
            f"{item.action}: {item.group_label} ({item.present_in_count}/{item.total_files} files)"
            for item in plan.removal_scope
        ) or "No metadata removal selected."
        self.confirm_scope.setText(scope)
        self.confirm_kept.setText(self._preserved_text())
        warning_lines = list(plan.warnings)
        if self._advanced_preview is not None:
            warning_lines.extend(self._advanced_preview.warnings)
        self.confirm_warnings.setText(
            "\n".join(f"• {warning}" for warning in dict.fromkeys(warning_lines))
            if warning_lines else "None"
        )

        changes_by_file: dict[Path, list] = {}
        for item in changing_items:
            changes_by_file.setdefault(item.file_path, []).append(item)
        paths_by_file = {change.source_path: change for change in plan.path_changes}
        for target in plan.targets:
            metadata_changes = changes_by_file.get(target.path, [])
            path_change = paths_by_file.get(target.path)
            file_changes = len(metadata_changes) + int(
                path_change is not None and path_change.status is ChangeStatus.MODIFIED
            )
            if not target.is_writable:
                text = f"⛔ {_short(target.path.name, 40)} — cannot be edited (no write access)"
                tone = "warn"
            elif file_changes:
                text = f"✎ {_short(target.path.name, 40)} — {file_changes} planned change(s)"
                tone = "change"
            else:
                text = f"＝ {_short(target.path.name, 40)} — nothing to change"
                tone = None
            top = QTreeWidgetItem([text, "", ""])
            top.setToolTip(0, str(target.path))
            if tone:
                for column in range(3):
                    top.setBackground(column, _tint(tone, 0.12))
            self.confirm_tree.addTopLevelItem(top)
            for item in metadata_changes:
                child = QTreeWidgetItem([
                    item.tag,
                    str(item.current_value) or "(empty)",
                    str(item.proposed_value) or "(empty)",
                ])
                for column in range(3):
                    child.setToolTip(column, child.text(column))
                top.addChild(child)
            if path_change is not None:
                path_label = "Destination path"
                path_child = QTreeWidgetItem([
                    path_label,
                    str(path_change.source_path),
                    str(path_change.destination_path),
                ])
                path_child.setToolTip(1, str(path_change.source_path))
                path_child.setToolTip(2, path_change.note or str(path_change.destination_path))
                top.addChild(path_child)

        if len(plan.targets) <= 6:
            self.confirm_tree.expandAll()

        backup_parts: list[str] = []
        metadata_change_paths = sorted({item.file_path for item in changing_items}, key=str)
        if metadata_change_paths:
            old = [f"{path}_original" for path in metadata_change_paths if Path(f"{path}_original").exists()]
            if old:
                backup_parts.append(
                    "⚠ Earlier _original backups exist and will be kept; no new current-version backup "
                    "is guaranteed for those files:\n" + "\n".join(old)
                )
            else:
                backup_parts.append(
                    "ExifTool creates an _original backup beside each file changed by the metadata stage. "
                    "Backups retain the original metadata, including fields selected for removal."
                )
        if plan.path_changes:
            if self._destination_root is not None:
                backup_parts.append(f"Files will be moved under: {self._destination_root}")
            else:
                backup_parts.append("Renamed files remain in their original directories.")
            backup_parts.append(
                "Filesystem operations do not create additional backups. Where metadata edits run first, "
                "their _original backup remains beside the source path while the edited file is moved. "
                "A failed/skipped/verification-failed metadata stage prevents that file from moving."
            )
        if not backup_parts:
            backup_parts.append("No metadata backups or filesystem path changes are expected.")
        self.confirm_backup.setText("\n\n".join(backup_parts))
        self.confirm_command.setText(plan.command_display)
        self.confirm_ack.setChecked(False)
        self.execute_button.setEnabled(False)
        self.execute_error.setProperty("role", "error" if plan.planned_change_count == 0 else "muted")
        self.execute_error.setText(
            "No writable file has an actionable change. Nothing can be written."
            if plan.planned_change_count == 0
            else "Tick the acknowledgement above to enable the confirm button."
        )
        self.execute_error.style().unpolish(self.execute_error)
        self.execute_error.style().polish(self.execute_error)
        self._show_page(2)

    def _update_execute_enabled(self, acknowledged: bool) -> None:
        if self.plan is None or self.plan.planned_change_count == 0 or self._execution_thread is not None:
            self.execute_button.setEnabled(False)
            return
        self.execute_button.setEnabled(acknowledged)
        if acknowledged:
            self.execute_error.clear()

    def _execute(self) -> None:
        if not self.confirm_ack.isChecked():
            self.execute_error.setText("Review the confirmation and check the acknowledgement to continue.")
            return
        if self.plan is None:
            return
        if self._execution_thread is not None:
            return
        if any(self._stamp(target.path) != self.stamps[target.path] for target in self.plan.targets):
            self.execute_error.setText(
                "A file changed on disk since it was read. Close this window and review the edits again."
            )
            return

        self.execute_button.setEnabled(False)
        self.confirm_ack.setEnabled(False)
        self.execution_progress.show()
        self.execute_error.setProperty("role", "muted")
        self.execute_error.setText("Executing the confirmed batch… The application remains responsive.")
        self.execute_error.repaint()
        self._execution_thread = QThread(self)
        self._execution_worker = _BatchExecutionWorker(
            self.plan,
            self.exiftool_path,
            self._advanced_preview,
            self._destination_root,
        )
        self._execution_worker.moveToThread(self._execution_thread)
        self._execution_thread.started.connect(self._execution_worker.run)
        self._execution_worker.completed.connect(self._on_execution_completed)
        self._execution_worker.completed.connect(self._execution_thread.quit)
        self._execution_worker.completed.connect(self._execution_worker.deleteLater)
        self._execution_thread.finished.connect(self._on_execution_thread_finished)
        self._execution_thread.finished.connect(self._execution_thread.deleteLater)
        self._execution_thread.start()

    @Slot(object, object, object)
    def _on_execution_completed(self, report, audits, error) -> None:
        self.execution_progress.hide()
        if error is not None:
            self.execute_button.setEnabled(True)
            self.confirm_ack.setEnabled(True)
            self.execute_error.setProperty("role", "error")
            self.execute_error.setText(f"Execution could not start or complete: {error}")
            self.execute_error.style().unpolish(self.execute_error)
            self.execute_error.style().polish(self.execute_error)
            return
        self.report = report
        self._final_removal_audits = audits
        self._render_results()
        self._show_page(3)

    @Slot()
    def _on_execution_thread_finished(self) -> None:
        self._execution_thread = None
        self._execution_worker = None

    # ---------------------------------------------------------------- results
    def _build_results(self) -> None:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(2, 2, 14, 2)
        layout.setSpacing(10)
        cards = QHBoxLayout()
        self.card_done = _StatCard("changed", "ok")
        self.card_same = _StatCard("unchanged", "neutral")
        self.card_skipped = _StatCard("skipped", "warn")
        self.card_failed = _StatCard("failed", "danger")
        self.card_verification_failed = _StatCard("verification failed", "danger")
        for card in (
            self.card_done, self.card_same, self.card_skipped,
            self.card_failed, self.card_verification_failed,
        ):
            cards.addWidget(card)
        layout.addLayout(cards)
        self.result_summary = QLabel()
        self.result_summary.setProperty("role", "muted")
        layout.addWidget(self.result_summary)
        layout.addWidget(self._muted(
            "✔ Changed: a metadata edit or path operation completed.   ＝ Unchanged: no edit was needed. "
            "Skipped: the operation was deliberately not run.   Failed: execution failed. "
            "Verification failed: a write ran but could not be confirmed."
        ))
        self.result_table = QTableWidget(0, 4)
        self.result_table.setHorizontalHeaderLabels(["File / destination", "Result", "Why", "Backup"])
        self.result_table.setWordWrap(True)
        self.result_table.verticalHeader().hide()
        self.result_table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        hdr = self.result_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.resizeSection(0, 200)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hdr.resizeSection(1, 120)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        hdr.resizeSection(3, 220)
        hdr.sectionResized.connect(lambda *_: QTimer.singleShot(0, self.result_table.resizeRowsToContents))
        layout.addWidget(self.result_table)

        layout.addWidget(self._heading("Backups and file locations"))
        self.output_location = QLabel()
        self.output_location.setWordWrap(True)
        self.output_location.setTextFormat(Qt.TextFormat.PlainText)
        self.output_location.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.output_location)

        self.recovery_box = _Collapsible("How to recover an original (there is no undo)")
        recovery = QLabel(RECOVERY_STEPS)
        recovery.setWordWrap(True)
        self.recovery_box.body_layout.addWidget(recovery)
        self.recovery_box.button.setChecked(True)
        layout.addWidget(self.recovery_box)

        self.technical_results_box, self.result_command, _copy = self._technical_box("Technical details (command and ExifTool output)")
        self.technical_results_toggle = self.technical_results_box.button
        self.raw_output = QLabel()
        self.raw_output.setWordWrap(True)
        self.raw_output.setTextFormat(Qt.TextFormat.PlainText)
        self.raw_output.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.technical_results_box.body_layout.addWidget(self.raw_output)
        layout.addWidget(self.technical_results_box)
        layout.addStretch()
        outer.addWidget(self._scrolled(body), 1)
        self.pages.addWidget(page)

    def _render_results(self) -> None:
        assert self.report is not None
        report = self.report
        self.card_done.set(report.changed_count)
        self.card_same.set(report.unchanged_count)
        self.card_skipped.set(report.skipped_count)
        self.card_failed.set(report.failed_count)
        self.card_verification_failed.set(report.verification_failed_count)
        self.result_summary.setText(
            f"Results — {report.changed_count} changed · {report.unchanged_count} unchanged · "
            f"{report.skipped_count} skipped · {report.failed_count} failed · "
            f"{report.verification_failed_count} verification failed · "
            f"{report.attempted_count} write/move attempt(s)"
        )
        status_labels = {
            ExecutionStatus.CHANGED: ("CHANGED", "A metadata edit or filesystem operation completed.", "ok"),
            ExecutionStatus.UNCHANGED: ("UNCHANGED", "No edit was needed for this file.", None),
            ExecutionStatus.SKIPPED: ("SKIPPED", "The operation was not run for this file.", "warn"),
            ExecutionStatus.FAILED: ("FAILED", "The operation could not be completed.", "danger"),
            ExecutionStatus.VERIFICATION_FAILED: (
                "VERIFICATION FAILED", "A write was attempted, but the resulting metadata could not be verified.", "danger"
            ),
        }
        destinations = {
            mapping.source_path: mapping.destination_path
            for mapping in report.path_mappings
            if mapping.status is ExecutionStatus.CHANGED
        }
        self.result_table.setRowCount(len(report.results))
        missing_backup: list[str] = []
        metadata_writes_were_planned = bool(self.plan and any(
            item.status in {ChangeStatus.MODIFIED, ChangeStatus.REMOVED}
            for item in self.plan.items
        ))
        for row, result in enumerate(report.results):
            label, explanation, tone = status_labels[result.status]
            detail = result.error_reason or result.summary
            why = explanation if not detail or detail == explanation else f"{explanation} {detail}"
            final_path = destinations.get(result.file_path)
            file_label = (
                f"{result.file_path.name} → {final_path}"
                if final_path is not None else result.file_name
            )
            if result.backup_path:
                backup = _short(Path(result.backup_path).name, 34)
            elif result.status is ExecutionStatus.CHANGED and metadata_writes_were_planned:
                backup = "No backup reported"
                missing_backup.append(result.file_name)
            elif result.status is ExecutionStatus.CHANGED and report.path_mappings:
                backup = "— path move; no backup"
            else:
                backup = "— none"
            values = [file_label, label, why, backup]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if column == 0:
                    cell.setToolTip(str(final_path or result.file_path))
                elif column == 3 and result.backup_path:
                    cell.setToolTip(str(result.backup_path))
                else:
                    cell.setToolTip(value)
                if tone:
                    cell.setBackground(_tint(tone))
                if column == 1:
                    font = cell.font()
                    font.setBold(True)
                    cell.setFont(font)
                self.result_table.setItem(row, column, cell)

        self.result_table.resizeRowsToContents()
        rows_height = sum(self.result_table.rowHeight(i) for i in range(self.result_table.rowCount()))
        self.result_table.setFixedHeight(
            max(90, min(360, rows_height + self.result_table.horizontalHeader().height() + 6))
        )
        backups = [Path(result.backup_path) for result in report.results if result.backup_path]
        if report.path_mappings:
            moved = [
                mapping for mapping in report.path_mappings
                if mapping.status is ExecutionStatus.CHANGED
            ]
            locations = "\n".join(
                f"{mapping.source_path} → {mapping.destination_path}" for mapping in moved
            ) or str(report.output_directory)
            text = f"Filesystem destinations:\n{locations}\n\n"
        else:
            folders = sorted({str(result.file_path.parent) for result in report.results})
            text = "Output folders:\n" + ("\n".join(folders) if folders else str(report.output_directory)) + "\n\n"
        if backups:
            text += (
                f"{len(backups)} metadata backup file(s) were reported. They may retain original sensitive metadata. "
                "Hover a Backup cell for its full path."
            )
        elif report.path_mappings and not metadata_writes_were_planned:
            text += "Path-only rename/move operations do not create backup files."
        else:
            text += "No backups were reported."
        if missing_backup:
            text += "\n⚠ No backup was reported for: " + ", ".join(missing_backup) + "."
        if report.backup_note:
            text += "\n\n" + report.backup_note
        self.output_location.setText(text)

        self.result_command.setText(report.command_display)
        streams = []
        if report.raw_stdout.strip():
            streams.append(f"ExifTool output:\n{report.raw_stdout.strip()}")
        if report.raw_stderr.strip():
            streams.append(f"Execution messages (stderr):\n{report.raw_stderr.strip()}")
        if self._final_removal_audits:
            streams.append("Final advanced removal audit:")
            for audit in self._final_removal_audits:
                streams.append(
                    f"{audit.file_path}: still unverified: "
                    + (", ".join(audit.cannot_be_verified) or "none")
                )
                streams.extend(f"  {note}" for note in audit.notes)
        self.raw_output.setText("\n\n".join(streams) if streams else "No additional execution output was reported.")
        self.technical_results_toggle.setChecked(
            bool(report.failed_count or report.verification_failed_count or report.raw_stderr.strip())
        )

    # ------------------------------------------------------------ nav / pages
    def _build_footer(self) -> QWidget:
        footer = QFrame()
        footer.setObjectName("footer")
        row = QHBoxLayout(footer)
        row.setContentsMargins(0, 8, 0, 0)
        self.nav_hint = QLabel()
        self.nav_hint.setWordWrap(True)
        self.nav_hint.setProperty("role", "muted")
        row.addWidget(self.nav_hint, 1)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        self.back_button = QPushButton("← Back")
        self.back_button.setAutoDefault(False)
        self.back_button.clicked.connect(lambda: self._show_page(self.pages.currentIndex() - 1))
        self.back_to_config_button = QPushButton("← Edit settings")
        self.back_to_config_button.setAutoDefault(False)
        self.back_to_config_button.clicked.connect(lambda: self._show_page(0))
        self.preview_button = QPushButton("Preview staged changes  →")
        self.preview_button.setObjectName("primaryAction")
        self.preview_button.clicked.connect(self._make_plan)
        self.review_confirmation_button = QPushButton("Review confirmation  →")
        self.review_confirmation_button.setObjectName("primaryAction")
        self.review_confirmation_button.setAutoDefault(False)
        self.review_confirmation_button.clicked.connect(self._show_confirmation)
        self.execute_button = QPushButton("Confirm and execute batch")
        self.execute_button.setObjectName("confirmAction")
        self.execute_button.setAutoDefault(False)
        self.execute_button.setEnabled(False)
        self.execute_button.clicked.connect(self._execute)
        self.close_button = QPushButton("Close")
        self.close_button.setObjectName("primaryAction")
        self.close_button.clicked.connect(self.accept)
        for button in (
            self.cancel_button, self.back_button, self.back_to_config_button, self.preview_button,
            self.review_confirmation_button, self.execute_button, self.close_button,
        ):
            row.addWidget(button)
        return footer

    def _show_help(self) -> None:
        QMessageBox.information(self, "Batch workflow help", HELP_TEXT[self.pages.currentIndex()])

    def _show_page(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        self.steps.setText("  →  ".join(
            f"Step {i+1}: {label}" + (" (current)" if i == index else " (complete)" if i < index else " (up next)")
            for i, label in enumerate(STEP_LABELS)
        ))
        self.stepper.set_current(index)
        self.stepper.setAccessibleDescription(self.steps.text())
        self.page_hint.setText(PAGE_HINTS[index])
        self.nav_hint.setText(NAV_HINTS[index])
        no_changes = self.plan is None or self.plan.planned_change_count == 0
        self.cancel_button.setVisible(index == 0)
        self.preview_button.setVisible(index == 0)
        self.back_button.setVisible(index in (1, 2))
        self.back_button.setText("← Back to settings" if index == 1 else "← Back to preview")
        self.review_confirmation_button.setVisible(index == 1 and not no_changes)
        self.back_to_config_button.setVisible(index == 2)
        self.execute_button.setVisible(index == 2 and not no_changes)
        self.close_button.setVisible(index == 3)
        if index == 0:
            self.preview_button.setDefault(True)
