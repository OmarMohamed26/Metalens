from __future__ import annotations

from pathlib import Path

from metalens.operations import (
    BatchExecutionReport,
    ChangePlan,
    ChangeStatus,
    ExecutionResult,
    ExecutionStatus,
    PathMapping,
)

BACKUP_EXPLANATION = (
    "ExifTool normally preserves the pre-edit file as '<filename>_original'. "
    "MetaLens reports a backup only when a new or updated backup is detected. "
    "Backups retain pre-edit metadata, which may include GPS coordinates or device identifiers."
)


def reconcile_results(
    plan: ChangePlan,
    per_file_outcomes: dict[Path, tuple[ExecutionStatus, str, Path | None]],
    invoked_files: set[Path],
    invocation_count: int,
    raw_stdout: str,
    raw_stderr: str,
    path_mappings: list[PathMapping] | None = None,
) -> BatchExecutionReport:
    """Reconcile plan rows with process outcomes and verified backup paths."""
    results: list[ExecutionResult] = []
    predicted_files = {
        item.file_path
        for item in plan.items
        if item.status in (ChangeStatus.MODIFIED, ChangeStatus.REMOVED)
    }

    for target in plan.targets:
        status, detail, backup_path = per_file_outcomes.get(
            target.path,
            (
                ExecutionStatus.FAILED,
                "No execution outcome was recorded for this file.",
                None,
            ),
        )
        error_reason = (
            detail
            if status in (ExecutionStatus.FAILED, ExecutionStatus.VERIFICATION_FAILED)
            else ""
        )
        results.append(
            ExecutionResult(
                file_path=target.path,
                file_name=target.path.name,
                status=status,
                summary=detail,
                backup_path=backup_path,
                error_reason=error_reason,
            )
        )

    changed_count = sum(1 for result in results if result.status is ExecutionStatus.CHANGED)
    unchanged_count = sum(
        1 for result in results if result.status is ExecutionStatus.UNCHANGED
    )
    skipped_count = sum(1 for result in results if result.status is ExecutionStatus.SKIPPED)
    failed_count = sum(1 for result in results if result.status is ExecutionStatus.FAILED)
    verification_failed_count = sum(
        1
        for result in results
        if result.status is ExecutionStatus.VERIFICATION_FAILED
    )
    output_directories = {target.path.parent for target in plan.targets}
    output_dir = next(iter(output_directories)) if len(output_directories) == 1 else Path(".")

    return BatchExecutionReport(
        attempted_count=len(invoked_files),
        changed_count=changed_count,
        unchanged_count=unchanged_count,
        failed_count=failed_count,
        predicted_change_files=len(predicted_files),
        results=results,
        command_display=plan.command_display,
        output_directory=output_dir,
        raw_stdout=raw_stdout,
        raw_stderr=raw_stderr,
        backup_note=BACKUP_EXPLANATION,
        selected_count=len(plan.targets),
        eligible_count=sum(1 for target in plan.targets if target.is_writable),
        actionable_count=len(predicted_files),
        invocation_count=invocation_count,
        skipped_count=skipped_count,
        verification_failed_count=verification_failed_count,
        path_mappings=list(path_mappings or []),
    )
