from __future__ import annotations

from pathlib import Path

import pytest

from metalens.advanced_removal import (
    AdvancedRemoveAllConfig,
    DestructiveAcknowledgementRequired,
    build_advanced_remove_all_plan,
    execute_advanced_remove_all,
)
from metalens.operations import (
    BatchExecutionReport,
    ChangeStatus,
    ExecutionResult,
    ExecutionStatus,
    FileTarget,
    OperationType,
)


def _target(path: Path, metadata: dict[str, object], *, writable: bool = True) -> FileTarget:
    path.write_bytes(b"image-fixture")
    return FileTarget(path, metadata, writable)


def _report(
    path: Path,
    status: ExecutionStatus,
    *,
    backup: Path | None = None,
    detail: str = "done",
) -> BatchExecutionReport:
    return BatchExecutionReport(
        attempted_count=1,
        changed_count=1 if status is ExecutionStatus.CHANGED else 0,
        unchanged_count=1 if status is ExecutionStatus.UNCHANGED else 0,
        failed_count=1 if status is ExecutionStatus.FAILED else 0,
        predicted_change_files=1,
        results=[
            ExecutionResult(
                file_path=path,
                file_name=path.name,
                status=status,
                summary=detail,
                backup_path=backup,
                error_reason=detail if status is not ExecutionStatus.CHANGED else "",
            )
        ],
        command_display="exiftool ...",
        output_directory=path.parent,
        raw_stdout="",
        raw_stderr="",
        backup_note="ExifTool backup note",
        selected_count=1,
        eligible_count=1,
        actionable_count=1,
        invocation_count=1,
    )


def test_advanced_remove_all_is_default_off_and_does_not_schedule_commands(tmp_path: Path) -> None:
    target = _target(tmp_path / "photo.jpg", {"EXIF:Artist": "A"})
    preview = build_advanced_remove_all_plan([target])

    assert preview.config.acknowledged is False
    assert not preview.change_plan.operations
    assert not preview.change_plan.command_invocations[target.path]
    assert preview.change_plan.items[0].status is ChangeStatus.BLOCKED
    assert not preview.audits[0].scheduled_for_removal
    assert "EXIF:Artist" in preview.audits[0].metadata_that_remains


def test_execution_requires_both_configuration_and_final_acknowledgement(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path / "photo.jpg", {"EXIF:Artist": "A"})
    unacknowledged = build_advanced_remove_all_plan(
        [target], AdvancedRemoveAllConfig(acknowledged=False)
    )
    with pytest.raises(DestructiveAcknowledgementRequired):
        execute_advanced_remove_all(unacknowledged, confirmed=True)

    acknowledged = build_advanced_remove_all_plan(
        [target], AdvancedRemoveAllConfig(acknowledged=True)
    )
    with pytest.raises(DestructiveAcknowledgementRequired):
        execute_advanced_remove_all(acknowledged, confirmed=False)


def test_advanced_remove_all_reuses_selective_removal_mapping_and_preserves_icc(
    tmp_path: Path,
) -> None:
    metadata = {
        "EXIF:Artist": "Photographer",
        "GPS:GPSLatitude": 30.1,
        "EXIF:SerialNumber": "serial-1",
        "IPTC:City": "Alexandria",
        "XMP-dc:Description": "Caption",
        "XMP-iptcCore:Location": "Harbor",
        "ICC_Profile": "present",
        "MakerNotes:CameraInfo": "vendor data",
        "File:FileName": "photo.jpg",
        "MysteryGroup:UnknownTag": "unknown",
    }
    target = _target(tmp_path / "photo.jpg", metadata)
    preview = build_advanced_remove_all_plan(
        [target], AdvancedRemoveAllConfig(acknowledged=True)
    )

    assert preview.change_plan.operations[0].op_type is OperationType.SCRUB_GPS
    assert preview.change_plan.operations[0].extension_config is preview.config
    audit = preview.audits[0]
    assert {
        "EXIF:Artist",
        "GPS:GPSLatitude",
        "EXIF:SerialNumber",
        "IPTC:City",
        "XMP-dc:Description",
        "XMP-iptcCore:Location",
    }.issubset(set(audit.scheduled_for_removal))
    assert "ICC_Profile" in audit.metadata_that_remains
    assert "MakerNotes:CameraInfo" in audit.metadata_that_remains
    assert "File:FileName" in audit.metadata_that_remains
    assert "MysteryGroup:UnknownTag" in audit.unsupported_tags
    assert "MysteryGroup:UnknownTag" in audit.metadata_that_remains

    arguments = [
        argument
        for commands in preview.change_plan.command_invocations.values()
        for command in commands
        for argument in command
    ]
    assert "-EXIF:Artist=" in arguments
    assert "-GPS:all=" in arguments
    assert "-ICC_Profile=" not in arguments
    assert "-all=" not in arguments
    assert "-overwrite_original" not in arguments


