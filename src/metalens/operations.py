from __future__ import annotations

import math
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
    SET_GPS = "set_gps"
    SET_ORIENTATION = "set_orientation"
    GEOTAG_GPX = "geotag_gpx"
    SET_ICC_PROFILE = "set_icc_profile"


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


SAFE_REMOVAL_GROUPS = frozenset(
    {
        "IPTC",
        "XMP-dc",
        "XMP-exif",
        "XMP-iptcCore",
        "XMP-iptcExt",
        "XMP-photoshop",
        "XMP-xmp",
        "XMP-xmpRights",
    }
)


@dataclass(frozen=True)
class ScrubGpsConfig:
    remove_gps: bool = True
    remove_camera_serial: bool = False
    remove_iptc_location: bool = (
        False  # M2-F02: Explicit separate control for IPTC City/Country/Sub-location
    )
    remove_xmp_location: bool = False
    sensitive_tags: tuple[str, ...] = ()
    metadata_groups: tuple[str, ...] = ()
    remove_icc_profile: bool = False

    def __post_init__(self) -> None:
        for name in (
            "remove_gps",
            "remove_camera_serial",
            "remove_iptc_location",
            "remove_xmp_location",
            "remove_icc_profile",
        ):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a boolean.")
        if not isinstance(self.sensitive_tags, tuple) or not all(
            isinstance(tag, str) for tag in self.sensitive_tags
        ):
            raise ValueError("sensitive_tags must be a tuple of exact ExifTool tag names.")
        if len(set(self.sensitive_tags)) != len(self.sensitive_tags):
            raise ValueError("sensitive_tags must not contain duplicate tag names.")
        for tag in self.sensitive_tags:
            group, separator, name = tag.partition(":")
            if (
                not separator
                or not group
                or not name
                or "*" in tag
                or "?" in tag
                or "=" in tag
                or name.casefold() == "all"
                or any(character.isspace() for character in tag)
                or group.casefold() in {
                    "file", "system", "composite", "exiftool", "makernotes",
                    "icc_profile", "icc-header",
                }
            ):
                raise ValueError(f"Unsafe or invalid selected sensitive tag: {tag!r}.")
        if not isinstance(self.metadata_groups, tuple) or not all(
            isinstance(group, str) for group in self.metadata_groups
        ):
            raise ValueError("metadata_groups must be a tuple of supported ExifTool groups.")
        if len(set(self.metadata_groups)) != len(self.metadata_groups):
            raise ValueError("metadata_groups must not contain duplicate group names.")
        unsupported = set(self.metadata_groups) - SAFE_REMOVAL_GROUPS
        if unsupported:
            raise ValueError(
                "Unsupported or unsafe metadata groups: " + ", ".join(sorted(unsupported))
            )


@dataclass(frozen=True)
class GpxGeotagConfig:
    gpx_path: Path
    time_offset_seconds: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.gpx_path, Path):
            raise ValueError("gpx_path must be a pathlib.Path.")
        if (
            isinstance(self.time_offset_seconds, bool)
            or not isinstance(self.time_offset_seconds, (int, float))
            or not math.isfinite(float(self.time_offset_seconds))
        ):
            raise ValueError("time_offset_seconds must be a finite number of seconds.")


class ICCProfileSourceKind(str, Enum):
    IMPORT_FILE = "import_file"
    COPY_FROM_FILE = "copy_from_file"


@dataclass(frozen=True)
class ICCProfileConfig:
    source_path: Path
    source_kind: ICCProfileSourceKind = ICCProfileSourceKind.IMPORT_FILE
    source_metadata: dict[str, object] = field(default_factory=dict)
    profile_sha256: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.source_path, Path):
            raise ValueError("source_path must be a pathlib.Path.")
        if not isinstance(self.source_kind, ICCProfileSourceKind):
            raise ValueError("source_kind must be an ICCProfileSourceKind value.")
        if not isinstance(self.source_metadata, dict):
            raise ValueError("source_metadata must be a metadata dictionary.")
        if self.profile_sha256 is not None and (
            len(self.profile_sha256) != 64
            or any(character not in "0123456789abcdefABCDEF" for character in self.profile_sha256)
        ):
            raise ValueError("profile_sha256 must be a 64-character hexadecimal SHA-256 digest.")


@dataclass(frozen=True)
class ShiftDateConfig:
    hours: int = 0
    minutes: int = 0
    include_create_date: bool = (
        False  # Primary: EXIF:DateTimeOriginal; Optional: EXIF:CreateDate
    )


