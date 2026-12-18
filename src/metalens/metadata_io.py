"""Import and export ExifTool metadata records as JSON or CSV."""

import csv
import io
import json
from pathlib import Path

from metalens.metadata import MetadataFile, format_metadata_value, parse_metadata_json


def load_metadata_export(path: Path) -> list[MetadataFile]:
    """Load an ExifTool-style JSON or wide CSV metadata export."""
    suffix = path.suffix.casefold()
    if suffix == ".json":
        return parse_metadata_json(path.read_bytes())
    if suffix == ".csv":
        return parse_metadata_csv(path.read_text(encoding="utf-8-sig"))
    raise ValueError("Choose a metadata export with a .json or .csv extension.")


def parse_metadata_csv(content: str) -> list[MetadataFile]:
    """Parse wide CSV data with a SourceFile column and metadata tag columns."""
    reader = csv.DictReader(io.StringIO(content))
    fieldnames = reader.fieldnames
    if not fieldnames:
        raise ValueError("The CSV file has no header row.")
    if len(fieldnames) != len(set(fieldnames)):
        raise ValueError("The CSV file has duplicate column names.")
    if any(not fieldname for fieldname in fieldnames):
        raise ValueError("The CSV file has an empty column name.")
    if "SourceFile" not in fieldnames:
        raise ValueError("The CSV file must contain a SourceFile column.")

    records: list[MetadataFile] = []
    try:
        for row_number, row in enumerate(reader, start=2):
            if None in row:
                raise ValueError(f"CSV row {row_number} has extra values.")
            path = row.get("SourceFile")
            if not isinstance(path, str) or not path.strip():
                raise ValueError(f"CSV row {row_number} has no source file path.")
            tags: dict[str, object] = {}
            for fieldname in fieldnames:
                if fieldname == "SourceFile":
                    continue
                value = row.get(fieldname)
                if isinstance(value, str) and value:
                    tags[fieldname] = value
            records.append(MetadataFile(path=path, tags=tags))
    except csv.Error as error:
        raise ValueError("The CSV file contains invalid data.") from error
    return records


def serialize_metadata_json(records: list[MetadataFile]) -> str:
    """Serialize complete metadata records in ExifTool-compatible JSON form."""
    payload = [{**record.tags, "SourceFile": record.path} for record in records]
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def serialize_metadata_csv(records: list[MetadataFile]) -> str:
    """Serialize metadata records as a wide CSV table with textual values."""
    tags = sorted({tag for record in records for tag in record.tags})
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=["SourceFile", *tags],
        lineterminator="\n",
    )
    writer.writeheader()
    for record in records:
        row = {"SourceFile": record.path}
        row.update(
            {
                tag: format_metadata_value(record.tags[tag])
                for tag in tags
                if tag in record.tags
            }
        )
        writer.writerow(row)
    return output.getvalue()
