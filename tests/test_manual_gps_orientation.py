from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from metalens.change_plan import build_change_plan
from metalens.exiftool_writer import execute_change_plan
from metalens.operations import (
    ChangeStatus,
    FileTarget,
    ManualGpsConfig,
    Operation,
    OperationType,
    OrientationConfig,
    ORIENTATION_LABELS,
)


def _target(path: Path, metadata: dict[str, object] | None = None) -> FileTarget:
    path.write_bytes(b"disposable fixture")
    return FileTarget(path=path, metadata=metadata or {}, is_writable=True)


def test_gps_config_accepts_legal_boundaries_and_signed_values() -> None:
    assert ManualGpsConfig(-90, 180, -430.5).latitude == -90
    assert ManualGpsConfig(90, -180, 0).longitude == -180


@pytest.mark.parametrize(
    ("latitude", "longitude"),
    [
        (-90.000001, 0),
        (90.000001, 0),
        (0, -180.000001),
        (0, 180.000001),
        (float("nan"), 0),
        (0, float("inf")),
        (True, 0),
        (0, False),
    ],
)
def test_gps_config_rejects_invalid_coordinates(
    latitude: float, longitude: float
) -> None:
    with pytest.raises(ValueError):
        ManualGpsConfig(latitude, longitude)


@pytest.mark.parametrize("altitude", [float("nan"), float("inf"), True])
def test_gps_config_rejects_invalid_altitude(altitude: float) -> None:
    with pytest.raises(ValueError):
        ManualGpsConfig(0, 0, altitude)


def test_gps_plan_previews_signed_coordinates_altitude_and_reference_args(
    tmp_path: Path,
) -> None:
    target = _target(
        tmp_path / "located.jpg",
        {
            "GPS:GPSLatitude": "30 deg 0' 0.00\"",
            "GPS:GPSLatitudeRef": "N",
            "GPS:GPSLongitude": 31.2,
            "GPS:GPSLongitudeRef": "E",
            "GPS:GPSAltitude": 12.0,
            "GPS:GPSAltitudeRef": 0,
        },
    )
    operation = Operation(
        OperationType.SET_GPS,
        manual_gps=ManualGpsConfig(-30.25, -31.75, -15.5),
    )

    plan = build_change_plan([target], [operation])
    rows = {item.tag: item for item in plan.items}

    assert rows["GPS:GPSLatitude"].current_value.endswith("N")
    assert rows["GPS:GPSLatitude"].proposed_value == "30.25"
    assert rows["GPS:GPSLatitudeRef"].proposed_value == "S"
    assert rows["GPS:GPSLongitude"].current_value.endswith("E")
    assert rows["GPS:GPSLongitudeRef"].proposed_value == "W"
    assert rows["GPS:GPSAltitude"].proposed_value == "15.5"
    assert rows["GPS:GPSAltitudeRef"].proposed_value == "1"
    assert all(item.status is ChangeStatus.MODIFIED for item in plan.items)

    args = plan.command_invocations[target.path][0]
    assert "-GPS:GPSLatitude=30.25" in args
    assert "-GPS:GPSLatitudeRef=S" in args
    assert "-GPS:GPSLongitude=31.75" in args
    assert "-GPS:GPSLongitudeRef=W" in args
    assert "-GPS:GPSAltitude=15.5" in args
    assert "-GPS:GPSAltitudeRef=1" in args
    assert args[-2:] == ["--", str(target.path)]


def test_gps_negative_zero_uses_south_and_west_references(tmp_path: Path) -> None:
    target = _target(tmp_path / "zero.jpg")
    plan = build_change_plan(
        [target],
        [
            Operation(
                OperationType.SET_GPS,
                manual_gps=ManualGpsConfig(-0.0, -0.0),
            )
        ],
    )
    args = plan.command_invocations[target.path][0]
    assert "-GPS:GPSLatitudeRef=S" in args
    assert "-GPS:GPSLongitudeRef=W" in args


def test_gps_missing_current_coordinates_are_explicit_and_previewed(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path / "missing.jpg")
    plan = build_change_plan(
        [target],
        [Operation(OperationType.SET_GPS, manual_gps=ManualGpsConfig(0, 0))],
    )
    latitude = next(item for item in plan.items if item.tag == "GPS:GPSLatitude")
    assert latitude.current_value == "(missing or invalid)"
    assert latitude.status is ChangeStatus.MODIFIED


def test_gps_unsupported_format_is_blocked_not_written(tmp_path: Path) -> None:
    target = _target(tmp_path / "document.png")
    plan = build_change_plan(
        [target],
        [Operation(OperationType.SET_GPS, manual_gps=ManualGpsConfig(10, 20))],
    )
    assert plan.blocked_file_count == 1
    assert all(item.status is ChangeStatus.BLOCKED for item in plan.items)
    assert plan.command_invocations[target.path] == []
    assert any("supported formats: JPEG, TIFF, DNG" in item.note for item in plan.items)


@pytest.mark.parametrize("value", range(1, 9))
def test_orientation_accepts_all_standard_values(value: int) -> None:
    assert OrientationConfig(value).value == value
    assert value in ORIENTATION_LABELS


@pytest.mark.parametrize("value", [0, 9, -1, 1.0, True])
def test_orientation_rejects_invalid_values(value: int) -> None:
    with pytest.raises(ValueError):
        OrientationConfig(value)  # type: ignore[arg-type]


