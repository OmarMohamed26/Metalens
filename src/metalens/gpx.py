"""GPX parsing and conservative timestamp-to-track matching.

Image timestamps use embedded timezone offsets or the matching EXIF OffsetTime*
field. When neither is available, they are explicitly treated as UTC rather than
using the host machine's local timezone. GPX timestamps are UTC. The separate
synchronization offset is passed to ExifTool through -geosync (positive means GPS
time is ahead of the camera clock).
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path


GPX_MAX_INTERPOLATION_GAP_SECONDS = 1800.0


class GpxError(ValueError):
    """The supplied GPX document is invalid or cannot be used safely."""


class GpxMatchError(ValueError):
    """A capture time cannot be mapped to one unambiguous GPX position."""


@dataclass(frozen=True)
class GpxTrackPoint:
    timestamp: datetime
    latitude: float
    longitude: float
    elevation_m: float | None = None
    segment_index: int = 0


@dataclass(frozen=True)
class GpxTrack:
    points: tuple[GpxTrackPoint, ...]
    segments: tuple[tuple[GpxTrackPoint, ...], ...]


@dataclass(frozen=True)
class GpxMatch:
    timestamp: datetime
    latitude: float
    longitude: float
    elevation_m: float | None
    lower_point_time: datetime
    upper_point_time: datetime
    interpolation_fraction: float


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].casefold()


def _parse_gpx_time(value: str, *, context: str) -> datetime:
    text = value.strip()
    if not text:
        raise GpxError(f"{context} has an empty time value.")
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as error:
        raise GpxError(f"{context} has an invalid ISO-8601 timestamp: {value!r}.") from error
    if parsed.tzinfo is None:
        # GPX 1.1 times are UTC. Tolerate an omitted timezone but make the
        # assumption explicit and consistent with image timestamp handling.
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _child_text(element: ET.Element, wanted: str) -> str | None:
    for child in element:
        if _local_name(child.tag) == wanted.casefold():
            return child.text.strip() if child.text else None
    return None


def _parse_track_point(element: ET.Element, segment_index: int, point_index: int) -> GpxTrackPoint:
    context = f"Track segment {segment_index + 1}, point {point_index + 1}"
    try:
        latitude = float(element.attrib["lat"])
        longitude = float(element.attrib["lon"])
    except (KeyError, TypeError, ValueError) as error:
        raise GpxError(f"{context} is missing valid latitude/longitude attributes.") from error
    if not math.isfinite(latitude) or not -90.0 <= latitude <= 90.0:
        raise GpxError(f"{context} latitude must be finite and between -90 and 90 degrees.")
    if not math.isfinite(longitude) or not -180.0 <= longitude <= 180.0:
        raise GpxError(f"{context} longitude must be finite and between -180 and 180 degrees.")

    raw_time = _child_text(element, "time")
    if not raw_time:
        raise GpxError(f"{context} has no <time> value; untimed points cannot be matched.")
    timestamp = _parse_gpx_time(raw_time, context=context)

    raw_elevation = _child_text(element, "ele")
    elevation: float | None = None
    if raw_elevation is not None:
        try:
            elevation = float(raw_elevation)
        except ValueError as error:
            raise GpxError(f"{context} has an invalid elevation value.") from error
        if not math.isfinite(elevation):
            raise GpxError(f"{context} elevation must be finite when provided.")

    return GpxTrackPoint(timestamp, latitude, longitude, elevation, segment_index)


def parse_gpx_bytes(data: bytes) -> GpxTrack:
    """Parse a GPX 1.0/1.1 document, retaining track-segment boundaries."""
    if not data:
        raise GpxError("The GPX file is empty.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise GpxError(f"The GPX document is not valid XML: {error}.") from error
    if _local_name(root.tag) != "gpx":
        raise GpxError("The selected XML document is not a GPX file (root element must be <gpx>).")

    segments: list[tuple[GpxTrackPoint, ...]] = []
    all_points: list[GpxTrackPoint] = []
    segment_index = 0
    for element in root.iter():
        if _local_name(element.tag) != "trkseg":
            continue
        point_elements = [child for child in element if _local_name(child.tag) == "trkpt"]
        if not point_elements:
            continue
        parsed_points = tuple(
            _parse_track_point(point, segment_index, index)
            for index, point in enumerate(point_elements)
        )
        if any(
            current.timestamp < previous.timestamp
            for previous, current in zip(parsed_points, parsed_points[1:])
        ):
            raise GpxError(
                f"Track segment {segment_index + 1} has non-chronological timestamps; "
                "points must be ordered by time."
            )
        segment_points = parsed_points
        segments.append(segment_points)
        all_points.extend(segment_points)
        segment_index += 1

    if not all_points:
        raise GpxError("The GPX file contains no timed <trkpt> track points.")

    return GpxTrack(tuple(all_points), tuple(segments))


def parse_gpx_file(path: Path) -> GpxTrack:
    """Read and parse a GPX path, rejecting non-GPX extensions early."""
    source = Path(path)
    if source.suffix.casefold() != ".gpx":
        raise GpxError("Select a .gpx track file.")
    try:
        data = source.read_bytes()
    except OSError as error:
        raise GpxError(f"Could not read GPX file {source}: {error}.") from error
    return parse_gpx_bytes(data)


def _timezone_from_exif_offset(value: object) -> timezone:
    """Parse EXIF OffsetTime* text (±HH:MM or ±HHMM) into a timezone."""
    text = str(value).strip()
    if text.casefold() == "z":
        return timezone.utc
    if len(text) == 6 and text[3] == ":":
        sign_text, hours_text, minutes_text = text[0], text[1:3], text[4:6]
    elif len(text) == 5:
        sign_text, hours_text, minutes_text = text[0], text[1:3], text[3:5]
    else:
        raise ValueError(f"Invalid EXIF timezone offset: {text!r}.")
    if sign_text not in {"+", "-"} or not hours_text.isdigit() or not minutes_text.isdigit():
        raise ValueError(f"Invalid EXIF timezone offset: {text!r}.")
    hours, minutes = int(hours_text), int(minutes_text)
    if hours > 23 or minutes > 59:
        raise ValueError(f"Invalid EXIF timezone offset: {text!r}.")
    delta = timedelta(hours=hours, minutes=minutes)
    if sign_text == "-":
        delta = -delta
    return timezone(delta)


def _offset_key_for_timestamp(key: str) -> tuple[str, ...]:
    if "DateTimeOriginal" in key:
        return ("EXIF:OffsetTimeOriginal", "OffsetTimeOriginal")
    if "CreateDate" in key or "DateTimeDigitized" in key:
        return (
            "EXIF:OffsetTimeDigitized",
            "OffsetTimeDigitized",
            "EXIF:OffsetTime",
            "OffsetTime",
        )
    return ("EXIF:OffsetTime", "OffsetTime")


def parse_capture_timestamp(metadata: dict[str, object]) -> tuple[datetime | None, str]:
    """Return the preferred capture timestamp and an actionable failure reason."""
    keys = (
        "EXIF:SubSecDateTimeOriginal",
        "EXIF:SubSecCreateDate",
        "EXIF:SubSecModifyDate",
        "EXIF:DateTimeOriginal",
        "EXIF:CreateDate",
        "EXIF:ModifyDate",
        "Composite:SubSecDateTimeOriginal",
        "Composite:DateTimeOriginal",
    )
    found_values: list[tuple[str, str]] = []
    for key in keys:
        raw = metadata.get(key)
        if raw is None or not str(raw).strip():
            continue
        value = str(raw).strip()
        found_values.append((key, value))
        normalized = value.replace("Z", "+00:00").replace("z", "+00:00")
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            # ExifTool's default EXIF display form uses colons in the date.
            # Normalize only the date portion; fromisoformat then handles
            # fractions and explicit offsets such as -05:00 or +02:30.
            if len(value) < 19:
                continue
            iso_candidate = value[:10].replace(":", "-") + "T" + value[11:]
            try:
                parsed = datetime.fromisoformat(
                    iso_candidate.replace("Z", "+00:00").replace("z", "+00:00")
                )
            except ValueError:
                continue
        note = f"Capture time from {key}."
        if parsed.tzinfo is None:
            offset_key = next(
                (candidate for candidate in _offset_key_for_timestamp(key) if metadata.get(candidate)),
                None,
            )
            if offset_key:
                try:
                    parsed = parsed.replace(tzinfo=_timezone_from_exif_offset(metadata[offset_key]))
                except ValueError as error:
                    return None, str(error)
                note += f" Applied timezone offset from {offset_key}."
            else:
                parsed = parsed.replace(tzinfo=timezone.utc)
                note += " No EXIF timezone offset was available; the timestamp is interpreted as UTC."
        return parsed.astimezone(timezone.utc), note

    if not found_values:
        return None, "No usable image capture timestamp was found (SubSecDateTimeOriginal/DateTimeOriginal/CreateDate)."
    keys_with_values = ", ".join(key for key, _ in found_values)
    return None, f"Malformed image capture timestamp in {keys_with_values}."


def _interpolate_longitude(left: float, right: float, fraction: float) -> float:
    delta = (right - left + 180.0) % 360.0 - 180.0
    value = left + delta * fraction
    return (value + 180.0) % 360.0 - 180.0


def _interpolate(left: GpxTrackPoint, right: GpxTrackPoint, timestamp: datetime) -> GpxMatch:
    elapsed = (right.timestamp - left.timestamp).total_seconds()
    if elapsed <= 0:
        raise GpxMatchError("The GPX track contains duplicate or non-increasing timestamps around the match.")
    fraction = (timestamp - left.timestamp).total_seconds() / elapsed
    if not 0.0 <= fraction <= 1.0:
        raise GpxMatchError("The requested time is outside the matched GPX interval.")
    elevation = None
    if left.elevation_m is not None and right.elevation_m is not None:
        elevation = left.elevation_m + (right.elevation_m - left.elevation_m) * fraction
    return GpxMatch(
        timestamp=timestamp,
        latitude=left.latitude + (right.latitude - left.latitude) * fraction,
        longitude=_interpolate_longitude(left.longitude, right.longitude, fraction),
        elevation_m=elevation,
        lower_point_time=left.timestamp,
        upper_point_time=right.timestamp,
        interpolation_fraction=fraction,
    )


def match_gpx_timestamp(
    track: GpxTrack,
    image_timestamp: datetime,
    *,
    time_offset_seconds: float = 0.0,
) -> GpxMatch:
    """Interpolate a position only inside one track segment; never extrapolate.

    ``matched_time = image_timestamp + time_offset_seconds``. A positive value
    means GPS time is ahead of the camera clock, matching ExifTool -geosync.
    """
    if (
        isinstance(time_offset_seconds, bool)
        or not isinstance(time_offset_seconds, (int, float))
        or not math.isfinite(float(time_offset_seconds))
    ):
        raise ValueError("time_offset_seconds must be a finite number of seconds.")
    timestamp = image_timestamp
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    timestamp = timestamp.astimezone(timezone.utc) + timedelta(seconds=time_offset_seconds)

    exact_matches = [point for point in track.points if point.timestamp == timestamp]
    if len(exact_matches) == 1:
        point = exact_matches[0]
        return GpxMatch(timestamp, point.latitude, point.longitude, point.elevation_m,
                        point.timestamp, point.timestamp, 0.0)
    if len(exact_matches) > 1:
        raise GpxMatchError("The capture time matches multiple GPX points; the result is ambiguous.")

    candidates: list[GpxMatch] = []
    for segment in track.segments:
        for left, right in zip(segment, segment[1:]):
            if left.timestamp < timestamp < right.timestamp:
                interval_seconds = (right.timestamp - left.timestamp).total_seconds()
                if interval_seconds > GPX_MAX_INTERPOLATION_GAP_SECONDS:
                    continue
                if left.timestamp == right.timestamp:
                    continue
                candidates.append(_interpolate(left, right, timestamp))

    if not candidates:
        raise GpxMatchError(
            "The adjusted capture time is outside the GPX track, falls in a segment gap, "
            f"or lies in an interval longer than ExifTool's {GPX_MAX_INTERPOLATION_GAP_SECONDS:g}-second interpolation limit."
        )
    if len(candidates) > 1:
        raise GpxMatchError("The adjusted capture time matches multiple GPX track segments; the result is ambiguous.")
    return candidates[0]
