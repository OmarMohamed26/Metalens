from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from metalens.change_plan import build_change_plan
from metalens.file_operations import (
    AmbiguousTimezonePolicy,
    CollisionPolicy,
    DirectoryOrganizationConfig,
    MissingValuePolicy,
    PathOperationConfirmationRequired,
    RenameTemplateConfig,
    application_refresh_mapping,
    build_directory_organization_plan,
    build_rename_plan,
    execute_path_changes,
    merge_path_changes,
)
from metalens.operations import (
    BatchExecutionReport,
    ChangeItem,
    ChangeStatus,
    ExecutionResult,
    ExecutionStatus,
    FileTarget,
    OperationType,
)


def _target(path: Path, metadata: dict[str, object] | None = None) -> FileTarget:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fixture-bytes")
    return FileTarget(path, metadata or {}, True)


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_rename_uses_capture_timestamp_and_preserves_extension(tmp_path: Path) -> None:
    source = _target(
        tmp_path / "original.photo.jpg",
        {
            "EXIF:DateTimeOriginal": "2024:02:03 04:05:06",
            "EXIF:OffsetTimeOriginal": "+02:00",
        },
    )
    plan = build_rename_plan([source])

    change = plan.path_changes[0]
    assert change.status is ChangeStatus.MODIFIED
    assert change.destination_path.name == "20240203_040506.jpg"
    assert source.path.exists()
    assert not change.destination_path.exists()


def test_rename_supports_other_group_qualified_metadata_fields(tmp_path: Path) -> None:
    source = _target(tmp_path / "source.tif", {"EXIF:Artist": "A Photographer"})
    plan = build_rename_plan(
        [source],
        RenameTemplateConfig(filename_template="{tag[EXIF|Artist]}"),
    )
    assert plan.path_changes[0].destination_path.name == "A Photographer.tif"


def test_missing_metadata_block_skip_and_fallback_policies(tmp_path: Path) -> None:
    source = _target(tmp_path / "no-date.jpg", {})

    blocked = build_rename_plan([source])
    assert blocked.path_changes[0].status is ChangeStatus.BLOCKED
    assert "No supported capture" in blocked.path_changes[0].note

    skipped = build_rename_plan(
        [source],
        RenameTemplateConfig(missing_value_policy=MissingValuePolicy.SKIP),
    )
    assert skipped.path_changes[0].status is ChangeStatus.UNCHANGED
    assert "Skipped" in skipped.path_changes[0].note

    fallback = build_rename_plan(
        [source],
        RenameTemplateConfig(
            missing_value_policy=MissingValuePolicy.FALLBACK,
            fallback_value="undated",
        ),
    )
    assert fallback.path_changes[0].destination_path.name == "undated.jpg"


def test_missing_metadata_skip_is_reported_as_skipped_not_unchanged(tmp_path: Path) -> None:
    source = _target(tmp_path / "missing.jpg", {})
    plan = build_rename_plan(
        [source],
        RenameTemplateConfig(missing_value_policy=MissingValuePolicy.SKIP),
    )

    report = execute_path_changes(plan, confirmed=True)

    assert report.results[0].status is ExecutionStatus.SKIPPED
    assert source.path.exists()
    assert list(tmp_path.iterdir()) == [source.path]


