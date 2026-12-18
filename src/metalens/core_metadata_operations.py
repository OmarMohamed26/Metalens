"""Core metadata editing adapters (Engineer 2 feature module).

This module is a *pure adapter*: it validates typed configuration, plans
field-level ``ChangeItem`` rows, builds per-file ExifTool argument arrays and
verifies read-back metadata.  It never starts a process and has no UI code.
Execution, backups, read-back and result reconciliation stay in the shared
writer (``exiftool_writer.execute_change_plan``).

Tag naming
----------
Every tag is written as ExifTool ``-G1`` ``Group:Name`` (for example
``IFD0:Artist``, ``IPTC:By-line``, ``XMP-dc:Creator``, ``PDF:Title``).  This is
the same key form the shared extraction and read-back use
(``exiftool -json -G1 -s``), so a planned ``ChangeItem.tag`` can be looked up
directly in read-back metadata.  Similarly named tags in different standards
are deliberately separate definitions and are never treated as identical.

Format support tables below are intentionally conservative.  A format that is
not listed for a standard is reported as *unsupported* for that file even when
ExifTool might be able to write it; nothing is silently skipped.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Union

from metalens.operations import (
    ChangeItem,
    ChangeStatus,
    FileTarget,
    Operation,
    OperationType,
)

# --------------------------------------------------------------------------
# Format support (by lower-case extension, without the dot)
# --------------------------------------------------------------------------

_RAW = frozenset({"dng", "cr2", "cr3", "nef", "arw", "orf", "rw2", "pef", "srw"})
_IMAGE_EXIF = frozenset({"jpg", "jpeg", "jpe", "tif", "tiff", "png", "webp", "heic", "heif"})
EXIF_FORMATS = _IMAGE_EXIF | _RAW
IPTC_FORMATS = frozenset({"jpg", "jpeg", "jpe", "tif", "tiff", "psd"})
XMP_FORMATS = (
    _IMAGE_EXIF
    | _RAW
    | frozenset({"psd", "pdf", "xmp", "mp4", "mov", "m4v"})
)
PDF_FORMATS = frozenset({"pdf"})
JPEG_COMMENT_FORMATS = frozenset({"jpg", "jpeg", "jpe", "png"})

STANDARD_FORMATS: dict[str, frozenset[str]] = {
    "exif": EXIF_FORMATS,
    "iptc": IPTC_FORMATS,
    "xmp": XMP_FORMATS,
    "pdf": PDF_FORMATS,
    "file": JPEG_COMMENT_FORMATS,
}

# Group-1 prefix -> standard, used to classify arbitrary Group:Name tags.
_GROUP_STANDARD: dict[str, str] = {
    "IFD0": "exif",
    "IFD1": "exif",
    "ExifIFD": "exif",
    "GPS": "exif",
    "IPTC": "iptc",
    "PDF": "pdf",
    "File": "file",
}


def standard_for_tag(tag: str) -> str | None:
    """Return the standard ('exif', 'iptc', 'xmp', 'pdf', 'file') for a tag."""
    group = tag.partition(":")[0]
    if group.startswith("XMP-") or group == "XMP":
        return "xmp"
    return _GROUP_STANDARD.get(group)


def file_extension(path: Path) -> str:
    return path.suffix.lower().lstrip(".")


# --------------------------------------------------------------------------
# Field definitions (feature E)
# --------------------------------------------------------------------------


class WriteMode(str, Enum):
    REPLACE = "replace"
    FILL_EMPTY = "fill_empty"


class KeywordAction(str, Enum):
    REPLACE = "replace"
    APPEND = "append"
    REMOVE = "remove"


@dataclass(frozen=True)
class TagDefinition:
    """One real ExifTool tag that implements part of a logical field."""

    tag: str  # ExifTool -G1 name, e.g. "IPTC:By-line"
    standard: str  # "exif" | "iptc" | "xmp" | "pdf" | "file"
    value_type: str = "text"  # "text" | "list" | "url"
    max_length: int | None = None
    note: str = ""

    @property
    def formats(self) -> frozenset[str]:
        return STANDARD_FORMATS[self.standard]


@dataclass(frozen=True)
class FieldDefinition:
    """A user-facing field and the distinct per-standard tags behind it."""

    key: str
    label: str
    tags: tuple[TagDefinition, ...]
    description: str = ""
    allow_multiline: bool = False


def _td(tag: str, standard: str, **kw: Any) -> TagDefinition:
    return TagDefinition(tag=tag, standard=standard, **kw)


FIELD_DEFINITIONS: dict[str, FieldDefinition] = {
    d.key: d
    for d in (
        FieldDefinition(
            "artist",
            "Artist",
            (
                _td("IFD0:Artist", "exif"),
                _td("XMP-tiff:Artist", "xmp"),
            ),
            "EXIF/TIFF Artist (the person who created the image).",
        ),
        FieldDefinition(
            "creator",
            "Creator",
            (
                _td("XMP-dc:Creator", "xmp", value_type="list"),
                _td("IPTC:By-line", "iptc", value_type="list", max_length=32),
            ),
            "Dublin Core Creator and IPTC By-line. IPTC By-line is the byline "
            "field; it is not the same tag as EXIF Artist.",
        ),
        FieldDefinition(
            "author",
            "Author",
            (
                _td(
                    "IFD0:XPAuthor",
                    "exif",
                    note="Windows XP author tag (not the EXIF Artist tag).",
                ),
                _td("PDF:Author", "pdf", note="PDF document information field."),
            ),
            "Author as stored by Windows (XPAuthor) and PDF document information.",
        ),
        FieldDefinition(
            "photographer",
            "Photographer",
            (
                _td(
                    "IPTC:By-line",
                    "iptc",
                    value_type="list",
                    max_length=32,
                    note="IPTC has no separate photographer tag; By-line is used.",
                ),
                _td(
                    "XMP-dc:Creator",
                    "xmp",
                    value_type="list",
                    note="XMP has no separate photographer tag; dc:Creator is used.",
                ),
            ),
            "No standard has a dedicated Photographer tag. This maps to IPTC "
            "By-line and XMP dc:Creator, so it collides with 'creator'.",
        ),
        FieldDefinition(
            "copyright",
            "Copyright",
            (
                _td("IFD0:Copyright", "exif"),
                _td("IPTC:CopyrightNotice", "iptc", max_length=128),
                _td("XMP-dc:Rights", "xmp"),
            ),
            "Copyright statement in EXIF, IPTC and XMP.",
        ),
        FieldDefinition(
            "usage_terms",
            "Usage terms / license text",
            (_td("XMP-xmpRights:UsageTerms", "xmp"),),
            "XMP Rights usage terms.",
            allow_multiline=True,
        ),
        FieldDefinition(
            "license_url",
            "License URL",
            (
                _td("XMP-cc:License", "xmp", value_type="url"),
                _td("XMP-xmpRights:WebStatement", "xmp", value_type="url"),
            ),
            "Creative Commons license URL and XMP rights web statement.",
        ),
        FieldDefinition(
            "title",
            "Title",
            (
                _td("XMP-dc:Title", "xmp"),
                _td("IPTC:ObjectName", "iptc", max_length=64),
            ),
            "Title (XMP dc:Title, IPTC ObjectName).",
        ),
        FieldDefinition(
            "description",
            "Description",
            (
                _td("IFD0:ImageDescription", "exif"),
                _td("XMP-dc:Description", "xmp"),
            ),
            "Description (EXIF ImageDescription, XMP dc:Description).",
            allow_multiline=True,
        ),
        FieldDefinition(
            "caption",
            "Caption",
            (_td("IPTC:Caption-Abstract", "iptc", max_length=2000),),
            "IPTC Caption-Abstract.",
            allow_multiline=True,
        ),
        FieldDefinition(
            "comment",
            "Comment",
            (
                _td("File:Comment", "file", note="JPEG COM segment / PNG comment."),
                _td("ExifIFD:UserComment", "exif"),
                _td("IFD0:XPComment", "exif", note="Windows XP comment."),
            ),
            "Free-form comments.",
            allow_multiline=True,
        ),
        # ---- PDF-specific fields (native information dictionary vs XMP) ----
        FieldDefinition(
            "pdf_title",
            "PDF Title",
            (_td("PDF:Title", "pdf"), _td("XMP-dc:Title", "xmp")),
            "PDF Info Title and the XMP title of the PDF.",
        ),
        FieldDefinition(
            "pdf_author",
            "PDF Author",
            (_td("PDF:Author", "pdf"), _td("XMP-dc:Creator", "xmp", value_type="list")),
            "PDF Info Author and XMP dc:Creator.",
        ),
        FieldDefinition(
            "pdf_subject",
            "PDF Subject",
            (_td("PDF:Subject", "pdf"), _td("XMP-dc:Description", "xmp")),
            "PDF Info Subject and XMP dc:Description.",
        ),
        FieldDefinition(
            "pdf_keywords",
            "PDF Keywords",
            (_td("PDF:Keywords", "pdf"), _td("XMP-pdf:Keywords", "xmp")),
            "PDF Info Keywords and the XMP pdf:Keywords string.",
        ),
        FieldDefinition(
            "pdf_creator",
            "PDF Creator (application)",
            (_td("PDF:Creator", "pdf"), _td("XMP-xmp:CreatorTool", "xmp")),
            "Application that created the original document.",
        ),
        FieldDefinition(
            "pdf_producer",
            "PDF Producer",
            (_td("PDF:Producer", "pdf"), _td("XMP-pdf:Producer", "xmp")),
            "Application that produced the PDF.",
        ),
    )
}

_PDF_ONLY_FIELDS = frozenset(k for k in FIELD_DEFINITIONS if k.startswith("pdf_"))


def get_field_definition(key: str) -> FieldDefinition:
    try:
        return FIELD_DEFINITIONS[key]
    except KeyError:
        raise KeyError(f"Unknown core metadata field: {key!r}") from None


def list_field_definitions() -> list[FieldDefinition]:
    return list(FIELD_DEFINITIONS.values())


# Keyword tags (list-valued).
KEYWORD_TAGS: dict[str, TagDefinition] = {
    "iptc": _td("IPTC:Keywords", "iptc", value_type="list", max_length=64),
    "xmp": _td("XMP-dc:Subject", "xmp", value_type="list"),
}

# Date tags (feature F).  Standard decides format support.
DATE_FIELDS: dict[str, TagDefinition] = {
    d.tag: d
    for d in (
        _td("ExifIFD:DateTimeOriginal", "exif", value_type="date"),
        _td("ExifIFD:CreateDate", "exif", value_type="date"),
        _td("IFD0:ModifyDate", "exif", value_type="date"),
        _td("XMP-exif:DateTimeOriginal", "xmp", value_type="date"),
        _td("XMP-xmp:CreateDate", "xmp", value_type="date"),
        _td("XMP-xmp:ModifyDate", "xmp", value_type="date"),
        _td("XMP-photoshop:DateCreated", "xmp", value_type="date"),
    )
}

# --------------------------------------------------------------------------
# Typed configuration
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class TextFieldEdit:
    """Set, fill or clear one logical field (artist, copyright, title ...).

    ``standards`` optionally restricts the edit to a subset of
    ``("exif", "iptc", "xmp", "pdf", "file")``; empty means every standard the
    field defines.  ``clear=True`` removes the field (value must be empty).
    """

    field_key: str
    value: str = ""
    mode: WriteMode = WriteMode.REPLACE
    standards: tuple[str, ...] = ()
    clear: bool = False


@dataclass(frozen=True)
class TextFieldsConfig:
    """Author/creator, rights, title/description/caption/comment and PDF text."""

    edits: tuple[TextFieldEdit, ...]


@dataclass(frozen=True)
class KeywordConfig:
    action: KeywordAction
    keywords: tuple[str, ...] = ()
    standards: tuple[str, ...] = ("iptc", "xmp")


@dataclass(frozen=True)
class DateShiftConfig:
    """Shift selected date fields by a signed amount of wall-clock time."""

    fields: tuple[str, ...]
    days: int = 0
    hours: int = 0
    minutes: int = 0
    seconds: int = 0
    preserve_file_modify_date: bool = True


@dataclass(frozen=True)
class MetadataCopyConfig:
    """Selective ``-TagsFromFile`` copy from one source file.

    ``source_metadata`` is the source file's -G1 metadata, obtained through
    the shared extraction path (this module cannot read files itself).
    """

    source_path: Path
    source_metadata: dict[str, Any]
    categories: tuple[str, ...] = ()
    extra_tags: tuple[str, ...] = ()
    include_gps: bool = False
    overwrite_existing: bool = False


CoreMetadataConfig = Union[
    TextFieldsConfig, KeywordConfig, DateShiftConfig, MetadataCopyConfig
]

COPY_CATEGORIES: dict[str, tuple[str, ...]] = {
    "creator_rights": (
        "IFD0:Artist",
        "IFD0:Copyright",
        "IPTC:By-line",
        "IPTC:CopyrightNotice",
        "XMP-dc:Creator",
        "XMP-dc:Rights",
        "XMP-xmpRights:UsageTerms",
        "XMP-xmpRights:WebStatement",
        "XMP-cc:License",
    ),
    "title_description": (
        "XMP-dc:Title",
        "XMP-dc:Description",
        "IFD0:ImageDescription",
        "IPTC:ObjectName",
        "IPTC:Caption-Abstract",
    ),
    "keywords": ("IPTC:Keywords", "XMP-dc:Subject"),
    "gps": (
        "GPS:GPSLatitude",
        "GPS:GPSLatitudeRef",
        "GPS:GPSLongitude",
        "GPS:GPSLongitudeRef",
        "GPS:GPSAltitude",
        "GPS:GPSAltitudeRef",
    ),
}

_BLOCKED_COPY_GROUPS = frozenset(
    {"File", "System", "Composite", "ExifTool", "MakerNotes", "ICC_Profile", "JFIF"}
)
_BLOCKED_COPY_NAME = re.compile(
    r"serial|width|height|filename|directory|filemodify|fileaccess|filecreate|"
    r"filesize|owner|lensid|imageuniqueid|thumbnail|preview",
    re.IGNORECASE,
)
_TAG_SYNTAX = re.compile(r"^[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)?:[A-Za-z0-9_\-]+$")

# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

ABSENT = "(absent)"
EMPTY = "(empty)"
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def core_operation(config: CoreMetadataConfig) -> Operation:
    """Wrap a typed core config in the shared ``Operation`` model."""
    return Operation(op_type=OperationType.CORE_METADATA, extension_config=config)


def _config(operation: Operation) -> CoreMetadataConfig | None:
    cfg = operation.extension_config
    if isinstance(
        cfg, (TextFieldsConfig, KeywordConfig, DateShiftConfig, MetadataCopyConfig)
    ):
        return cfg
    return None


def _as_list(value: Any) -> list[str]:
    """Normalise a read-back value to a list of non-empty strings."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        out = []
        for v in value:
            text = _as_text(v)
            if text != "":
                out.append(text)
        return out
    text = _as_text(value)
    return [text] if text != "" else []


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.replace("\r\n", "\n").strip()
    if isinstance(value, (list, tuple)):
        return "; ".join(_as_text(v) for v in value)
    if isinstance(value, bool):
        return "True" if value else "False"
    return json.dumps(value, ensure_ascii=False)


