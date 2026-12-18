from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from metalens.change_plan import build_change_plan, check_file_writable
from metalens.exiftool_writer import execute_change_plan
from metalens.operations import (
    ChangeStatus,
    CopyrightConfig,
    FileTarget,
    Operation,
    OperationType,
    ScrubGpsConfig,
    ShiftDateConfig,
)


def _make_targets(tmp_path: Path) -> list[FileTarget]:
    f1 = tmp_path / "IMG_0412.jpg"
    f2 = tmp_path / "IMG_0415.dng"
    f3 = tmp_path / "IMG_0416.jpg"
    for f in (f1, f2, f3):
        f.write_bytes(b"fake-image-bytes")

    # Make f3 read-only
    os.chmod(f3, 0o444)

    return [
        FileTarget(
            path=f1,
            is_writable=check_file_writable(f1),
            metadata={
                "EXIF:Copyright": "2019 John Doe",
                "EXIF:DateTimeOriginal": "2026:03:28 14:15:02",
                "Composite:GPSPosition": "30.0444 N, 31.2357 E",
                "GPS:GPSLatitude": 30.0444,
                "GPS:GPSLongitude": 31.2357,
                "IPTC:City": "Cairo",
            },
        ),
        FileTarget(
            path=f2,
            is_writable=check_file_writable(f2),
            metadata={
                "EXIF:Copyright": "2026 Studio",
                # No GPS tags on DNG
            },
        ),
        FileTarget(
            path=f3,
            is_writable=check_file_writable(f3),
            metadata={
                "EXIF:Copyright": "",
                "Composite:GPSPosition": "31.2001 N, 29.9187 E",
            },
        ),
    ]


def test_copyright_and_gps_plan_handles_readonly_and_gps_counts(tmp_path: Path) -> None:
    targets = _make_targets(tmp_path)
    ops = [
        Operation(
            OperationType.SET_COPYRIGHT, copyright=CopyrightConfig(value="2026 Studio")
        ),
        Operation(
            OperationType.SCRUB_GPS,
            scrub_gps=ScrubGpsConfig(remove_gps=True, remove_iptc_location=False),
        ),
    ]

    plan = build_change_plan(targets, ops)

    # Check read-only file is explicitly BLOCKED (M2-F01)
    f3_items = [i for i in plan.items if i.file_name == "IMG_0416.jpg"]
    assert all(i.status == ChangeStatus.BLOCKED for i in f3_items)

    # Check matching copyright on IMG_0415.dng is UNCHANGED
    f2_copy = next(
        i
        for i in plan.items
        if i.file_name == "IMG_0415.dng" and i.tag == "EXIF:Copyright"
    )
    assert f2_copy.status == ChangeStatus.UNCHANGED

    # Check DNG with no GPS shows explicit 'No GPS tags' (M2-F08)
    f2_gps = next(
        i for i in plan.items if i.file_name == "IMG_0415.dng" and "GPS" in i.tag
    )
    assert f2_gps.tag == "GPS group (No GPS tags)"
    assert f2_gps.status == ChangeStatus.UNCHANGED

    # Check IPTC City warning is raised when remove_iptc_location=False (M2-F02)
    iptc_row = next(s for s in plan.removal_scope if "IPTC location" in s.group_label)
    assert iptc_row.action == "KEEP"
    assert iptc_row.present_in_count == 1
    assert any("IPTC location" in w for w in plan.warnings)

    # Restore write permission for pytest tmp_path cleanup
    os.chmod(tmp_path / "IMG_0416.jpg", 0o644)


def test_date_shift_plan_computes_proposed_timestamps(tmp_path: Path) -> None:
    targets = _make_targets(tmp_path)
    ops = [
        Operation(
            OperationType.SHIFT_DATE,
            shift_date=ShiftDateConfig(hours=2, minutes=30, include_create_date=False),
        )
    ]

    plan = build_change_plan(targets, ops)
    f1_date = next(i for i in plan.items if i.file_name == "IMG_0412.jpg")
    assert f1_date.current_value == "2026:03:28 14:15:02"
    assert f1_date.proposed_value == "2026:03:28 16:45:02"
    assert f1_date.status == ChangeStatus.MODIFIED

    os.chmod(tmp_path / "IMG_0416.jpg", 0o644)