def test_invalid_and_timezone_ambiguous_capture_times_require_policy(tmp_path: Path) -> None:
    invalid = _target(
        tmp_path / "invalid.jpg",
        {"EXIF:DateTimeOriginal": "2024:19:55 12:00:00", "EXIF:OffsetTimeOriginal": "+02:00"},
    )
    invalid_plan = build_rename_plan(
        [invalid],
        RenameTemplateConfig(
            missing_value_policy=MissingValuePolicy.FALLBACK,
            fallback_value="invalid-date",
        ),
    )
    assert invalid_plan.path_changes[0].destination_path.name == "invalid-date.jpg"

    ambiguous = _target(
        tmp_path / "ambiguous.jpg",
        {"EXIF:DateTimeOriginal": "2024:01:02 03:04:05"},
    )
    blocked = build_rename_plan([ambiguous])
    assert blocked.path_changes[0].status is ChangeStatus.BLOCKED
    assert "no timezone offset" in blocked.path_changes[0].note

    as_recorded = build_rename_plan(
        [ambiguous],
        RenameTemplateConfig(
            ambiguous_timezone_policy=AmbiguousTimezonePolicy.USE_AS_RECORDED
        ),
    )
    assert as_recorded.path_changes[0].destination_path.name == "20240102_030405.jpg"

    assume_utc = build_rename_plan(
        [ambiguous],
        RenameTemplateConfig(
            ambiguous_timezone_policy=AmbiguousTimezonePolicy.ASSUME_UTC
        ),
    )
    assert assume_utc.path_changes[0].destination_path.name == "20240102_030405.jpg"


def test_illegal_filename_characters_and_reserved_names_are_sanitized(tmp_path: Path) -> None:
    source = _target(tmp_path / "a.jpg", {"EXIF:Artist": "CON"})
    reserved = build_rename_plan(
        [source],
        RenameTemplateConfig(filename_template="{tag[EXIF|Artist]}"),
    )
    assert reserved.path_changes[0].destination_path.name == "_CON.jpg"

    illegal = _target(tmp_path / "b.jpg", {"EXIF:Artist": 'portrait<>:"/\\|?*'})
    sanitized = build_rename_plan(
        [illegal],
        RenameTemplateConfig(filename_template="{tag[EXIF|Artist]}"),
    )
    name = sanitized.path_changes[0].destination_path.name
    assert name.endswith(".jpg")
    assert not any(character in name for character in '<>:"/\\|?*')


def test_duplicate_timestamps_get_deterministic_suffixes(tmp_path: Path) -> None:
    metadata = {
        "EXIF:DateTimeOriginal": "2024:02:03 04:05:06",
        "EXIF:OffsetTimeOriginal": "+00:00",
    }
    second = _target(tmp_path / "b.jpg", metadata)
    first = _target(tmp_path / "a.jpg", metadata)

    plan = build_rename_plan([second, first])
    by_source = {change.source_path.name: change.destination_path.name for change in plan.path_changes}
    assert by_source == {"a.jpg": "20240203_040506.jpg", "b.jpg": "20240203_040506_2.jpg"}


def test_existing_destination_is_never_overwritten_and_can_be_blocked(tmp_path: Path) -> None:
    source = _target(
        tmp_path / "source.jpg",
        {"EXIF:DateTimeOriginal": "2024:02:03 04:05:06", "EXIF:OffsetTimeOriginal": "+00:00"},
    )
    existing = tmp_path / "20240203_040506.jpg"
    existing.write_bytes(b"do-not-overwrite")

    suffix_plan = build_rename_plan([source])
    assert suffix_plan.path_changes[0].destination_path.name == "20240203_040506_2.jpg"
    assert existing.read_bytes() == b"do-not-overwrite"

    blocked_plan = build_rename_plan(
        [source],
        RenameTemplateConfig(collision_policy=CollisionPolicy.BLOCK),
    )
    assert blocked_plan.path_changes[0].status is ChangeStatus.BLOCKED
    assert existing.read_bytes() == b"do-not-overwrite"