@dataclass(frozen=True)
class ManualGpsConfig:
    """Signed decimal GPS coordinates; negative values mean south/west.

    Altitude uses signed meters relative to sea level. A negative altitude is
    encoded as a positive GPSAltitude magnitude with GPSAltitudeRef=1.
    """

    latitude: float
    longitude: float
    altitude_m: float | None = None

    def __post_init__(self) -> None:
        for name, value, minimum, maximum in (
            ("latitude", self.latitude, -90.0, 90.0),
            ("longitude", self.longitude, -180.0, 180.0),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} must be a finite decimal number.")
            if not math.isfinite(float(value)):
                raise ValueError(f"{name} must be a finite decimal number.")
            if not minimum <= float(value) <= maximum:
                raise ValueError(f"{name} must be between {minimum:g} and {maximum:g} degrees.")
        if self.altitude_m is not None:
            if isinstance(self.altitude_m, bool) or not isinstance(self.altitude_m, (int, float)):
                raise ValueError("altitude_m must be a finite decimal number when supplied.")
            if not math.isfinite(float(self.altitude_m)):
                raise ValueError("altitude_m must be a finite decimal number when supplied.")


ORIENTATION_LABELS: dict[int, str] = {
    1: "Horizontal (normal)",
    2: "Mirror horizontal",
    3: "Rotate 180",
    4: "Mirror vertical",
    5: "Mirror horizontal and rotate 270 CW",
    6: "Rotate 90 CW",
    7: "Mirror horizontal and rotate 90 CW",
    8: "Rotate 270 CW",
}


@dataclass(frozen=True)
class OrientationConfig:
    """EXIF Orientation value (1–8); updates metadata only, never pixels."""

    value: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.value, bool)
            or not isinstance(self.value, int)
            or self.value not in ORIENTATION_LABELS
        ):
            raise ValueError("EXIF Orientation must be an integer from 1 through 8.")


@dataclass(frozen=True)
class Operation:
    op_type: OperationType
    copyright: CopyrightConfig | None = None
    scrub_gps: ScrubGpsConfig | None = None
    shift_date: ShiftDateConfig | None = None
    manual_gps: ManualGpsConfig | None = None
    orientation: OrientationConfig | None = None
    gpx_geotag: GpxGeotagConfig | None = None
    icc_profile: ICCProfileConfig | None = None
    extension_config: object | None = None

    def __post_init__(self) -> None:
        if self.op_type is OperationType.SET_GPS and self.manual_gps is None:
            raise ValueError("SET_GPS requires a ManualGpsConfig.")
        if self.op_type is OperationType.SET_ORIENTATION and self.orientation is None:
            raise ValueError("SET_ORIENTATION requires an OrientationConfig.")
        if self.op_type is OperationType.GEOTAG_GPX and self.gpx_geotag is None:
            raise ValueError("GEOTAG_GPX requires a GpxGeotagConfig.")
        if self.op_type is OperationType.SET_ICC_PROFILE and self.icc_profile is None:
            raise ValueError("SET_ICC_PROFILE requires an ICCProfileConfig.")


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
class PlannedPathChange:
    """Preview-only filesystem destination; no rename or move is performed here."""

    source_path: Path
    destination_path: Path
    status: ChangeStatus
    note: str = ""


@dataclass(frozen=True)
class PathMapping:
    """Original-to-final path outcome returned by a confirmed path operation."""

    source_path: Path
    destination_path: Path
    status: ExecutionStatus
    error_reason: str = ""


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
    path_changes: list[PlannedPathChange] = field(default_factory=list)

    @property
    def planned_change_count(self) -> int:
        metadata_changes = sum(
            1
            for item in self.items
            if item.status in (ChangeStatus.MODIFIED, ChangeStatus.REMOVED)
        )
        path_changes = sum(
            1 for change in self.path_changes if change.status is ChangeStatus.MODIFIED
        )
        return metadata_changes + path_changes

    @property
    def blocked_file_count(self) -> int:
        blocked_paths = {
            item.file_path for item in self.items if item.status is ChangeStatus.BLOCKED
        }
        blocked_paths.update(
            change.source_path for change in self.path_changes
            if change.status is ChangeStatus.BLOCKED
        )
        blocked_paths.update(target.path for target in self.targets if not target.is_writable)
        return len(blocked_paths)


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
    path_mappings: list[PathMapping] = field(default_factory=list)
