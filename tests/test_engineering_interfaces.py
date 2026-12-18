from __future__ import annotations

import ast
from pathlib import Path

from metalens.change_plan import build_change_plan, build_gps_exiftool_arguments
from metalens.operations import (
    BatchExecutionReport,
    ChangeStatus,
    ExecutionStatus,
    FileTarget,
    ManualGpsConfig,
    PathMapping,
    PlannedPathChange,
)
from metalens.results import reconcile_results

def test_gps_argument_helper_is_reusable_for_manual_and_gpx_sources() -> None:
    config = ManualGpsConfig(-12.5, 44.25, -3.0)
    assert build_gps_exiftool_arguments(config) == [
        "-GPS:GPSLatitude=12.5",
        "-GPS:GPSLatitudeRef=S",
        "-GPS:GPSLongitude=44.25",
        "-GPS:GPSLongitudeRef=E",
        "-GPS:GPSAltitude=3",
        "-GPS:GPSAltitudeRef=1",
    ]
    assert build_gps_exiftool_arguments(
        config, include_latitude=False, include_altitude=False
    ) == ["-GPS:GPSLongitude=44.25", "-GPS:GPSLongitudeRef=E"]

def test_change_plan_exposes_path_change_extension_without_exiftool_commands(
    tmp_path: Path,
) -> None:
    source = tmp_path / "photo.jpg"
    source.write_bytes(b"fixture")
    plan = build_change_plan(
        [FileTarget(source, {}, True)],
        [],
    )
    assert plan.path_changes == []
    assert plan.command_invocations[source] == []
    planned = PlannedPathChange(
        source, tmp_path / "2026" / "photo.jpg", ChangeStatus.MODIFIED, "date folder"
    )
    assert planned.source_path == source
    assert planned.destination_path == tmp_path / "2026" / "photo.jpg"

def test_result_reconciliation_preserves_original_to_final_path_mapping(
    tmp_path: Path,
) -> None:
    source = tmp_path / "before.jpg"
    destination = tmp_path / "2026" / "after.jpg"
    source.write_bytes(b"fixture")
    target = FileTarget(source, {}, True)
    plan = build_change_plan([target], [])
    mapping = PathMapping(source, destination, ExecutionStatus.CHANGED)
    report: BatchExecutionReport = reconcile_results(
        plan=plan,
        per_file_outcomes={
            source: (ExecutionStatus.UNCHANGED, "No metadata edits.", None)
        },
        invoked_files=set(),
        invocation_count=0,
        raw_stdout="",
        raw_stderr="",
        path_mappings=[mapping],
    )
    assert report.path_mappings == [mapping]
    assert report.results[0].file_path == source

def test_extended_workflow_path_planners_are_imported_from_their_service() -> None:
    source = Path(__file__).parents[1] / "src" / "metalens" / "extended_workflow.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    imports = {
        node.module: {alias.name for alias in node.names}
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    assert {"build_directory_organization_plan", "build_rename_plan"} <= imports[
        "metalens.file_operations"
    ]
    assert "build_directory_organization_plan" not in imports.get(
        "metalens.change_plan", set()
    )