def test_directory_template_preview_and_safe_creation(tmp_path: Path) -> None:
    source = _target(
        tmp_path / "photo.jpg",
        {
            "EXIF:DateTimeOriginal": "2025:06:07 08:09:10",
            "EXIF:OffsetTimeOriginal": "+00:00",
        },
    )
    root = tmp_path / "organized"
    plan = build_directory_organization_plan(
        [source],
        DirectoryOrganizationConfig(root, folder_template="YYYY/MM/DD/"),
    )

    change = plan.path_changes[0]
    assert change.destination_path == root / "2025" / "06" / "07" / "photo.jpg"
    assert change.status is ChangeStatus.MODIFIED
    assert not root.exists()

    report = execute_path_changes(
        plan,
        confirmed=True,
        destination_root=root,
    )
    destination = root / "2025" / "06" / "07" / "photo.jpg"
    assert destination.exists()
    assert not source.path.exists()
    assert report.changed_count == 1
    assert report.path_mappings[0].source_path == source.path
    assert report.path_mappings[0].destination_path == destination
    assert application_refresh_mapping(report) == {source.path: destination}
    assert "do not create ExifTool" in report.backup_note


def test_directory_traversal_and_absolute_templates_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="relative|parent path"):
        DirectoryOrganizationConfig(tmp_path / "out", folder_template="../outside")
    with pytest.raises(ValueError, match="relative"):
        DirectoryOrganizationConfig(tmp_path / "out", folder_template="/outside")
    with pytest.raises(ValueError, match="backslashes"):
        DirectoryOrganizationConfig(tmp_path / "out", folder_template=r"..\\outside")


def test_metadata_folder_values_are_sanitized_as_one_segment(tmp_path: Path) -> None:
    source = _target(
        tmp_path / "photo.jpg",
        {
            "EXIF:Artist": "../CON ",
            "EXIF:DateTimeOriginal": "2025:06:07 08:09:10",
            "EXIF:OffsetTimeOriginal": "+00:00",
        },
    )
    plan = build_directory_organization_plan(
        [source],
        DirectoryOrganizationConfig(
            tmp_path / "out",
            folder_template="{tag[EXIF|Artist]}",
        ),
    )
    destination = plan.path_changes[0].destination_path
    assert destination.parent.parent == (tmp_path / "out")
    assert ".." not in destination.parent.name
    assert destination.parent.name.startswith("_")


def test_preexisting_directories_are_reused_but_files_are_collision_checked(tmp_path: Path) -> None:
    source = _target(
        tmp_path / "photo.jpg",
        {
            "EXIF:DateTimeOriginal": "2025:06:07 08:09:10",
            "EXIF:OffsetTimeOriginal": "+00:00",
        },
    )
    root = tmp_path / "out"
    folder = root / "2025" / "06" / "07"
    folder.mkdir(parents=True)
    existing = folder / "photo.jpg"
    existing.write_bytes(b"existing")

    plan = build_directory_organization_plan(
        [source], DirectoryOrganizationConfig(root)
    )
    assert plan.path_changes[0].destination_path.name == "photo_2.jpg"
    assert existing.read_bytes() == b"existing"


def test_rename_execution_requires_confirmation_and_moves_without_overwrite(tmp_path: Path) -> None:
    source = _target(
        tmp_path / "before.jpg",
        {
            "EXIF:DateTimeOriginal": "2025:06:07 08:09:10",
            "EXIF:OffsetTimeOriginal": "+00:00",
        },
    )
    before_hash = _hash(source.path)
    plan = build_rename_plan([source])
    with pytest.raises(PathOperationConfirmationRequired):
        execute_path_changes(plan)

    report = execute_path_changes(plan, confirmed=True)
    destination = tmp_path / "20250607_080910.jpg"
    assert destination.exists()
    assert _hash(destination) == before_hash
    assert not source.path.exists()
    assert report.changed_count == 1
    assert report.failed_count == 0
    assert report.path_mappings[0].status is ExecutionStatus.CHANGED


def test_destination_created_after_preview_causes_failure_without_overwrite(tmp_path: Path) -> None:
    source = _target(
        tmp_path / "before.jpg",
        {
            "EXIF:DateTimeOriginal": "2025:06:07 08:09:10",
            "EXIF:OffsetTimeOriginal": "+00:00",
        },
    )
    plan = build_rename_plan([source])
    destination = plan.path_changes[0].destination_path
    destination.write_bytes(b"created-after-preview")

    report = execute_path_changes(plan, confirmed=True)
    assert source.path.exists()
    assert destination.read_bytes() == b"created-after-preview"
    assert report.failed_count == 1
    assert report.path_mappings[0].status is ExecutionStatus.FAILED
    assert report.path_mappings[0].destination_path == source.path