def test_raw_rendering_and_makernote_data_are_preserved(tmp_path: Path) -> None:
    target = _target(
        tmp_path / "camera.dng",
        {
            "EXIF:Artist": "A",
            "IFD0:DNGVersion": "1.4.0.0",
            "IFD0:ColorMatrix1": "1 2 3",
            "IFD0:BlackLevel": "64",
            "MakerNotes:CameraInfo": "raw-specific",
            "Canon:ShotInfo": "maker note",
            "EXIF:MakerNote": "vendor binary block",
            "EXIF:WhiteBalance": "Auto",
            "XMP-crs:Exposure2012": "0.35",
        },
    )
    preview = build_advanced_remove_all_plan(
        [target], AdvancedRemoveAllConfig(acknowledged=True)
    )

    audit = preview.audits[0]
    assert "EXIF:Artist" in audit.scheduled_for_removal
    assert {
        "IFD0:DNGVersion",
        "IFD0:ColorMatrix1",
        "IFD0:BlackLevel",
        "MakerNotes:CameraInfo",
        "Canon:ShotInfo",
        "EXIF:MakerNote",
        "EXIF:WhiteBalance",
        "XMP-crs:Exposure2012",
    }.issubset(set(audit.metadata_that_remains))
    assert "XMP-crs:Exposure2012" not in audit.unsupported_tags
    assert any("RAW" in note or "MakerNote" in note for note in audit.notes)


def test_explicit_icc_removal_is_scheduled_only_when_opted_in(tmp_path: Path) -> None:
    target = _target(
        tmp_path / "profile.jpg",
        {"EXIF:Artist": "A", "ICC_Profile": "present"},
    )
    preview = build_advanced_remove_all_plan(
        [target],
        AdvancedRemoveAllConfig(acknowledged=True, remove_icc_profile=True),
    )

    assert "ICC_Profile" in preview.audits[0].scheduled_for_removal
    arguments = [
        argument
        for commands in preview.change_plan.command_invocations.values()
        for command in commands
        for argument in command
    ]
    assert "-ICC_Profile=" in arguments
    assert "ICC_Profile" not in preview.audits[0].metadata_that_remains


def test_uninspected_icc_is_reported_as_unverifiable_not_assumed_absent(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path / "unknown.jpg", {"EXIF:Artist": "A"})
    preview = build_advanced_remove_all_plan(
        [target],
        AdvancedRemoveAllConfig(acknowledged=True, remove_icc_profile=True),
    )

    assert "ICC_Profile (profile presence not inspected)" in preview.audits[0].cannot_be_verified
    icc_items = [item for item in preview.change_plan.items if item.tag == "ICC_Profile"]
    assert icc_items and icc_items[0].status is ChangeStatus.BLOCKED


def test_pdf_limitations_are_explicit_and_pdf_updates_are_not_scheduled(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path / "document.pdf", {"PDF:Title": "Private", "XMP-dc:Creator": "A"})
    preview = build_advanced_remove_all_plan(
        [target], AdvancedRemoveAllConfig(acknowledged=True)
    )

    assert not preview.change_plan.command_invocations[target.path]
    assert all(item.status is not ChangeStatus.REMOVED for item in preview.change_plan.items)
    assert any("incremental" in warning.lower() for warning in preview.warnings)
    assert any("historical/incremental" in item for item in preview.audits[0].cannot_be_verified)
    assert {"PDF:Title", "XMP-dc:Creator"}.issubset(set(preview.audits[0].unsupported_tags))