def test_scrub_plan_exposes_each_removed_location_field(tmp_path: Path) -> None:
    image = tmp_path / "located.jpg"
    image.write_bytes(b"fake-image-bytes")
    plan = build_change_plan(
        [
            FileTarget(
                path=image,
                metadata={"GPS:GPSLatitude": 30.0, "IPTC:City": "Cairo"},
            )
        ],
        [
            Operation(
                OperationType.SCRUB_GPS,
                scrub_gps=ScrubGpsConfig(
                    remove_gps=True,
                    remove_iptc_location=True,
                ),
            )
        ],
    )

    rows = {item.tag: item for item in plan.items}
    assert rows["GPS:GPSLatitude"].current_value == "30.0"
    assert rows["GPS:GPSLatitude"].proposed_value == "(removed)"
    assert rows["IPTC:City"].current_value == "Cairo"
    assert rows["IPTC:City"].proposed_value == "(removed)"


def test_execution_reconciles_invoked_verified_unchanged_and_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    targets = _make_targets(tmp_path)
    ops = [
        Operation(
            OperationType.SET_COPYRIGHT, copyright=CopyrightConfig(value="2026 Studio")
        )
    ]
    plan = build_change_plan(targets, ops)

    monkeypatch.setattr(
        "metalens.exiftool_writer.resolve_exiftool_binary", lambda _: "exiftool"
    )

    write_calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        target_file = Path(cmd[-1])
        if "-json" in cmd:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps(
                    [{"SourceFile": str(target_file), "EXIF:Copyright": "2026 Studio"}]
                ),
                stderr="",
            )
        # Simulate ExifTool creating a backup; the writer then reads the file back.
        write_calls.append(cmd)
        Path(f"{target_file}_original").write_bytes(b"backup")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)

    report = execute_change_plan(plan)
    assert report.selected_count == 3
    assert report.eligible_count == 2
    assert report.actionable_count == 1
    assert report.attempted_count == 1
    assert report.invocation_count == 1
    assert report.changed_count == 1
    assert report.unchanged_count == 1
    assert report.skipped_count == 1
    assert report.failed_count == 0
    assert write_calls == [
        ["exiftool", *plan.command_invocations[targets[0].path][0][1:]]
    ]
    assert [result.status.value for result in report.results] == [
        "CHANGED",
        "UNCHANGED",
        "SKIPPED",
    ]

    os.chmod(tmp_path / "IMG_0416.jpg", 0o644)


@pytest.mark.skipif(
    shutil.which("exiftool") is None, reason="Real exiftool binary not installed"
)
def test_real_exiftool_execution_on_disposable_file(tmp_path: Path) -> None:
    # Minimal 1x1 valid JPEG bytes
    minimal_jpeg = bytes.fromhex(
        "ffd8ffe000104a46494600010101004800480000ffdb004300080606070605080707070909080a0c140d0c0b0b0c1912130f"
        "141d1a1f1e1d1a1c1c20242e2720222c231c1c2837292c30313434341f27393d38323c2e333432ffdb0043010909090c0b0c"
        "180d0d1832211c21323232323232323232323232323232323232323232323232323232323232323232323232323232323232"
        "323232323232323232ffc00011080001000103012200021101031101ffc4001f0000010501010101010100000000000000"
        "000102030405060708090a0bffc400b5100002010303020403050504040000017d01020300041105122131410613516107"
        "227114328191a1082342b1c11552d1f02433627282090a161718191a25262728292a3435363738393a434445464748494a"
        "535455565758595a636465666768696a737475767778797a838485868788898a92939495969798999aa2a3a4a5a6a7a8a9"
        "aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faff"
        "da000c03010002110311003f00f7fa28a2803fffd9"
    )
    img = tmp_path / "disposable.jpg"
    img.write_bytes(minimal_jpeg)

    target = FileTarget(path=img, metadata={}, is_writable=True)
    plan = build_change_plan(
        [target],
        [
            Operation(
                OperationType.SET_COPYRIGHT,
                copyright=CopyrightConfig(value="2026 Studio"),
            )
        ],
    )
    report = execute_change_plan(plan)
    assert report.changed_count == 1
    assert (tmp_path / "disposable.jpg_original").exists()