def test_partial_failures_keep_complete_original_to_final_path_mapping(tmp_path: Path) -> None:
    metadata = {
        "EXIF:DateTimeOriginal": "2025:06:07 08:09:10",
        "EXIF:OffsetTimeOriginal": "+00:00",
    }
    first = _target(tmp_path / "a.jpg", metadata)
    second = _target(tmp_path / "b.jpg", metadata)
    plan = build_rename_plan(
        [first, second],
        RenameTemplateConfig(
            filename_template="{source_stem}_renamed",
            collision_policy=CollisionPolicy.AUTO_SUFFIX,
        ),
    )
    second.path.unlink()

    report = execute_path_changes(plan, confirmed=True)
    mappings = {mapping.source_path.name: mapping for mapping in report.path_mappings}
    assert mappings["a.jpg"].status is ExecutionStatus.CHANGED
    assert mappings["a.jpg"].destination_path.exists()
    assert mappings["b.jpg"].status is ExecutionStatus.FAILED
    assert mappings["b.jpg"].destination_path == second.path
    assert report.changed_count == 1
    assert report.failed_count == 1
    assert len(report.path_mappings) == 2


def test_cross_device_fallback_uses_exclusive_creation_and_verifies_copy(monkeypatch, tmp_path: Path) -> None:
    source = _target(tmp_path / "source" / "photo.jpg", {})
    root = tmp_path / "destination"
    plan = build_directory_organization_plan(
        [source], DirectoryOrganizationConfig(root, folder_template="archive")
    )
    original_link = os.link

    def deny_hardlinks(*args, **kwargs):
        raise OSError("hard links unavailable")

    monkeypatch.setattr("metalens.file_operations.os.link", deny_hardlinks)
    report = execute_path_changes(plan, confirmed=True, destination_root=root)
    destination = root / "archive" / "photo.jpg"
    assert destination.read_bytes() == b"fixture-bytes"
    assert not source.path.exists()
    assert report.path_mappings[0].status is ExecutionStatus.CHANGED
    monkeypatch.setattr("metalens.file_operations.os.link", original_link)


def test_merge_path_changes_keeps_shared_change_plan_and_results_types(tmp_path: Path) -> None:
    source = _target(
        tmp_path / "before.jpg",
        {
            "EXIF:DateTimeOriginal": "2025:06:07 08:09:10",
            "EXIF:OffsetTimeOriginal": "+00:00",
        },
    )
    path_plan = build_rename_plan([source])
    empty_metadata_plan = build_change_plan([source], [])
    merged = merge_path_changes(empty_metadata_plan, path_plan)
    assert merged.path_changes == path_plan.path_changes
    assert merged.targets == path_plan.targets


def test_fixed_timezone_offset_is_explicitly_applied_in_template(tmp_path: Path) -> None:
    source = _target(
        tmp_path / "camera.jpg",
        {"EXIF:DateTimeOriginal": "2025:06:07 08:09:10"},
    )
    plan = build_rename_plan(
        [source],
        RenameTemplateConfig(
            filename_template="{capture_datetime:%Y%m%d_%H%M%S_%z}",
            ambiguous_timezone_policy=AmbiguousTimezonePolicy.ASSUME_FIXED_OFFSET,
            fixed_timezone_offset_minutes=330,
        ),
    )
    assert plan.path_changes[0].destination_path.name == "20250607_080910_+0530.jpg"


