from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class OperationType(str, Enum):
    SET_COPYRIGHT = "set_copyright"
    SCRUB_GPS = "scrub_gps"
    SHIFT_DATE = "shift_date"
    CORE_METADATA = "core_metadata"
    ADVANCED_METADATA = "advanced_metadata"


class ChangeStatus(str, Enum):
    MODIFIED = "MODIFIED"
    REMOVED = "REMOVED"
    UNCHANGED = "UNCHANGED"
    BLOCKED = "BLOCKED"  # M2-F01: Read-only or ineligible files


class ExecutionStatus(str, Enum):
    CHANGED = "CHANGED"
    UNCHANGED = "UNCHANGED"
    SKIPPED = "SKIPPED"
    FAILED = "FAILED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"


@dataclass(frozen=True)
class CopyrightConfig:
    value: str
    overwrite_existing: bool = (
        True  # True = Replace existing values, False = Only fill empty fields
    )


@dataclass(frozen=True)
class ScrubGpsConfig:
    remove_gps: bool = True
    remove_camera_serial: bool = False
    remove_iptc_location: bool = (
        False  # M2-F02: Explicit separate control for IPTC City/Country/Sub-location
    )


@dataclass(frozen=True)
class ShiftDateConfig:
    hours: int = 0
    minutes: int = 0
    include_create_date: bool = (
        False  # Primary: EXIF:DateTimeOriginal; Optional: EXIF:CreateDate
    )


@dataclass(frozen=True)
class Operation:
    op_type: OperationType
    copyright: CopyrightConfig | None = None
    scrub_gps: ScrubGpsConfig | None = None
    shift_date: ShiftDateConfig | None = None
    extension_config: object | None = None


@dataclass(frozen=True)
class FileTarget:
    """Represents a file selected in Screen 1 along with its pre-loaded metadata dict."""

    path: Path
    metadata: dict[str, Any] = field(default_factory=dict)
    is_writable: bool = True


@dataclass(frozen=True)
class ChangeItem:
    """Per-file, per-tag planned change displayed on Screen 3 (Changes Table)."""

    file_path: Path
    file_name: str
    operation_type: OperationType
    tag: str
    current_value: str
    proposed_value: str
    status: ChangeStatus
    is_writable: bool
    note: str = ""


@dataclass(frozen=True)
class RemovalScopeItem:
    """Row for Screen 3 'Removal scope' tab (REMOVED vs REMAIN)."""

    group_label: str
    present_in_count: int
    total_files: int
    action: str  # "REMOVE" or "KEEP"
    warning: str = ""


@dataclass(frozen=True)
class ChangePlan:
    """Complete preview bundle passed from Person 2's planner to Person 1's Preview & Confirm UI."""

    targets: list[FileTarget]
    operations: list[Operation]
    items: list[ChangeItem]
    removal_scope: list[RemovalScopeItem]
    command_invocations: dict[Path, list[list[str]]]
    command_display: str
    warnings: list[str]

    @property
    def planned_change_count(self) -> int:
        return sum(
            1
            for item in self.items
            if item.status in (ChangeStatus.MODIFIED, ChangeStatus.REMOVED)
        )

    @property
    def blocked_file_count(self) -> int:
        return sum(1 for t in self.targets if not t.is_writable)


@dataclass(frozen=True)
class ExecutionResult:
    """Per-file execution outcome displayed on Screen 5."""

    file_path: Path
    file_name: str
    status: ExecutionStatus
    summary: str
    backup_path: Path | None = None
    error_reason: str = ""


@dataclass(frozen=True)
class BatchExecutionReport:
    """Reconciled batch outcome summary for Screen 5."""

    attempted_count: int
    changed_count: int
    unchanged_count: int
    failed_count: int
    predicted_change_files: int
    results: list[ExecutionResult]
    command_display: str
    output_directory: Path
    raw_stdout: str
    raw_stderr: str
    backup_note: str
    selected_count: int = 0
    eligible_count: int = 0
    actionable_count: int = 0
    invocation_count: int = 0
    skipped_count: int = 0
    verification_failed_count: int = 0
