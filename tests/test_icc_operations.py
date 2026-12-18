from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from metalens.change_plan import build_change_plan
from metalens.exiftool_writer import execute_change_plan
from metalens.icc_profiles import (
    IccProfileError,
    inspect_embedded_icc_profile,
    load_icc_profile_file,
    parse_icc_profile,
)
from metalens.operations import (
    ChangeStatus,
    CopyrightConfig,
    ExecutionStatus,
    FileTarget,
    ICCProfileConfig,
    ICCProfileSourceKind,
    Operation,
    OperationType,
    ScrubGpsConfig,
)


def make_icc_profile(color_space: bytes = b"RGB ") -> bytes:
    data = bytearray(128)
    data[0:4] = (128).to_bytes(4, "big")
    data[8:12] = bytes((4, 0x30, 0, 0))
    data[12:16] = b"mntr"
    data[16:20] = color_space
    data[20:24] = b"XYZ "
    data[36:40] = b"acsp"
    return bytes(data)


def test_icc_profile_header_validation_and_hash(tmp_path: Path) -> None:
    profile = make_icc_profile()
    info = parse_icc_profile(profile)
    assert info.declared_size == 128
    assert info.version == "4.3.0"
    assert info.color_space == "RGB"
    assert len(info.sha256) == 64

    path = tmp_path / "display profile.icc"
    path.write_bytes(profile)
    loaded, loaded_info = load_icc_profile_file(path)
    assert loaded == profile
    assert loaded_info.sha256 == info.sha256

    with pytest.raises(IccProfileError, match="128-byte"):
        parse_icc_profile(b"short")
    invalid_signature = bytearray(profile)
    invalid_signature[36:40] = b"nope"
    with pytest.raises(IccProfileError, match="acsp"):
        parse_icc_profile(bytes(invalid_signature))
    invalid_size = bytearray(profile)
    invalid_size[0:4] = (256).to_bytes(4, "big")
    with pytest.raises(IccProfileError, match="only 128"):
        parse_icc_profile(bytes(invalid_size))