def test_directory_missing_value_policy_supports_fallback_and_skip(tmp_path: Path) -> None:
    source = _target(tmp_path / "no-date.jpg", {})
    root = tmp_path / "organized"

    fallback = build_directory_organization_plan(
        [source],
        DirectoryOrganizationConfig(
            root,
            folder_template="YYYY/MM",
            missing_value_policy=MissingValuePolicy.FALLBACK,
            fallback_value="NoDate",
        ),
    )
    assert fallback.path_changes[0].destination_path == root / "NoDate" / "NoDate" / "no-date.jpg"

    skipped = build_directory_organization_plan(
        [source],
        DirectoryOrganizationConfig(
            root,
            folder_template="YYYY",
            missing_value_policy=MissingValuePolicy.SKIP,
        ),
    )
    assert skipped.path_changes[0].status is ChangeStatus.UNCHANGED
    assert "Skipped" in skipped.path_changes[0].note


def test_unicode_spaces_and_dash_prefixed_source_names_are_safe(tmp_path: Path) -> None:
    source = _target(tmp_path / "-ملف old photo.JPG", {"EXIF:Artist": "Équipe 東京"})
    plan = build_rename_plan(
        [source],
        RenameTemplateConfig(filename_template="{tag[EXIF|Artist]}_{source_stem}"),
    )
    name = plan.path_changes[0].destination_path.name
    assert name.endswith("_-ملف old photo.JPG")
    assert name.startswith("Équipe 東京_")


def test_directory_collisions_across_source_folders_are_deterministic(tmp_path: Path) -> None:
    first = _target(tmp_path / "a" / "photo.jpg", {"EXIF:Artist": "A"})
    second = _target(tmp_path / "b" / "photo.jpg", {"EXIF:Artist": "B"})
    root = tmp_path / "out"
    plan = build_directory_organization_plan(
        [second, first], DirectoryOrganizationConfig(root, folder_template="shared")
    )
    by_source = {change.source_path.parent.name: change.destination_path.name for change in plan.path_changes}
    assert by_source == {"a": "photo.jpg", "b": "photo_2.jpg"}


def test_destination_root_changed_to_symlink_after_preview_is_blocked(tmp_path: Path) -> None:
    source = _target(tmp_path / "photo.jpg", {})
    root = tmp_path / "approved-root"
    external = tmp_path / "external"
    external.mkdir()
    plan = build_directory_organization_plan(
        [source], DirectoryOrganizationConfig(root, folder_template="archive")
    )
    try:
        root.symlink_to(external, target_is_directory=True)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"Directory symlinks are unavailable on this platform: {error}")

    report = execute_path_changes(plan, confirmed=True, destination_root=root)
    assert source.path.exists()
    assert not (external / "archive" / source.path.name).exists()
    assert report.failed_count == 1
    assert "symbolic link" in report.path_mappings[0].error_reason.lower()


