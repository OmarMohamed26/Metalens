from __future__ import annotations

import math
import os
import re
import shlex
import stat
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from metalens.operations import (
    ChangeItem,
    ChangePlan,
    ChangeStatus,
    FileTarget,
    ManualGpsConfig,
    Operation,
    OperationType,
    ORIENTATION_LABELS,
    RemovalScopeItem,
)

EXIF_DATE_FORMAT = "%Y:%m:%d %H:%M:%S"

GPS_TAG_PREFIXES = ("GPS:", "Composite:GPS")
SERIAL_TAGS = ("EXIF:SerialNumber", "EXIF:BodySerialNumber")
GPS_WRITABLE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".tif", ".tiff", ".dng"})
ORIENTATION_WRITABLE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".tif", ".tiff", ".dng"})

IPTC_LOCATION_TAGS = (
    "IPTC:City",
    "IPTC:Country-PrimaryLocationName",
    "IPTC:Country-PrimaryLocationCode",
    "IPTC:Sub-location",
    "IPTC:Province-State",
)


def check_file_writable(path: Path) -> bool:
    """Check whether the file exists and is writable by the current user."""
    try:
        file_stat = path.stat()
    except OSError:
        return False
    if not stat.S_ISREG(file_stat.st_mode):
        return False

    # os.access() alone reports writable for a root process even when every
    # write bit is cleared. Treat that file as ineligible in the UI as well.
    has_write_bit = bool(
        file_stat.st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
    )
    return has_write_bit and os.access(path, os.W_OK)


def _get_tag_value(metadata: dict[str, Any], candidates: tuple[str, ...]) -> str:
    for key in candidates:
        val = metadata.get(key)
        if val is not None and str(val).strip() != "":
            return str(val).strip()
    return ""


def _count_matching_tags(
    metadata: dict[str, Any], prefixes: tuple[str, ...], exact: tuple[str, ...] = ()
) -> list[str]:
    matched: list[str] = []
    for k, v in metadata.items():
        if v is None or str(v).strip() == "":
            continue
        if k in exact or any(k.startswith(p) for p in prefixes):
            matched.append(k)
    return matched


def _shift_exif_timestamp(raw_value: str, hours: int, minutes: int) -> str | None:
    if not raw_value:
        return None
    try:
        dt = datetime.strptime(raw_value[:19], EXIF_DATE_FORMAT)
        shifted = dt + timedelta(hours=hours, minutes=minutes)
        return shifted.strftime(EXIF_DATE_FORMAT)
    except ValueError:
        return None


def _number_text(value: float) -> str:
    return format(float(value), ".10g")


def build_gps_exiftool_arguments(
    config: ManualGpsConfig,
    *,
    include_latitude: bool = True,
    include_longitude: bool = True,
    include_altitude: bool = True,
) -> list[str]:
    """Build reusable safe ExifTool assignments for signed decimal GPS data.

    Engineers adding another GPS source (for example GPX) should pass a
    validated ``ManualGpsConfig`` and reuse this mapping rather than inventing
    separate reference or altitude semantics.
    """
    arguments: list[str] = []
    if include_latitude:
        latitude_ref = (
            "S"
            if config.latitude < 0
            or (config.latitude == 0 and math.copysign(1, config.latitude) < 0)
            else "N"
        )
        arguments.extend(
            [
                f"-GPS:GPSLatitude={_number_text(abs(config.latitude))}",
                f"-GPS:GPSLatitudeRef={latitude_ref}",
            ]
        )
    if include_longitude:
        longitude_ref = (
            "W"
            if config.longitude < 0
            or (config.longitude == 0 and math.copysign(1, config.longitude) < 0)
            else "E"
        )
        arguments.extend(
            [
                f"-GPS:GPSLongitude={_number_text(abs(config.longitude))}",
                f"-GPS:GPSLongitudeRef={longitude_ref}",
            ]
        )
    if include_altitude and config.altitude_m is not None:
        arguments.extend(
            [
                f"-GPS:GPSAltitude={_number_text(abs(config.altitude_m))}",
                f"-GPS:GPSAltitudeRef={1 if config.altitude_m < 0 or (config.altitude_m == 0 and math.copysign(1, config.altitude_m) < 0) else 0}",
            ]
        )
    return arguments


