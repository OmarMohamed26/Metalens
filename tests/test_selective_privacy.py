from __future__ import annotations

from pathlib import Path

import pytest

from metalens.change_plan import build_change_plan
from metalens.operations import (
    ChangeStatus,
    FileTarget,
    Operation,
    OperationType,
    ScrubGpsConfig,
)


def target_with_private_metadata(path: Path) -> FileTarget:
    path.write_bytes(b"fixture")
    return FileTarget(
        path,
        {
            "GPS:GPSLatitude": 30.0,
            "GPS:GPSLongitude": 31.0,
            "EXIF:CameraSerialNumber": "camera-serial",
            "EXIF:LensSerialNumber": "lens-serial",
            "IPTC:City": "Alexandria",
            "XMP-photoshop:City": "Alexandria",
            "XMP-iptcCore:Location": "Corniche",
            "EXIF:ImageUniqueID": "unique-id",
            "XMP-dc:Creator": "Photographer",
            "ICC_Profile:ProfileDescription": "sRGB IEC61966-2.1",
            "MakerNotes:SerialNumber": "maker-notes-serial",
        },
    )


def test_all_six_selective_scopes_are_separately_planned_and_mapped(tmp_path: Path) -> None:
    image = tmp_path / "private.jpg"
    target = target_with_private_metadata(image)
    config = ScrubGpsConfig(
        remove_gps=True,
        remove_camera_serial=True,
        remove_iptc_location=True,
        remove_xmp_location=True,
        sensitive_tags=("EXIF:ImageUniqueID",),
        metadata_groups=("XMP-dc",),
        remove_icc_profile=False,
    )
    plan = build_change_plan([target], [Operation(OperationType.SCRUB_GPS, scrub_gps=config)])

    rows = {item.tag: item for item in plan.items}
    for tag in (
        "GPS:GPSLatitude", "GPS:GPSLongitude",
        "EXIF:CameraSerialNumber", "EXIF:LensSerialNumber",
        "IPTC:City", "XMP-photoshop:City", "XMP-iptcCore:Location",
        "EXIF:ImageUniqueID", "XMP-dc:Creator",
    ):
        assert rows[tag].status is ChangeStatus.REMOVED
        assert rows[tag].proposed_value == "(removed)"

    scopes = {item.group_label: item for item in plan.removal_scope}
    assert len(plan.removal_scope) == 7
    assert scopes["GPS metadata (position, altitude, timestamp, datum)"].action == "REMOVE"
    assert scopes["Camera/device identifiers (camera and lens serial numbers)"].action == "REMOVE"
    assert scopes["IPTC location information"].action == "REMOVE"
    assert scopes["XMP location information"].action == "REMOVE"
    assert scopes["Other explicitly selected sensitive tags"].action == "REMOVE"
    assert scopes["Selected metadata groups: XMP-dc"].action == "REMOVE"
    assert scopes["ICC color profile"].action == "KEEP"

    command = plan.command_invocations[image][0]
    assert "-GPS:all=" in command
    assert "-EXIF:CameraSerialNumber=" in command
    assert "-EXIF:LensSerialNumber=" in command
    assert "-IPTC:City=" in command
    assert "-XMP-photoshop:City=" in command
    assert "-XMP-iptcCore:Location=" in command
    assert "-EXIF:ImageUniqueID=" in command
    assert "-XMP-dc:all=" in command
    assert "-ICC_Profile=" not in command
    assert "-MakerNotes:all=" not in command
    assert any("not secure sanitization" in warning for warning in plan.warnings)
    assert any("_original backups may retain" in warning for warning in plan.warnings)


def test_default_privacy_config_preserves_icc_and_unselected_metadata(tmp_path: Path) -> None:
    image = tmp_path / "private.jpg"
    target = target_with_private_metadata(image)
    plan = build_change_plan(
        [target],
        [Operation(OperationType.SCRUB_GPS, scrub_gps=ScrubGpsConfig(remove_gps=True))],
    )
    scopes = {item.group_label: item for item in plan.removal_scope}
    assert scopes["ICC color profile"].action == "KEEP"
    assert scopes["Camera/device identifiers (camera and lens serial numbers)"].action == "KEEP"
    assert scopes["IPTC location information"].action == "KEEP"
    assert scopes["XMP location information"].action == "KEEP"
    rows = {item.tag: item for item in plan.items}
    assert rows["EXIF:CameraSerialNumber"].status is ChangeStatus.UNCHANGED
    assert rows["IPTC:City"].status is ChangeStatus.UNCHANGED
    assert rows["XMP-photoshop:City"].status is ChangeStatus.UNCHANGED
    assert rows["ICC_Profile"].status is ChangeStatus.UNCHANGED
    command = plan.command_invocations[image][0]
    assert "-GPS:all=" in command
    assert not any(argument.startswith("-ICC_Profile") for argument in command)
    assert "-IPTC:City=" not in command
    assert "-XMP-photoshop:City=" not in command


