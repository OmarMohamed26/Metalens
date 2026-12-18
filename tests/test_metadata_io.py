"""Tests for importing and exporting metadata in JSON and CSV formats."""

import json

import pytest

from metalens.metadata import MetadataFile
from metalens.metadata_io import (
    load_metadata_export,
    parse_metadata_csv,
    serialize_metadata_csv,
    serialize_metadata_json,
)


def test_json_export_round_trips_typed_metadata(tmp_path) -> None:
    records = [
        MetadataFile(
            path="/photos/one image.jpg",
            tags={
                "EXIF:ISO": 100,
                "EXIF:Make": "Café Camera",
                "XMP:Subjects": ["Travel", "Family"],
                "EXIF:Optional": None,
            },
        )
    ]
    json_path = tmp_path / "comparison.json"
    json_path.write_text(serialize_metadata_json(records), encoding="utf-8")

    assert load_metadata_export(json_path) == records


def test_csv_export_round_trips_paths_and_text_values(tmp_path) -> None:
    records = [
        MetadataFile(
            path="/photos/one, image.jpg",
            tags={"EXIF:Make": "Canon, Inc.", "XMP:Caption": "First line\nSecond"},
        ),
        MetadataFile(
            path="/photos/two.jpg",
            tags={"EXIF:Make": "Nikon"},
        ),
    ]
    csv_path = tmp_path / "comparison.csv"
    csv_path.write_text(serialize_metadata_csv(records), encoding="utf-8")

    assert load_metadata_export(csv_path) == [
        MetadataFile(
            path="/photos/one, image.jpg",
            tags={"EXIF:Make": "Canon, Inc.", "XMP:Caption": "First line\nSecond"},
        ),
        MetadataFile(path="/photos/two.jpg", tags={"EXIF:Make": "Nikon"}),
    ]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "header row"),
        ("EXIF:Make\nCanon\n", "SourceFile"),
        ("SourceFile,EXIF:Make,EXIF:Make\n/path/image.jpg,Canon,Nikon\n", "duplicate"),
        ("SourceFile,EXIF:Make\n,Canon\n", "source file path"),
        ("SourceFile,EXIF:Make\n/path/image.jpg,Canon,Extra\n", "extra values"),
    ],
)
def test_csv_import_rejects_malformed_data(content: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_metadata_csv(content)


def test_json_export_uses_exiftool_source_file_shape() -> None:
    result = serialize_metadata_json(
        [MetadataFile(path="/photos/image.jpg", tags={"EXIF:ISO": 100})]
    )

    assert json.loads(result) == [{"EXIF:ISO": 100, "SourceFile": "/photos/image.jpg"}]