def _format_supported(path: Path, supported: frozenset[str]) -> bool:
    return path.suffix.casefold() in supported


def _parse_coordinate(value: object) -> float | None:
    """Parse ExifTool decimal, DMS, or altitude display text to magnitude."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return abs(number) if number == number and abs(number) != float("inf") else None
    text = str(value).strip()
    if text.casefold().endswith(" m"):
        text = text[:-2].strip()
    try:
        number = float(text)
        return abs(number) if number == number and abs(number) != float("inf") else None
    except ValueError:
        pass
    match = re.search(r"(-?\d+(?:\.\d+)?)\s*deg\s*(\d+(?:\.\d+)?)?['′]?\s*(\d+(?:\.\d+)?)?", text, re.I)
    if not match:
        return None
    degrees = float(match.group(1))
    minutes = float(match.group(2) or 0)
    seconds = float(match.group(3) or 0)
    if minutes >= 60 or seconds >= 60:
        return None
    return abs(degrees) + minutes / 60 + seconds / 3600


def _current_signed_coordinate(metadata: dict[str, Any], name: str) -> float | None:
    composite = metadata.get(f"Composite:GPS{name}")
    if composite is not None:
        try:
            return float(composite)
        except (TypeError, ValueError):
            pass
    value = metadata.get(f"GPS:GPS{name}")
    reference = metadata.get(f"GPS:GPS{name}Ref")
    if value is None:
        value = metadata.get(f"Composite:GPS{name}")
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                return None
    magnitude = _parse_coordinate(value)
    if magnitude is None:
        return None
    ref = str(reference or "").strip().upper()
    if ref in {"S", "W", "SOUTH", "WEST"}:
        return -magnitude
    if ref in {"N", "E", "NORTH", "EAST"}:
        return magnitude
    return None


def _coordinate_display(value: float | None, axis: str) -> str:
    if value is None:
        return "(missing or invalid)"
    positive_ref, negative_ref = (
        ("N", "S") if axis == "latitude" else ("E", "W")
    )
    ref = negative_ref if math.copysign(1, value) < 0 else positive_ref
    return f"{abs(value):.8f}° {ref}"


def _current_orientation(metadata: dict[str, Any]) -> int | None:
    raw = metadata.get("IFD0:Orientation", metadata.get("EXIF:Orientation"))
    if raw is None:
        return None
    try:
        value = int(str(raw).strip().split()[0])
    except (TypeError, ValueError):
        # ExifTool's non-numeric display values are mapped to standard labels.
        label = str(raw).strip().casefold()
        for number, description in ORIENTATION_LABELS.items():
            if label == description.casefold():
                return number
        return None
    return value if value in ORIENTATION_LABELS else None


def build_exiftool_invocations(
    operations: list[Operation],
    targets: list[FileTarget],
    items: list[ChangeItem],
) -> dict[Path, list[list[str]]]:
    """Build the exact per-file write commands represented by the preview.

    A fill-empty copyright write uses ExifTool's ``-if`` condition in its own
    invocation. Keeping it separate prevents that condition from suppressing
    unrelated operations (for example, a date shift) on the same file.
    """
    invocations_by_file: dict[Path, list[list[str]]] = {}

    for target in targets:
        target_items = [item for item in items if item.file_path == target.path]
        actionable_items = [
            item
            for item in target_items
            if item.status in (ChangeStatus.MODIFIED, ChangeStatus.REMOVED)
        ]
        if not target.is_writable or not actionable_items:
            invocations_by_file[target.path] = []
            continue

        regular_args: list[str] = []
        conditional_copyright_args: list[str] = []

        for operation in operations:
            operation_items = [
                item for item in actionable_items if item.operation_type == operation.op_type
            ]

            if operation.op_type is OperationType.SET_COPYRIGHT and operation.copyright:
                if not any(item.tag == "EXIF:Copyright" for item in operation_items):
                    continue
                assignment = f"-EXIF:Copyright={operation.copyright.value}"
                if operation.copyright.overwrite_existing:
                    regular_args.append(assignment)
                else:
                    # ExifTool's '<=' copies a tag value from an external file;
                    # it is not a conditional literal assignment. The -if guard
                    # is scoped to this dedicated invocation only.
                    conditional_copyright_args.extend(
                        ["-if", "not $EXIF:Copyright", assignment]
                    )

            elif operation.op_type is OperationType.SHIFT_DATE and operation.shift_date:
                total_minutes = (
                    operation.shift_date.hours * 60 + operation.shift_date.minutes
                )
                if total_minutes == 0:
                    continue
                sign = "+=" if total_minutes > 0 else "-="
                hours, minutes = divmod(abs(total_minutes), 60)
                offset = f"0:0:0 {hours:02d}:{minutes:02d}:00"
                for item in operation_items:
                    if item.tag in {"EXIF:DateTimeOriginal", "EXIF:CreateDate"}:
                        regular_args.append(f"-{item.tag}{sign}{offset}")

            elif operation.op_type is OperationType.SCRUB_GPS and operation.scrub_gps:
                removed_tags = {item.tag for item in operation_items}
                if operation.scrub_gps.remove_gps and any(
                    tag.startswith(("GPS:", "Composite:GPS")) for tag in removed_tags
                ):
                    regular_args.append("-GPS:all=")

                if operation.scrub_gps.remove_camera_serial:
                    regular_args.extend(
                        f"-{tag}="
                        for tag in ("EXIF:SerialNumber", "EXIF:BodySerialNumber")
                        if tag in removed_tags
                    )

                if operation.scrub_gps.remove_iptc_location:
                    regular_args.extend(
                        f"-{tag}="
                        for tag in IPTC_LOCATION_TAGS
                        if tag in removed_tags
                    )

            elif operation.op_type is OperationType.SET_GPS and operation.manual_gps:
                changed_tags = {item.tag for item in operation_items}
                cfg = operation.manual_gps
                if changed_tags & {"GPS:GPSLatitude", "GPS:GPSLatitudeRef"}:
                    regular_args.extend(
                        build_gps_exiftool_arguments(
                            cfg, include_longitude=False, include_altitude=False
                        )
                    )
                if changed_tags & {"GPS:GPSLongitude", "GPS:GPSLongitudeRef"}:
                    regular_args.extend(
                        build_gps_exiftool_arguments(
                            cfg, include_latitude=False, include_altitude=False
                        )
                    )
                if changed_tags & {"GPS:GPSAltitude", "GPS:GPSAltitudeRef"}:
                    regular_args.extend(
                        build_gps_exiftool_arguments(
                            cfg, include_latitude=False, include_longitude=False
                        )
                    )

            elif operation.op_type is OperationType.SET_ORIENTATION and operation.orientation:
                if any(item.tag == "IFD0:Orientation" for item in operation_items):
                    regular_args.append(f"-IFD0:Orientation={operation.orientation.value}")

        commands: list[list[str]] = []
        if regular_args:
            commands.append(["exiftool", *regular_args, "--", str(target.path)])
        if conditional_copyright_args:
            commands.append(
                [
                    "exiftool",
                    *conditional_copyright_args,
                    "--",
                    str(target.path),
                ]
            )
        invocations_by_file[target.path] = commands

    return invocations_by_file


def build_removal_scope(
    targets: list[FileTarget], operations: list[Operation]
) -> list[RemovalScopeItem]:
    """Build the REMOVED vs REMAIN breakdown for Screen 3 (M2-F02 & M2-F07)."""
    scrub_ops = [
        op.scrub_gps
        for op in operations
        if op.op_type == OperationType.SCRUB_GPS and op.scrub_gps
    ]
    if not scrub_ops:
        return []

    cfg = scrub_ops[0]
    total = len(targets)

    gps_files = sum(
        1 for t in targets if _count_matching_tags(t.metadata, GPS_TAG_PREFIXES)
    )
    serial_files = sum(
        1 for t in targets if _count_matching_tags(t.metadata, (), SERIAL_TAGS)
    )
    iptc_loc_files = sum(
        1 for t in targets if _count_matching_tags(t.metadata, (), IPTC_LOCATION_TAGS)
    )
    xmp_files = sum(1 for t in targets if _count_matching_tags(t.metadata, ("XMP:",)))
    icc_files = sum(
        1 for t in targets if _count_matching_tags(t.metadata, ("ICC_Profile:",))
    )

    scope: list[RemovalScopeItem] = [
        RemovalScopeItem(
            group_label="GPS group (position, altitude, timestamp, datum)",
            present_in_count=gps_files,
            total_files=total,
            action="REMOVE" if cfg.remove_gps else "KEEP",
        ),
        RemovalScopeItem(
            group_label="Camera serial numbers (EXIF:SerialNumber, BodySerialNumber)",
            present_in_count=serial_files,
            total_files=total,
            action="REMOVE" if cfg.remove_camera_serial else "KEEP",
            warning="Remains in files unless ticked in Configure."
            if (not cfg.remove_camera_serial and serial_files > 0)
            else "",
        ),
        RemovalScopeItem(
            group_label="IPTC location text (City, Country, Sub-location, State)",
            present_in_count=iptc_loc_files,
            total_files=total,
            action="REMOVE" if cfg.remove_iptc_location else "KEEP",
            warning="IPTC location text stays in files unless ticked in Configure."
            if (not cfg.remove_iptc_location and iptc_loc_files > 0)
            else "",
        ),
        RemovalScopeItem(
            group_label="XMP metadata (Creator, Rights, keywords)",
            present_in_count=xmp_files,
            total_files=total,
            action="KEEP",
        ),
        RemovalScopeItem(
            group_label="ICC_Profile & image pixel data",
            present_in_count=icc_files or total,
            total_files=total,
            action="KEEP",
        ),
    ]
    return scope


def build_change_plan(
    targets: list[FileTarget], operations: list[Operation]
) -> ChangePlan:
    """Generate a per-file change plan before running ExifTool."""
    items: list[ChangeItem] = []
    warnings: list[str] = []

    read_only_names = [t.path.name for t in targets if not t.is_writable]
    if read_only_names:
        warnings.append(
            f"{len(read_only_names)} file(s) are read-only and blocked from modification: {', '.join(read_only_names)}."
        )

    for op in operations:
        if op.op_type == OperationType.SET_COPYRIGHT and op.copyright:
            proposed = op.copyright.value
            for t in targets:
                current = _get_tag_value(t.metadata, ("EXIF:Copyright", "Copyright"))
                disp_current = current if current else "(empty)"

                if not t.is_writable:
                    status = ChangeStatus.BLOCKED
                    disp_proposed = disp_current
                    note = "Read-only file: will be skipped or fail write."
                elif current == proposed:
                    status = ChangeStatus.UNCHANGED
                    disp_proposed = proposed
                    note = "Already matches proposed copyright."
                elif current and not op.copyright.overwrite_existing:
                    status = ChangeStatus.UNCHANGED
                    disp_proposed = current
                    note = "Existing value preserved ('Only fill empty fields')."
                else:
                    status = ChangeStatus.MODIFIED
                    disp_proposed = proposed
                    note = (
                        "Replaces existing copyright."
                        if current
                        else "Adds copyright to empty tag."
                    )

                items.append(
                    ChangeItem(
                        file_path=t.path,
                        file_name=t.path.name,
                        operation_type=op.op_type,
                        tag="EXIF:Copyright",
                        current_value=disp_current,
                        proposed_value=disp_proposed,
                        status=status,
                        is_writable=t.is_writable,
                        note=note,
                    )
                )

        elif op.op_type == OperationType.SCRUB_GPS and op.scrub_gps:
            for t in targets:
                gps_tags = _count_matching_tags(t.metadata, GPS_TAG_PREFIXES)
                # M2-F08: Accurate per-file GPS tag presence & count
                if not gps_tags:
                    items.append(
                        ChangeItem(
                            file_path=t.path,
                            file_name=t.path.name,
                            operation_type=op.op_type,
                            tag="GPS group (No GPS tags)",
                            current_value="(none)",
                            proposed_value="(none)",
                            status=(
                                ChangeStatus.UNCHANGED
                                if t.is_writable
                                else ChangeStatus.BLOCKED
                            ),
                            is_writable=t.is_writable,
                            note="No GPS tags present in file.",
                        )
                    )
                else:
                    for tag in gps_tags:
                        current = str(t.metadata[tag])
                        if not t.is_writable:
                            status = ChangeStatus.BLOCKED
                            proposed = current
                            note = "Read-only file: GPS cannot be removed."
                        elif op.scrub_gps.remove_gps:
                            status = ChangeStatus.REMOVED
                            proposed = "(removed)"
                            note = "This GPS metadata field will be removed."
                        else:
                            status = ChangeStatus.UNCHANGED
                            proposed = current
                            note = "GPS removal unchecked."
                        items.append(
                            ChangeItem(
                                file_path=t.path,
                                file_name=t.path.name,
                                operation_type=op.op_type,
                                tag=tag,
                                current_value=current,
                                proposed_value=proposed,
                                status=status,
                                is_writable=t.is_writable,
                                note=note,
                            )
                        )

                selected_removal_groups = []
                if op.scrub_gps.remove_camera_serial:
                    selected_removal_groups.append(
                        (
                            SERIAL_TAGS,
                            "Camera serial numbers",
                        )
                    )
                if op.scrub_gps.remove_iptc_location:
                    selected_removal_groups.append(
                        (
                            IPTC_LOCATION_TAGS,
                            "IPTC location text",
                        )
                    )
                for tag_names, group_label in selected_removal_groups:
                    present = [
                        (tag, str(t.metadata[tag]))
                        for tag in tag_names
                        if tag in t.metadata
                        and t.metadata[tag] is not None
                        and str(t.metadata[tag]).strip()
                    ]
                    if not present:
                        items.append(
                            ChangeItem(
                                file_path=t.path,
                                file_name=t.path.name,
                                operation_type=op.op_type,
                                tag=f"{group_label} (No tags)",
                                current_value="(none)",
                                proposed_value="(none)",
                                status=(
                                    ChangeStatus.UNCHANGED
                                    if t.is_writable
                                    else ChangeStatus.BLOCKED
                                ),
                                is_writable=t.is_writable,
                                note=f"No {group_label.lower()} tags present.",
                            )
                        )
                        continue
                    for tag, current in present:
                        blocked = not t.is_writable
                        items.append(
                            ChangeItem(
                                file_path=t.path,
                                file_name=t.path.name,
                                operation_type=op.op_type,
                                tag=tag,
                                current_value=current,
                                proposed_value=current if blocked else "(removed)",
                                status=(
                                    ChangeStatus.BLOCKED
                                    if blocked
                                    else ChangeStatus.REMOVED
                                ),
                                is_writable=t.is_writable,
                                note=(
                                    f"Read-only file: {group_label.lower()} cannot be removed."
                                    if blocked
                                    else f"This {group_label.lower()} field will be removed."
                                ),
                            )
                        )

        elif op.op_type == OperationType.SHIFT_DATE and op.shift_date:
            date_tags = ["EXIF:DateTimeOriginal"]
            if op.shift_date.include_create_date:
                date_tags.append("EXIF:CreateDate")

            for tag in date_tags:
                for t in targets:
                    current = _get_tag_value(t.metadata, (tag,))
                    if not current:
                        items.append(
                            ChangeItem(
                                file_path=t.path,
                                file_name=t.path.name,
                                operation_type=op.op_type,
                                tag=tag,
                                current_value="(none)",
                                proposed_value="(none)",
                                status=ChangeStatus.UNCHANGED
                                if t.is_writable
                                else ChangeStatus.BLOCKED,
                                is_writable=t.is_writable,
                                note="Tag not present in file.",
                            )
                        )
                        continue

                    shifted = _shift_exif_timestamp(
                        current, op.shift_date.hours, op.shift_date.minutes
                    )
                    if not t.is_writable:
                        status = ChangeStatus.BLOCKED
                        disp_proposed = current
                        note = "Read-only file: timestamp cannot be shifted."
                    elif shifted is None:
                        status = ChangeStatus.BLOCKED
                        disp_proposed = current
                        note = "Unrecognized date format in file."
                    elif shifted == current:
                        status = ChangeStatus.UNCHANGED
                        disp_proposed = current
                        note = "Zero time offset configured."
                    else:
                        status = ChangeStatus.MODIFIED
                        disp_proposed = shifted
                        note = f"Shifted by {op.shift_date.hours:+d}h {op.shift_date.minutes:+d}m."

                    items.append(
                        ChangeItem(
                            file_path=t.path,
                            file_name=t.path.name,
                            operation_type=op.op_type,
                            tag=tag,
                            current_value=current,
                            proposed_value=disp_proposed,
                            status=status,
                            is_writable=t.is_writable,
                            note=note,
                        )
                    )

        elif op.op_type == OperationType.SET_GPS and op.manual_gps:
            cfg = op.manual_gps
            gps_assignments = {
                argument.split("=", 1)[0][1:]: argument.split("=", 1)[1]
                for argument in build_gps_exiftool_arguments(cfg)
            }
            latitude_ref = gps_assignments["GPS:GPSLatitudeRef"]
            longitude_ref = gps_assignments["GPS:GPSLongitudeRef"]
            for target in targets:
                supported = _format_supported(target.path, GPS_WRITABLE_EXTENSIONS)
                blocked_note = (
                    f"GPS writing is not enabled for {target.path.suffix or 'extensionless'} files; supported formats: JPEG, TIFF, DNG."
                )
                current_lat = _current_signed_coordinate(target.metadata, "Latitude")
                current_lon = _current_signed_coordinate(target.metadata, "Longitude")
                fields = [
                    ("GPS:GPSLatitude", _coordinate_display(current_lat, "latitude"), _number_text(abs(cfg.latitude)), current_lat is not None and abs(current_lat - cfg.latitude) < 2e-6, "Latitude magnitude; reference is stored separately."),
                    ("GPS:GPSLatitudeRef", str(target.metadata.get("GPS:GPSLatitudeRef", "(missing)")), latitude_ref, str(target.metadata.get("GPS:GPSLatitudeRef", "")).strip().upper() == latitude_ref, "N/S reference derived from the sign of latitude."),
                    ("GPS:GPSLongitude", _coordinate_display(current_lon, "longitude"), _number_text(abs(cfg.longitude)), current_lon is not None and abs(current_lon - cfg.longitude) < 2e-6, "Longitude magnitude; reference is stored separately."),
                    ("GPS:GPSLongitudeRef", str(target.metadata.get("GPS:GPSLongitudeRef", "(missing)")), longitude_ref, str(target.metadata.get("GPS:GPSLongitudeRef", "")).strip().upper() == longitude_ref, "E/W reference derived from the sign of longitude."),
                ]
                if cfg.altitude_m is not None:
                    alt_ref = 1 if cfg.altitude_m < 0 or (cfg.altitude_m == 0 and math.copysign(1, cfg.altitude_m) < 0) else 0
                    current_alt = target.metadata.get("GPS:GPSAltitude")
                    current_alt_ref = target.metadata.get("GPS:GPSAltitudeRef")
                    fields.extend(
                        [
                            ("GPS:GPSAltitude", str(current_alt) if current_alt is not None else "(missing)", _number_text(abs(cfg.altitude_m)), current_alt is not None and _parse_coordinate(current_alt) is not None and abs(_parse_coordinate(current_alt) - abs(cfg.altitude_m)) < 1e-3, "Altitude magnitude in meters."),
                            ("GPS:GPSAltitudeRef", str(current_alt_ref) if current_alt_ref is not None else "(missing)", str(alt_ref), str(current_alt_ref).strip() == str(alt_ref) if current_alt_ref is not None else False, "0 = above sea level; 1 = below sea level."),
                        ]
                    )
                for tag, current, proposed, unchanged, detail in fields:
                    if not target.is_writable or not supported:
                        status = ChangeStatus.BLOCKED
                        note = "Read-only file: GPS cannot be changed." if not target.is_writable else blocked_note
                        shown_proposed = current
                    elif unchanged:
                        status = ChangeStatus.UNCHANGED
                        note = "Already matches the proposed GPS value. " + detail
                        shown_proposed = proposed
                    else:
                        status = ChangeStatus.MODIFIED
                        note = detail
                        shown_proposed = proposed
                    items.append(
                        ChangeItem(
                            file_path=target.path, file_name=target.path.name,
                            operation_type=op.op_type, tag=tag,
                            current_value=current, proposed_value=shown_proposed,
                            status=status, is_writable=target.is_writable, note=note,
                        )
                    )

        elif op.op_type == OperationType.SET_ORIENTATION and op.orientation:
            proposed = op.orientation.value
            for target in targets:
                raw_current = target.metadata.get("IFD0:Orientation", target.metadata.get("EXIF:Orientation"))
                current = str(raw_current) if raw_current is not None else "(missing)"
                current_number = _current_orientation(target.metadata)
                supported = _format_supported(target.path, ORIENTATION_WRITABLE_EXTENSIONS)
                if not target.is_writable:
                    status = ChangeStatus.BLOCKED
                    shown_proposed = current
                    note = "Read-only file: Orientation cannot be changed."
                elif not supported:
                    status = ChangeStatus.BLOCKED
                    shown_proposed = current
                    note = f"EXIF Orientation writing is not enabled for {target.path.suffix or 'extensionless'} files; supported formats: JPEG, TIFF, DNG."
                elif current_number == proposed:
                    status = ChangeStatus.UNCHANGED
                    shown_proposed = str(proposed)
                    note = f"Already set to {ORIENTATION_LABELS[proposed]}. Metadata only; pixels are not rotated or re-encoded."
                else:
                    status = ChangeStatus.MODIFIED
                    shown_proposed = str(proposed)
                    note = f"{ORIENTATION_LABELS[proposed]}. Metadata only; pixels are not rotated or re-encoded."
                items.append(
                    ChangeItem(
                        file_path=target.path, file_name=target.path.name,
                        operation_type=op.op_type, tag="IFD0:Orientation",
                        current_value=current, proposed_value=shown_proposed,
                        status=status, is_writable=target.is_writable, note=note,
                    )
                )

    removal_scope = build_removal_scope(targets, operations)
    for scope_item in removal_scope:
        if scope_item.warning:
            warnings.append(scope_item.warning)

    command_invocations = build_exiftool_invocations(operations, targets, items)
    command_lines = []
    for target in targets:
        commands = command_invocations[target.path]
        if commands:
            rendered = "  |  ".join(shlex.join(command) for command in commands)
            command_lines.append(f"{target.path.name}: {rendered}")
    cmd_display = "\n".join(command_lines) or "No ExifTool write invocation is required."

    return ChangePlan(
        targets=targets,
        operations=operations,
        items=items,
        removal_scope=removal_scope,
        command_invocations=command_invocations,
        command_display=cmd_display,
        warnings=warnings,
    )