def test_explicit_icc_scope_is_removed_only_when_profile_presence_is_known(tmp_path: Path) -> None:
    image = tmp_path / "private.jpg"
    target = target_with_private_metadata(image)
    plan = build_change_plan(
        [target],
        [
            Operation(
                OperationType.SCRUB_GPS,
                scrub_gps=ScrubGpsConfig(remove_gps=False, remove_icc_profile=True),
            )
        ],
    )
    row = next(item for item in plan.items if item.tag == "ICC_Profile")
    assert row.status is ChangeStatus.REMOVED
    assert "-ICC_Profile=" in plan.command_invocations[image][0]
    assert {item.group_label: item for item in plan.removal_scope}["ICC color profile"].action == "REMOVE"

    image2 = tmp_path / "unknown.jpg"
    image2.write_bytes(b"fixture")
    unknown_plan = build_change_plan(
        [FileTarget(image2, {})],
        [
            Operation(
                OperationType.SCRUB_GPS,
                scrub_gps=ScrubGpsConfig(remove_gps=False, remove_icc_profile=True),
            )
        ],
    )
    unknown = next(item for item in unknown_plan.items if item.tag == "ICC_Profile")
    assert unknown.status is ChangeStatus.BLOCKED
    assert unknown_plan.command_invocations[image2] == []

    image3 = tmp_path / "known-no-profile.jpg"
    image3.write_bytes(b"fixture")
    known_absent_plan = build_change_plan(
        [FileTarget(image3, {"ICC_Profile": None})],
        [
            Operation(
                OperationType.SCRUB_GPS,
                scrub_gps=ScrubGpsConfig(remove_gps=False, remove_icc_profile=True),
            )
        ],
    )
    known_absent = next(item for item in known_absent_plan.items if item.tag == "ICC_Profile")
    assert known_absent.status is ChangeStatus.UNCHANGED
    assert known_absent.current_value == "absent"
    assert known_absent_plan.command_invocations[image3] == []



def test_selected_metadata_group_also_covers_location_tags_in_that_group(
    tmp_path: Path,
) -> None:
    image = tmp_path / "iptc-group.jpg"
    target = target_with_private_metadata(image)
    plan = build_change_plan(
        [target],
        [
            Operation(
                OperationType.SCRUB_GPS,
                scrub_gps=ScrubGpsConfig(
                    remove_gps=False,
                    metadata_groups=("IPTC",),
                ),
            )
        ],
    )
    rows = {item.tag: item for item in plan.items}
    assert rows["IPTC:City"].status is ChangeStatus.REMOVED
    assert rows["IPTC:City"].proposed_value == "(removed)"
    command = plan.command_invocations[image][0]
    assert "-IPTC:all=" in command


def test_selected_exact_sensitive_tag_overrides_unselected_parent_scope(
    tmp_path: Path,
) -> None:
    image = tmp_path / "serial-exact.jpg"
    target = target_with_private_metadata(image)
    plan = build_change_plan(
        [target],
        [
            Operation(
                OperationType.SCRUB_GPS,
                scrub_gps=ScrubGpsConfig(
                    remove_gps=False,
                    remove_camera_serial=False,
                    sensitive_tags=("EXIF:CameraSerialNumber",),
                ),
            )
        ],
    )
    serial_row = next(item for item in plan.items if item.tag == "EXIF:CameraSerialNumber")
    assert serial_row.status is ChangeStatus.REMOVED
    assert "-EXIF:CameraSerialNumber=" in plan.command_invocations[image][0]

def test_group_and_sensitive_tag_validation_rejects_unsafe_bulk_deletion() -> None:
    with pytest.raises(ValueError, match="Unsafe or invalid"):
        ScrubGpsConfig(sensitive_tags=("EXIF:all",))
    with pytest.raises(ValueError, match="Unsafe or invalid"):
        ScrubGpsConfig(sensitive_tags=("ICC_Profile:ProfileDescription",))
    with pytest.raises(ValueError, match="Unsupported or unsafe"):
        ScrubGpsConfig(metadata_groups=("MakerNotes",))
    with pytest.raises(ValueError, match="Unsupported or unsafe"):
        ScrubGpsConfig(metadata_groups=("EXIF",))
    with pytest.raises(ValueError, match="Unsupported or unsafe"):
        ScrubGpsConfig(metadata_groups=("XMP",))
    with pytest.raises(ValueError, match="duplicate"):
        ScrubGpsConfig(metadata_groups=("XMP-dc", "XMP-dc"))


def test_unsupported_format_and_read_only_files_are_blocked(tmp_path: Path) -> None:
    pdf = tmp_path / "private.pdf"
    pdf.write_bytes(b"fixture")
    target = FileTarget(pdf, {"GPS:GPSLatitude": 10.0, "IPTC:City": "Alexandria"})
    plan = build_change_plan(
        [target],
        [
            Operation(
                OperationType.SCRUB_GPS,
                scrub_gps=ScrubGpsConfig(remove_gps=True, remove_iptc_location=True),
            )
        ],
    )
    assert all(
        item.status is ChangeStatus.BLOCKED
        for item in plan.items
        if item.tag in {"GPS:GPSLatitude", "IPTC:City"}
    )
    assert plan.command_invocations[pdf] == []

    jpeg = tmp_path / "readonly.jpg"
    jpeg.write_bytes(b"fixture")
    read_only = FileTarget(jpeg, {"IPTC:City": "Alexandria"}, is_writable=False)
    blocked = build_change_plan(
        [read_only],
        [
            Operation(
                OperationType.SCRUB_GPS,
                scrub_gps=ScrubGpsConfig(remove_gps=False, remove_iptc_location=True),
            )
        ],
    )
    assert next(item for item in blocked.items if item.tag == "IPTC:City").status is ChangeStatus.BLOCKED
    assert blocked.command_invocations[jpeg] == []


def test_raw_rendering_and_icc_are_not_removed_by_selected_xmp_group(tmp_path: Path) -> None:
    raw = tmp_path / "camera.dng"
    target = target_with_private_metadata(raw)
    plan = build_change_plan(
        [target],
        [
            Operation(
                OperationType.SCRUB_GPS,
                scrub_gps=ScrubGpsConfig(
                    remove_gps=False,
                    metadata_groups=("XMP-dc",),
                ),
            )
        ],
    )
    command = plan.command_invocations[raw][0]
    assert "-XMP-dc:all=" in command
    assert not any(argument.startswith("-ICC_Profile") for argument in command)
    assert not any(argument.startswith("-MakerNotes") for argument in command)
    assert "-EXIF:all=" not in command
