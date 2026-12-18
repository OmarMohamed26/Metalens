"""Batch edit review flow, backed by the shared change planner and executor."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from metalens.change_plan import build_change_plan, check_file_writable
from metalens.exiftool_writer import execute_change_plan
from metalens.metadata import MetadataFile
from metalens.operations import (
    BatchExecutionReport,
    ChangePlan,
    CopyrightConfig,
    FileTarget,
    Operation,
    OperationType,
    ScrubGpsConfig,
    ShiftDateConfig,
)


class BatchWorkflowDialog(QDialog):
    """Select files, configure edits, inspect the plan, confirm, and review results."""

    def __init__(
        self,
        records: list[MetadataFile],
        parent: QWidget | None = None,
        *,
        exiftool_path: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.exiftool_path = exiftool_path
        self.setWindowTitle("Review batch metadata edits")
        self.resize(980, 680)
        self.targets = [
            FileTarget(
                path=Path(str(record.path)),
                metadata=dict(record.tags),
                is_writable=check_file_writable(Path(str(record.path))),
            )
            for record in records
        ]
        self.plan: ChangePlan | None = None
        self.report: BatchExecutionReport | None = None
        root = QVBoxLayout(self)
        self.steps = QLabel("1 Select files and configure  →  2 Preview  →  3 Confirm  →  4 Results")
        root.addWidget(self.steps)
        self.pages = QStackedWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.pages)
        root.addWidget(scroll, 1)
        self._build_setup()
        self._build_preview()
        self._build_confirmation()
        self._build_results()
        self._show_page(0)

    def _build_setup(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Choose target files. Nothing is written while configuring."))
        self.file_checks: list[QCheckBox] = []
        for target in self.targets:
            check = QCheckBox(f"{target.path.name}   ·   {'Ready to write' if target.is_writable else 'Ineligible: not writable'}")
            check.setChecked(True)
            check.setProperty("file_path", str(target.path))
            self.file_checks.append(check)
            layout.addWidget(check)

        layout.addWidget(QLabel("Select one or more operations"))
        self.copyright_check = QCheckBox("Set copyright")
        layout.addWidget(self.copyright_check)
        copyright_form = QFormLayout()
        self.copyright_value = QLineEdit()
        self.copyright_value.setPlaceholderText("Copyright value")
        copyright_form.addRow("Proposed copyright", self.copyright_value)
        self.overwrite_check = QCheckBox("Replace existing values")
        self.overwrite_check.setChecked(True)
        copyright_form.addRow("Existing values", self.overwrite_check)
        layout.addLayout(copyright_form)

        self.date_check = QCheckBox("Shift date and time")
        layout.addWidget(self.date_check)
        date_form = QFormLayout()
        self.date_hours = QSpinBox()
        self.date_hours.setRange(-999, 999)
        self.date_minutes = QSpinBox()
        self.date_minutes.setRange(-59, 59)
        date_values = QHBoxLayout()
        date_values.addWidget(QLabel("Hours")); date_values.addWidget(self.date_hours)
        date_values.addWidget(QLabel("Minutes")); date_values.addWidget(self.date_minutes)
        date_form.addRow("Adjustment (negative values subtract)", date_values)
        self.create_date_check = QCheckBox("Also shift EXIF:CreateDate")
        date_form.addRow("Additional field", self.create_date_check)
        layout.addLayout(date_form)

        self.gps_check = QCheckBox("Remove GPS and selected sensitive fields")
        layout.addWidget(self.gps_check)
        self.gps_check.setChecked(False)
        self.remove_gps_check = QCheckBox("GPS:* position, altitude, time and datum")
        self.remove_gps_check.setChecked(True)
        self.remove_serial_check = QCheckBox("Camera serial numbers")
        self.remove_iptc_check = QCheckBox("IPTC location text (City, Country, Sub-location and State)")
        layout.addWidget(self.remove_gps_check)
        layout.addWidget(self.remove_serial_check)
        layout.addWidget(self.remove_iptc_check)
        self.retained_scope_note = QLabel(
            "Unticked metadata remains. In particular, IPTC City/Country remains unless its option is selected."
        )
        self.retained_scope_note.setWordWrap(True)
        layout.addWidget(self.retained_scope_note)
        self.setup_error = QLabel()
        self.setup_error.setWordWrap(True)
        layout.addWidget(self.setup_error)
        layout.addStretch()
        actions = QHBoxLayout()
        actions.addStretch()
        preview = QPushButton("Preview staged changes")
        preview.setObjectName("primaryAction")
        preview.clicked.connect(self._make_plan)
        actions.addWidget(preview)
        layout.addLayout(actions)
        self.pages.addWidget(page)

    def _make_plan(self) -> None:
        selected_paths = {Path(str(c.property("file_path"))) for c in self.file_checks if c.isChecked()}
        targets = [t for t in self.targets if t.path in selected_paths]
        operations: list[Operation] = []
        if self.copyright_check.isChecked():
            value = self.copyright_value.text().strip()
            if not value:
                self.setup_error.setText("Enter a copyright value, or clear Set copyright.")
                return
            operations.append(Operation(OperationType.SET_COPYRIGHT, copyright=CopyrightConfig(value, self.overwrite_check.isChecked())))
        if self.date_check.isChecked():
            operations.append(Operation(OperationType.SHIFT_DATE, shift_date=ShiftDateConfig(self.date_hours.value(), self.date_minutes.value(), self.create_date_check.isChecked())))
        if self.gps_check.isChecked():
            if not any(
                (
                    self.remove_gps_check.isChecked(),
                    self.remove_serial_check.isChecked(),
                    self.remove_iptc_check.isChecked(),
                )
            ):
                self.setup_error.setText(
                    "Select at least one metadata group to remove."
                )
                return
            operations.append(Operation(OperationType.SCRUB_GPS, scrub_gps=ScrubGpsConfig(self.remove_gps_check.isChecked(), self.remove_serial_check.isChecked(), self.remove_iptc_check.isChecked())))
        if not targets or not operations:
            self.setup_error.setText("Select at least one file and one operation.")
            return
        self.setup_error.clear()
        self.plan = build_change_plan(targets, operations)
        self._render_plan()
        self._show_page(1)

    def _build_preview(self) -> None:
        page = QWidget(); layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Proposed changes by file and metadata field. Ineligible files are blocked, not predicted as writable."))
        self.preview_summary = QLabel(); layout.addWidget(self.preview_summary)
        self.change_table = QTableWidget(0, 6)
        self.change_table.setHorizontalHeaderLabels(["File", "Field", "Current", "Proposed", "State", "Details"])
        self.change_table.setWordWrap(True); self.change_table.setSortingEnabled(False)
        layout.addWidget(self.change_table, 1)
        self.scope_label = QLabel(); self.scope_label.setWordWrap(True); layout.addWidget(self.scope_label)
        self.plan_warnings = QLabel(); self.plan_warnings.setWordWrap(True); layout.addWidget(self.plan_warnings)
        self.command_preview = QPlainTextEdit()
        self.command_preview.setReadOnly(True)
        self.command_preview.setMaximumHeight(110)
        self.command_preview.setAccessibleName("Per-file ExifTool command preview")
        layout.addWidget(QLabel("Command preview (not yet run)")); layout.addWidget(self.command_preview)
        buttons = QHBoxLayout(); back = QPushButton("Back to configuration"); back.clicked.connect(lambda: self._show_page(0)); buttons.addWidget(back); buttons.addStretch()
        confirm = QPushButton("Review confirmation"); confirm.setObjectName("primaryAction"); confirm.clicked.connect(self._show_confirmation); buttons.addWidget(confirm)
        layout.addLayout(buttons); self.pages.addWidget(page)

    def _render_plan(self) -> None:
        assert self.plan is not None
        p = self.plan
        self.preview_summary.setText(f"Targets: {len(p.targets)} selected · {len(p.items)} field-level rows · {p.planned_change_count} proposed changes · {p.blocked_file_count} ineligible files")
        self.change_table.setRowCount(len(p.items))
        for row, item in enumerate(p.items):
            vals = [item.file_name, item.tag, item.current_value, item.proposed_value, item.status.value, item.note]
            for col, value in enumerate(vals):
                cell = QTableWidgetItem(str(value)); cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.change_table.setItem(row, col, cell)
        self.change_table.resizeColumnsToContents(); self.change_table.horizontalHeader().setStretchLastSection(True)
        scope = [f"{s.action}: {s.group_label} ({s.present_in_count}/{s.total_files} files)" for s in p.removal_scope]
        self.scope_label.setText("Removal scope: " + ("; ".join(scope) if scope else "No metadata removal selected."))
        self.plan_warnings.setText("Warnings: " + ("; ".join(p.warnings) if p.warnings else "None"))
        self.command_preview.setPlainText(p.command_display)

    def _build_confirmation(self) -> None:
        page = QWidget(); layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Final confirmation — review the full target list, operations, warnings and expected changes."))
        self.confirm_summary = QLabel(); self.confirm_summary.setWordWrap(True); layout.addWidget(self.confirm_summary)
        self.confirm_ack = QCheckBox("I reviewed the staged changes, target files and safety information.")
        layout.addWidget(self.confirm_ack)
        self.confirm_command = QPlainTextEdit()
        self.confirm_command.setReadOnly(True)
        self.confirm_command.setMaximumHeight(110)
        layout.addWidget(QLabel("Per-file commands to execute"))
        layout.addWidget(self.confirm_command)
        self.execute_error = QLabel(); self.execute_error.setWordWrap(True); layout.addWidget(self.execute_error)
        layout.addStretch(); buttons = QHBoxLayout()
        back = QPushButton("Back to preview"); back.clicked.connect(lambda: self._show_page(1)); buttons.addWidget(back); buttons.addStretch()
        self.execute_button = QPushButton("Confirm and execute batch"); self.execute_button.setObjectName("primaryAction"); self.execute_button.clicked.connect(self._execute); buttons.addWidget(self.execute_button)
        layout.addLayout(buttons); self.pages.addWidget(page)

    def _show_confirmation(self) -> None:
        assert self.plan is not None
        p = self.plan
        files = "\n".join(f"• {t.path.name} — {'eligible' if t.is_writable else 'ineligible: not writable'}" for t in p.targets)
        operations = []
        for op in p.operations:
            if op.op_type is OperationType.SET_COPYRIGHT and op.copyright:
                mode = (
                    "replace existing"
                    if op.copyright.overwrite_existing
                    else "fill empty only"
                )
                operations.append(
                    f"Set copyright to {op.copyright.value!r} ({mode})"
                )
            elif op.op_type is OperationType.SHIFT_DATE and op.shift_date:
                create_date = (
                    "; also EXIF:CreateDate"
                    if op.shift_date.include_create_date
                    else ""
                )
                operations.append(
                    "Shift EXIF:DateTimeOriginal by "
                    f"{op.shift_date.hours:+d}h {op.shift_date.minutes:+d}m"
                    f"{create_date}"
                )
            elif op.op_type is OperationType.SCRUB_GPS and op.scrub_gps:
                groups = []
                if op.scrub_gps.remove_gps:
                    groups.append("GPS:*")
                if op.scrub_gps.remove_camera_serial:
                    groups.append("camera serial numbers")
                if op.scrub_gps.remove_iptc_location:
                    groups.append("IPTC location text")
                operations.append(
                    "Remove " + (", ".join(groups) if groups else "(no groups selected)")
                )
        ops = "\n".join(operations)
        blocked = [i for i in p.items if i.status.value == "BLOCKED"]
        proposed = sum(i.status.value in {"MODIFIED", "REMOVED"} for i in p.items)
        scope = "; ".join(
            f"{item.action}: {item.group_label} "
            f"({item.present_in_count}/{item.total_files} files)"
            for item in p.removal_scope
        ) or "No metadata removal selected."
        self.confirm_summary.setText(
            f"{len(p.targets)} selected file(s):\n{files}\n\n"
            f"Operations:\n{ops}\nExpected field changes: {proposed}\n"
            f"Blocked field rows: {len(blocked)}\n"
            f"Removal scope: {scope}\n"
            f"Warnings: {'; '.join(p.warnings) if p.warnings else 'None'}\n\n"
            "Only eligible files with actionable changes will be written."
        )
        self.confirm_command.setPlainText(p.command_display)
        self.confirm_ack.setChecked(False)
        has_writable_target = any(target.is_writable for target in p.targets)
        self.execute_button.setEnabled(has_writable_target)
        self.execute_error.setText(
            "No selected file is currently writable. This batch cannot be executed."
            if not has_writable_target
            else ""
        )
        self._show_page(2)

    def _execute(self) -> None:
        if not self.confirm_ack.isChecked():
            self.execute_error.setText("Review the confirmation and check the acknowledgement to continue.")
            return
        assert self.plan is not None
        self.execute_button.setEnabled(False); self.execute_error.setText("Running ExifTool for eligible files…")
        try:
            self.report = execute_change_plan(self.plan, exiftool_path=self.exiftool_path)
        except Exception as exc:
            self.execute_button.setEnabled(True)
            self.execute_error.setText(f"Execution could not start or complete: {exc}")
            return
        self._render_results(); self._show_page(3)

    def _build_results(self) -> None:
        page = QWidget(); layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Execution results supplied by the ExifTool execution layer."))
        self.result_summary = QLabel()
        self.result_summary.setWordWrap(True)
        layout.addWidget(self.result_summary)
        self.result_table = QTableWidget(0, 4); self.result_table.setHorizontalHeaderLabels(["File", "Status", "Reason / changes", "Backup"]); self.result_table.setWordWrap(True); layout.addWidget(self.result_table, 1)
        self.result_command = QPlainTextEdit()
        self.result_command.setReadOnly(True)
        self.result_command.setMaximumHeight(110)
        layout.addWidget(QLabel("Per-file write commands"))
        layout.addWidget(self.result_command)
        self.output_location = QLabel(); self.output_location.setWordWrap(True); layout.addWidget(self.output_location)
        self.raw_output = QLabel(); self.raw_output.setWordWrap(True); layout.addWidget(self.raw_output)
        close = QPushButton("Close"); close.clicked.connect(self.accept); layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
        self.pages.addWidget(page)

    def _render_results(self) -> None:
        assert self.report is not None
        r = self.report
        self.result_summary.setText(
            f"Selected: {r.selected_count} · Eligible: {r.eligible_count} · "
            f"Actionable: {r.actionable_count} · Invoked: {r.attempted_count} "
            f"({r.invocation_count} write command(s)) · Skipped: {r.skipped_count} · "
            f"Changed & verified: {r.changed_count} · Unchanged: {r.unchanged_count} · "
            f"Failed: {r.failed_count} · Verification failed: {r.verification_failed_count}"
        )
        self.result_table.setRowCount(len(r.results))
        for row, result in enumerate(r.results):
            vals = [result.file_name, result.status.value, result.error_reason or result.summary, str(result.backup_path) if result.backup_path else "No backup reported"]
            for col, value in enumerate(vals):
                cell = QTableWidgetItem(value); cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable); self.result_table.setItem(row, col, cell)
        self.result_table.resizeColumnsToContents(); self.result_table.horizontalHeader().setStretchLastSection(True)
        self.result_command.setPlainText(r.command_display)
        location = (
            str(r.output_directory)
            if r.output_directory != Path(".")
            else "the original folders (targets span multiple directories)"
        )
        self.output_location.setText(
            f"Output location: edited in place in {location}\n{r.backup_note}"
        )
        self.raw_output.setText(f"stdout:\n{r.raw_stdout or '(empty)'}\n\nstderr:\n{r.raw_stderr or '(empty)'}")

    def _show_page(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        labels = ["1 Select files and configure", "2 Preview staged changes", "3 Confirm batch", "4 Review results"]
        self.steps.setText("  →  ".join(f"[{i+1}] {label}" if i == index else label for i, label in enumerate(labels)))