def test_orientation_preview_is_metadata_only_and_unsupported_formats_blocked(
    tmp_path: Path,
) -> None:
    jpeg = _target(tmp_path / "portrait.jpg", {"IFD0:Orientation": 6})
    png = _target(tmp_path / "portrait.png", {"IFD0:Orientation": 6})
    plan = build_change_plan(
        [jpeg, png],
        [Operation(OperationType.SET_ORIENTATION, orientation=OrientationConfig(1))],
    )

    jpeg_item = next(item for item in plan.items if item.file_path == jpeg.path)
    png_item = next(item for item in plan.items if item.file_path == png.path)
    assert jpeg_item.current_value == "6"
    assert jpeg_item.proposed_value == "1"
    assert jpeg_item.status is ChangeStatus.MODIFIED
    assert "pixels are not rotated or re-encoded" in jpeg_item.note
    assert png_item.status is ChangeStatus.BLOCKED
    assert plan.command_invocations[png.path] == []


def test_orientation_already_set_is_unchanged(tmp_path: Path) -> None:
    target = _target(tmp_path / "already.jpg", {"IFD0:Orientation": 6})
    plan = build_change_plan(
        [target],
        [Operation(OperationType.SET_ORIENTATION, orientation=OrientationConfig(6))],
    )
    item = plan.items[0]
    assert item.status is ChangeStatus.UNCHANGED
    assert plan.command_invocations[target.path] == []


def test_gps_execution_verifies_readback_and_reports_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _target(tmp_path / "verify.jpg")
    plan = build_change_plan(
        [target],
        [
            Operation(
                OperationType.SET_GPS,
                manual_gps=ManualGpsConfig(-30.25, -31.75, -15.5),
            )
        ],
    )
    monkeypatch.setattr(
        "metalens.exiftool_writer.resolve_exiftool_binary", lambda _: "exiftool"
    )
    observed_calls: list[list[str]] = []

    def fake_run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        observed_calls.append(command)
        if "-json" in command:
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(
                    [
                        {
                            "SourceFile": str(target.path),
                            "GPS:GPSLatitude": 30.25,
                            "GPS:GPSLatitudeRef": "S",
                            "GPS:GPSLongitude": 31.75,
                            "GPS:GPSLongitudeRef": "W",
                            "GPS:GPSAltitude": 15.5,
                            "GPS:GPSAltitudeRef": 1,
                        }
                    ]
                ),
                stderr="",
            )
        Path(f"{target.path}_original").write_bytes(b"original")
        return subprocess.CompletedProcess(command, 0, stdout="1 image files updated", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    report = execute_change_plan(plan)

    assert report.changed_count == 1
    assert report.failed_count == 0
    assert report.verification_failed_count == 0
    assert report.results[0].backup_path == Path(f"{target.path}_original")
    assert "-n" in observed_calls[-1]


def test_orientation_execution_verification_failure_is_not_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _target(tmp_path / "orientation.jpg", {"IFD0:Orientation": 3})
    plan = build_change_plan(
        [target],
        [Operation(OperationType.SET_ORIENTATION, orientation=OrientationConfig(6))],
    )
    monkeypatch.setattr(
        "metalens.exiftool_writer.resolve_exiftool_binary", lambda _: "exiftool"
    )

    def fake_run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if "-json" in command:
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(
                    [{"SourceFile": str(target.path), "IFD0:Orientation": 3}]
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(command, 0, stdout="updated", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    report = execute_change_plan(plan)
    assert report.changed_count == 0
    assert report.verification_failed_count == 1
    assert report.results[0].status.value == "VERIFICATION_FAILED"
    assert "IFD0:Orientation" in report.results[0].error_reason


def test_manual_gps_without_altitude_does_not_clear_existing_altitude(
    tmp_path: Path,
) -> None:
    target = _target(
        tmp_path / "altitude-preserved.jpg",
        {
            "GPS:GPSLatitude": 1.0,
            "GPS:GPSLatitudeRef": "N",
            "GPS:GPSLongitude": 2.0,
            "GPS:GPSLongitudeRef": "E",
            "GPS:GPSAltitude": "42 m",
            "GPS:GPSAltitudeRef": 0,
        },
    )
    plan = build_change_plan(
        [target],
        [Operation(OperationType.SET_GPS, manual_gps=ManualGpsConfig(1.0, 2.0))],
    )
    assert plan.command_invocations[target.path] == []
    assert all(item.status is ChangeStatus.UNCHANGED for item in plan.items)


def test_gps_write_failure_is_reported_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _target(tmp_path / "write-failure.jpg")
    plan = build_change_plan(
        [target],
        [Operation(OperationType.SET_GPS, manual_gps=ManualGpsConfig(12.0, 34.0))],
    )
    monkeypatch.setattr(
        "metalens.exiftool_writer.resolve_exiftool_binary", lambda _: "exiftool"
    )

    def fake_run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 2, stdout="", stderr="write denied")

    monkeypatch.setattr("subprocess.run", fake_run)
    report = execute_change_plan(plan)
    assert report.changed_count == 0
    assert report.failed_count == 1
    assert report.results[0].status.value == "FAILED"
    assert "write denied" in report.results[0].error_reason


def test_gps_and_orientation_operations_require_typed_configuration() -> None:
    with pytest.raises(ValueError, match="ManualGpsConfig"):
        Operation(OperationType.SET_GPS)
    with pytest.raises(ValueError, match="OrientationConfig"):
        Operation(OperationType.SET_ORIENTATION)