def test_fill_empty_uses_literal_assignment_with_scoped_condition(tmp_path: Path) -> None:
    image = tmp_path / "-named image.jpg"
    image.write_bytes(b"image")
    plan = build_change_plan(
        [
            FileTarget(
                path=image,
                is_writable=True,
                metadata={"EXIF:Copyright": ""},
            )
        ],
        [
            Operation(
                OperationType.SET_COPYRIGHT,
                copyright=CopyrightConfig(
                    value="2026 Studio", overwrite_existing=False
                ),
            )
        ],
    )

    invocations = plan.command_invocations[image]
    assert len(invocations) == 1
    command = invocations[0]
    assert "-if" in command
    assert "not $EXIF:Copyright" in command
    assert "-EXIF:Copyright=2026 Studio" in command
    assert "-EXIF:Copyright<=2026 Studio" not in command
    assert command[-2:] == ["--", str(image)]
    assert "--" in plan.command_display


def test_fill_empty_guard_does_not_suppress_other_operations(tmp_path: Path) -> None:
    image = tmp_path / "multi.jpg"
    image.write_bytes(b"image")
    plan = build_change_plan(
        [
            FileTarget(
                path=image,
                is_writable=True,
                metadata={
                    "EXIF:Copyright": "",
                    "EXIF:DateTimeOriginal": "2026:03:28 14:15:02",
                },
            )
        ],
        [
            Operation(
                OperationType.SET_COPYRIGHT,
                copyright=CopyrightConfig(
                    value="2026 Studio", overwrite_existing=False
                ),
            ),
            Operation(
                OperationType.SHIFT_DATE,
                shift_date=ShiftDateConfig(hours=1),
            ),
        ],
    )

    commands = plan.command_invocations[image]
    assert len(commands) == 2
    assert all(command[-2:] == ["--", str(image)] for command in commands)
    guarded = next(command for command in commands if "-if" in command)
    unguarded = next(command for command in commands if "-if" not in command)
    assert "-EXIF:Copyright=2026 Studio" in guarded
    assert any(argument.startswith("-EXIF:DateTimeOriginal+=") for argument in unguarded)


def test_operation_accepts_feature_specific_extension_payload() -> None:
    payload = {"creator": "Example Author"}
    operation = Operation(
        OperationType.CORE_METADATA,
        extension_config=payload,
    )

    assert operation.op_type is OperationType.CORE_METADATA
    assert operation.extension_config is payload


def test_readback_mismatch_is_not_reported_as_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    image = tmp_path / "mismatch.jpg"
    image.write_bytes(b"image")
    plan = build_change_plan(
        [FileTarget(path=image, metadata={"EXIF:Copyright": "Old"})],
        [
            Operation(
                OperationType.SET_COPYRIGHT,
                copyright=CopyrightConfig(value="New"),
            )
        ],
    )
    monkeypatch.setattr(
        "metalens.exiftool_writer.resolve_exiftool_binary",
        lambda configured_path=None: "/tools/exiftool",
    )

    def fake_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if "-json" in cmd:
            output = json.dumps(
                [{"SourceFile": str(image), "EXIF:Copyright": "Still old"}]
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=output, stderr="")
        Path(f"{image}_original").write_bytes(b"backup")
        return subprocess.CompletedProcess(cmd, 0, stdout="write complete", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    report = execute_change_plan(plan, exiftool_path="/tools/exiftool")

    assert report.attempted_count == 1
    assert report.changed_count == 0
    assert report.verification_failed_count == 1
    assert report.results[0].status.value == "VERIFICATION_FAILED"
    assert "expected 'New'" in report.results[0].error_reason