def _state(metadata: dict[str, Any], tag: str) -> tuple[str, str]:
    """Return ``(state, text)`` where state is absent, empty or present."""
    if tag not in metadata or metadata[tag] is None:
        return "absent", ""
    text = _as_text(metadata[tag])
    return ("empty", "") if text == "" else ("present", text)


def _display(state: str, text: str) -> str:
    return {"absent": ABSENT, "empty": EMPTY}.get(state, text)


def _target_block_reason(target: FileTarget) -> str:
    """Reason a target cannot be written at all (empty string if it can)."""
    if not target.is_writable:
        return "Read-only file: cannot be modified."
    if file_extension(target.path) == "pdf":
        enc = target.metadata.get("PDF:Encryption")
        if enc not in (None, "", "None"):
            return (
                "Password-protected/encrypted PDF: ExifTool cannot write "
                "encrypted PDF files."
            )
    return ""


def _unsupported_reason(tagdef: TagDefinition, target: FileTarget) -> str:
    ext = file_extension(target.path)
    if ext not in tagdef.formats:
        return (
            f"Unsupported: {tagdef.standard.upper()} metadata is not writable "
            f"for .{ext or '?'} files in MetaLens."
        )
    return ""


def _item(
    target: FileTarget,
    tag: str,
    current: str,
    proposed: str,
    status: ChangeStatus,
    note: str,
) -> ChangeItem:
    return ChangeItem(
        file_path=target.path,
        file_name=target.path.name,
        operation_type=OperationType.CORE_METADATA,
        tag=tag,
        current_value=current,
        proposed_value=proposed,
        status=status,
        is_writable=target.is_writable,
        note=note,
    )


