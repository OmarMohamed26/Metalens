"""Parse ExifTool JSON output for display in the comparison table."""

import json
import re
from dataclasses import dataclass
from enum import Enum
from importlib.resources import files
from pathlib import Path


class GroupingPolicy(Enum):
    """Available ways to group files for metadata comparison."""

    FILE_TYPE = "file_type"
    EXTENSION = "extension"


HIDDEN_METADATA_NAMES = frozenset(
    {
        "exiftoolversion",
        "filename",
        "filepermissions",
        "filetypeextension",
    }
)
HIDDEN_METADATA_GROUPS = frozenset({"exififd"})


@dataclass(frozen=True)
class MetadataFile:
    """Metadata values extracted from a single file."""

    path: str
    tags: dict[str, object]


def metadata_category(path: str) -> str:
    """Return a broad format category or an extension-specific fallback."""
    extension = Path(path).suffix.casefold()
    for category, extensions in FILE_TYPE_CATEGORIES.items():
        if extension in extensions:
            return category
    return f"Other ({extension})" if extension else "Other (no extension)"


def metadata_group(path: str, policy: GroupingPolicy) -> str:
    """Return a file's group under the selected grouping policy."""
    if policy is GroupingPolicy.EXTENSION:
        extension = Path(path).suffix.casefold()
        return extension or "No extension"
    return metadata_category(path)


def _load_file_type_categories() -> dict[str, frozenset[str]]:
    """Load extension categories from the packaged JSON resource."""
    try:
        category_data = json.loads(
            files("metalens")
            .joinpath("file_categories.json")
            .read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError("Could not load file type categories.") from error

    if not isinstance(category_data, dict):
        raise RuntimeError("File type categories must be a JSON object.")

    categories: dict[str, frozenset[str]] = {}
    seen_extensions: set[str] = set()
    for category, extensions in category_data.items():
        if (
            not isinstance(category, str)
            or not category.strip()
            or not isinstance(extensions, list)
            or not all(
                isinstance(extension, str) and extension.startswith(".")
                for extension in extensions
            )
        ):
            raise RuntimeError("File type category data has an invalid format.")

        normalized_extensions = frozenset(
            extension.casefold() for extension in extensions
        )
        if seen_extensions & normalized_extensions:
            raise RuntimeError("A file extension appears in multiple categories.")
        seen_extensions.update(normalized_extensions)
        categories[category] = normalized_extensions

    return categories


FILE_TYPE_CATEGORIES = _load_file_type_categories()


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
    """Return visible metadata tags shared across the selected files."""
    tags = {
        tag
        for record in records
        for tag in record.tags
        if _is_visible_metadata_tag(tag)
    }
    labels = metadata_column_labels(list(tags))
    return sorted(tags, key=lambda tag: (labels[tag].casefold(), tag.casefold()))


def metadata_column_labels(tags: list[str]) -> dict[str, str]:
    """Make tag labels human-readable and disambiguate duplicate names."""
    names = {tag: _humanize(_tag_name(tag)) for tag in tags}
    name_counts: dict[str, int] = {}
    for name in names.values():
        name_counts[name.casefold()] = name_counts.get(name.casefold(), 0) + 1

    labels: dict[str, str] = {}
    for tag, name in names.items():
        if name_counts[name.casefold()] > 1:
            group = tag.partition(":")[0]
            labels[tag] = f"{name} ({_humanize(group)})"
        else:
            labels[tag] = name
    return labels


def _is_visible_metadata_tag(tag: str) -> bool:
    group, separator, name = tag.partition(":")
    if separator and group.casefold() in HIDDEN_METADATA_GROUPS:
        return False
    return _tag_name(tag).casefold() not in HIDDEN_METADATA_NAMES


def _tag_name(tag: str) -> str:
    return tag.rsplit(":", maxsplit=1)[-1]


def _humanize(value: str) -> str:
    """Split common camel-case and acronym boundaries into readable words."""
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", value)
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", words)
    words = words.replace("_", " ").replace("-", " ")
    return " ".join(
        word if word.isupper() else word[0].upper() + word[1:] for word in words.split()
    )


def format_metadata_value(value: object) -> str:
    """Convert a JSON metadata value into readable table text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)
