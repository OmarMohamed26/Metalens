"""Helpers for detecting ExifTool and guiding users through installation."""

import platform
import shutil


def find_exiftool() -> str | None:
    """Return ExifTool's executable path when it is available on PATH."""
    return shutil.which("exiftool")


def installation_instructions(system_name: str | None = None) -> str:
    """Return concise ExifTool installation guidance for the current OS."""
    system = system_name or platform.system()

    if system == "Windows":
        return (
            "Download the Windows executable from https://exiftool.org/. "
            "Rename exiftool(-k).exe to exiftool.exe, add its folder to PATH, "
            "then restart Metalens."
        )
    if system == "Darwin":
        return (
            "Install ExifTool with Homebrew by running `brew install exiftool` "
            "in Terminal. See https://brew.sh/ to install Homebrew."
        )
    if system == "Linux":
        return (
            "Install ExifTool using your distribution's package manager. "
            "On Debian or Ubuntu, run `sudo apt install libimage-exiftool-perl`, "
            "or on Fedora, run `sudo dnf install perl-Image-ExifTool`. "
            "Then restart Metalens."
        )
    return (
        "Install ExifTool using the instructions for your operating system "
        "at https://exiftool.org/, then restart Metalens."
    )