def test_icc_import_plan_uses_safe_file_argument_and_warns_about_color(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "wide gamut profile.icc"
    profile_path.write_bytes(make_icc_profile())
    image = tmp_path / "image file.jpg"
    image.write_bytes(b"fixture")
    plan = build_change_plan(
        [FileTarget(image, {"ICC_Profile:ProfileDescription": "Existing sRGB"})],
        [
            Operation(
                OperationType.SET_ICC_PROFILE,
                icc_profile=ICCProfileConfig(profile_path),
            )
        ],
    )
    row = next(item for item in plan.items if item.tag == "ICC_Profile")
    assert row.status is ChangeStatus.MODIFIED
    assert row.current_value == "present"
    assert row.proposed_value.startswith("SHA256:")
    assert any("change how colors are interpreted" in warning for warning in plan.warnings)
    invocation = plan.command_invocations[image][0]
    assert f"-ICC_Profile<={profile_path.resolve()}" in invocation
    assert "--" in invocation
    assert str(image) in invocation


def test_icc_invalid_source_and_incompatible_target_are_blocked(tmp_path: Path) -> None:
    invalid = tmp_path / "bad.icc"
    invalid.write_bytes(b"bad")
    cr3 = tmp_path / "raw.cr3"
    cr3.write_bytes(b"fixture")
    plan = build_change_plan(
        [FileTarget(cr3, {})],
        [Operation(OperationType.SET_ICC_PROFILE, icc_profile=ICCProfileConfig(invalid))],
    )
    row = next(item for item in plan.items if item.tag == "ICC_Profile")
    assert row.status is ChangeStatus.BLOCKED
    assert "128-byte" in row.note
    assert plan.command_invocations[cr3] == []

    valid = tmp_path / "valid.icc"
    valid.write_bytes(make_icc_profile())
    plan = build_change_plan(
        [FileTarget(cr3, {})],
        [Operation(OperationType.SET_ICC_PROFILE, icc_profile=ICCProfileConfig(valid))],
    )
    assert next(item for item in plan.items if item.tag == "ICC_Profile").status is ChangeStatus.BLOCKED



def test_incompatible_icc_color_space_is_blocked_even_with_other_changes(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "cmyk profile.icc"
    profile_path.write_bytes(make_icc_profile(b"CMYK"))
    image = tmp_path / "rgb target.jpg"
    image.write_bytes(b"fixture")
    plan = build_change_plan(
        [FileTarget(image, {"File:ColorType": "RGB Color"})],
        [
            Operation(
                OperationType.SET_ICC_PROFILE,
                icc_profile=ICCProfileConfig(profile_path),
            ),
            Operation(
                OperationType.SET_COPYRIGHT,
                copyright=CopyrightConfig("MetaLens"),
            ),
        ],
    )
    icc_row = next(item for item in plan.items if item.tag == "ICC_Profile")
    assert icc_row.status is ChangeStatus.BLOCKED
    assert "color-space mismatch" in icc_row.note
    command = plan.command_invocations[image][0]
    assert "-EXIF:Copyright=MetaLens" in command
    assert not any(argument.startswith("-ICC_Profile<=") for argument in command)

def test_copy_from_compatible_file_requires_confirmed_profile_and_uses_tagsfromfile(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.jpg"
    target = tmp_path / "target.png"
    source.write_bytes(b"source")
    target.write_bytes(b"target")
    config = ICCProfileConfig(
        source_path=source,
        source_kind=ICCProfileSourceKind.COPY_FROM_FILE,
        source_metadata={
            "ICC_Profile:ProfileDescription": "Display P3",
            "ICC-header:ColorSpace": "RGB",
        },
        profile_sha256=parse_icc_profile(make_icc_profile()).sha256,
    )
    plan = build_change_plan(
        [FileTarget(target, {})],
        [Operation(OperationType.SET_ICC_PROFILE, icc_profile=config)],
    )
    row = next(item for item in plan.items if item.tag == "ICC_Profile")
    assert row.status is ChangeStatus.MODIFIED
    assert plan.command_invocations[target][0][:3] == [
        "exiftool", "-tagsFromFile", str(source.resolve())
    ]

    no_profile = ICCProfileConfig(
        source_path=source,
        source_kind=ICCProfileSourceKind.COPY_FROM_FILE,
    )
    blocked = build_change_plan(
        [FileTarget(target, {})],
        [Operation(OperationType.SET_ICC_PROFILE, icc_profile=no_profile)],
    )
    assert next(item for item in blocked.items if item.tag == "ICC_Profile").status is ChangeStatus.BLOCKED

    unvalidated = ICCProfileConfig(
        source_path=source,
        source_kind=ICCProfileSourceKind.COPY_FROM_FILE,
        source_metadata={"ICC_Profile:ProfileDescription": "Display P3"},
    )
    unvalidated_plan = build_change_plan(
        [FileTarget(target, {})],
        [Operation(OperationType.SET_ICC_PROFILE, icc_profile=unvalidated)],
    )
    unvalidated_row = next(item for item in unvalidated_plan.items if item.tag == "ICC_Profile")
    assert unvalidated_row.status is ChangeStatus.BLOCKED
    assert "SHA-256 digest" in unvalidated_row.note


def test_embedded_icc_inspection_reports_present_absent_and_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    image = tmp_path / "-profile source.jpg"
    image.write_bytes(b"fixture")
    calls: list[list[str]] = []

    def fake_run(command: list[str], **_: object) -> subprocess.CompletedProcess:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=make_icc_profile(), stderr=b"")

    monkeypatch.setattr("metalens.icc_profiles.subprocess.run", fake_run)
    result = inspect_embedded_icc_profile(image, exiftool_path="exiftool")
    assert result.present and result.info is not None
    assert "RGB" in result.detail
    assert "--" in calls[0]

    monkeypatch.setattr(
        "metalens.icc_profiles.subprocess.run",
        lambda command, **_: subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b""),
    )
    absent = inspect_embedded_icc_profile(image)
    assert not absent.present and absent.info is None

    monkeypatch.setattr(
        "metalens.icc_profiles.subprocess.run",
        lambda command, **_: subprocess.CompletedProcess(command, 0, stdout=b"bad", stderr=b""),
    )
    invalid = inspect_embedded_icc_profile(image)
    assert invalid.present and invalid.info is None


def test_icc_writer_verifies_profile_bytes_and_backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = make_icc_profile()
    profile_path = tmp_path / "profile.icc"
    profile_path.write_bytes(profile)
    image = tmp_path / "image.jpg"
    image.write_bytes(b"fixture")
    plan = build_change_plan(
        [FileTarget(image, {})],
        [Operation(OperationType.SET_ICC_PROFILE, icc_profile=ICCProfileConfig(profile_path))],
    )
    monkeypatch.setattr("metalens.exiftool_writer.resolve_exiftool_binary", lambda _: "exiftool")

    def fake_run(command: list[str], **_: object) -> subprocess.CompletedProcess:
        if "-icc_profile" in command and "-b" in command:
            return subprocess.CompletedProcess(command, 0, stdout=profile, stderr=b"")
        if "-json" in command:
            return subprocess.CompletedProcess(
                command, 0,
                stdout=json.dumps([{"SourceFile": str(image)}]),
                stderr="",
            )
        Path(f"{image}_original").write_bytes(b"backup")
        return subprocess.CompletedProcess(command, 0, stdout="1 image files updated", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    report = execute_change_plan(plan)
    assert report.changed_count == 1
    assert report.results[0].status is ExecutionStatus.CHANGED
    assert report.results[0].backup_path == Path(f"{image}_original")


def test_icc_readback_mismatch_is_verification_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = make_icc_profile()
    different = make_icc_profile(b"GRAY")
    source = tmp_path / "profile.icc"
    source.write_bytes(profile)
    image = tmp_path / "image.jpg"
    image.write_bytes(b"fixture")
    plan = build_change_plan(
        [FileTarget(image, {})],
        [Operation(OperationType.SET_ICC_PROFILE, icc_profile=ICCProfileConfig(source))],
    )
    monkeypatch.setattr("metalens.exiftool_writer.resolve_exiftool_binary", lambda _: "exiftool")

    def fake_run(command: list[str], **_: object) -> subprocess.CompletedProcess:
        if "-icc_profile" in command and "-b" in command:
            return subprocess.CompletedProcess(command, 0, stdout=different, stderr=b"")
        if "-json" in command:
            return subprocess.CompletedProcess(
                command, 0,
                stdout=json.dumps([{"SourceFile": str(image)}]), stderr="",
            )
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    report = execute_change_plan(plan)
    assert report.verification_failed_count == 1
    assert report.results[0].status is ExecutionStatus.VERIFICATION_FAILED
    assert "SHA-256" in report.results[0].error_reason


def test_plan_rejects_simultaneous_icc_replacement_and_explicit_removal(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "profile.icc"
    profile_path.write_bytes(make_icc_profile())
    image = tmp_path / "image.jpg"
    image.write_bytes(b"fixture")
    operations = [
        Operation(
            OperationType.SCRUB_GPS,
            scrub_gps=ScrubGpsConfig(remove_gps=False, remove_icc_profile=True),
        ),
        Operation(
            OperationType.SET_ICC_PROFILE,
            icc_profile=ICCProfileConfig(profile_path),
        ),
    ]
    with pytest.raises(ValueError, match="cannot be removed and imported/replaced"):
        build_change_plan([FileTarget(image, {})], operations)