def test_failed_metadata_stage_prevents_file_move_and_preserves_mapping(tmp_path: Path) -> None:
    from dataclasses import replace

    from metalens.operations import Operation, OperationType, ScrubGpsConfig

    source = _target(tmp_path / "before.jpg", {"EXIF:Artist": "A"})
    metadata_plan = build_change_plan(
        [source],
        [Operation(OperationType.SCRUB_GPS, scrub_gps=ScrubGpsConfig())],
    )
    path_plan = build_rename_plan(
        [source], RenameTemplateConfig(filename_template="{source_stem}_new")
    )
    combined = merge_path_changes(metadata_plan, path_plan)
    failed_metadata = BatchExecutionReport(
        attempted_count=1,
        changed_count=0,
        unchanged_count=0,
        failed_count=1,
        predicted_change_files=1,
        results=[
            ExecutionResult(
                file_path=source.path,
                file_name=source.path.name,
                status=ExecutionStatus.FAILED,
                summary="metadata writer failed",
                backup_path=tmp_path / "before.jpg_original",
                error_reason="metadata writer failed",
            )
        ],
        command_display="metadata write",
        output_directory=tmp_path,
        raw_stdout="",
        raw_stderr="metadata writer failed",
        backup_note="",
    )
    combined = replace(combined, command_display="combined preview")

    report = execute_path_changes(
        combined,
        confirmed=True,
        metadata_report=failed_metadata,
    )
    assert source.path.exists()
    assert not (tmp_path / "before_new.jpg").exists()
    assert report.skipped_count == 1
    assert report.path_mappings[0].source_path == source.path
    assert report.path_mappings[0].destination_path == source.path
    assert report.results[0].backup_path == tmp_path / "before.jpg_original"
    assert "preceding metadata stage" in report.backup_note

    successful_metadata = replace(
        failed_metadata,
        changed_count=1,
        failed_count=0,
        results=[
            replace(
                failed_metadata.results[0],
                status=ExecutionStatus.CHANGED,
                summary="metadata write verified",
                error_reason="",
            )
        ],
    )
    moved = execute_path_changes(
        combined,
        confirmed=True,
        metadata_report=successful_metadata,
    )
    final_path = tmp_path / "before_new.jpg"
    assert final_path.exists() and not source.path.exists()
    assert moved.path_mappings[0].destination_path == final_path
    assert moved.results[0].backup_path == tmp_path / "before.jpg_original"


def test_blocked_metadata_field_prevents_move_even_when_another_write_succeeded(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from metalens.operations import Operation, ScrubGpsConfig

    source = _target(tmp_path / "before.jpg", {"EXIF:Artist": "A"})
    metadata_plan = build_change_plan(
        [source],
        [Operation(OperationType.SCRUB_GPS, scrub_gps=ScrubGpsConfig())],
    )
    path_plan = build_rename_plan(
        [source], RenameTemplateConfig(filename_template="{source_stem}_new")
    )
    combined = merge_path_changes(metadata_plan, path_plan)
    blocked_item = ChangeItem(
        file_path=source.path,
        file_name=source.path.name,
        operation_type=OperationType.SET_ORIENTATION,
        tag="EXIF:Orientation",
        current_value="(unsupported)",
        proposed_value="6",
        status=ChangeStatus.BLOCKED,
        is_writable=True,
        note="This file format does not support orientation writes.",
    )
    combined = replace(combined, items=[blocked_item])
    successful_metadata = BatchExecutionReport(
        attempted_count=1,
        changed_count=1,
        unchanged_count=0,
        failed_count=0,
        predicted_change_files=1,
        results=[
            ExecutionResult(
                file_path=source.path,
                file_name=source.path.name,
                status=ExecutionStatus.CHANGED,
                summary="Another metadata field was written and verified.",
            )
        ],
        command_display="metadata write",
        output_directory=tmp_path,
        raw_stdout="",
        raw_stderr="",
        backup_note="",
    )

    report = execute_path_changes(
        combined,
        confirmed=True,
        metadata_report=successful_metadata,
    )

    assert source.path.exists()
    assert not (tmp_path / "before_new.jpg").exists()
    assert report.results[0].status is ExecutionStatus.SKIPPED
    assert "blocked during preview" in report.results[0].summary


def test_both_copies_are_reported_when_source_and_destination_cannot_be_removed(
    monkeypatch, tmp_path: Path
) -> None:
    source = _target(tmp_path / "before.jpg", {})
    plan = build_rename_plan(
        [source], RenameTemplateConfig(filename_template="{source_stem}_new")
    )
    destination = plan.path_changes[0].destination_path
    original_unlink = Path.unlink

    def fail_pair_unlink(path: Path, *args, **kwargs):
        if path in {source.path, destination}:
            raise PermissionError("simulated locked file")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_pair_unlink)
    report = execute_path_changes(plan, confirmed=True)

    mapping = report.path_mappings[0]
    assert source.path.exists() and destination.exists()
    assert mapping.status is ExecutionStatus.FAILED
    assert mapping.destination_path == destination
    assert "both copies may remain" in mapping.error_reason