def test_execution_reports_backup_path_and_verification_failure(monkeypatch, tmp_path: Path) -> None:
    target = _target(tmp_path / "photo.jpg", {"EXIF:Artist": "A"})
    backup = tmp_path / "photo.jpg_original"
    preview = build_advanced_remove_all_plan(
        [target], AdvancedRemoveAllConfig(acknowledged=True)
    )

    def success_report(*args, **kwargs):
        return _report(target.path, ExecutionStatus.CHANGED, backup=backup)

    monkeypatch.setattr("metalens.advanced_removal.execute_change_plan", success_report)
    executed = execute_advanced_remove_all(preview, confirmed=True)
    assert any(str(backup) in note for note in executed.audits[0].notes)
    assert not executed.audits[0].cannot_be_verified

    def failed_report(*args, **kwargs):
        return _report(
            target.path,
            ExecutionStatus.VERIFICATION_FAILED,
            backup=backup,
            detail="EXIF:Artist is still present",
        )

    monkeypatch.setattr("metalens.advanced_removal.execute_change_plan", failed_report)
    failed = execute_advanced_remove_all(preview, confirmed=True)
    assert "EXIF:Artist" in failed.audits[0].cannot_be_verified
    assert any("could not be confirmed" in note for note in failed.audits[0].notes)


def test_unsupported_format_and_read_only_target_report_metadata_as_remaining(
    tmp_path: Path,
) -> None:
    unsupported = _target(
        tmp_path / "animation.gif", {"EXIF:Artist": "A", "XMP-dc:Title": "Private"}
    )
    unsupported_preview = build_advanced_remove_all_plan(
        [unsupported], AdvancedRemoveAllConfig(acknowledged=True)
    )
    unsupported_audit = unsupported_preview.audits[0]
    assert not unsupported_preview.change_plan.command_invocations[unsupported.path]
    assert {"EXIF:Artist", "XMP-dc:Title"}.issubset(
        set(unsupported_audit.unsupported_tags)
    )
    assert {"EXIF:Artist", "XMP-dc:Title"}.issubset(
        set(unsupported_audit.metadata_that_remains)
    )

    readonly = _target(
        tmp_path / "readonly.jpg", {"EXIF:Artist": "A"}, writable=False
    )
    readonly_preview = build_advanced_remove_all_plan(
        [readonly], AdvancedRemoveAllConfig(acknowledged=True)
    )
    assert "EXIF:Artist" not in readonly_preview.audits[0].scheduled_for_removal
    assert "EXIF:Artist" in readonly_preview.audits[0].metadata_that_remains
    assert "EXIF:Artist" in readonly_preview.audits[0].unsupported_tags


def test_no_command_batch_does_not_require_exiftool_and_reports_skipped(
    monkeypatch, tmp_path: Path
) -> None:
    target = _target(tmp_path / "document.pdf", {"PDF:Title": "Private"})
    preview = build_advanced_remove_all_plan(
        [target], AdvancedRemoveAllConfig(acknowledged=True)
    )

    def unexpected_writer_call(*args, **kwargs):
        raise AssertionError("The ExifTool writer must not run for a no-command batch.")

    monkeypatch.setattr(
        "metalens.advanced_removal.execute_change_plan", unexpected_writer_call
    )
    result = execute_advanced_remove_all(preview, confirmed=True)

    assert result.report.attempted_count == 0
    assert result.report.skipped_count == 1
    assert result.report.results[0].status is ExecutionStatus.SKIPPED
    assert "PDF:Title" in result.audits[0].unsupported_tags
    assert "PDF:Title" in result.audits[0].metadata_that_remains


def test_explicit_icc_removal_is_blocked_on_raw_formats(tmp_path: Path) -> None:
    target = _target(
        tmp_path / "camera.dng", {"EXIF:Artist": "A", "ICC_Profile": "present"}
    )
    preview = build_advanced_remove_all_plan(
        [target],
        AdvancedRemoveAllConfig(acknowledged=True, remove_icc_profile=True),
    )

    audit = preview.audits[0]
    assert "ICC_Profile" not in audit.scheduled_for_removal
    assert "ICC_Profile" in audit.metadata_that_remains
    assert "ICC_Profile" in audit.unsupported_tags
    assert "-ICC_Profile=" not in [
        argument
        for commands in preview.change_plan.command_invocations.values()
        for command in commands
        for argument in command
    ]
