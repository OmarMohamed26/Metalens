from __future__ import annotations

import math
import os
import re
import shlex
import stat
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from metalens.gpx import (
    GpxError,
    GpxMatchError,
    match_gpx_timestamp,
    parse_capture_timestamp,
    parse_gpx_file,
)
from metalens.icc_profiles import (
    ICC_WRITABLE_EXTENSIONS,
    IccProfileError,
    infer_color_space,
    load_icc_profile_file,
    profile_color_space_from_metadata,
)
from metalens.operations import (
    ChangeItem,
    ChangePlan,
    ChangeStatus,
    FileTarget,
    GpxGeotagConfig,
    ICCProfileConfig,
    ICCProfileSourceKind,
    ManualGpsConfig,
    Operation,
    OperationType,
    ORIENTATION_LABELS,
    SAFE_REMOVAL_GROUPS,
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

CAMERA_DEVICE_SERIAL_TAGS = (
    "EXIF:SerialNumber",
    "EXIF:BodySerialNumber",
    "EXIF:CameraSerialNumber",
    "EXIF:LensSerialNumber",
    "EXIF:InternalSerialNumber",
    "XMP-aux:SerialNumber",
    "XMP-aux:LensSerialNumber",
    "XMP-exifEX:SerialNumber",
)

XMP_LOCATION_TAGS = (
    "XMP-iptcCore:Location",
    "XMP-iptcCore:CountryCode",
    "XMP-iptcCore:CountryName",
    "XMP-photoshop:City",
    "XMP-photoshop:State",
    "XMP-photoshop:Country",
    "XMP-exif:GPSLatitude",
    "XMP-exif:GPSLongitude",
    "XMP-exif:GPSAltitude",
    "XMP-exif:GPSDateTime",
    "XMP-exif:GPSAreaInformation",
    "XMP-exif:GPSDestLatitude",
    "XMP-exif:GPSDestLongitude",
    "XMP-exif:GPSDestBearing",
    "XMP-exif:GPSDestDistance",
)
XMP_LOCATION_PREFIXES = (
    "XMP-iptcExt:LocationShown",
    "XMP-iptcExt:LocationCreated",
)

SELECTIVE_REMOVAL_EXTENSIONS = frozenset(
    {".jpg", ".jpeg", ".tif", ".tiff", ".png", ".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".rw2", ".orf"}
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
                        f"-{tag}=" for tag in CAMERA_DEVICE_SERIAL_TAGS if tag in removed_tags
                    )

                if operation.scrub_gps.remove_iptc_location:
                    regular_args.extend(
                        f"-{tag}=" for tag in IPTC_LOCATION_TAGS if tag in removed_tags
                    )

                if operation.scrub_gps.remove_xmp_location:
                    regular_args.extend(
                        f"-{tag}="
                        for tag in removed_tags
                        if tag in XMP_LOCATION_TAGS
                        or any(tag.startswith(prefix) for prefix in XMP_LOCATION_PREFIXES)
                    )

                regular_args.extend(
                    f"-{tag}=" for tag in operation.scrub_gps.sensitive_tags if tag in removed_tags
                )
                regular_args.extend(
                    f"-{group}:all="
                    for group in operation.scrub_gps.metadata_groups
                    if any(_group_matches_tag(group, tag) for tag in removed_tags)
                )
                if operation.scrub_gps.remove_icc_profile and "ICC_Profile" in removed_tags:
                    regular_args.append("-ICC_Profile=")

            elif operation.op_type is OperationType.GEOTAG_GPX and operation.gpx_geotag:
                # A file may be actionable for another operation while its GPX
                # match is blocked. Never let that unrelated write trigger an
                # unmatched or unsupported geotag operation.
                if not any(item.tag.startswith("GPS:") for item in operation_items):
                    continue
                timestamp, _ = parse_capture_timestamp(target.metadata)
                if timestamp is None:
                    continue
                timestamp_text = timestamp.strftime("%Y:%m:%d %H:%M:%S")
                if timestamp.microsecond:
                    timestamp_text += f".{timestamp.microsecond:06d}".rstrip("0")
                timestamp_text += "+00:00"
                regular_args.append(f"-geotag={operation.gpx_geotag.gpx_path.resolve(strict=False)}")
                # Keep ExifTool's default 1800-second interpolation window, but
                # disable its default 1800-second edge extrapolation: preview
                # eligibility never approves an extrapolated position.
                regular_args.extend([
                    "-api", "GeoMaxIntSecs=1800",
                    "-api", "GeoMaxExtSecs=0",
                ])
                if operation.gpx_geotag.time_offset_seconds:
                    offset_text = format(float(operation.gpx_geotag.time_offset_seconds), "+.6g")
                    regular_args.append(f"-geosync={offset_text}")
                # Restrict geotagging to EXIF so pre-existing XMP GPS values are
                # not silently updated outside this operation's preview scope.
                regular_args.append(f"-EXIF:Geotime={timestamp_text}")

            elif operation.op_type is OperationType.SET_ICC_PROFILE and operation.icc_profile:
                if not any(
                    item.tag == "ICC_Profile" and item.status is ChangeStatus.MODIFIED
                    for item in operation_items
                ):
                    continue
                config = operation.icc_profile
                if config.source_kind is ICCProfileSourceKind.IMPORT_FILE:
                    regular_args.append(
                        f"-ICC_Profile<={config.source_path.resolve(strict=False)}"
                    )
                else:
                    regular_args.extend(
                        ["-tagsFromFile", str(config.source_path.resolve(strict=False)), "-ICC_Profile"]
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

        regular_args = list(dict.fromkeys(regular_args))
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


def _metadata_has_icc(metadata: dict[str, Any]) -> bool | None:
    """Return True/False when ICC presence was inspected, else None.

    An explicit ``ICC_Profile: None`` sentinel may be added by the integration
    layer after binary profile inspection to distinguish a known-absent profile
    from a metadata snapshot that simply did not request ICC data.
    """
    keys = [
        key for key in metadata
        if key == "ICC_Profile" or key.startswith(("ICC_Profile:", "ICC-header:"))
    ]
    if not keys:
        # The ordinary metadata query does not include the binary ICC block
        # unless it was explicitly requested. Absence is therefore unknown.
        return None
    return any(
        metadata[key] is not None and str(metadata[key]).strip()
        for key in keys
    )


def _xmp_location_tags(metadata: dict[str, Any]) -> list[str]:
    selected = set(XMP_LOCATION_TAGS)
    return sorted(
        key
        for key, value in metadata.items()
        if value is not None
        and str(value).strip()
        and (
            key in selected
            or any(key.startswith(prefix) for prefix in XMP_LOCATION_PREFIXES)
        )
    )


def _group_matches_tag(group: str, tag: str) -> bool:
    tag_group = tag.partition(":")[0]
    if group == "XMP":
        return tag_group == "XMP" or tag_group.startswith("XMP-")
    return tag_group.casefold() == group.casefold()


def _selected_sensitive_group_tags(metadata: dict[str, Any], groups: tuple[str, ...]) -> list[str]:
    return sorted(
        key
        for key, value in metadata.items()
        if value is not None
        and str(value).strip()
        and any(_group_matches_tag(group, key) for group in groups)
        and key.partition(":")[0].casefold() not in {"icc_profile", "icc-header", "makernotes"}
    )


def _present_tags(metadata: dict[str, Any], candidates: tuple[str, ...]) -> list[str]:
    return [
        tag for tag in candidates
        if tag in metadata and metadata[tag] is not None and str(metadata[tag]).strip()
    ]


def _scope_row(
    label: str,
    targets: list[FileTarget],
    tag_selector,
    selected: bool,
    *,
    keep_warning: str = "",
) -> RemovalScopeItem:
    present_count = sum(1 for target in targets if tag_selector(target.metadata))
    return RemovalScopeItem(
        group_label=label,
        present_in_count=present_count,
        total_files=len(targets),
        action="REMOVE" if selected else "KEEP",
        warning=keep_warning if not selected and present_count else "",
    )


def build_removal_scope(
    targets: list[FileTarget], operations: list[Operation]
) -> list[RemovalScopeItem]:
    """Summarize the six independently selectable privacy scopes plus ICC."""
    scrub_ops = [
        op.scrub_gps
        for op in operations
        if op.op_type == OperationType.SCRUB_GPS and op.scrub_gps
    ]
    if not scrub_ops:
        return []
    cfg = scrub_ops[0]
    selected_groups = cfg.metadata_groups
    return [
        _scope_row(
            "GPS metadata (position, altitude, timestamp, datum)",
            targets,
            lambda metadata: _count_matching_tags(metadata, GPS_TAG_PREFIXES),
            cfg.remove_gps,
            keep_warning="GPS metadata remains unless its scope is selected.",
        ),
        _scope_row(
            "Camera/device identifiers (camera and lens serial numbers)",
            targets,
            lambda metadata: _present_tags(metadata, CAMERA_DEVICE_SERIAL_TAGS),
            cfg.remove_camera_serial,
            keep_warning="Camera/device serial identifiers remain unless selected.",
        ),
        _scope_row(
            "IPTC location information",
            targets,
            lambda metadata: _present_tags(metadata, IPTC_LOCATION_TAGS),
            cfg.remove_iptc_location,
            keep_warning="IPTC location text remains unless selected.",
        ),
        _scope_row(
            "XMP location information",
            targets,
            _xmp_location_tags,
            cfg.remove_xmp_location,
            keep_warning="XMP location fields remain unless selected.",
        ),
        _scope_row(
            "Other explicitly selected sensitive tags",
            targets,
            lambda metadata: _present_tags(metadata, cfg.sensitive_tags),
            bool(cfg.sensitive_tags),
            keep_warning="Only explicitly named sensitive tags are considered; all others remain.",
        ),
        _scope_row(
            "Selected metadata groups: " + (", ".join(selected_groups) if selected_groups else "none"),
            targets,
            lambda metadata: _selected_sensitive_group_tags(metadata, selected_groups),
            bool(selected_groups),
            keep_warning="Unselected metadata groups remain.",
        ),
        _scope_row(
            "ICC color profile",
            targets,
            lambda metadata: _metadata_has_icc(metadata) is True,
            cfg.remove_icc_profile,
            keep_warning="ICC profiles are preserved by default.",
        ),
    ]


def build_change_plan(
    targets: list[FileTarget], operations: list[Operation]
) -> ChangePlan:
    """Generate a per-file change plan before running ExifTool."""
    removes_icc = any(
        operation.op_type is OperationType.SCRUB_GPS
        and operation.scrub_gps is not None
        and operation.scrub_gps.remove_icc_profile
        for operation in operations
    )
    replaces_icc = any(
        operation.op_type is OperationType.SET_ICC_PROFILE
        and operation.icc_profile is not None
        for operation in operations
    )
    if removes_icc and replaces_icc:
        raise ValueError(
            "An ICC profile cannot be removed and imported/replaced in the same operation plan."
        )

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
                        elif op.scrub_gps.remove_gps and _format_supported(
                            t.path, SELECTIVE_REMOVAL_EXTENSIONS
                        ):
                            status = ChangeStatus.REMOVED
                            proposed = "(removed)"
                            note = "This GPS metadata field will be removed."
                        elif op.scrub_gps.remove_gps:
                            status = ChangeStatus.BLOCKED
                            proposed = current
                            note = "This file format is not enabled for selective GPS removal."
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

                reported_tags = set(gps_tags)
                privacy_scopes = (
                    (
                        CAMERA_DEVICE_SERIAL_TAGS,
                        "Camera/device serial identifiers",
                        op.scrub_gps.remove_camera_serial,
                    ),
                    (
                        IPTC_LOCATION_TAGS,
                        "IPTC location information",
                        op.scrub_gps.remove_iptc_location,
                    ),
                    (
                        tuple(XMP_LOCATION_TAGS),
                        "XMP location information",
                        op.scrub_gps.remove_xmp_location,
                    ),
                )
                for tag_names, group_label, selected in privacy_scopes:
                    present = [
                        (tag, str(t.metadata[tag]))
                        for tag in tag_names
                        if tag in t.metadata
                        and t.metadata[tag] is not None
                        and str(t.metadata[tag]).strip()
                    ]
                    if group_label == "XMP location information":
                        present.extend(
                            (tag, str(t.metadata[tag]))
                            for tag in _xmp_location_tags(t.metadata)
                            if tag not in {existing[0] for existing in present}
                        )
                    if not present:
                        if selected:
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
                                        if t.is_writable else ChangeStatus.BLOCKED
                                    ),
                                    is_writable=t.is_writable,
                                    note=(
                                        f"No {group_label.lower()} tags are visible in this file."
                                        if t.is_writable else
                                        "Read-only file; no metadata changes can be applied."
                                    ),
                                )
                            )
                        continue
                    for tag, current in present:
                        reported_tags.add(tag)
                        selected_by_group = any(
                            _group_matches_tag(group, tag)
                            for group in op.scrub_gps.metadata_groups
                        )
                        selected_by_exact_tag = tag in op.scrub_gps.sensitive_tags
                        selected_for_tag = (
                            selected or selected_by_group or selected_by_exact_tag
                        )
                        blocked = selected_for_tag and (
                            not t.is_writable
                            or not _format_supported(t.path, SELECTIVE_REMOVAL_EXTENSIONS)
                        )
                        status = (
                            ChangeStatus.BLOCKED if blocked or not t.is_writable else
                            ChangeStatus.REMOVED if selected_for_tag else ChangeStatus.UNCHANGED
                        )
                        proposed = current if not selected_for_tag or blocked else "(removed)"
                        if blocked or not t.is_writable:
                            note = (
                                "The file is read-only or this format is not enabled for "
                                "selective metadata removal."
                                if selected_for_tag else
                                "Read-only file; this metadata remains unchanged."
                            )
                        elif selected_for_tag:
                            note = f"This {group_label.lower()} field will be removed by a selected scope."
                        else:
                            note = f"This {group_label.lower()} field remains; its scope is not selected."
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

                for tag in op.scrub_gps.sensitive_tags:
                    if tag in reported_tags:
                        continue
                    current_value = t.metadata.get(tag)
                    present = current_value is not None and str(current_value).strip()
                    if not present:
                        items.append(
                            ChangeItem(
                                file_path=t.path,
                                file_name=t.path.name,
                                operation_type=op.op_type,
                                tag=tag,
                                current_value="(not present)",
                                proposed_value="(not present)",
                                status=(
                                    ChangeStatus.UNCHANGED
                                    if t.is_writable else ChangeStatus.BLOCKED
                                ),
                                is_writable=t.is_writable,
                                note=(
                                    "Selected sensitive tag is not present in this file."
                                    if t.is_writable else
                                    "Read-only file; no metadata changes can be applied."
                                ),
                            )
                        )
                    else:
                        reported_tags.add(tag)
                        blocked = not t.is_writable or not _format_supported(
                            t.path, SELECTIVE_REMOVAL_EXTENSIONS
                        )
                        items.append(
                            ChangeItem(
                                file_path=t.path,
                                file_name=t.path.name,
                                operation_type=op.op_type,
                                tag=tag,
                                current_value=str(current_value),
                                proposed_value=str(current_value) if blocked else "(removed)",
                                status=ChangeStatus.BLOCKED if blocked else ChangeStatus.REMOVED,
                                is_writable=t.is_writable,
                                note=(
                                    "Unsupported format or read-only file."
                                    if blocked else "Selected sensitive tag will be removed."
                                ),
                            )
                        )

                for group in sorted(SAFE_REMOVAL_GROUPS):
                    group_selected = group in op.scrub_gps.metadata_groups
                    group_tags = _selected_sensitive_group_tags(t.metadata, (group,))
                    visible_group_tags = [tag for tag in group_tags if tag not in reported_tags]
                    if not visible_group_tags:
                        if group_selected and not group_tags:
                            items.append(
                                ChangeItem(
                                    file_path=t.path,
                                    file_name=t.path.name,
                                    operation_type=op.op_type,
                                    tag=f"{group}:all (No tags)",
                                    current_value="(none)",
                                    proposed_value="(none)",
                                    status=ChangeStatus.UNCHANGED,
                                    is_writable=t.is_writable,
                                    note=f"No visible tags were found in selected {group} group.",
                                )
                            )
                        continue
                    for tag in visible_group_tags:
                        reported_tags.add(tag)
                        blocked = group_selected and (
                            not t.is_writable
                            or not _format_supported(t.path, SELECTIVE_REMOVAL_EXTENSIONS)
                        )
                        status = (
                            ChangeStatus.BLOCKED if blocked or not t.is_writable else
                            ChangeStatus.REMOVED if group_selected else ChangeStatus.UNCHANGED
                        )
                        current = str(t.metadata[tag])
                        items.append(
                            ChangeItem(
                                file_path=t.path,
                                file_name=t.path.name,
                                operation_type=op.op_type,
                                tag=tag,
                                current_value=current,
                                proposed_value=(
                                    current if not group_selected or blocked else "(removed)"
                                ),
                                status=status,
                                is_writable=t.is_writable,
                                note=(
                                    "Unsupported format or read-only file."
                                    if blocked else
                                    f"Selected {group} group field will be removed."
                                    if group_selected else
                                    "Read-only file; this metadata remains unchanged."
                                    if not t.is_writable else
                                    f"{group} group is not selected; this field remains."
                                ),
                            )
                        )

                icc_present = _metadata_has_icc(t.metadata)
                if icc_present is True:
                    if op.scrub_gps.remove_icc_profile:
                        blocked = not t.is_writable or not _format_supported(
                            t.path, ICC_WRITABLE_EXTENSIONS
                        )
                        status = ChangeStatus.BLOCKED if blocked else ChangeStatus.REMOVED
                        proposed = "present" if blocked else "(removed)"
                        note = (
                            "ICC removal is unsupported for this format or file is read-only."
                            if blocked else "Explicit ICC profile removal."
                        )
                    else:
                        status = (
                            ChangeStatus.UNCHANGED if t.is_writable else ChangeStatus.BLOCKED
                        )
                        proposed = "present"
                        note = (
                            "ICC profile is preserved by default; explicit removal is not selected."
                            if t.is_writable else
                            "Read-only file; ICC profile remains unchanged."
                        )
                    items.append(
                        ChangeItem(
                            file_path=t.path,
                            file_name=t.path.name,
                            operation_type=op.op_type,
                            tag="ICC_Profile",
                            current_value="present",
                            proposed_value=proposed,
                            status=status,
                            is_writable=t.is_writable,
                            note=note,
                        )
                    )
                elif op.scrub_gps.remove_icc_profile:
                    known_absent = icc_present is False
                    items.append(
                        ChangeItem(
                            file_path=t.path,
                            file_name=t.path.name,
                            operation_type=op.op_type,
                            tag="ICC_Profile",
                            current_value="absent" if known_absent else "not confirmed",
                            proposed_value="absent" if known_absent else "not confirmed",
                            status=(
                                ChangeStatus.UNCHANGED
                                if known_absent and t.is_writable else ChangeStatus.BLOCKED
                            ),
                            is_writable=t.is_writable,
                            note=(
                                "The profile was inspected and is not present; no write is needed."
                                if known_absent and t.is_writable else
                                "ICC removal was selected but profile presence is not confirmed; "
                                "inspect the embedded profile before writing."
                            ),
                        )
                    )
                else:
                    items.append(
                        ChangeItem(
                            file_path=t.path,
                            file_name=t.path.name,
                            operation_type=op.op_type,
                            tag="ICC_Profile",
                            current_value="not confirmed",
                            proposed_value="not changed",
                            status=(
                                ChangeStatus.UNCHANGED
                                if t.is_writable else ChangeStatus.BLOCKED
                            ),
                            is_writable=t.is_writable,
                            note=(
                                "ICC profile presence is not confirmed in this metadata snapshot; "
                                "no ICC change is scheduled."
                                if t.is_writable else
                                "Read-only file; ICC profile remains unchanged."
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

        elif op.op_type == OperationType.GEOTAG_GPX and op.gpx_geotag:
            config: GpxGeotagConfig = op.gpx_geotag
            track = None
            track_error = ""
            try:
                track = parse_gpx_file(config.gpx_path)
            except GpxError as error:
                track_error = str(error)
            for target in targets:
                tag_prefix = "GPX match"
                if not target.is_writable:
                    blocked_reason = "Read-only file: GPX geotagging is blocked."
                elif not _format_supported(target.path, GPS_WRITABLE_EXTENSIONS):
                    blocked_reason = (
                        f"GPX GPS writing is not enabled for {target.path.suffix or 'extensionless'} files; "
                        "supported formats: JPEG, TIFF, DNG."
                    )
                elif track_error:
                    blocked_reason = f"Invalid GPX source: {track_error}"
                else:
                    image_time, time_note = parse_capture_timestamp(target.metadata)
                    if image_time is None:
                        blocked_reason = time_note
                    else:
                        try:
                            match = match_gpx_timestamp(
                                track,
                                image_time,
                                time_offset_seconds=config.time_offset_seconds,
                            )
                        except GpxMatchError as error:
                            blocked_reason = str(error)
                        else:
                            gps_config = ManualGpsConfig(
                                match.latitude, match.longitude, match.elevation_m
                            )
                            # Reuse Engineer 1's canonical sign/reference mapping
                            # for all preview fields. The actual write is performed
                            # by ExifTool's documented -geotag/-geosync mechanism.
                            gps_arguments = {
                                argument.split("=", 1)[0][1:]: argument.split("=", 1)[1]
                                for argument in build_gps_exiftool_arguments(gps_config)
                            }
                            current_lat = _current_signed_coordinate(target.metadata, "Latitude")
                            current_lon = _current_signed_coordinate(target.metadata, "Longitude")
                            fields = [
                                ("GPS:GPSLatitude", _coordinate_display(current_lat, "latitude"), gps_arguments["GPS:GPSLatitude"]),
                                ("GPS:GPSLatitudeRef", str(target.metadata.get("GPS:GPSLatitudeRef", "(missing)")), gps_arguments["GPS:GPSLatitudeRef"]),
                                ("GPS:GPSLongitude", _coordinate_display(current_lon, "longitude"), gps_arguments["GPS:GPSLongitude"]),
                                ("GPS:GPSLongitudeRef", str(target.metadata.get("GPS:GPSLongitudeRef", "(missing)")), gps_arguments["GPS:GPSLongitudeRef"]),
                            ]
                            if "GPS:GPSAltitude" in gps_arguments:
                                fields.extend(
                                    [
                                        ("GPS:GPSAltitude", str(target.metadata.get("GPS:GPSAltitude", "(missing)")), gps_arguments["GPS:GPSAltitude"]),
                                        ("GPS:GPSAltitudeRef", str(target.metadata.get("GPS:GPSAltitudeRef", "(missing)")), gps_arguments["GPS:GPSAltitudeRef"]),
                                    ]
                                )
                            matched_time_text = match.timestamp.strftime("%Y:%m:%d %H:%M:%S")
                            if match.timestamp.microsecond:
                                matched_time_text += (
                                    f".{match.timestamp.microsecond:06d}".rstrip("0")
                                )
                            date_text, _, time_text = matched_time_text.partition(" ")
                            fields.extend(
                                [
                                    (
                                        "GPS:GPSDateStamp",
                                        str(target.metadata.get("GPS:GPSDateStamp", "(missing)")),
                                        date_text,
                                    ),
                                    (
                                        "GPS:GPSTimeStamp",
                                        str(target.metadata.get("GPS:GPSTimeStamp", "(missing)")),
                                        time_text,
                                    ),
                                ]
                            )
                            for tag, current, proposed in fields:
                                items.append(
                                    ChangeItem(
                                        file_path=target.path,
                                        file_name=target.path.name,
                                        operation_type=op.op_type,
                                        tag=tag,
                                        current_value=current,
                                        proposed_value=proposed,
                                        status=ChangeStatus.MODIFIED,
                                        is_writable=target.is_writable,
                                        note=(
                                            f"GPX timestamp match at {match.timestamp.isoformat()}; "
                                            f"interpolated between {match.lower_point_time.isoformat()} and "
                                            f"{match.upper_point_time.isoformat()} ({match.interpolation_fraction:.3f}). "
                                            f"{time_note} GPS/camera offset: {config.time_offset_seconds:+.6g} seconds."
                                        ),
                                    )
                                )
                            continue
                items.append(
                    ChangeItem(
                        file_path=target.path,
                        file_name=target.path.name,
                        operation_type=op.op_type,
                        tag=tag_prefix,
                        current_value="(not geotagged)",
                        proposed_value="(blocked)",
                        status=ChangeStatus.BLOCKED,
                        is_writable=target.is_writable,
                        note=blocked_reason,
                    )
                )

        elif op.op_type == OperationType.SET_ICC_PROFILE and op.icc_profile:
            config: ICCProfileConfig = op.icc_profile
            source_error = ""
            source_digest = config.profile_sha256
            source_color_space: str | None = None
            if config.source_kind is ICCProfileSourceKind.IMPORT_FILE:
                try:
                    _, profile_info = load_icc_profile_file(config.source_path)
                    source_digest = profile_info.sha256
                    source_color_space = profile_info.color_space.strip().upper()
                except IccProfileError as error:
                    source_error = str(error)
            else:
                if not config.source_path.is_file():
                    source_error = f"ICC source image does not exist: {config.source_path}."
                elif config.source_path.suffix.casefold() not in ICC_WRITABLE_EXTENSIONS:
                    source_error = "The selected source image format is not enabled for ICC copy."
                elif not any(
                    key == "ICC_Profile" or key.startswith(("ICC_Profile:", "ICC-header:"))
                    for key in config.source_metadata
                ):
                    source_error = (
                        "The source metadata snapshot does not confirm an embedded ICC profile. "
                        "Inspect the source with inspect_embedded_icc_profile before copying."
                    )
                elif not config.profile_sha256:
                    source_error = (
                        "The source ICC bytes have not been validated. Inspect the source with "
                        "inspect_embedded_icc_profile and supply its SHA-256 digest before copying."
                    )
                else:
                    raw_space = profile_color_space_from_metadata(config.source_metadata)
                    source_color_space = raw_space.strip().upper() if raw_space else None
            for target in targets:
                target_color_space = infer_color_space(target.metadata)
                incompatible_space = bool(
                    source_color_space
                    and target_color_space
                    and source_color_space != target_color_space.strip().upper()
                )
                if source_error:
                    status = ChangeStatus.BLOCKED
                    note = source_error
                elif not target.is_writable:
                    status = ChangeStatus.BLOCKED
                    note = "Read-only file: ICC profile cannot be replaced."
                elif not _format_supported(target.path, ICC_WRITABLE_EXTENSIONS):
                    status = ChangeStatus.BLOCKED
                    note = (
                        f"ICC profile writing is not enabled for {target.path.suffix or 'extensionless'} files; "
                        "supported formats: JPEG, TIFF, PNG."
                    )
                elif incompatible_space:
                    status = ChangeStatus.BLOCKED
                    note = (
                        f"ICC color-space mismatch: source profile is {source_color_space}, "
                        f"but the target image is {target_color_space}. Select a compatible profile."
                    )
                else:
                    status = ChangeStatus.MODIFIED
                    compatibility_note = (
                        f"Profile color space ({source_color_space}) matches the target image. "
                        if source_color_space and target_color_space else
                        "Pixel/profile color-space compatibility could not be fully confirmed from this metadata snapshot. "
                    )
                    note = (
                        compatibility_note
                        + "Replacing an ICC profile can change how colors are interpreted. "
                        "The image pixel values are not color-converted."
                    )
                current_icc = _metadata_has_icc(target.metadata)
                current_display = (
                    "present" if current_icc is True else
                    "absent" if current_icc is False else
                    "not confirmed (the metadata snapshot may omit ICC data)"
                )
                proposed = (
                    f"SHA256:{source_digest}" if source_digest else
                    f"ICC profile from {config.source_path.name}"
                )
                items.append(
                    ChangeItem(
                        file_path=target.path,
                        file_name=target.path.name,
                        operation_type=op.op_type,
                        tag="ICC_Profile",
                        current_value=current_display,
                        proposed_value=proposed if status is ChangeStatus.MODIFIED else current_display,
                        status=status,
                        is_writable=target.is_writable,
                        note=note,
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

    if any(op.op_type is OperationType.SCRUB_GPS and op.scrub_gps for op in operations):
        warnings.append(
            "Selective metadata removal is not secure sanitization. ExifTool _original backups may retain the original sensitive metadata."
        )
    if any(op.op_type is OperationType.SET_ICC_PROFILE for op in operations):
        warnings.append(
            "Replacing an ICC profile can change how colors are interpreted; MetaLens does not convert image pixel values as part of this operation."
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
