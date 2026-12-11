from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from metalens.operations import (
    BatchExecutionReport,
    ChangePlan,
    ChangeStatus,
    ExecutionStatus,
)
from metalens.results import reconcile_results


class ExifToolNotFoundError(RuntimeError):
    """Raised when the exiftool executable cannot be located."""


def resolve_exiftool_binary(configured_path: str | None = None) -> str:
    candidate = configured_path or shutil.which("exiftool")
    if not candidate:
        raise ExifToolNotFoundError(
            "ExifTool executable was not found in PATH. Install ExifTool or configure its path in Settings."
        )
    return candidate


def execute_change_plan(
    plan: ChangePlan,
    exiftool_path: str | None = None,
) -> BatchExecutionReport:
    """Execute a confirmed ChangePlan via ExifTool and capture per-file outcomes."""
    binary = resolve_exiftool_binary(exiftool_path)

    # Separate files with planned actionable changes from unchanged/blocked files
    actionable_files: set[Path] = {
        item.file_path
        for item in plan.items
        if item.status in (ChangeStatus.MODIFIED, ChangeStatus.REMOVED)
    }

    per_file_outcomes: dict[Path, tuple[ExecutionStatus, str]] = {}
    all_stdout: list[str] = []
    all_stderr: list[str] = []

    # Run per-file so individual failures (e.g. read-only permission) do not abort the batch
    for target in plan.targets:
        if not target.is_writable:
            per_file_outcomes[target.path] = (
                ExecutionStatus.FAILED,
                "Could not write: file is read-only (permission denied). No changes were made.",
            )
            continue

        if target.path not in actionable_files:
            per_file_outcomes[target.path] = (
                ExecutionStatus.UNCHANGED,
                "File metadata already matched proposed values or had no matching tags. Nothing written.",
            )
            continue

        # Build single-file command preserving exact operation flags
        single_cmd = [
            binary,
            *plan.command_args[1 : -len(plan.targets)],
            str(target.path),
        ]
        proc = subprocess.run(
            single_cmd,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.stdout.strip():
            all_stdout.append(f"[{target.path.name}] {proc.stdout.strip()}")
        if proc.stderr.strip():
            all_stderr.append(f"[{target.path.name}] {proc.stderr.strip()}")

        if proc.returncode != 0:
            err_msg = (
                proc.stderr.strip() or f"ExifTool exited with status {proc.returncode}"
            )
            per_file_outcomes[target.path] = (
                ExecutionStatus.FAILED,
                f"ExifTool failed: {err_msg}",
            )
        elif "1 image files updated" in proc.stdout:
            file_items = [
                i
                for i in plan.items
                if i.file_path == target.path
                and i.status in (ChangeStatus.MODIFIED, ChangeStatus.REMOVED)
            ]
            changes_desc = "; ".join(
                f"{i.tag} -> {i.proposed_value}" for i in file_items
            )
            per_file_outcomes[target.path] = (
                ExecutionStatus.CHANGED,
                f"Updated ({changes_desc}). Backup: {target.path.name}_original",
            )
        else:
            per_file_outcomes[target.path] = (
                ExecutionStatus.UNCHANGED,
                "ExifTool reported 0 files updated. No backup created.",
            )

    return reconcile_results(
        plan=plan,
        per_file_outcomes=per_file_outcomes,
        raw_stdout="\n".join(all_stdout),
        raw_stderr="\n".join(all_stderr),
    )
