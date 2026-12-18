"""ICC profile validation and ExifTool-backed profile inspection helpers."""

from __future__ import annotations

import hashlib
import subprocess
from dataclasses import dataclass
from pathlib import Path


ICC_MINIMUM_HEADER_SIZE = 128
ICC_SIGNATURE = b"acsp"
ICC_WRITABLE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".tif", ".tiff", ".png"})


class IccProfileError(ValueError):
    """An ICC profile is missing, malformed, or cannot be inspected."""


@dataclass(frozen=True)
class IccProfileInfo:
    declared_size: int
    version: str
    device_class: str
    color_space: str
    connection_space: str
    profile_id: str
    sha256: str


@dataclass(frozen=True)
class IccProfileInspection:
    present: bool
    info: IccProfileInfo | None
    detail: str


def parse_icc_profile(data: bytes) -> IccProfileInfo:
    """Validate the ICC header signature and declared profile length."""
    if len(data) < ICC_MINIMUM_HEADER_SIZE:
        raise IccProfileError("ICC profile is shorter than the required 128-byte header.")
    declared_size = int.from_bytes(data[0:4], "big")
    if declared_size < ICC_MINIMUM_HEADER_SIZE:
        raise IccProfileError("ICC profile declares an invalid size smaller than 128 bytes.")
    if declared_size > len(data):
        raise IccProfileError(
            f"ICC profile declares {declared_size} bytes but only {len(data)} bytes are available."
        )
    if data[36:40] != ICC_SIGNATURE:
        raise IccProfileError("ICC profile header is missing the 'acsp' signature.")

    version_raw = data[8:12]
    version = f"{version_raw[0]}.{version_raw[1] >> 4}.{version_raw[1] & 0x0F}"
    profile_id = data[84:100].hex()
    return IccProfileInfo(
        declared_size=declared_size,
        version=version,
        device_class=data[12:16].decode("ascii", errors="replace").strip(),
        color_space=data[16:20].decode("ascii", errors="replace").strip(),
        connection_space=data[20:24].decode("ascii", errors="replace").strip(),
        profile_id=profile_id,
        sha256=hashlib.sha256(data[:declared_size]).hexdigest(),
    )


def load_icc_profile_file(path: Path) -> tuple[bytes, IccProfileInfo]:
    source = Path(path)
    if source.suffix.casefold() not in {".icc", ".icm"}:
        raise IccProfileError("Choose an ICC/ICM profile file (.icc or .icm).")
    try:
        data = source.read_bytes()
    except OSError as error:
        raise IccProfileError(f"Could not read ICC profile file {source}: {error}.") from error
    return data, parse_icc_profile(data)


def inspect_embedded_icc_profile(
    file_path: Path,
    *,
    exiftool_path: str = "exiftool",
) -> IccProfileInspection:
    """Extract and validate an embedded ICC block through ExifTool.

    Uses argument arrays and -- so paths containing spaces or beginning with
    a dash are handled safely. This helper is suitable for source selectors
    and target detection before a plan is built.
    """
    target = Path(file_path)
    try:
        process = subprocess.run(
            [exiftool_path, "-icc_profile", "-b", "--", str(target)],
            capture_output=True,
            check=False,
        )
    except OSError as error:
        raise IccProfileError(f"Could not start ExifTool: {error}.") from error
    if process.returncode != 0:
        detail = process.stderr.decode("utf-8", errors="replace").strip()
        raise IccProfileError(detail or f"ExifTool could not inspect {target}.")
    if not process.stdout:
        return IccProfileInspection(False, None, "No embedded ICC profile was found.")
    try:
        info = parse_icc_profile(process.stdout)
    except IccProfileError as error:
        return IccProfileInspection(True, None, f"An embedded ICC block was found but could not be validated: {error}")
    return IccProfileInspection(True, info, f"ICC profile detected (version {info.version}, {info.color_space}).")


def infer_color_space(metadata: dict[str, object]) -> str | None:
    """Infer a target image color space from common ExifTool metadata."""
    raw = metadata.get("File:ColorType") or metadata.get("File:ColorComponents")
    if raw is None:
        raw = metadata.get("ICC-header:ColorSpace")
    if raw is None:
        return None
    value = str(raw).strip().casefold()
    if "cmyk" in value:
        return "CMYK"
    if "gray" in value or "grey" in value or value in {"1", "2"}:
        return "GRAY"
    if "rgb" in value or value in {"3"}:
        return "RGB"
    if "lab" in value:
        return "Lab"
    if "xyz" in value:
        return "XYZ"
    return None


def profile_color_space_from_metadata(metadata: dict[str, object]) -> str | None:
    """Read the ICC header color-space signature from an extracted snapshot."""
    raw = metadata.get("ICC-header:ColorSpace") or metadata.get("ICC_Profile:ColorSpace")
    if raw is None:
        return None
    value = str(raw).strip().upper()
    return value if value else None
