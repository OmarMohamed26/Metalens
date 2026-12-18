"""Safe metadata-driven file renaming and directory organization.

Planning uses the shared ``ChangePlan.path_changes`` / ``PlannedPathChange``
models. Execution returns the shared ``BatchExecutionReport`` and
``PathMapping`` results, and never shells out or overwrites a destination.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path, PureWindowsPath
from string import Formatter
from typing import Callable

from metalens.operations import (
    BatchExecutionReport,
    ChangePlan,
    ChangeStatus,
    ExecutionStatus,
    FileTarget,
    PathMapping,
    PlannedPathChange,
)
from metalens.results import reconcile_results


class MissingValuePolicy(str, Enum):
    """Handling for absent, invalid, or unavailable template values."""

    BLOCK = "block"
    SKIP = "skip"
    FALLBACK = "fallback"


class AmbiguousTimezonePolicy(str, Enum):
    """Explicit interpretation for EXIF timestamps without a UTC offset."""

    BLOCK = "block"
    USE_AS_RECORDED = "use_as_recorded"
    ASSUME_UTC = "assume_utc"
    ASSUME_FIXED_OFFSET = "assume_fixed_offset"


class CollisionPolicy(str, Enum):
    """How to resolve a generated destination that is already occupied."""

    BLOCK = "block"
    AUTO_SUFFIX = "auto_suffix"


class PathOperationConfirmationRequired(RuntimeError):
    """Raised when a planned move/rename is executed without final confirmation."""


@dataclass(frozen=True)
class RenameTemplateConfig:
    """Configuration for metadata-based file-name templates.

    The template defines the filename stem; the original extension is appended
    automatically. Supported fields include ``capture_datetime``,
    ``capture_date``, ``capture_time``, ``year``, ``month``, ``day``,
    ``hour``, ``minute``, ``second``, ``source_stem``, and
    ``tag[EXIF|Artist]``. Date fields accept Python ``strftime`` format specs.
    """

    filename_template: str = "{capture_datetime:%Y%m%d_%H%M%S}"
    missing_value_policy: MissingValuePolicy = MissingValuePolicy.BLOCK
    fallback_value: str | None = None
    ambiguous_timezone_policy: AmbiguousTimezonePolicy = AmbiguousTimezonePolicy.BLOCK
    fixed_timezone_offset_minutes: int | None = None
    collision_policy: CollisionPolicy = CollisionPolicy.AUTO_SUFFIX

    def __post_init__(self) -> None:
        _validate_template(self.filename_template, allow_separators=False)
        _validate_policies(
            self.missing_value_policy,
            self.fallback_value,
            self.ambiguous_timezone_policy,
            self.fixed_timezone_offset_minutes,
            self.collision_policy,
        )


@dataclass(frozen=True)
class DirectoryOrganizationConfig:
    """Configuration for metadata-based destination folder structures.

    ``YYYY/MM/DD`` is supported as a shorthand. Explicit fields such as
    ``{capture_datetime:%Y}/{capture_datetime:%m}`` and
    ``{tag[EXIF|Artist]}`` are also accepted. Template paths must be relative
    to ``destination_root``.
    """

    destination_root: Path
    folder_template: str = "YYYY/MM/DD"
    missing_value_policy: MissingValuePolicy = MissingValuePolicy.BLOCK
    fallback_value: str | None = None
    ambiguous_timezone_policy: AmbiguousTimezonePolicy = AmbiguousTimezonePolicy.BLOCK
    fixed_timezone_offset_minutes: int | None = None
    collision_policy: CollisionPolicy = CollisionPolicy.AUTO_SUFFIX

    def __post_init__(self) -> None:
        if not isinstance(self.destination_root, Path):
            raise ValueError("destination_root must be a pathlib.Path.")
        _validate_folder_template(self.folder_template)
        _validate_policies(
            self.missing_value_policy,
            self.fallback_value,
            self.ambiguous_timezone_policy,
            self.fixed_timezone_offset_minutes,
            self.collision_policy,
        )


def _validate_policies(
    missing_value_policy: MissingValuePolicy,
    fallback_value: str | None,
    ambiguous_timezone_policy: AmbiguousTimezonePolicy,
    fixed_timezone_offset_minutes: int | None,
    collision_policy: CollisionPolicy,
) -> None:
    if not isinstance(missing_value_policy, MissingValuePolicy):
        raise ValueError("missing_value_policy must be a MissingValuePolicy value.")
    if not isinstance(ambiguous_timezone_policy, AmbiguousTimezonePolicy):
        raise ValueError("ambiguous_timezone_policy must be an AmbiguousTimezonePolicy value.")
    if not isinstance(collision_policy, CollisionPolicy):
        raise ValueError("collision_policy must be a CollisionPolicy value.")
    if missing_value_policy is MissingValuePolicy.FALLBACK:
        if not isinstance(fallback_value, str) or not fallback_value.strip():
            raise ValueError("fallback_value is required when missing_value_policy is FALLBACK.")
    elif fallback_value is not None and not isinstance(fallback_value, str):
        raise ValueError("fallback_value must be a string or None.")
    if ambiguous_timezone_policy is AmbiguousTimezonePolicy.ASSUME_FIXED_OFFSET:
        if (
            isinstance(fixed_timezone_offset_minutes, bool)
            or not isinstance(fixed_timezone_offset_minutes, int)
            or not -14 * 60 <= fixed_timezone_offset_minutes <= 14 * 60
        ):
            raise ValueError(
                "fixed_timezone_offset_minutes must be between -840 and 840 when ASSUME_FIXED_OFFSET is selected."
            )
    elif fixed_timezone_offset_minutes is not None and (
        isinstance(fixed_timezone_offset_minutes, bool)
        or not isinstance(fixed_timezone_offset_minutes, int)
        or not -14 * 60 <= fixed_timezone_offset_minutes <= 14 * 60
    ):
        raise ValueError("fixed_timezone_offset_minutes must be a valid integer UTC offset.")


def _validate_template(template: str, *, allow_separators: bool) -> None:
    if not isinstance(template, str) or not template.strip():
        raise ValueError("The metadata template must be a non-empty string.")
    if not allow_separators and ("/" in template or "\\" in template):
        raise ValueError("A filename template must produce one filename stem, not a path.")
    try:
        parsed = list(Formatter().parse(template))
    except ValueError as error:
        raise ValueError(f"Invalid metadata template: {error}") from error
    for _, field_name, _, conversion in parsed:
        if field_name is None:
            continue
        if conversion is not None:
            raise ValueError("Template conversions such as !r are not supported.")
        if field_name not in {
            "capture_datetime", "capture_date", "capture_time", "year", "month",
            "day", "hour", "minute", "second", "source_stem", "source_name",
            "extension",
        } and not _tag_field(field_name):
            raise ValueError(f"Unsupported metadata template field: {field_name!r}.")


def _validate_folder_template(template: str) -> None:
    if not isinstance(template, str) or not template.strip():
        raise ValueError("folder_template must be a non-empty relative path template.")
    if "\\" in template:
        raise ValueError("Use forward slashes in folder templates; backslashes are rejected for path safety.")
    windows_path = PureWindowsPath(template)
    if template.startswith("/") or windows_path.is_absolute() or windows_path.drive:
        raise ValueError("folder_template must be relative to destination_root.")
    parts = template.split("/")
    if parts and parts[-1] == "":
        parts.pop()
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("folder_template contains an empty, current, or parent path segment.")
    for part in parts:
        translated = _translate_folder_token(part)
        _validate_template(translated, allow_separators=False)


def _translate_folder_token(segment: str) -> str:
    shorthand = {
        "YYYY": "{capture_datetime:%Y}",
        "MM": "{capture_datetime:%m}",
        "DD": "{capture_datetime:%d}",
        "HH": "{capture_datetime:%H}",
        "mm": "{capture_datetime:%M}",
        "ss": "{capture_datetime:%S}",
    }
    return shorthand.get(segment, segment)


def _tag_field(field_name: str) -> str | None:
    match = re.fullmatch(r"(?:tag|metadata)\[([^\]]+)\]", field_name)
    if not match:
        return None
    # A vertical bar keeps ExifTool's Group:Tag delimiter from being parsed as
    # Formatter's field/format-spec separator, e.g. {tag[EXIF|Artist]}.
    return match.group(1).replace("|", ":")


def _has_value(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


def _metadata_text(value: object) -> str:
    if isinstance(value, (list, tuple)):
        return "-".join(_metadata_text(item) for item in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value).strip()


def _parse_datetime_value(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    exif_date = re.match(r"^(\d{4}):(\d{2}):(\d{2})(.*)$", text)
    if exif_date:
        text = f"{exif_date.group(1)}-{exif_date.group(2)}-{exif_date.group(3)}{exif_date.group(4)}"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        pass
    for pattern in (
        "%Y:%m:%d %H:%M:%S",
        "%Y:%m:%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y%m%d %H%M%S",
    ):
        try:
            return datetime.strptime(value.strip(), pattern)
        except ValueError:
            continue
    return None


def _parse_offset(value: object) -> timezone | None:
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"\s*([+-])(\d{2}):?(\d{2})\s*", value)
    if not match:
        return None
    hours = int(match.group(2))
    minutes = int(match.group(3))
    if hours > 14 or minutes > 59 or (hours == 14 and minutes != 0):
        return None
    total = hours * 60 + minutes
    if match.group(1) == "-":
        total = -total
    return timezone(timedelta(minutes=total))


_CAPTURE_TIME_TAGS = (
    "EXIF:SubSecDateTimeOriginal",
    "EXIF:DateTimeOriginal",
    "ExifIFD:DateTimeOriginal",
    "Composite:SubSecDateTimeOriginal",
    "Composite:DateTimeOriginal",
    "EXIF:CreateDate",
    "ExifIFD:CreateDate",
    "QuickTime:CreateDate",
    "QuickTime:MediaCreateDate",
    "QuickTime:TrackCreateDate",
)
_CAPTURE_OFFSET_TAGS = (
    "EXIF:OffsetTimeOriginal",
    "ExifIFD:OffsetTimeOriginal",
    "EXIF:OffsetTimeDigitized",
    "ExifIFD:OffsetTimeDigitized",
    "EXIF:OffsetTime",
    "ExifIFD:OffsetTime",
)


@dataclass(frozen=True)
class _FieldValue:
    value: str | None
    reason: str = ""


def _capture_datetime(
    metadata: dict[str, object],
    config: RenameTemplateConfig | DirectoryOrganizationConfig,
) -> _FieldValue:
    raw_value: object | None = None
    raw_tag = ""
    for tag in _CAPTURE_TIME_TAGS:
        if _has_value(metadata.get(tag)):
            raw_value = metadata[tag]
            raw_tag = tag
            break
    if raw_value is None:
        return _FieldValue(None, "No supported capture date/time metadata is available.")
    parsed = _parse_datetime_value(raw_value)
    if parsed is None:
        return _FieldValue(None, f"Capture date/time value in {raw_tag} is invalid.")
    if parsed.tzinfo is not None and parsed.utcoffset() is not None:
        return _FieldValue(parsed.isoformat(), "",)

    explicit_offset: timezone | None = None
    explicit_offset_present = False
    for tag in _CAPTURE_OFFSET_TAGS:
        if _has_value(metadata.get(tag)):
            explicit_offset_present = True
            explicit_offset = _parse_offset(metadata[tag])
            if explicit_offset is None:
                return _FieldValue(None, f"Timezone offset in {tag} is invalid.")
            break
    if explicit_offset_present and explicit_offset is not None:
        parsed = parsed.replace(tzinfo=explicit_offset)
        return _FieldValue(parsed.isoformat())

    policy = config.ambiguous_timezone_policy
    if policy is AmbiguousTimezonePolicy.BLOCK:
        return _FieldValue(
            None,
            "Capture date/time has no timezone offset; choose an explicit timezone policy.",
        )
    if policy is AmbiguousTimezonePolicy.ASSUME_UTC:
        parsed = parsed.replace(tzinfo=timezone.utc)
    elif policy is AmbiguousTimezonePolicy.ASSUME_FIXED_OFFSET:
        assert config.fixed_timezone_offset_minutes is not None
        parsed = parsed.replace(
            tzinfo=timezone(timedelta(minutes=config.fixed_timezone_offset_minutes))
        )
    # USE_AS_RECORDED deliberately keeps the camera's displayed wall-clock
    # time without claiming that it is UTC or a globally unambiguous instant.
    return _FieldValue(parsed.isoformat())


def _get_field_value(
    field_name: str,
    format_spec: str,
    target: FileTarget,
    config: RenameTemplateConfig | DirectoryOrganizationConfig,
) -> _FieldValue:
    if field_name in {"capture_datetime", "capture_date", "capture_time", "year", "month", "day", "hour", "minute", "second"}:
        captured = _capture_datetime(target.metadata, config)
        if captured.value is None:
            return captured
        parsed = _parse_datetime_value(captured.value)
        if parsed is None:
            return _FieldValue(None, "Capture date/time could not be parsed after timezone handling.")
        default_formats = {
            "capture_datetime": "%Y%m%d_%H%M%S",
            "capture_date": "%Y%m%d",
            "capture_time": "%H%M%S",
            "year": "%Y",
            "month": "%m",
            "day": "%d",
            "hour": "%H",
            "minute": "%M",
            "second": "%S",
        }
        try:
            return _FieldValue(parsed.strftime(format_spec or default_formats[field_name]))
        except (ValueError, OverflowError) as error:
            return _FieldValue(None, f"Invalid date/time format specifier: {error}")

    tag = _tag_field(field_name)
    if tag is not None:
        value = target.metadata.get(tag)
        if not _has_value(value):
            return _FieldValue(None, f"Metadata field {tag!r} is missing or empty.")
        if format_spec:
            return _FieldValue(None, "Date format specs are only supported for capture date/time fields.")
        return _FieldValue(_metadata_text(value))

    if field_name == "source_stem":
        return _FieldValue(target.path.stem)
    if field_name == "source_name":
        return _FieldValue(target.path.name)
    if field_name == "extension":
        return _FieldValue(target.path.suffix.lstrip("."))
    return _FieldValue(None, f"Unsupported template field {field_name!r}.")


def _render_template(
    template: str,
    target: FileTarget,
    config: RenameTemplateConfig | DirectoryOrganizationConfig,
) -> tuple[str | None, str, bool]:
    """Return rendered value, explanation, and whether policy requested skip."""
    output: list[str] = []
    try:
        parts = Formatter().parse(template)
        for literal, field_name, format_spec, conversion in parts:
            output.append(literal)
            if field_name is None:
                continue
            if conversion is not None:
                return None, "Template conversions are not supported.", False
            field_value = _get_field_value(field_name, format_spec, target, config)
            if field_value.value is None:
                policy = config.missing_value_policy
                if policy is MissingValuePolicy.BLOCK:
                    return None, field_value.reason, False
                if policy is MissingValuePolicy.SKIP:
                    return None, f"Skipped because {field_value.reason}", True
                assert config.fallback_value is not None
                output.append(config.fallback_value)
            else:
                output.append(field_value.value)
    except (KeyError, ValueError, TypeError) as error:
        return None, f"Could not render metadata template: {error}", False
    return "".join(output), "", False


def _sanitize_component(value: str, *, max_bytes: int = 240) -> str:
    """Sanitize one Windows/macOS/Linux-compatible filename or folder segment."""
    if max_bytes < 1:
        raise ValueError("A path component must have room for at least one byte.")
    invalid = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
    result = invalid.sub("_", value).strip().rstrip(" .")
    if result.startswith("."):
        result = "_" + result.lstrip(".")
    if result in {"", ".", ".."}:
        result = "_"
    reserved = {
        "con", "prn", "aux", "nul",
        *(f"com{index}" for index in range(1, 10)),
        *(f"lpt{index}" for index in range(1, 10)),
    }
    if result.split(".", 1)[0].casefold() in reserved:
        result = f"_{result}"
    # Leave headroom below the common 255-byte component limit.
    while len(os.fsencode(result)) > max_bytes:
        result = result[:-1]
    return result or "_"


def _rename_filename(target: FileTarget, config: RenameTemplateConfig) -> tuple[str | None, str, bool]:
    rendered, reason, should_skip = _render_template(
        config.filename_template, target, config
    )
    if rendered is None:
        return None, reason, should_skip
    suffix = target.path.suffix
    suffix_bytes = len(os.fsencode(suffix))
    if suffix_bytes >= 240:
        return None, "The original file extension is too long to preserve safely.", False
    stem = _sanitize_component(rendered, max_bytes=240 - suffix_bytes)
    if suffix and stem.casefold().endswith(suffix.casefold()):
        stem = stem[: -len(suffix)].rstrip(" .") or "_"
    return f"{stem}{suffix}", "", False


def _organization_folders(
    target: FileTarget,
    config: DirectoryOrganizationConfig,
) -> tuple[tuple[str, ...] | None, str, bool]:
    segments = config.folder_template.split("/")
    if segments and segments[-1] == "":
        segments.pop()
    rendered_segments: list[str] = []
    for raw_segment in segments:
        translated = _translate_folder_token(raw_segment)
        rendered, reason, should_skip = _render_template(translated, target, config)
        if rendered is None:
            return None, reason, should_skip
        segment = _sanitize_component(rendered)
        if segment in {".", ".."}:
            return None, "A rendered folder segment is not a safe relative path.", False
        rendered_segments.append(segment)
    return tuple(rendered_segments), "", False


def _path_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path))).casefold()


def _lexists(path: Path) -> bool:
    return os.path.lexists(os.fspath(path))


def _inside_root(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except (OSError, ValueError):
        return False


def _symlink_ancestor(path: Path) -> Path | None:
    current = path.absolute()
    while current != current.parent:
        if current.is_symlink():
            return current
        current = current.parent
    return None


def _root_problem(root: Path) -> str:
    link = _symlink_ancestor(root)
    if link is not None:
        return f"Destination root has a symbolic-link component: {link}."
    if _lexists(root) and not root.is_dir():
        return "Destination root exists but is not a directory."
    return ""


def _directory_is_writable(path: Path) -> bool:
    """Check directory type, ordinary write bits, and effective access."""
    try:
        if path.is_symlink():
            return False
        info = path.stat()
    except OSError:
        return False
    has_write_bit = bool(info.st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    return stat.S_ISDIR(info.st_mode) and has_write_bit and os.access(path, os.W_OK)


def _source_problem(target: FileTarget) -> str:
    if target.path.is_symlink():
        return "Symbolic-link sources are not moved; select the actual file instead."
    try:
        info = target.path.stat()
    except OSError as error:
        return f"Source file is not available: {error}"
    if not stat.S_ISREG(info.st_mode):
        return "Only regular files can be renamed or organized."
    # Moving a read-only file is valid when its containing directory is
    # writable; FileTarget.is_writable is a metadata-write preflight flag.
    if not _directory_is_writable(target.path.parent):
        return "Source directory is not writable."
    return ""


def _nearest_existing_directory(path: Path) -> Path | None:
    candidate = path
    while not _lexists(candidate):
        if candidate.parent == candidate:
            return None
        candidate = candidate.parent
    return candidate if candidate.is_dir() else None


def _directory_problem(destination_parent: Path, root: Path) -> str:
    if not _inside_root(destination_parent, root):
        return "Destination path escapes the selected destination root."
    current = root
    try:
        relative = destination_parent.relative_to(root)
    except ValueError:
        return "Destination directory is outside the selected destination root."
    for part in relative.parts:
        current = current / part
        if _lexists(current):
            if current.is_symlink():
                return f"Destination path contains a symbolic link: {current}."
            if not current.is_dir():
                return f"Destination path component is not a directory: {current}."
    nearest = _nearest_existing_directory(destination_parent)
    if nearest is None:
        return "No existing parent directory is available for the destination."
    if not _directory_is_writable(nearest):
        return f"Destination directory is not writable: {nearest}."
    return ""


def _with_suffix(path: Path, number: int) -> Path:
    suffix = path.suffix
    stem = path.name[: -len(suffix)] if suffix else path.name
    max_stem_bytes = max(1, 240 - len(os.fsencode(suffix)))
    safe_stem = _sanitize_component(f"{stem}_{number}", max_bytes=max_stem_bytes)
    return path.with_name(f"{safe_stem}{suffix}")


def _reserve_collision_safe_destinations(
    destinations: list[tuple[FileTarget, Path, ChangeStatus, str]],
    collision_policy: CollisionPolicy,
) -> list[PlannedPathChange]:
    """Resolve selected-file and pre-existing destination collisions deterministically."""
    destinations = sorted(destinations, key=lambda entry: _path_key(entry[0].path))
    source_keys = {_path_key(target.path.resolve(strict=False)) for target, *_ in destinations}
    assigned: set[str] = set()
    planned: list[PlannedPathChange] = []

    for target, requested, initial_status, initial_note in destinations:
        if initial_status is not ChangeStatus.MODIFIED:
            planned.append(
                PlannedPathChange(target.path, requested, initial_status, initial_note)
            )
            continue

        candidate = requested
        suffix_number = 2
        collision_notes: list[str] = []
        while True:
            key = _path_key(candidate)
            same_as_source = key == _path_key(target.path.resolve(strict=False))
            occupied_by_source = key in source_keys and not same_as_source
            occupied_by_plan = key in assigned
            occupied_on_disk = _lexists(candidate) and not same_as_source
            if not (occupied_by_source or occupied_by_plan or occupied_on_disk):
                break
            collision_reason = (
                "destination matches another selected source"
                if occupied_by_source
                else "destination is already assigned to another selected file"
                if occupied_by_plan
                else "destination file already exists"
            )
            if collision_policy is CollisionPolicy.BLOCK:
                planned.append(
                    PlannedPathChange(
                        target.path,
                        candidate,
                        ChangeStatus.BLOCKED,
                        f"Collision detected: {collision_reason}; no file will be overwritten.",
                    )
                )
                candidate = None  # type: ignore[assignment]
                break
            candidate = _with_suffix(requested, suffix_number)
            suffix_number += 1
            collision_notes.append(collision_reason)
            if suffix_number > 100_000:
                planned.append(
                    PlannedPathChange(
                        target.path,
                        requested,
                        ChangeStatus.BLOCKED,
                        "Could not find a collision-free destination name.",
                    )
                )
                candidate = None  # type: ignore[assignment]
                break

        if candidate is None:
            continue
        assigned.add(_path_key(candidate))
        note = initial_note
        if collision_notes:
            note = (
                (note + " ")
                + f"Collision avoided with deterministic suffix _{suffix_number - 1}; "
                + "; ".join(dict.fromkeys(collision_notes))
                + "."
            ).strip()
        status = ChangeStatus.UNCHANGED if _path_key(candidate) == _path_key(target.path) else ChangeStatus.MODIFIED
        planned.append(PlannedPathChange(target.path, candidate, status, note))

    return planned


def _build_path_change_plan(
    targets: list[FileTarget],
    destination_builder: Callable[[FileTarget], tuple[Path | None, str, bool]],
    collision_policy: CollisionPolicy,
    *,
    operation_label: str,
    destination_root: Path | None = None,
) -> ChangePlan:
    from metalens.change_plan import build_change_plan

    base_plan = build_change_plan(targets, [])
    root = (destination_root or Path(".")).resolve(strict=False)
    root_error = _root_problem(root) if destination_root is not None else ""
    requested: list[tuple[FileTarget, Path, ChangeStatus, str]] = []
    warnings: list[str] = []

    if root_error:
        warnings.append(root_error)

    for target in targets:
        source_error = _source_problem(target)
        if source_error:
            requested.append(
                (target, target.path, ChangeStatus.BLOCKED, source_error)
            )
            continue
        if root_error:
            requested.append(
                (target, target.path, ChangeStatus.BLOCKED, root_error)
            )
            continue
        try:
            destination, note, should_skip = destination_builder(target)
        except (OSError, ValueError) as error:
            requested.append(
                (target, target.path, ChangeStatus.BLOCKED, str(error))
            )
            continue
        if destination is None:
            status = ChangeStatus.UNCHANGED if should_skip else ChangeStatus.BLOCKED
            requested.append((target, target.path, status, note))
            continue
        destination = destination.absolute()
        selected_root = target.path.parent.resolve(strict=False) if destination_root is None else root
        if not _inside_root(destination, selected_root):
            requested.append(
                (
                    target,
                    destination,
                    ChangeStatus.BLOCKED,
                    "Destination escapes the selected destination root.",
                )
            )
            continue
        directory_error = _directory_problem(destination.parent, selected_root)
        if directory_error:
            # New directory trees are allowed. The nearest existing parent is
            # checked for write access; only existing symlink/file components
            # or inaccessible parents are blocked.
            if "not a directory" in directory_error or "symbolic link" in directory_error or "outside" in directory_error or "escapes" in directory_error:
                requested.append((target, destination, ChangeStatus.BLOCKED, directory_error))
                continue
            nearest = _nearest_existing_directory(destination.parent)
            if nearest is None or not os.access(nearest, os.W_OK):
                requested.append((target, destination, ChangeStatus.BLOCKED, directory_error))
                continue
        if _path_key(destination) == _path_key(target.path):
            requested.append((target, destination, ChangeStatus.UNCHANGED, note or "The generated path is unchanged."))
        else:
            requested.append((target, destination, ChangeStatus.MODIFIED, note))

    planned_changes = _reserve_collision_safe_destinations(requested, collision_policy)
    for change in planned_changes:
        if change.status is ChangeStatus.BLOCKED:
            warnings.append(f"{change.source_path.name}: {change.note}")

    preview_lines = [f"{operation_label} — filesystem preview (no shell commands):"]
    preview_lines.extend(
        f"{change.status.value}: {change.source_path} -> {change.destination_path}"
        + (f" [{change.note}]" if change.note else "")
        for change in planned_changes
    )
    if not planned_changes:
        preview_lines.append("No files were selected.")

    return replace(
        base_plan,
        path_changes=planned_changes,
        warnings=list(dict.fromkeys([*base_plan.warnings, *warnings])),
        command_display="\n".join(preview_lines),
    )


def build_rename_plan(
    targets: list[FileTarget],
    config: RenameTemplateConfig | None = None,
) -> ChangePlan:
    """Preview all metadata-based file names while preserving source extensions."""
    effective = config or RenameTemplateConfig()
    if not isinstance(effective, RenameTemplateConfig):
        raise TypeError("config must be a RenameTemplateConfig instance.")

    def destination(target: FileTarget) -> tuple[Path | None, str, bool]:
        file_name, note, should_skip = _rename_filename(target, effective)
        if file_name is None:
            return None, note, should_skip
        return target.path.parent.resolve(strict=False) / file_name, note, False

    return _build_path_change_plan(
        targets,
        destination,
        effective.collision_policy,
        operation_label="Metadata-based rename",
    )


def build_directory_organization_plan(
    targets: list[FileTarget],
    config: DirectoryOrganizationConfig,
) -> ChangePlan:
    """Preview destination directories/full paths without moving any files."""
    if not isinstance(config, DirectoryOrganizationConfig):
        raise TypeError("config must be a DirectoryOrganizationConfig instance.")
    link = _symlink_ancestor(config.destination_root)
    if link is not None:
        raise ValueError(f"destination_root cannot contain a symbolic link: {link}.")
    root = config.destination_root.resolve(strict=False)

    def destination(target: FileTarget) -> tuple[Path | None, str, bool]:
        folders, note, should_skip = _organization_folders(target, config)
        if folders is None:
            return None, note, should_skip
        return root.joinpath(*folders, target.path.name), note, False

    return _build_path_change_plan(
        targets,
        destination,
        config.collision_policy,
        operation_label="Metadata-based directory organization",
        destination_root=root,
    )


def merge_path_changes(metadata_plan: ChangePlan, path_plan: ChangePlan) -> ChangePlan:
    """Attach a separately previewed path operation to the shared metadata plan.

    The metadata writer still runs first against original paths; call
    ``execute_path_changes`` afterwards and pass its metadata report so failed
    metadata writes are not moved away from their source location.
    """
    metadata_sources = {target.path for target in metadata_plan.targets}
    path_sources = {target.path for target in path_plan.targets}
    if metadata_sources != path_sources:
        raise ValueError("Metadata and path plans must contain the same selected source files.")
    if metadata_plan.path_changes:
        raise ValueError("The metadata plan already contains a path operation.")
    return replace(
        metadata_plan,
        path_changes=list(path_plan.path_changes),
        warnings=list(dict.fromkeys([*metadata_plan.warnings, *path_plan.warnings])),
        command_display=(
            metadata_plan.command_display
            + ("\n\n" if metadata_plan.command_display else "")
            + path_plan.command_display
        ),
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_to_exclusive_destination(source: Path, destination: Path) -> None:
    """Cross-device no-clobber move using a verified temporary copy."""
    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix=".metalens-move-", dir=destination.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(file_descriptor, "wb") as destination_stream, source.open("rb") as source_stream:
            shutil.copyfileobj(source_stream, destination_stream, length=1024 * 1024)
            destination_stream.flush()
            os.fsync(destination_stream.fileno())
        shutil.copystat(source, temporary, follow_symlinks=False)
        if temporary.stat().st_size != source.stat().st_size or _sha256(temporary) != _sha256(source):
            raise OSError("Cross-device copy verification failed; the source was retained.")

        try:
            os.link(temporary, destination, follow_symlinks=False)
        except OSError:
            # Some filesystems disallow hard links. O_EXCL still prevents
            # overwriting a destination created by another process.
            descriptor = os.open(
                destination,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                stat.S_IMODE(source.stat().st_mode),
            )
            try:
                with os.fdopen(descriptor, "wb") as output, temporary.open("rb") as input_stream:
                    shutil.copyfileobj(input_stream, output, length=1024 * 1024)
                    output.flush()
                    os.fsync(output.fileno())
                shutil.copystat(source, destination, follow_symlinks=False)
                if _sha256(destination) != _sha256(source):
                    raise OSError("Final destination verification failed; the source was retained.")
            except Exception:
                try:
                    destination.unlink()
                except OSError:
                    pass
                raise
        temporary.unlink(missing_ok=True)
        try:
            source.unlink()
        except OSError:
            try:
                destination.unlink()
            except OSError:
                raise OSError(
                    f"Destination was created at {destination}, but the original source "
                    f"could not be removed at {source}; both copies may remain."
                )
            raise
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _move_no_overwrite(source: Path, destination: Path, root: Path) -> None:
    """Move a regular file without replacing a destination, including cross-device moves."""
    if source.is_symlink():
        raise OSError("Symbolic-link sources are not moved.")
    if not source.is_file():
        raise OSError("The source is no longer a regular file.")
    if _lexists(destination):
        raise FileExistsError(f"Destination already exists: {destination}")
    if not _inside_root(destination, root):
        raise OSError("Destination escaped the approved root after preview.")

    link = _symlink_ancestor(root)
    if link is not None:
        raise OSError(f"Destination root contains a symbolic link: {link}")
    nearest_root_parent = _nearest_existing_directory(root)
    if nearest_root_parent is not None and not _directory_is_writable(nearest_root_parent):
        raise PermissionError(f"Destination parent is not writable: {nearest_root_parent}")
    root.mkdir(parents=True, exist_ok=True)
    if not _directory_is_writable(root):
        raise OSError("Destination root changed or is not a writable real directory.")
    current = root
    relative_parent = destination.parent.relative_to(root)
    for part in relative_parent.parts:
        if not _directory_is_writable(current):
            raise PermissionError(f"Destination directory is not writable: {current}")
        current = current / part
        if _lexists(current):
            if current.is_symlink():
                raise OSError(f"Destination contains a symbolic link: {current}")
            if not current.is_dir():
                raise NotADirectoryError(f"Destination component is not a directory: {current}")
        else:
            current.mkdir()

    if not _directory_is_writable(destination.parent):
        raise PermissionError(f"Destination directory is not writable: {destination.parent}")

    try:
        # Hard-link creation is atomic and fails rather than replacing an
        # existing destination. Unlinking the source completes a same-device move.
        os.link(source, destination, follow_symlinks=False)
    except OSError:
        _copy_to_exclusive_destination(source, destination)
        return

    try:
        source.unlink()
    except OSError:
        try:
            destination.unlink()
        except OSError:
            raise OSError(
                f"Destination was created at {destination}, but the original source "
                f"could not be removed at {source}; both copies may remain."
            )
        raise


def execute_path_changes(
    plan: ChangePlan,
    *,
    confirmed: bool = False,
    metadata_report: BatchExecutionReport | None = None,
    destination_root: Path | None = None,
) -> BatchExecutionReport:
    """Execute planned path changes and return the shared batch result contract.

    The caller must invoke this only after the existing confirmation step.
    For a combined metadata/path plan, pass the metadata-stage report; files
    whose metadata writes failed, were skipped, or could not be verified are
    not moved.
    """
    if not confirmed:
        raise PathOperationConfirmationRequired(
            "Rename and directory organization require the final batch confirmation."
        )
    if destination_root is not None and not isinstance(destination_root, Path):
        raise TypeError("destination_root must be a pathlib.Path or None.")
    if not isinstance(plan, ChangePlan):
        raise TypeError("plan must be a shared ChangePlan instance.")
    if not plan.path_changes:
        raise ValueError("The supplied ChangePlan contains no planned path changes.")
    if plan.operations and metadata_report is None:
        raise ValueError(
            "Run the metadata writer first and pass its report before executing path changes."
        )

    path_only_plan = replace(
        plan,
        operations=[],
        items=[],
        removal_scope=[],
        command_invocations={target.path: [] for target in plan.targets},
    )
    outcomes: dict[Path, tuple[ExecutionStatus, str, Path | None]] = {}
    mappings: list[PathMapping] = []
    invoked: set[Path] = set()
    raw_errors: list[str] = []
    metadata_outcomes = (
        {result.file_path: result for result in metadata_report.results}
        if metadata_report is not None
        else {}
    )
    blocked_metadata_paths = {
        item.file_path for item in plan.items if item.status is ChangeStatus.BLOCKED
    }

    change_by_source = {change.source_path: change for change in plan.path_changes}
    for target in plan.targets:
        change = change_by_source.get(target.path)
        if change is None:
            metadata_result = metadata_outcomes.get(target.path)
            outcomes[target.path] = (
                ExecutionStatus.SKIPPED,
                "No path-change mapping was present for this selected file.",
                metadata_result.backup_path if metadata_result is not None else None,
            )
            mappings.append(
                PathMapping(target.path, target.path, ExecutionStatus.SKIPPED, "No planned mapping.")
            )
            continue

        if metadata_report is not None:
            metadata_result = metadata_outcomes.get(target.path)
            if target.path in blocked_metadata_paths:
                reason = "At least one selected metadata operation was blocked during preview."
            elif metadata_result is None or metadata_result.status not in {
                ExecutionStatus.CHANGED,
                ExecutionStatus.UNCHANGED,
            }:
                reason = (
                    metadata_result.error_reason or metadata_result.summary
                    if metadata_result is not None
                    else "No metadata execution result was returned."
                )
            else:
                reason = ""
            if reason:
                outcomes[target.path] = (
                    ExecutionStatus.SKIPPED,
                    f"Path change skipped because the metadata stage did not complete successfully: {reason}",
                    metadata_result.backup_path if metadata_result is not None else None,
                )
                mappings.append(
                    PathMapping(target.path, target.path, ExecutionStatus.SKIPPED, reason)
                )
                continue

        if change.status is ChangeStatus.BLOCKED:
            metadata_result = metadata_outcomes.get(target.path)
            outcomes[target.path] = (
                ExecutionStatus.SKIPPED,
                f"Path change blocked during preview: {change.note}",
                metadata_result.backup_path if metadata_result is not None else None,
            )
            mappings.append(
                PathMapping(target.path, target.path, ExecutionStatus.SKIPPED, change.note)
            )
            continue
        if change.status is ChangeStatus.UNCHANGED or _path_key(change.source_path) == _path_key(change.destination_path):
            was_skipped = change.note.casefold().startswith("skipped because")
            outcome_status = ExecutionStatus.SKIPPED if was_skipped else ExecutionStatus.UNCHANGED
            detail = change.note or "The generated destination is the original path; no move was needed."
            outcomes[target.path] = (outcome_status, detail, None)
            mappings.append(PathMapping(target.path, target.path, outcome_status, change.note))
            continue

        source = change.source_path
        destination = change.destination_path
        invoked.add(target.path)
        try:
            if not source.exists() or source.is_symlink() or not source.is_file():
                raise FileNotFoundError("The original source is no longer an available regular file.")
            if _lexists(destination):
                raise FileExistsError(f"Destination appeared after preview: {destination}")
            if destination_root is None:
                # Rename plan: the destination must remain beside the source.
                root = source.parent.resolve(strict=False)
            else:
                # Keep the unresolved root so symlink checks still see a root
                # swapped to a symlink after preview. _move_no_overwrite checks
                # every root ancestor again immediately before creating paths.
                root = Path(os.path.abspath(os.fspath(destination_root)))
            if not _inside_root(destination, root):
                raise OSError("Destination is outside the approved root.")
            _move_no_overwrite(source, destination, root)
            metadata_result = metadata_outcomes.get(target.path)
            outcomes[target.path] = (
                ExecutionStatus.CHANGED,
                f"Moved successfully to {destination}.",
                metadata_result.backup_path if metadata_result is not None else None,
            )
            mappings.append(PathMapping(target.path, destination, ExecutionStatus.CHANGED))
        except OSError as error:
            detail = str(error)
            metadata_result = metadata_outcomes.get(target.path)
            outcomes[target.path] = (
                ExecutionStatus.FAILED,
                f"Path operation failed; source retained when possible: {detail}",
                metadata_result.backup_path if metadata_result is not None else None,
            )
            actual_location = (
                destination
                if "both copies may remain" in detail
                else target.path
            )
            mappings.append(
                PathMapping(target.path, actual_location, ExecutionStatus.FAILED, detail)
            )
            raw_errors.append(f"[{target.path.name}] {detail}")

    report = reconcile_results(
        plan=path_only_plan,
        per_file_outcomes=outcomes,
        invoked_files=invoked,
        invocation_count=len(invoked),
        raw_stdout="",
        raw_stderr="\n".join(raw_errors),
        path_mappings=mappings,
    )
    successful_count = sum(
        1 for mapping in mappings if mapping.status is ExecutionStatus.CHANGED
    )
    predicted_count = sum(
        1 for change in plan.path_changes if change.status is ChangeStatus.MODIFIED
    )
    output_directories = {
        mapping.destination_path.parent
        for mapping in mappings
        if mapping.status is ExecutionStatus.CHANGED
    }
    output_directory = (
        next(iter(output_directories))
        if len(output_directories) == 1
        else (
            Path(os.path.abspath(os.fspath(destination_root)))
            if destination_root is not None
            else Path(".")
        )
    )
    if destination_root is not None:
        output_directory = Path(os.path.abspath(os.fspath(destination_root)))
    return replace(
        report,
        changed_count=successful_count,
        predicted_change_files=predicted_count,
        actionable_count=predicted_count,
        eligible_count=sum(
            1 for change in plan.path_changes if change.status is not ChangeStatus.BLOCKED
        ),
        output_directory=output_directory,
        backup_note=(
            "Filesystem path operations do not create ExifTool _original backups. "
            + (
                "Backup paths created by the preceding metadata stage are retained in each file result; "
                "those backups may still contain original sensitive metadata. "
                if metadata_report is not None
                else "No metadata backup is created by a path-only operation. "
            )
            + "A successful same-device move preserves the original file data and metadata; "
            "a cross-device move is copied and SHA-256 verified before the source is removed."
        ),
        command_display=plan.command_display,
        path_mappings=mappings,
    )


def application_refresh_mapping(report: BatchExecutionReport) -> dict[Path, Path]:
    """Return source-to-final-path pairs for successful moves only."""
    return {
        mapping.source_path: mapping.destination_path
        for mapping in report.path_mappings
        if mapping.status is ExecutionStatus.CHANGED
    }
