"""Tests for parsing and formatting ExifTool metadata."""

import pytest

from metalens.metadata import (
    GroupingPolicy,
    MetadataFile,
    format_metadata_value,
    metadata_category,
    metadata_column_labels,
    metadata_columns,
    metadata_group,
    parse_metadata_json,
)


def test_parses_file_records_and_metadata_tags() -> None:
    records = parse_metadata_json(
        b'[{"SourceFile":"/photos/one.jpg","EXIF:Make":"Canon","EXIF:ISO":100}]'
    )

    assert records == [
        MetadataFile(
            path="/photos/one.jpg",
            tags={"EXIF:Make": "Canon", "EXIF:ISO": 100},
        )
    ]


def test_file_categories_group_known_formats_and_fallback_by_extension() -> None:
    assert metadata_category("/photos/portrait.JPG") == "Images"
    assert metadata_category("/documents/report.pdf") == "Documents"
    assert metadata_category("/slides/lecture.pptx") == "Presentations"
    assert metadata_category("/sheets/budget.xlsx") == "Spreadsheets"
    assert metadata_category("/misc/data.custom") == "Other (.custom)"
    assert metadata_category("/misc/README") == "Other (no extension)"


def test_extension_grouping_is_case_insensitive_and_handles_missing_extensions() -> (
    None
):
    assert metadata_group("/photos/portrait.JPG", GroupingPolicy.EXTENSION) == ".jpg"
    assert metadata_group("/documents/report.PDF", GroupingPolicy.EXTENSION) == ".pdf"
    assert (
        metadata_group("/documents/README", GroupingPolicy.EXTENSION) == "No extension"
    )


def test_metadata_columns_are_union_of_all_file_tags() -> None:
    records = [
        MetadataFile(path="one.jpg", tags={"EXIF:Make": "Canon"}),
        MetadataFile(path="two.jpg", tags={"EXIF:Model": "D750"}),
    ]

    assert metadata_columns(records) == ["EXIF:Make", "EXIF:Model"]


def test_metadata_columns_hide_version_and_system_file_details() -> None:
    record = MetadataFile(
        path="one.jpg",
        tags={
            "ExifTool:ExifToolVersion": "13.42",
            "File:FileName": "one.jpg",
            "File:FilePermissions": "rw-r--r--",
            "File:FileType": "JPEG",
            "File:FileTypeExtension": "jpg",
            "EXIF:Make": "Canon",
        },
    )

    assert metadata_columns([record]) == ["File:FileType", "EXIF:Make"]


def test_humanizes_tag_names_and_only_keeps_namespace_for_collisions() -> None:
    tags = [
        "Composite:ImageSize",
        "EXIF:DateTimeOriginal",
        "XMP:DateTimeOriginal",
        "EXIF:GPSLatitude",
    ]

    assert metadata_column_labels(tags) == {
        "Composite:ImageSize": "Image Size",
        "EXIF:DateTimeOriginal": "Date Time Original (EXIF)",
        "XMP:DateTimeOriginal": "Date Time Original (XMP)",
        "EXIF:GPSLatitude": "GPS Latitude",
    }


def test_exif_ifd_group_is_not_shown() -> None:
    record = MetadataFile(
        path="one.jpg",
        tags={"ExifIFD:ExposureTime": "1/100", "EXIF:Make": "Canon"},
    )

    assert metadata_columns([record]) == ["EXIF:Make"]


def test_rejects_invalid_exiftool_json() -> None:
    with pytest.raises(ValueError, match="invalid JSON"):
        parse_metadata_json(b"not json")


def test_rejects_entries_without_a_source_file() -> None:
    with pytest.raises(ValueError, match="no source file path"):
        parse_metadata_json(b'[{"EXIF:Make":"Canon"}]')


def test_formats_metadata_values_for_table_cells() -> None:
    assert format_metadata_value(None) == ""
    assert format_metadata_value("Canon") == "Canon"
    assert format_metadata_value(["red", "green"]) == '["red", "green"]'
