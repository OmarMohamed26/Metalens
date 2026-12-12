from __future__ import annotations

from pathlib import Path

from metalens.operations import (
    BatchExecutionReport,
    ChangePlan,
    ChangeStatus,
    ExecutionResult,
    ExecutionStatus,
)

BACKUP_EXPLANATION = (
    "'<filename>_original' files are backups. If one already existed, ExifTool keeps it, "
    "so it may be older than your latest edit. Backups may still contain removed metadata. "
    "Metalens has no undo. To recover:\n"
    "1. Copy the backup into a new, separate folder.\n"
    "2. Rename that copy to the original filename.\n"
    "3. Open it and check it is the version you want.\n"
    "4. Only then decide whether to replace the edited file. Keep both until verified."
)


def reconcile_results(
    plan: ChangePlan,
    per_file_outcomes: dict[Path, tuple[ExecutionStatus, str]],
    raw_stdout: str,
    raw_stderr: str,
) -> BatchExecutionReport:
    """Reconcile planned changes with actual ExifTool execution results (M2-F01, M2-F06, M2-F09)."""
    results: list[ExecutionResult] = []
    predicted_files = {
        item.file_path
        for item in plan.items
        if item.status in (ChangeStatus.MODIFIED, ChangeStatus.REMOVED)
    }

    for target in plan.targets:
        status, detail = per_file_outcomes.get(
            target.path,
            (ExecutionStatus.FAILED, "No execution outcome recorded for file."),
        )
        backup_candidate = Path(f"{target.path}_original")
        backup_path = backup_candidate if backup_candidate.exists() else None

        error_reason = detail if status == ExecutionStatus.FAILED else ""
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

    changed_count = sum(1 for r in results if r.status == ExecutionStatus.CHANGED)
    unchanged_count = sum(1 for r in results if r.status == ExecutionStatus.UNCHANGED)
    failed_count = sum(1 for r in results if r.status == ExecutionStatus.FAILED)
    output_dir = plan.targets[0].path.parent if plan.targets else Path(".")

    return BatchExecutionReport(
        attempted_count=len(results),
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
    )
