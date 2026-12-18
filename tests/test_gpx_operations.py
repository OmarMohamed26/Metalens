from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from metalens.change_plan import build_change_plan
from metalens.gpx import (
    GpxError,
    GpxMatchError,
    match_gpx_timestamp,
    parse_capture_timestamp,
    parse_gpx_bytes,
)
from metalens.exiftool_writer import execute_change_plan
from metalens.operations import (
    ChangeStatus,
    ExecutionStatus,
    FileTarget,
    CopyrightConfig,
    GpxGeotagConfig,
    Operation,
    OperationType,
)


GPX = b'''<?xml version="1.0"?>
<gpx version="1.1" creator="MetaLens" xmlns="http://www.topografix.com/GPX/1/1">
  <trk><name>Test</name><trkseg>
    <trkpt lat="30.000000" lon="31.000000"><ele>10</ele><time>2026-12-18T10:00:00Z</time></trkpt>
    <trkpt lat="32.000000" lon="33.000000"><ele>30</ele><time>2026-12-18T10:10:00Z</time></trkpt>
  </trkseg></trk>
</gpx>'''


def test_valid_gpx_interpolates_lat_lon_and_elevation() -> None:
    track = parse_gpx_bytes(GPX)
    match = match_gpx_timestamp(
        track,
        datetime(2026, 12, 18, 10, 5, tzinfo=timezone.utc),
    )
    assert match.latitude == pytest.approx(31.0)
    assert match.longitude == pytest.approx(32.0)
    assert match.elevation_m == pytest.approx(20.0)
    assert match.interpolation_fraction == pytest.approx(0.5)


def test_positive_time_offset_means_track_time_ahead_of_camera() -> None:
    track = parse_gpx_bytes(GPX)
    match = match_gpx_timestamp(
        track,
        datetime(2026, 12, 18, 9, 59, 55, tzinfo=timezone.utc),
        time_offset_seconds=5,
    )
    assert match.timestamp == datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    assert (match.latitude, match.longitude) == (30.0, 31.0)
    fractional_match = match_gpx_timestamp(
        track,
        datetime(2026, 12, 18, 9, 59, 59, 500000, tzinfo=timezone.utc),
        time_offset_seconds=0.5,
    )
    assert fractional_match.timestamp == datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)


def test_invalid_empty_and_malformed_gpx_are_rejected() -> None:
    with pytest.raises(GpxError, match="empty"):
        parse_gpx_bytes(b"")
    with pytest.raises(GpxError, match="valid XML"):
        parse_gpx_bytes(b"<gpx>")
    with pytest.raises(GpxError, match="no timed"):
        parse_gpx_bytes(b'<gpx><trk><trkseg /></trk></gpx>')
    with pytest.raises(GpxError, match="invalid ISO-8601"):
        parse_gpx_bytes(
            b'<gpx><trk><trkseg><trkpt lat="0" lon="0"><time>not-a-date</time></trkpt></trkseg></trk></gpx>'
        )
    with pytest.raises(GpxError, match="latitude"):
        parse_gpx_bytes(
            b'<gpx><trk><trkseg><trkpt lat="91" lon="0"><time>2026-12-18T10:00:00Z</time></trkpt></trkseg></trk></gpx>'
        )



def test_non_chronological_track_points_are_rejected() -> None:
    with pytest.raises(GpxError, match="non-chronological"):
        parse_gpx_bytes(
            b'''<gpx><trk><trkseg>
            <trkpt lat="1" lon="1"><time>2026-12-18T10:10:00Z</time></trkpt>
            <trkpt lat="2" lon="2"><time>2026-12-18T10:00:00Z</time></trkpt>
            </trkseg></trk></gpx>'''
        )

def test_out_of_range_segment_gap_and_duplicate_matches_are_not_guessed() -> None:
    track = parse_gpx_bytes(GPX)
    with pytest.raises(GpxMatchError, match="outside"):
        match_gpx_timestamp(track, datetime(2026, 12, 18, 9, 59, tzinfo=timezone.utc))

    long_gap = parse_gpx_bytes(
        b'''<gpx><trk><trkseg>
        <trkpt lat="1" lon="1"><time>2026-12-18T10:00:00Z</time></trkpt>
        <trkpt lat="2" lon="2"><time>2026-12-18T10:40:00Z</time></trkpt>
        </trkseg></trk></gpx>'''
    )
    with pytest.raises(GpxMatchError, match="1800-second"):
        match_gpx_timestamp(long_gap, datetime(2026, 12, 18, 10, 20, tzinfo=timezone.utc))

    duplicate = parse_gpx_bytes(
        b'''<gpx><trk><trkseg>
        <trkpt lat="1" lon="1"><time>2026-12-18T10:00:00Z</time></trkpt>
        <trkpt lat="2" lon="2"><time>2026-12-18T10:00:00Z</time></trkpt>
        </trkseg></trk></gpx>'''
    )
    with pytest.raises(GpxMatchError, match="multiple"):
        match_gpx_timestamp(duplicate, datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc))

    gap = parse_gpx_bytes(
        b'''<gpx><trk>
        <trkseg><trkpt lat="1" lon="1"><time>2026-12-18T10:00:00Z</time></trkpt></trkseg>
        <trkseg><trkpt lat="2" lon="2"><time>2026-12-18T10:10:00Z</time></trkpt></trkseg>
        </trk></gpx>'''
    )
    with pytest.raises(GpxMatchError, match="segment gap"):
        match_gpx_timestamp(gap, datetime(2026, 12, 18, 10, 5, tzinfo=timezone.utc))