def _pdf_warning_note(target: FileTarget) -> str:
    if file_extension(target.path) != "pdf":
        return ""
    return (
        " PDF edits are incremental updates: earlier metadata may remain "
        "recoverable in the file; this is not secure sanitization."
    )


def _validate_text_value(
    value: str, tagdef: TagDefinition, multiline: bool
) -> str:
    if "\x00" in value or _CONTROL.search(value):
        return "contains control characters"
    if not multiline and ("\n" in value or "\r" in value):
        return "must be a single line"
    if tagdef.value_type == "url" and not re.match(r"^https?://\S+$", value):
        return "must be an http(s) URL"
    if tagdef.max_length is not None and len(value) > tagdef.max_length:
        return f"exceeds the {tagdef.max_length}-character limit for {tagdef.tag}"
    return ""


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


def _tags_for_edit(edit: TextFieldEdit) -> list[TagDefinition]:
    definition = FIELD_DEFINITIONS[edit.field_key]
    if not edit.standards:
        return list(definition.tags)
    return [t for t in definition.tags if t.standard in edit.standards]


def _validate_text_config(cfg: TextFieldsConfig) -> list[str]:
    errors: list[str] = []
    if not cfg.edits:
        return ["No metadata fields were selected."]
    claimed: dict[str, tuple[str, bool, str]] = {}
    for edit in cfg.edits:
        if edit.field_key not in FIELD_DEFINITIONS:
            errors.append(f"Unknown metadata field: {edit.field_key!r}.")
            continue
        definition = FIELD_DEFINITIONS[edit.field_key]
        for std in edit.standards:
            if std not in STANDARD_FORMATS:
                errors.append(f"{definition.label}: unknown standard {std!r}.")
        tags = _tags_for_edit(edit)
        if not tags:
            errors.append(
                f"{definition.label}: none of the selected standards define this field."
            )
            continue
        if edit.clear:
            if edit.value:
                errors.append(f"{definition.label}: a value was given with 'clear'.")
        else:
            if edit.value.strip() == "":
                errors.append(
                    f"{definition.label}: value is empty. Choose 'clear' to remove the field."
                )
            for tagdef in tags:
                # Length limits are per-file blocked items, not global errors;
                # only reject values invalid for every defined tag.
                problem = _validate_text_value(
                    edit.value, tagdef, definition.allow_multiline
                )
                if problem and not problem.startswith("exceeds"):
                    errors.append(f"{definition.label}: value {problem}.")
                    break
        for tagdef in tags:
            prev = claimed.get(tagdef.tag)
            this = (edit.value, edit.clear, edit.field_key)
            if prev and (prev[0], prev[1]) != (this[0], this[1]):
                errors.append(
                    f"{tagdef.tag} is targeted by both '{prev[2]}' and "
                    f"'{edit.field_key}' with different values."
                )
            claimed[tagdef.tag] = this
    return errors


