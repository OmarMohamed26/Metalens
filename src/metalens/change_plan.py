from __future__ import annotations

import os
import shlex
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from metalens.operations import (
    ChangeItem,
    ChangePlan,
    ChangeStatus,
    FileTarget,
    Operation,
    OperationType,
    RemovalScopeItem,
)

EXIF_DATE_FORMAT = "%Y:%m:%d %H:%M:%S"

GPS_TAG_PREFIXES = ("GPS:", "Composite:GPS")
SERIAL_TAGS = ("EXIF:SerialNumber", "EXIF:BodySerialNumber")
IPTC_LOCATION_TAGS = (
    "IPTC:City",
    "IPTC:Country-PrimaryLocationName",
    "IPTC:Country-PrimaryLocationCode",
    "IPTC:Sub-location",
    "IPTC:Province-State",
)


def check_file_writable(path: Path) -> bool:
    """Check whether the file exists and is writable by the current user."""
    if not path.exists() or not path.is_file():
        return False
    return os.access(path, os.W_OK)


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


def build_exiftool_args(
    operations: list[Operation], targets: list[FileTarget]
) -> list[str]:
    """Construct exact ExifTool CLI arguments without executing them."""
    args: list[str] = ["exiftool"]

    for op in operations:
        if op.op_type == OperationType.SET_COPYRIGHT and op.copyright:
            val = op.copyright.value
            if op.copyright.overwrite_existing:
                args.append(f"-EXIF:Copyright={val}")
            else:
                # Only set if tag does not already exist
                args.append(f"-EXIF:Copyright<={val}")

        elif op.op_type == OperationType.SCRUB_GPS and op.scrub_gps:
            if op.scrub_gps.remove_gps:
                args.append("-GPS:all=")
            if op.scrub_gps.remove_camera_serial:
                args.extend(["-EXIF:SerialNumber=", "-EXIF:BodySerialNumber="])
            if op.scrub_gps.remove_iptc_location:
                args.extend(
                    [
                        "-IPTC:City=",
                        "-IPTC:Country-PrimaryLocationName=",
                        "-IPTC:Country-PrimaryLocationCode=",
                        "-IPTC:Sub-location=",
                        "-IPTC:Province-State=",
                    ]
                )

        elif op.op_type == OperationType.SHIFT_DATE and op.shift_date:
            total_minutes = op.shift_date.hours * 60 + op.shift_date.minutes
            sign = "+=" if total_minutes >= 0 else "-="
            abs_mins = abs(total_minutes)
            h, m = divmod(abs_mins, 60)
            offset_str = f"0:0:0 {h:02d}:{m:02d}:00"
            args.append(f"-EXIF:DateTimeOriginal{sign}{offset_str}")
            if op.shift_date.include_create_date:
                args.append(f"-EXIF:CreateDate{sign}{offset_str}")

    for target in targets:
        args.append(str(target.path))

    return args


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

    removal_scope = build_removal_scope(targets, operations)
    for scope_item in removal_scope:
        if scope_item.warning:
            warnings.append(scope_item.warning)

    cmd_args = build_exiftool_args(operations, targets)
    cmd_display = " ".join(shlex.quote(arg) for arg in cmd_args)

    return ChangePlan(
        targets=targets,
        operations=operations,
        items=items,
        removal_scope=removal_scope,
        command_args=cmd_args,
        command_display=cmd_display,
        warnings=warnings,
    )