def test_capture_timestamp_missing_malformed_and_subsecond_values() -> None:
    missing, reason = parse_capture_timestamp({})
    assert missing is None and "No usable" in reason
    malformed, reason = parse_capture_timestamp({"EXIF:DateTimeOriginal": "bad"})
    assert malformed is None and "Malformed" in reason
    parsed, reason = parse_capture_timestamp(
        {"EXIF:SubSecDateTimeOriginal": "2026:12:18 10:00:00.125"}
    )
    assert parsed == datetime(2026, 12, 18, 10, 0, 0, 125000, tzinfo=timezone.utc)
    assert "SubSecDateTimeOriginal" in reason
    zoned, reason = parse_capture_timestamp(
        {"EXIF:DateTimeOriginal": "2026:12:18 12:00:00-02:00"}
    )
    assert zoned == datetime(2026, 12, 18, 14, 0, tzinfo=timezone.utc)
    assert "interpreted as UTC" not in reason
    no_timezone = parse_capture_timestamp(
        {"EXIF:DateTimeOriginal": "2026:12:18 10:00:00"}
    )
    assert "No EXIF timezone offset" in no_timezone[1]
    with_offset, offset_note = parse_capture_timestamp(
        {
            "EXIF:DateTimeOriginal": "2026:12:18 10:00:00",
            "EXIF:OffsetTimeOriginal": "+02:00",
        }
    )
    assert with_offset == datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)
    assert "Applied timezone offset" in offset_note
    invalid_offset, invalid_note = parse_capture_timestamp(
        {
            "EXIF:DateTimeOriginal": "2026:12:18 10:00:00",
            "EXIF:OffsetTimeOriginal": "not-an-offset",
        }
    )
    assert invalid_offset is None and "Invalid EXIF timezone offset" in invalid_note


def test_plan_previews_matched_and_blocks_missing_unmatched_and_unsupported_files(
    tmp_path: Path,
) -> None:
    gpx_path = tmp_path / "walk track.gpx"
    gpx_path.write_bytes(GPX)
    good = tmp_path / "matched photo.jpg"
    missing = tmp_path / "no time.jpg"
    outside = tmp_path / "outside.jpg"
    unsupported = tmp_path / "video.mp4"
    for file in (good, missing, outside, unsupported):
        file.write_bytes(b"fixture")

    targets = [
        FileTarget(good, {"EXIF:DateTimeOriginal": "2026:12:18 10:05:00"}),
        FileTarget(missing, {}),
        FileTarget(outside, {"EXIF:DateTimeOriginal": "2026:12:18 09:00:00"}),
        FileTarget(unsupported, {"EXIF:DateTimeOriginal": "2026:12:18 10:05:00"}),
    ]
    plan = build_change_plan(
        targets,
        [Operation(OperationType.GEOTAG_GPX, gpx_geotag=GpxGeotagConfig(gpx_path, 5))],
    )

    good_rows = [item for item in plan.items if item.file_path == good]
    assert {item.tag for item in good_rows} == {
        "GPS:GPSLatitude", "GPS:GPSLatitudeRef", "GPS:GPSLongitude",
        "GPS:GPSLongitudeRef", "GPS:GPSAltitude", "GPS:GPSAltitudeRef",
        "GPS:GPSDateStamp", "GPS:GPSTimeStamp",
    }
    assert all(item.status is ChangeStatus.MODIFIED for item in good_rows)
    command = plan.command_invocations[good][0]
    assert f"-geotag={gpx_path.resolve()}" in command
    assert "-geosync=+5" in command
    assert "GeoMaxIntSecs=1800" in command
    assert "GeoMaxExtSecs=0" in command
    assert "-EXIF:Geotime=2026:12:18 10:05:00+00:00" in command
    assert plan.command_invocations[missing] == []
    assert plan.command_invocations[outside] == []
    assert plan.command_invocations[unsupported] == []
    blocked = [item for item in plan.items if item.status is ChangeStatus.BLOCKED]
    assert any(item.file_path == missing and "No usable" in item.note for item in blocked)
    assert any(item.file_path == outside and "outside" in item.note for item in blocked)
    assert any(item.file_path == unsupported and "not enabled" in item.note for item in blocked)



