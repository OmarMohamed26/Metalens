from __future__ import annotations

from pathlib import Path

from metalens.metadata import MetadataFile
from metalens.operations import (
    BatchExecutionReport,
    ExecutionResult,
    ExecutionStatus,
)
from metalens.workflow import BatchWorkflowDialog


def _dialog(qtbot, tmp_path: Path, tags: dict[str, object]) -> BatchWorkflowDialog:
    path = tmp_path / "sample.jpg"
    path.write_bytes(b"image")
    dialog = BatchWorkflowDialog([MetadataFile(str(path), tags)])
    qtbot.addWidget(dialog)
    return dialog


def test_copyright_only_review_reaches_separate_confirmation(qtbot, tmp_path) -> None:
    dialog = _dialog(qtbot, tmp_path, {"EXIF:Copyright": "Old name"})
    dialog.copyright_check.setChecked(True)
    dialog.copyright_value.setText("New name")
    dialog._make_plan()

    assert dialog.pages.currentIndex() == 1
    assert dialog.change_table.rowCount() == 1
    assert dialog.change_table.item(0, 1).text() == "EXIF:Copyright"
    assert dialog.change_table.item(0, 2).text() == "Old name"
    assert dialog.change_table.item(0, 3).text() == "New name"
    assert "1 selected file" in dialog.preview_summary.text()

    dialog._show_confirmation()
    assert dialog.pages.currentIndex() == 2
    assert "sample.jpg" in dialog.confirm_summary.text()
    assert "set copyright" in dialog.confirm_summary.text().lower()


def test_preview_shows_retained_iptc_and_per_file_date_values(qtbot, tmp_path) -> None:
    dialog = _dialog(
        qtbot,
        tmp_path,
        {
            "EXIF:DateTimeOriginal": "2026:03:28 14:15:02",
            "IPTC:City": "Cairo",
        },
    )
    dialog.copyright_check.setChecked(False)
    dialog.date_check.setChecked(True)
    dialog.date_hours.setValue(2)
    dialog.gps_check.setChecked(True)
    dialog.remove_gps_check.setChecked(True)
    dialog._make_plan()

    values = [dialog.change_table.item(0, col).text() for col in range(6)]
    assert values[1:5] == [
        "EXIF:DateTimeOriginal",
        "2026:03:28 14:15:02",
        "2026:03:28 16:15:02",
        "MODIFIED",
    ]
    assert "IPTC location text" in dialog.scope_label.text()
    assert "KEEP" in dialog.scope_label.text()
    assert "IPTC City/Country remains" in dialog.retained_scope_note.text()


def test_results_view_displays_execution_status_reasons_and_output(qtbot, tmp_path, monkeypatch) -> None:
    dialog = _dialog(qtbot, tmp_path, {"EXIF:Copyright": "Old"})
    dialog.copyright_check.setChecked(True)
    dialog.copyright_value.setText("New")
    dialog._make_plan()
    dialog._show_confirmation()
    dialog.confirm_ack.setChecked(True)
    path = dialog.targets[0].path
    unchanged_path = path.with_name("unchanged.jpg")
    failed_path = path.with_name("failed.jpg")

    def fake_execute(_plan, exiftool_path=None):
        return BatchExecutionReport(
            attempted_count=3,
            changed_count=1,
            unchanged_count=1,
            failed_count=1,
            predicted_change_files=1,
            results=[
                ExecutionResult(
                    path,
                    path.name,
                    ExecutionStatus.CHANGED,
                    "Copyright updated",
                    backup_path=path.with_name("sample.jpg_original"),
                ),
                ExecutionResult(
                    unchanged_path,
                    unchanged_path.name,
                    ExecutionStatus.UNCHANGED,
                    "Already matched; nothing written",
                ),
                ExecutionResult(
                    failed_path,
                    failed_path.name,
                    ExecutionStatus.FAILED,
                    "failed",
                    error_reason="Permission denied",
                )
            ],
            command_display="exiftool -EXIF:Copyright=New sample.jpg",
            output_directory=path.parent,
            raw_stdout="",
            raw_stderr="permission denied",
            backup_note="No backup created for failed files.",
        )

    monkeypatch.setattr("metalens.workflow.execute_change_plan", fake_execute)
    dialog._execute()

    assert dialog.pages.currentIndex() == 3
    assert "Changed: 1" in dialog.result_summary.text()
    assert "Unchanged: 1" in dialog.result_summary.text()
    assert "Failed: 1" in dialog.result_summary.text()
    assert [dialog.result_table.item(row, 1).text() for row in range(3)] == [
        "CHANGED",
        "UNCHANGED",
        "FAILED",
    ]
    assert dialog.result_table.item(2, 2).text() == "Permission denied"
    assert dialog.result_command.toPlainText().startswith("exiftool")
    assert "permission denied" in dialog.raw_output.text()


def test_ineligible_file_is_not_shown_as_a_predicted_change(qtbot, tmp_path) -> None:
    dialog = _dialog(qtbot, tmp_path, {"EXIF:Copyright": "Old"})
    dialog.copyright_check.setChecked(True)
    target = dialog.targets[0]
    dialog.targets[0] = type(target)(target.path, target.metadata, False)
    dialog.copyright_value.setText("New")
    dialog._make_plan()

    assert dialog.change_table.item(0, 3).text() == "Old"
    assert dialog.change_table.item(0, 4).text() == "BLOCKED"
    dialog._show_confirmation()
    assert "ineligible: not writable" in dialog.confirm_summary.text()
    assert not dialog.execute_button.isEnabled()
