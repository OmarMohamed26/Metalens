"""Parse ExifTool JSON output for display in the comparison table."""

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class MetadataFile:
    """Metadata values extracted from a single file."""

    path: str
    tags: dict[str, object]


def parse_metadata_json(output: bytes) -> list[MetadataFile]:
    """Parse ExifTool's JSON output into file records."""
    try:
        decoded = json.loads(output)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("ExifTool returned invalid JSON.") from error

    if not isinstance(decoded, list):
        raise ValueError("Expected ExifTool to return a JSON array.")

    records: list[MetadataFile] = []
    for index, item in enumerate(decoded, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Metadata entry {index} is not a JSON object.")

        path = item.get("SourceFile")
        if not isinstance(path, str):
            raise ValueError(f"Metadata entry {index} has no source file path.")

        tags = {key: value for key, value in item.items() if key != "SourceFile"}
        records.append(MetadataFile(path=path, tags=tags))

    return records


def metadata_columns(records: list[MetadataFile]) -> list[str]:
    """Return the sorted union of metadata tags present in the records."""
    return sorted({tag for record in records for tag in record.tags})


def format_metadata_value(value: object) -> str:
    """Convert a JSON metadata value into readable table text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)