def test_unmatched_gpx_is_not_written_as_a_side_effect_of_another_operation(
    tmp_path: Path,
) -> None:
    gpx_path = tmp_path / "track.gpx"
    gpx_path.write_bytes(GPX)
    image = tmp_path / "outside-but-copyrightable.jpg"
    image.write_bytes(b"fixture")
    plan = build_change_plan(
        [FileTarget(image, {"EXIF:DateTimeOriginal": "2026:12:18 09:00:00"})],
        [
            Operation(OperationType.GEOTAG_GPX, gpx_geotag=GpxGeotagConfig(gpx_path)),
            Operation(OperationType.SET_COPYRIGHT, copyright=CopyrightConfig("MetaLens")),
        ],
    )
    command = plan.command_invocations[image][0]
    assert "-EXIF:Copyright=MetaLens" in command
    assert not any(argument.startswith("-geotag=") for argument in command)
    assert not any("Geotime=" in argument for argument in command)

def test_invalid_gpx_blocks_every_target_without_writer_invocation(tmp_path: Path) -> None:
    gpx_path = tmp_path / "empty.gpx"
    gpx_path.write_text("<gpx><trk><trkseg /></trk></trk></gpx>", encoding="utf-8")
    image = tmp_path / "image.jpg"
    image.write_bytes(b"fixture")
    plan = build_change_plan(
        [FileTarget(image, {"EXIF:DateTimeOriginal": "2026:12:18 10:00:00"})],
        [Operation(OperationType.GEOTAG_GPX, gpx_geotag=GpxGeotagConfig(gpx_path))],
    )
    assert plan.command_invocations[image] == []
    assert plan.items[0].status is ChangeStatus.BLOCKED
    assert "Invalid GPX source" in plan.items[0].note


def test_writer_backup_and_gps_readback_verification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gpx_path = tmp_path / "track.gpx"
    gpx_path.write_bytes(GPX)
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"fixture")
    target = FileTarget(
        image,
        {"EXIF:DateTimeOriginal": "2026:12:18 10:05:00"},
    )
    plan = build_change_plan(
        [target],
        [Operation(OperationType.GEOTAG_GPX, gpx_geotag=GpxGeotagConfig(gpx_path))],
    )
    monkeypatch.setattr("metalens.exiftool_writer.resolve_exiftool_binary", lambda _: "exiftool")
    calls: list[list[str]] = []

    def fake_run(command: list[str], **_: object) -> subprocess.CompletedProcess:
        calls.append(command)
        if "-json" in command:
            return subprocess.CompletedProcess(
                command, 0,
                stdout=json.dumps([{
                    "SourceFile": str(image),
                    "GPS:GPSLatitude": 31.0,
                    "GPS:GPSLatitudeRef": "N",
                    "GPS:GPSLongitude": 32.0,
                    "GPS:GPSLongitudeRef": "E",
                    "GPS:GPSAltitude": 20.0,
                    "GPS:GPSAltitudeRef": 0,
                    "GPS:GPSDateStamp": "2026:12:18",
                    "GPS:GPSTimeStamp": [10, 5, 0],
                }]),
                stderr="",
            )
        Path(f"{image}_original").write_bytes(b"backup")
        return subprocess.CompletedProcess(command, 0, stdout="1 image files updated", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    report = execute_change_plan(plan)
    assert report.changed_count == 1
    assert report.results[0].status is ExecutionStatus.CHANGED
    assert report.results[0].backup_path == Path(f"{image}_original")
    assert any("-geotag=" in " ".join(call) for call in calls)


def test_writer_reports_verification_failure_when_gps_readback_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gpx_path = tmp_path / "track.gpx"
    gpx_path.write_bytes(GPX)
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"fixture")
    plan = build_change_plan(
        [FileTarget(image, {"EXIF:DateTimeOriginal": "2026:12:18 10:05:00"})],
        [Operation(OperationType.GEOTAG_GPX, gpx_geotag=GpxGeotagConfig(gpx_path))],
    )
    monkeypatch.setattr("metalens.exiftool_writer.resolve_exiftool_binary", lambda _: "exiftool")

    def fake_run(command: list[str], **_: object) -> subprocess.CompletedProcess:
        if "-json" in command:
            return subprocess.CompletedProcess(
                command, 0,
                stdout=json.dumps([{
                    "SourceFile": str(image),
                    "GPS:GPSLatitude": 40.0,
                    "GPS:GPSLatitudeRef": "N",
                    "GPS:GPSLongitude": 32.0,
                    "GPS:GPSLongitudeRef": "E",
                    "GPS:GPSAltitude": 20.0,
                    "GPS:GPSAltitudeRef": 0,
                    "GPS:GPSDateStamp": "2026:12:18",
                    "GPS:GPSTimeStamp": [10, 5, 0],
                }]),
                stderr="",
            )
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    report = execute_change_plan(plan)
    assert report.verification_failed_count == 1
    assert report.results[0].status is ExecutionStatus.VERIFICATION_FAILED
    assert "GPS:GPSLatitude" in report.results[0].error_reason
