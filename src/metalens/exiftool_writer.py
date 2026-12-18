from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import TypeAlias

from metalens.metadata import format_metadata_value, parse_metadata_json
from metalens.operations import (
    BatchExecutionReport,
    ChangeItem,
    ChangePlan,
    ChangeStatus,
    ExecutionStatus,
)
from metalens.results import reconcile_results


class ExifToolNotFoundError(RuntimeError):
    """Raised when the exiftool executable cannot be located."""


PerFileOutcome: TypeAlias = tuple[ExecutionStatus, str, Path | None]


def resolve_exiftool_binary(configured_path: str | None = None) -> str:
    candidate = configured_path or shutil.which("exiftool")
    if not candidate:
        raise ExifToolNotFoundError(
            "ExifTool executable was not found in PATH. Install ExifTool before editing metadata."
        )
    return candidate


def _file_signature(path: Path) -> tuple[int, int, int, int] | None:
    """Return a signature that detects creation or replacement of a backup."""
    try:
        details = path.stat()
    except OSError:
        return None
    return details.st_dev, details.st_ino, details.st_mtime_ns, details.st_size


def _new_backup_path(target: Path, before: tuple[int, int, int, int] | None) -> Path | None:
    candidate = Path(f"{target}_original")
    after = _file_signature(candidate)
    return candidate if after is not None and after != before else None


def _read_back_metadata(binary: str, target: Path) -> dict[str, object]:
    """Read one file using the same resolved ExifTool executable as the writer."""
    process = subprocess.run(
        [binary, "-json", "-G1", "-s", "-n", "--", str(target)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if process.returncode != 0:
        details = process.stderr.strip() or f"ExifTool exited with status {process.returncode}."
        raise RuntimeError(f"Read-back failed: {details}")

    records = parse_metadata_json(process.stdout.encode("utf-8"))
    if not records:
        raise RuntimeError("Read-back returned no metadata record for the file.")
    return records[0].tags


def _verify_planned_changes(
    target: Path,
    items: list[ChangeItem],
    metadata: dict[str, object],
) -> list[str]:
    """Return verification discrepancies for the planned fields of one file."""
    problems: list[str] = []
    for item in items:
        if item.file_path != target or item.status not in (
            ChangeStatus.MODIFIED,
            ChangeStatus.REMOVED,
        ):
            continue

        actual = metadata.get(item.tag)
        if item.status is ChangeStatus.REMOVED:
            if actual is not None and str(actual).strip():
                problems.append(f"{item.tag} is still present")
            continue

        if actual is None:
            problems.append(f"{item.tag} is missing after the write")
            continue
        actual_text = format_metadata_value(actual)
        if item.tag in {"GPS:GPSLatitude", "GPS:GPSLongitude", "GPS:GPSAltitude"}:
            try:
                tolerance = 1e-3 if item.tag == "GPS:GPSAltitude" else 2e-6
                numeric_match = abs(float(actual) - float(item.proposed_value)) <= tolerance
            except (TypeError, ValueError):
                numeric_match = False
            if not numeric_match:
                problems.append(
                    f"{item.tag} read back as {actual_text!r}, expected {item.proposed_value!r}"
                )
        elif actual_text != item.proposed_value:
            problems.append(
                f"{item.tag} read back as {actual_text!r}, expected {item.proposed_value!r}"
            )

    return problems


def execute_change_plan(
    plan: ChangePlan,
    exiftool_path: str | None = None,
) -> BatchExecutionReport:
    """Execute planned per-file invocations, read back changes, and reconcile outcomes."""
    binary = resolve_exiftool_binary(exiftool_path)

    actionable_files = {
        item.file_path
        for item in plan.items
        if item.status in (ChangeStatus.MODIFIED, ChangeStatus.REMOVED)
    }
    per_file_outcomes: dict[Path, PerFileOutcome] = {}
    invoked_files: set[Path] = set()
    write_invocation_count = 0
    all_stdout: list[str] = []
    all_stderr: list[str] = []

    for target in plan.targets:
        if not target.is_writable:
            per_file_outcomes[target.path] = (
                ExecutionStatus.SKIPPED,
                "Skipped: the file is not writable according to the preflight check.",
                None,
            )
            continue

        if target.path not in actionable_files:
            per_file_outcomes[target.path] = (
                ExecutionStatus.UNCHANGED,
                "No actionable field changes were planned; no write was invoked.",
                None,
            )
            continue

        commands = plan.command_invocations.get(target.path, [])
        if not commands:
            per_file_outcomes[target.path] = (
                ExecutionStatus.FAILED,
                "The planner marked this file actionable but produced no write command.",
                None,
            )
            continue

        backup_path = Path(f"{target.path}_original")
        backup_before = _file_signature(backup_path)
        write_error = ""

        # A file can need two commands when fill-empty copyright must be
        # guarded independently from other edits. Each command is the exact
        # argument array shown in ChangePlan.command_display, except that the
        # placeholder executable is replaced with the resolved binary.
        for invocation in commands:
            command = [binary, *invocation[1:]]
            invoked_files.add(target.path)
            write_invocation_count += 1
            try:
                process = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
            except OSError as error:
                write_error = f"Could not start ExifTool: {error}"
                break

            if process.stdout.strip():
                all_stdout.append(f"[{target.path.name}] {process.stdout.strip()}")
            if process.stderr.strip():
                all_stderr.append(f"[{target.path.name}] {process.stderr.strip()}")
            if process.returncode != 0:
                write_error = process.stderr.strip() or (
                    f"ExifTool exited with status {process.returncode}."
                )
                break

        created_backup = _new_backup_path(target.path, backup_before)
        if write_error:
            per_file_outcomes[target.path] = (
                ExecutionStatus.FAILED,
                f"ExifTool write failed: {write_error}",
                created_backup,
            )
            continue

        try:
            readback = _read_back_metadata(binary, target.path)
        except (OSError, RuntimeError, ValueError) as error:
            per_file_outcomes[target.path] = (
                ExecutionStatus.VERIFICATION_FAILED,
                f"Write command completed, but the result could not be verified: {error}",
                created_backup,
            )
            all_stderr.append(f"[{target.path.name}] {error}")
            continue

        discrepancies = _verify_planned_changes(target.path, plan.items, readback)
        if discrepancies:
            detail = "Post-write verification failed: " + "; ".join(discrepancies)
            per_file_outcomes[target.path] = (
                ExecutionStatus.VERIFICATION_FAILED,
                detail,
                created_backup,
            )
            all_stderr.append(f"[{target.path.name}] {detail}")
            continue

        changes = [
            item
            for item in plan.items
            if item.file_path == target.path
            and item.status in (ChangeStatus.MODIFIED, ChangeStatus.REMOVED)
        ]
        change_summary = "; ".join(
            f"{item.tag} -> {item.proposed_value}" for item in changes
        )
        backup_detail = (
            f"New or updated backup: {created_backup}"
            if created_backup
            else "No new backup was detected."
        )
        per_file_outcomes[target.path] = (
            ExecutionStatus.CHANGED,
            f"Changes verified ({change_summary}). {backup_detail}",
            created_backup,
        )

    return reconcile_results(
        plan=plan,
        per_file_outcomes=per_file_outcomes,
        invoked_files=invoked_files,
        invocation_count=write_invocation_count,
        raw_stdout="\n".join(all_stdout),
        raw_stderr="\n".join(all_stderr),
    )