def _normalise_keywords(keywords: tuple[str, ...]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in keywords:
        kw = raw.strip()
        if kw and kw.casefold() not in seen:
            seen.add(kw.casefold())
            out.append(kw)
    return out


def _validate_keyword_config(cfg: KeywordConfig) -> list[str]:
    errors: list[str] = []
    for std in cfg.standards:
        if std not in KEYWORD_TAGS:
            errors.append(f"Keywords are only supported for IPTC and XMP, not {std!r}.")
    if not cfg.standards:
        errors.append("Select at least one keyword standard (IPTC or XMP).")
    for kw in cfg.keywords:
        if _CONTROL.search(kw) or "\n" in kw or "\r" in kw:
            errors.append(f"Keyword {kw!r} contains control characters or line breaks.")
    if cfg.action is not KeywordAction.REPLACE and not _normalise_keywords(cfg.keywords):
        errors.append("Enter at least one keyword to append or remove.")
    return errors


def _validate_date_config(cfg: DateShiftConfig) -> list[str]:
    errors: list[str] = []
    if not cfg.fields:
        errors.append("Select at least one date field to shift.")
    for name in cfg.fields:
        if name not in DATE_FIELDS:
            errors.append(f"{name!r} is not a supported writable date field.")
    if cfg.days == cfg.hours == cfg.minutes == cfg.seconds == 0:
        errors.append("The time shift is zero; enter a non-zero shift.")
    total = abs(cfg.days * 86400 + cfg.hours * 3600 + cfg.minutes * 60 + cfg.seconds)
    if total > 3650 * 86400:
        errors.append("The time shift exceeds the 10-year safety limit.")
    return errors


def _copy_candidate_tags(cfg: MetadataCopyConfig) -> tuple[list[str], list[str]]:
    """Return ``(tags, errors)`` for the selected categories/extra tags."""
    errors: list[str] = []
    tags: list[str] = []
    for category in cfg.categories:
        if category not in COPY_CATEGORIES:
            errors.append(f"Unknown copy category: {category!r}.")
            continue
        if category == "gps" and not cfg.include_gps:
            errors.append(
                "GPS copy requires an explicit GPS opt-in (include_gps=True)."
            )
            continue
        tags.extend(COPY_CATEGORIES[category])
    if cfg.include_gps and "gps" not in cfg.categories:
        errors.append("include_gps is set but the 'gps' category was not selected.")
    for tag in cfg.extra_tags:
        group = tag.partition(":")[0]
        if not _TAG_SYNTAX.match(tag):
            errors.append(f"{tag!r} is not a valid Group:Name ExifTool tag.")
        elif group in _BLOCKED_COPY_GROUPS:
            errors.append(f"{tag} cannot be copied (excluded group {group}).")
        elif group == "GPS":
            errors.append(f"{tag}: use the explicit 'gps' category to copy GPS data.")
        elif _BLOCKED_COPY_NAME.search(tag.partition(":")[2]):
            errors.append(f"{tag} cannot be copied (file/device-specific or sensitive).")
        else:
            tags.append(tag)
    seen: set[str] = set()
    ordered = [t for t in tags if not (t in seen or seen.add(t))]
    return ordered, errors


def _validate_copy_config(cfg: MetadataCopyConfig) -> list[str]:
    errors: list[str] = []
    if not cfg.source_path.is_absolute():
        errors.append("The copy source must be an absolute path.")
    if not cfg.categories and not cfg.extra_tags:
        errors.append("Select at least one category or tag to copy.")
    _, tag_errors = _copy_candidate_tags(cfg)
    errors.extend(tag_errors)
    return errors


def validate_core_metadata_operation(
    operation: Operation,
    targets: list[FileTarget],
) -> list[str]:
    """Return blocking validation messages (empty list means valid)."""
    if operation.op_type is not OperationType.CORE_METADATA:
        return ["Operation type is not CORE_METADATA."]
    cfg = _config(operation)
    if cfg is None:
        return ["Operation has no recognised core metadata configuration."]
    if not targets:
        return ["No files were selected."]

    if isinstance(cfg, TextFieldsConfig):
        errors = _validate_text_config(cfg)
    elif isinstance(cfg, KeywordConfig):
        errors = _validate_keyword_config(cfg)
    elif isinstance(cfg, DateShiftConfig):
        errors = _validate_date_config(cfg)
    else:
        errors = _validate_copy_config(cfg)
    if errors:
        return errors

    # Compatibility across the batch: at least one file must be able to accept
    # at least one planned tag, otherwise the operation can never succeed.
    items = plan_core_metadata_changes(operation, targets)
    if not any(i.status in (ChangeStatus.MODIFIED, ChangeStatus.REMOVED) for i in items):
        reasons = sorted({i.note for i in items if i.status is ChangeStatus.BLOCKED})
        if reasons and all(i.status is ChangeStatus.BLOCKED for i in items):
            return [
                "No selected file can accept this edit. " + " ".join(reasons[:3])
            ]
    return []


def core_metadata_warnings(
    operation: Operation, targets: list[FileTarget]
) -> list[str]:
    """Plan-level warnings Engineer 1 can append to ``ChangePlan.warnings``."""
    warnings: list[str] = []
    if any(file_extension(t.path) == "pdf" for t in targets):
        warnings.append(
            "PDF metadata edits are written as incremental updates; previous "
            "metadata may remain recoverable. This is not secure sanitization."
        )
    cfg = _config(operation)
    if isinstance(cfg, MetadataCopyConfig):
        warnings.append(
            "Copied metadata comes from "
            f"{cfg.source_path.name} and may include personal information."
        )
        if cfg.include_gps:
            warnings.append("GPS location data will be copied from the source file.")
    if isinstance(cfg, DateShiftConfig):
        warnings.append(
            "Only the selected metadata date fields are shifted; time zone "
            "offsets are preserved, not recalculated."
        )
    return warnings


# --------------------------------------------------------------------------
# Date parsing/shifting
# --------------------------------------------------------------------------

_DATE_RE = re.compile(
    r"^(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})(\.\d+)?(Z|[+-]\d{2}:\d{2})?$"
)


def shift_timestamp(
    raw: str, days: int, hours: int, minutes: int, seconds: int
) -> str | None:
    """Shift an ExifTool date string; keep sub-seconds and timezone suffix.

    Returns ``None`` for unparseable, zero-date or out-of-range values.
    """
    match = _DATE_RE.match(raw.strip())
    if not match:
        return None
    year, month, day, hh, mm, ss = (int(match.group(i)) for i in range(1, 7))
    fraction = match.group(7) or ""
    tz = match.group(8) or ""
    try:
        base = datetime(year, month, day, hh, mm, ss)
        shifted = base + timedelta(
            days=days, hours=hours, minutes=minutes, seconds=seconds
        )
    except (ValueError, OverflowError):
        return None
    return shifted.strftime("%Y:%m:%d %H:%M:%S") + fraction + tz


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------


def _plan_text(cfg: TextFieldsConfig, targets: list[FileTarget]) -> list[ChangeItem]:
    items: list[ChangeItem] = []
    for target in targets:
        block = _target_block_reason(target)
        done: set[str] = set()
        for edit in cfg.edits:
            definition = FIELD_DEFINITIONS[edit.field_key]
            for tagdef in _tags_for_edit(edit):
                if tagdef.tag in done:
                    continue
                done.add(tagdef.tag)
                state, current = _state(target.metadata, tagdef.tag)
                cur_disp = _display(state, current)
                unsupported = _unsupported_reason(tagdef, target)
                pdf_note = _pdf_warning_note(target)
                if block:
                    items.append(
                        _item(target, tagdef.tag, cur_disp, cur_disp, ChangeStatus.BLOCKED, block)
                    )
                    continue
                if unsupported:
                    items.append(
                        _item(target, tagdef.tag, cur_disp, cur_disp, ChangeStatus.BLOCKED, unsupported)
                    )
                    continue
                if edit.clear:
                    if state == "absent":
                        items.append(_item(target, tagdef.tag, cur_disp, ABSENT,
                                           ChangeStatus.UNCHANGED, "Field is absent; nothing to clear."))
                    else:
                        items.append(_item(target, tagdef.tag, cur_disp, "(removed)",
                                           ChangeStatus.REMOVED,
                                           f"{definition.label} will be removed." + pdf_note))
                    continue
                too_long = _validate_text_value(
                    edit.value, tagdef, definition.allow_multiline
                )
                if too_long:
                    items.append(
                        _item(target, tagdef.tag, cur_disp, cur_disp, ChangeStatus.BLOCKED,
                              f"Value {too_long}.")
                    )
                    continue
                if edit.mode is WriteMode.FILL_EMPTY and state == "present":
                    items.append(_item(target, tagdef.tag, cur_disp, current,
                                       ChangeStatus.UNCHANGED,
                                       "Existing value preserved (fill-empty mode)."))
                elif state == "present" and _same_text(target.metadata[tagdef.tag], edit.value):
                    items.append(_item(target, tagdef.tag, cur_disp, edit.value,
                                       ChangeStatus.UNCHANGED, "Already matches proposed value."))
                else:
                    note = {
                        "absent": "Adds value to absent field.",
                        "empty": "Fills empty field.",
                        "present": "Replaces existing value.",
                    }[state]
                    items.append(_item(target, tagdef.tag, cur_disp, edit.value,
                                       ChangeStatus.MODIFIED, note + pdf_note))
    return items


def _same_text(current: Any, value: str) -> bool:
    cur = _as_list(current)
    return cur == [value.replace("\r\n", "\n").strip()]


def _keyword_result(
    action: KeywordAction, current: list[str], keywords: list[str]
) -> tuple[list[str], list[str], list[str]]:
    """Return ``(new_list, to_add, to_remove_exact)``."""
    cur_fold = {c.casefold() for c in current}
    if action is KeywordAction.REPLACE:
        return list(keywords), list(keywords), []
    if action is KeywordAction.APPEND:
        add = [k for k in keywords if k.casefold() not in cur_fold]
        return current + add, add, []
    fold = {k.casefold() for k in keywords}
    remove = [c for c in current if c.casefold() in fold]
    return [c for c in current if c.casefold() not in fold], [], remove


def _plan_keywords(cfg: KeywordConfig, targets: list[FileTarget]) -> list[ChangeItem]:
    keywords = _normalise_keywords(cfg.keywords)
    items: list[ChangeItem] = []
    for target in targets:
        block = _target_block_reason(target)
        for std in cfg.standards:
            tagdef = KEYWORD_TAGS[std]
            state, _ = _state(target.metadata, tagdef.tag)
            current = _as_list(target.metadata.get(tagdef.tag))
            cur_disp = "; ".join(current) if current else _display(state, "")
            reason = block or _unsupported_reason(tagdef, target)
            if reason:
                items.append(_item(target, tagdef.tag, cur_disp, cur_disp, ChangeStatus.BLOCKED, reason))
                continue
            too_long = [k for k in keywords if tagdef.max_length and len(k) > tagdef.max_length]
            if too_long and cfg.action is not KeywordAction.REMOVE:
                items.append(_item(target, tagdef.tag, cur_disp, cur_disp, ChangeStatus.BLOCKED,
                                   f"Keyword exceeds the {tagdef.max_length}-character {tagdef.standard.upper()} limit: {too_long[0]!r}."))
                continue
            new, _, _ = _keyword_result(cfg.action, current, keywords)
            note_pdf = _pdf_warning_note(target)
            if new == current:
                items.append(_item(target, tagdef.tag, cur_disp, cur_disp, ChangeStatus.UNCHANGED,
                                   "No keyword change needed (already present/absent)."))
            elif not new:
                items.append(_item(target, tagdef.tag, cur_disp, "(removed)", ChangeStatus.REMOVED,
                                   "All keywords will be removed." + note_pdf))
            else:
                note = {
                    KeywordAction.REPLACE: "Keyword list replaced.",
                    KeywordAction.APPEND: "New keywords appended; existing kept.",
                    KeywordAction.REMOVE: "Selected keywords removed.",
                }[cfg.action]
                items.append(_item(target, tagdef.tag, cur_disp, "; ".join(new),
                                   ChangeStatus.MODIFIED, note + note_pdf))
    return items


def _plan_dates(cfg: DateShiftConfig, targets: list[FileTarget]) -> list[ChangeItem]:
    items: list[ChangeItem] = []
    shift_text = (
        f"{cfg.days:+d}d {cfg.hours:+d}h {cfg.minutes:+d}m {cfg.seconds:+d}s"
    )
    for target in targets:
        block = _target_block_reason(target)
        for name in cfg.fields:
            tagdef = DATE_FIELDS[name]
            state, current = _state(target.metadata, name)
            cur_disp = _display(state, current)
            reason = block or _unsupported_reason(tagdef, target)
            if reason:
                items.append(_item(target, name, cur_disp, cur_disp, ChangeStatus.BLOCKED, reason))
            elif state != "present":
                items.append(_item(target, name, cur_disp, cur_disp, ChangeStatus.UNCHANGED,
                                   "Date field is absent or empty; it is not created by a shift."))
            else:
                shifted = shift_timestamp(current, cfg.days, cfg.hours, cfg.minutes, cfg.seconds)
                if shifted is None:
                    items.append(_item(target, name, cur_disp, cur_disp, ChangeStatus.BLOCKED,
                                       "Unrecognised, zero or out-of-range date value; not shifted."))
                else:
                    items.append(_item(target, name, cur_disp, shifted, ChangeStatus.MODIFIED,
                                       f"Shifted by {shift_text}; time zone suffix preserved."
                                       + _pdf_warning_note(target)))
    return items


def _plan_copy(cfg: MetadataCopyConfig, targets: list[FileTarget]) -> list[ChangeItem]:
    tags, _ = _copy_candidate_tags(cfg)
    items: list[ChangeItem] = []
    for target in targets:
        block = _target_block_reason(target)
        if target.path == cfg.source_path:
            for tag in tags:
                items.append(_item(target, tag, "-", "-", ChangeStatus.BLOCKED,
                                   "The destination is the same file as the source."))
            continue
        for tag in tags:
            s_state, s_text = _state(cfg.source_metadata, tag)
            d_state, d_text = _state(target.metadata, tag)
            d_disp = _display(d_state, d_text)
            standard = standard_for_tag(tag)
            ext = file_extension(target.path)
            if block:
                items.append(_item(target, tag, d_disp, d_disp, ChangeStatus.BLOCKED, block))
            elif standard is None:
                items.append(_item(target, tag, d_disp, d_disp, ChangeStatus.BLOCKED,
                                   f"Unsupported tag group for {tag}."))
            elif ext not in STANDARD_FORMATS[standard]:
                items.append(_item(target, tag, d_disp, d_disp, ChangeStatus.BLOCKED,
                                   f"Unsupported: {standard.upper()} metadata is not writable for .{ext or '?'} files."))
            elif s_state == "absent":
                items.append(_item(target, tag, d_disp, d_disp, ChangeStatus.UNCHANGED,
                                   "Source tag is absent; nothing to copy."))
            elif s_state == "empty":
                items.append(_item(target, tag, d_disp, d_disp, ChangeStatus.UNCHANGED,
                                   "Source value is intentionally empty; not copied."))
            elif d_state == "present" and not cfg.overwrite_existing:
                items.append(_item(target, tag, d_disp, d_text, ChangeStatus.UNCHANGED,
                                   "Destination value preserved (overwrite not selected)."))
            elif d_state == "present" and d_text == s_text:
                items.append(_item(target, tag, d_disp, s_text, ChangeStatus.UNCHANGED,
                                   "Destination already matches the source."))
            else:
                items.append(_item(target, tag, d_disp, s_text, ChangeStatus.MODIFIED,
                                   ("Overwrites destination value." if d_state == "present"
                                    else "Copies value from source.") + _pdf_warning_note(target)))
    return items


def plan_core_metadata_changes(
    operation: Operation,
    targets: list[FileTarget],
) -> list[ChangeItem]:
    """Produce per-file, per-tag ``ChangeItem`` rows (no process is run)."""
    if operation.op_type is not OperationType.CORE_METADATA:
        return []
    cfg = _config(operation)
    if isinstance(cfg, TextFieldsConfig):
        if any(e.field_key not in FIELD_DEFINITIONS for e in cfg.edits):
            return []
        return _plan_text(cfg, targets)
    if isinstance(cfg, KeywordConfig):
        if any(s not in KEYWORD_TAGS for s in cfg.standards):
            return []
        return _plan_keywords(cfg, targets)
    if isinstance(cfg, DateShiftConfig):
        if any(n not in DATE_FIELDS for n in cfg.fields):
            return []
        return _plan_dates(cfg, targets)
    if isinstance(cfg, MetadataCopyConfig):
        return _plan_copy(cfg, targets)
    return []


# --------------------------------------------------------------------------
# Invocation building
# --------------------------------------------------------------------------

_ACTIONABLE = (ChangeStatus.MODIFIED, ChangeStatus.REMOVED)


def _my_items(
    target: FileTarget, items: list[ChangeItem]
) -> list[ChangeItem]:
    return [
        i
        for i in items
        if i.file_path == target.path
        and i.operation_type is OperationType.CORE_METADATA
        and i.status in _ACTIONABLE
    ]


def _iptc_args(tags: list[str]) -> list[str]:
    # IPTC text is written as UTF-8 so non-ASCII values round-trip.
    return ["-IPTC:CodedCharacterSet=UTF8"] if any(t.startswith("IPTC:") for t in tags) else []


def _text_invocations(
    cfg: TextFieldsConfig, target: FileTarget, mine: list[ChangeItem]
) -> list[list[str]]:
    wanted = {i.tag: i for i in mine}
    replace_args: list[str] = []
    guarded: list[list[str]] = []
    seen: set[str] = set()
    for edit in cfg.edits:
        for tagdef in _tags_for_edit(edit):
            item = wanted.get(tagdef.tag)
            if item is None or tagdef.tag in seen:
                continue
            seen.add(tagdef.tag)
            arg = f"-{tagdef.tag}=" if item.status is ChangeStatus.REMOVED else f"-{tagdef.tag}={edit.value}"
            if edit.mode is WriteMode.FILL_EMPTY and item.status is ChangeStatus.MODIFIED:
                # Guard against stale preview data: write only if still empty.
                guarded.append(
                    ["exiftool", "-if", f"not ${tagdef.tag}",
                     *_iptc_args([tagdef.tag]), arg, "--", str(target.path)]
                )
            else:
                replace_args.append(arg)
    commands: list[list[str]] = []
    if replace_args:
        commands.append(
            ["exiftool", *_iptc_args(list(seen)), *replace_args, "--", str(target.path)]
        )
    commands.extend(guarded)
    return commands


def _keyword_invocations(
    cfg: KeywordConfig, target: FileTarget, mine: list[ChangeItem]
) -> list[list[str]]:
    keywords = _normalise_keywords(cfg.keywords)
    args: list[str] = []
    tags: list[str] = []
    for std in cfg.standards:
        tag = KEYWORD_TAGS[std].tag
        item = next((i for i in mine if i.tag == tag), None)
        if item is None:
            continue
        tags.append(tag)
        current = _as_list(target.metadata.get(tag))
        new, add, remove = _keyword_result(cfg.action, current, keywords)
        if item.status is ChangeStatus.REMOVED:
            args.append(f"-{tag}=")
        elif cfg.action is KeywordAction.REPLACE:
            args.append(f"-{tag}=")
            args.extend(f"-{tag}+={k}" for k in add)
        elif cfg.action is KeywordAction.APPEND:
            args.extend(f"-{tag}+={k}" for k in add)
        else:
            args.extend(f"-{tag}-={k}" for k in remove)
    if not args:
        return []
    return [["exiftool", *_iptc_args(tags), *args, "--", str(target.path)]]


def _date_invocations(
    cfg: DateShiftConfig, target: FileTarget, mine: list[ChangeItem]
) -> list[list[str]]:
    # The exact computed value is written (not a relative ExifTool shift) so
    # the preview, the argv and the read-back all describe the same string.
    args = [f"-{i.tag}={i.proposed_value}" for i in mine]
    if not args:
        return []
    preserve = ["-P"] if cfg.preserve_file_modify_date else []
    return [["exiftool", *preserve, *args, "--", str(target.path)]]


def _copy_invocations(
    cfg: MetadataCopyConfig, target: FileTarget, mine: list[ChangeItem]
) -> list[list[str]]:
    if not mine:
        return []
    mode = [] if cfg.overwrite_existing else ["-wm", "cg"]
    return [
        [
            "exiftool",
            *mode,
            "-TagsFromFile",
            str(cfg.source_path),
            *[f"-{i.tag}" for i in mine],
            "--",
            str(target.path),
        ]
    ]


def build_core_metadata_invocations(
    operation: Operation,
    target: FileTarget,
    items: list[ChangeItem],
) -> list[list[str]]:
    """Build the exact argv arrays (``"exiftool"`` placeholder first)."""
    cfg = _config(operation)
    if operation.op_type is not OperationType.CORE_METADATA or cfg is None:
        return []
    if not target.is_writable:
        return []
    mine = _my_items(target, items)
    if not mine:
        return []
    if isinstance(cfg, TextFieldsConfig):
        return _text_invocations(cfg, target, mine)
    if isinstance(cfg, KeywordConfig):
        return _keyword_invocations(cfg, target, mine)
    if isinstance(cfg, DateShiftConfig):
        return _date_invocations(cfg, target, mine)
    return _copy_invocations(cfg, target, mine)


# --------------------------------------------------------------------------
# Verification
# --------------------------------------------------------------------------


def verify_core_metadata_changes(
    operation: Operation,
    target: FileTarget,
    items: list[ChangeItem],
    readback: dict[str, object],
) -> list[str]:
    """Compare read-back metadata with the plan; return discrepancy strings."""
    cfg = _config(operation)
    problems: list[str] = []
    for item in _my_items(target, items):
        actual = readback.get(item.tag)
        if item.status is ChangeStatus.REMOVED:
            if _as_list(actual):
                problems.append(f"{item.tag} is still present after removal")
            continue
        if isinstance(cfg, KeywordConfig):
            problems.extend(_verify_keywords(cfg, target, item, actual))
            continue
        if actual is None:
            problems.append(f"{item.tag} is missing after the write")
            continue
        got = _as_list(actual)
        if isinstance(cfg, MetadataCopyConfig):
            expected_values = _as_list(cfg.source_metadata.get(item.tag))
            if got != expected_values:
                problems.append(
                    f"{item.tag} read back as {got!r}, expected copied values {expected_values!r}"
                )
            continue
        expected = item.proposed_value.replace("\r\n", "\n").strip()
        if got != [expected]:
            problems.append(
                f"{item.tag} read back as {_as_text(actual)!r}, expected {expected!r}"
            )
    return problems


def _verify_keywords(
    cfg: KeywordConfig, target: FileTarget, item: ChangeItem, actual: object
) -> list[str]:
    got = _as_list(actual)
    keywords = _normalise_keywords(cfg.keywords)
    current = _as_list(target.metadata.get(item.tag))
    expected, _, _ = _keyword_result(cfg.action, current, keywords)
    if sorted(got, key=str.casefold) != sorted(expected, key=str.casefold):
        return [
            f"{item.tag} read back as {got!r}, expected {expected!r}"
        ]
    if len({g.casefold() for g in got}) != len(got):
        return [f"{item.tag} contains duplicate keywords after the write"]
    return []
