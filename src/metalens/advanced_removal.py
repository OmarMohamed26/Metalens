"""Advanced, separately acknowledged metadata removal.

The adapter deliberately extends Engineer 2's selective-removal operation. It
creates exact group-qualified tag selections and delegates planning, ExifTool
argument generation, backup handling, and post-write verification to the
existing MetaLens modules. It never uses ExifTool's broad ``-all=`` assignment.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable

from metalens.change_plan import (
    CAMERA_DEVICE_SERIAL_TAGS,
    IPTC_LOCATION_TAGS,
    SELECTIVE_REMOVAL_EXTENSIONS,
    XMP_LOCATION_PREFIXES,
    XMP_LOCATION_TAGS,
    build_change_plan,
)
from metalens.exiftool_writer import execute_change_plan
from metalens.operations import (
    BatchExecutionReport,
    ChangeItem,
    ChangePlan,
    ChangeStatus,
    ExecutionStatus,
    FileTarget,
    Operation,
    OperationType,
    ScrubGpsConfig,
)
from metalens.results import reconcile_results


RAW_EXTENSIONS = frozenset(
    {
        ".3fr", ".arw", ".cr2", ".cr3", ".dcr", ".dng", ".erf", ".fff",
        ".iiq", ".k25", ".kdc", ".mef", ".mos", ".mrw", ".nef", ".nrw",
        ".orf", ".pef", ".raf", ".raw", ".rw2", ".rwl", ".srw", ".x3f",
    }
)

_PROTECTED_GROUPS = frozenset(
    {
        "file", "system", "composite", "exiftool", "makernotes",
        "icc_profile", "icc-header",
    }
)

# These are camera-maker namespaces or explicit MakerNote namespaces. They
# are retained because they can contain rendering, calibration, and
# manufacturer-specific capture information which is not safe to flatten.
_MAKER_NOTE_GROUPS = frozenset(
    {
        "apple", "canon", "canonvrd", "casio", "dji", "fujifilm", "ge",
        "gopro", "hasselblad", "hp", "jvc", "kodak", "kowa",
        "leaf", "minolta", "nikon", "nikoncapture", "olympus", "panasonic",
        "pentax", "phaseone", "ricoh", "samsung", "sigma", "sony",
    }
)

# DNG/RAW rendering and color-calibration fields. On a RAW file these are
# deliberately preserved even when their Group:Name namespace is IFD0/EXIF.
_RAW_RENDERING_GROUPS = frozenset({"xmp-crs"})

_RAW_RENDERING_TAG_NAMES = frozenset(
    {
        "activearea", "analogbalance", "asshoticcprofile", "asshotneutral",
        "asshotpreprofilematrix", "asshotwhitexy", "baselineexposure",
        "baselinelinearresponse",
        "baselinenoise", "baselinesharpness", "bayergreensplit", "blacklevel",
        "blackleveldeltah", "blackleveldeltav", "blacklevelrepeatdim",
        "bestqualityscale", "cameracalibration1", "cameracalibration2",
        "cameraprofile", "colorspace",
        "cameracalibrationsignature", "cfalayout", "cfaplanecolor",
        "colormatrix1", "colormatrix2", "colorimetricreference",
        "currenticcprofile", "currentpreprofilematrix", "defaultcroporigin",
        "defaultcropsize", "defaultscale", "dngbackwardversion", "dngversion",
        "gamma", "lensprofile", "makernote",
        "forwardmatrix1", "forwardmatrix2", "linearizationtable",
        "linearresponselimit", "localizedcameramodel", "maskedareas",
        "noiseprofile", "op codelist1", "op codelist2", "op codelist3",
        "opcodelist1", "opcodelist2", "opcodelist3",
        "profilecalibrationsignature", "profilehuesatmapdata1",
        "profilehuesatmapdata2", "profilehuesatmapdims", "profilelooktabledata",
        "profilelooktabledims", "profilename", "profiletonecurve", "tonecurve",
        "whitebalance", "whitepoint", "primarychromaticities", "ycbcrcoefficients",
        "rawdatauniqueid", "rawimagedigest", "reductionmatrix1",
        "reductionmatrix2", "rowinterleavefactor", "subtileblocksize",
        "uniquecameramodel", "whitelevel",
    }
)

# ExifTool groups that are commonly writable metadata namespaces. Unknown
# namespaces are reported as unsupported rather than guessed at.
_SUPPORTED_GROUPS = frozenset(
    {
        "exif", "ifd0", "ifd1", "exififd", "gps", "iptc", "pdf", "png",
        "photoshop", "quicktime", "track1", "track2", "itemlist", "userdata",
        "keys", "riff", "avi", "wav", "id3", "mpeg", "matroska", "asf",
        "flac", "vorbis", "ape", "flash", "jpeg", "jfif", "dng", "xmp",
    }
)


@dataclass(frozen=True)
class AdvancedRemoveAllConfig:
    """Configuration for the advanced destructive removal operation.

    ``acknowledged`` defaults to False so merely creating a configuration can
    never authorize removal. Execution additionally requires ``confirmed``.
    ICC profiles remain untouched unless ``remove_icc_profile`` is True.
    """

    acknowledged: bool = False
    remove_icc_profile: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.acknowledged, bool):
            raise ValueError("acknowledged must be a boolean.")
        if not isinstance(self.remove_icc_profile, bool):
            raise ValueError("remove_icc_profile must be a boolean.")


@dataclass(frozen=True)
class RemovalAudit:
    """Per-file breakdown of scheduled, remaining, unsupported, and unverified data."""

    file_path: Path
    scheduled_for_removal: tuple[str, ...] = ()
    metadata_that_remains: tuple[str, ...] = ()
    unsupported_tags: tuple[str, ...] = ()
    cannot_be_verified: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class AdvancedRemoveAllPlan:
    """Typed E3 operation facade around the shared ``ChangePlan``."""

    change_plan: ChangePlan
    config: AdvancedRemoveAllConfig
    audits: tuple[RemovalAudit, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class AdvancedRemoveAllExecution:
    """Shared execution report plus the final per-file privacy audit."""

    report: BatchExecutionReport
    audits: tuple[RemovalAudit, ...]


class DestructiveAcknowledgementRequired(RuntimeError):
    """Raised when an advanced remove-all plan is executed without both gates."""


def _has_value(value: object) -> bool:
    return value is not None and bool(str(value).strip())


def _is_raw_file(path: Path) -> bool:
    return path.suffix.casefold() in RAW_EXTENSIONS


def _is_maker_note_group(group: str) -> bool:
    normalized = group.casefold().replace(" ", "")
    return (
        normalized in _MAKER_NOTE_GROUPS
        or "makernote" in normalized
        or normalized.endswith("vrd")
        or normalized.endswith("capture") and normalized in _MAKER_NOTE_GROUPS
    )


def _tag_name(tag: str) -> str:
    return tag.rpartition(":")[2]


def _safe_exact_tag(tag: str, *, preserve_raw_rendering: bool) -> tuple[bool, str]:
    group, separator, name = tag.partition(":")
    if not separator or not group or not name:
        return False, "Tag is not a group-qualified ExifTool metadata field."
    if (
        any(character.isspace() for character in tag)
        or any(character in tag for character in "*?=")
        or group.casefold() in _PROTECTED_GROUPS
        or name.casefold() == "all"
    ):
        return False, "Tag is protected or cannot be addressed safely."
    if _is_maker_note_group(group):
        return False, "MakerNote/vendor namespace retained to protect camera-specific data."
    if preserve_raw_rendering and group.casefold() in _RAW_RENDERING_GROUPS:
        return False, "RAW develop/rendering metadata group retained."
    if group.casefold() not in _SUPPORTED_GROUPS and not group.casefold().startswith("xmp-"):
        return False, f"ExifTool group {group!r} is not in the conservative removal allowlist."
    if preserve_raw_rendering and _tag_name(tag).casefold() in _RAW_RENDERING_TAG_NAMES:
        return False, "RAW rendering/calibration field retained."
    return True, ""


def _present_metadata_tags(metadata: dict[str, object]) -> set[str]:
    return {tag for tag, value in metadata.items() if _has_value(value)}


def _known_scope_tag(tag: str) -> bool:
    if tag.startswith("GPS:") or tag.startswith("Composite:GPS"):
        return True
    if tag in CAMERA_DEVICE_SERIAL_TAGS or tag in IPTC_LOCATION_TAGS or tag in XMP_LOCATION_TAGS:
        return True
    return any(tag.startswith(prefix) for prefix in XMP_LOCATION_PREFIXES)


def _build_removal_config(
    targets: list[FileTarget], config: AdvancedRemoveAllConfig
) -> ScrubGpsConfig:
    exact_tags: set[str] = set()
    for target in targets:
        raw_target = _is_raw_file(target.path)
        for tag in target.metadata:
            if not _has_value(target.metadata[tag]) or _known_scope_tag(tag):
                continue
            safe, _ = _safe_exact_tag(tag, preserve_raw_rendering=raw_target)
            if safe:
                exact_tags.add(tag)
    return ScrubGpsConfig(
        remove_gps=True,
        remove_camera_serial=True,
        remove_iptc_location=True,
        remove_xmp_location=True,
        sensitive_tags=tuple(sorted(exact_tags)),
        metadata_groups=(),
        remove_icc_profile=config.remove_icc_profile,
    )


def _audit_for_target(
    target: FileTarget,
    plan: ChangePlan,
    *,
    config: AdvancedRemoveAllConfig,
    extra_unsupported: Iterable[str] = (),
    extra_unverified: Iterable[str] = (),
    extra_notes: Iterable[str] = (),
) -> RemovalAudit:
    target_items = [item for item in plan.items if item.file_path == target.path]
    scheduled = {
        item.tag
        for item in target_items
        if item.status is ChangeStatus.REMOVED
        and item.tag not in {"GPS group (No GPS tags)"}
        and "(No tags)" not in item.tag
    }
    blocked = {
        item.tag
        for item in target_items
        if item.status is ChangeStatus.BLOCKED
        and item.tag in target.metadata
        and _has_value(target.metadata.get(item.tag))
    }
    unsupported = set(extra_unsupported) | blocked
    if config.remove_icc_profile and any(
        item.tag == "ICC_Profile" and item.status is ChangeStatus.BLOCKED
        for item in target_items
    ):
        unsupported.add("ICC_Profile")
    present = _present_metadata_tags(target.metadata)
    # Every visible field not scheduled is reported as remaining. Unsupported
    # fields also appear in unsupported_tags so the reason is independently clear.
    remains = present - scheduled
    if config.remove_icc_profile and "ICC_Profile" in scheduled:
        remains = {
            tag for tag in remains
            if tag != "ICC_Profile" and not tag.startswith(("ICC_Profile:", "ICC-header:"))
        }
    unverified = set(extra_unverified)
    notes = list(extra_notes)

    if config.remove_icc_profile:
        icc_keys = {
            key for key in target.metadata
            if key == "ICC_Profile" or key.startswith(("ICC_Profile:", "ICC-header:"))
        }
        if not icc_keys:
            unverified.add("ICC_Profile (profile presence not inspected)")

    if target.path.suffix.casefold() == ".pdf":
        notes.append(
            "PDF metadata updates are not enabled by this selective-removal adapter. "
            "ExifTool PDF updates can be incremental; old metadata may remain recoverable."
        )

    if _is_raw_file(target.path):
        protected = sorted(
            tag for tag in remains
            if _is_maker_note_group(tag.partition(":")[0])
            or tag.partition(":")[0].casefold() in _RAW_RENDERING_GROUPS
            or _tag_name(tag).casefold() in _RAW_RENDERING_TAG_NAMES
        )
        if protected:
            notes.append("MakerNote and RAW rendering/calibration fields are intentionally preserved.")

    return RemovalAudit(
        file_path=target.path,
        scheduled_for_removal=tuple(sorted(scheduled)),
        metadata_that_remains=tuple(sorted(remains)),
        unsupported_tags=tuple(sorted(unsupported)),
        cannot_be_verified=tuple(sorted(unverified)),
        notes=tuple(dict.fromkeys(notes)),
    )


def build_advanced_remove_all_plan(
    targets: list[FileTarget],
    config: AdvancedRemoveAllConfig | None = None,
) -> AdvancedRemoveAllPlan:
    """Build a separate advanced remove-all preview using selective-removal plumbing.

    The planner selects each visible, safely addressable metadata tag rather
    than using ``-all=``. This lets the existing selective-removal framework
    retain ICC and RAW rendering fields and report unsupported fields exactly.
    """
    effective_config = config or AdvancedRemoveAllConfig()
    if not isinstance(effective_config, AdvancedRemoveAllConfig):
        raise TypeError("config must be an AdvancedRemoveAllConfig instance.")

    warnings = [
        "Advanced remove-all is destructive and is never selected by default. "
        "The separate acknowledgement must be checked before planning and execution.",
        "This operation removes visible, safely addressable metadata fields; it does not guarantee complete erasure and is not secure sanitization.",
        "ExifTool's _original backup may retain the original sensitive metadata. Keep the backup path visible and protect or dispose of it separately.",
        "ICC profiles are preserved unless ICC removal is explicitly selected and the target format supports it.",
        "RAW MakerNotes and known rendering/calibration fields are preserved to avoid damaging important camera-specific information.",
        "PDF metadata removal is not enabled here. ExifTool PDF updates may be incremental, and old metadata may remain recoverable; this is not secure PDF sanitization.",
    ]

    if not effective_config.acknowledged:
        base = build_change_plan(targets, [])
        blocked_items = [
            ChangeItem(
                file_path=target.path,
                file_name=target.path.name,
                operation_type=OperationType.SCRUB_GPS,
                tag="Advanced remove-all metadata",
                current_value="(not changed)",
                proposed_value="(blocked: acknowledgement required)",
                status=ChangeStatus.BLOCKED,
                is_writable=target.is_writable,
                note="This separate destructive operation requires explicit user acknowledgement.",
            )
            for target in targets
        ]
        safe_plan = replace(
            base,
            items=blocked_items,
            warnings=list(dict.fromkeys([*base.warnings, *warnings])),
            command_display="No ExifTool command is planned: explicit destructive acknowledgement is required.",
        )
        audits = tuple(
            RemovalAudit(
                file_path=target.path,
                metadata_that_remains=tuple(sorted(_present_metadata_tags(target.metadata))),
                cannot_be_verified=("No removal planned; acknowledgement is missing.",),
                notes=("No metadata changes are scheduled.",),
            )
            for target in targets
        )
        return AdvancedRemoveAllPlan(safe_plan, effective_config, audits, tuple(warnings))

    scrub_config = _build_removal_config(targets, effective_config)
    operation = Operation(
        OperationType.SCRUB_GPS,
        scrub_gps=scrub_config,
        extension_config=effective_config,
    )
    plan = build_change_plan(targets, [operation])

    extra_unsupported_by_path: dict[Path, set[str]] = {target.path: set() for target in targets}
    extra_unverified_by_path: dict[Path, set[str]] = {target.path: set() for target in targets}
    extra_notes_by_path: dict[Path, list[str]] = {target.path: [] for target in targets}
    extra_items: list[ChangeItem] = []

    for target in targets:
        is_supported = target.path.suffix.casefold() in SELECTIVE_REMOVAL_EXTENSIONS
        if not is_supported and _present_metadata_tags(target.metadata):
            unsupported_tags = _present_metadata_tags(target.metadata)
            extra_unsupported_by_path[target.path].update(unsupported_tags)
            extra_notes_by_path[target.path].append(
                f"Selective removal is not enabled for {target.path.suffix or 'extensionless'} files."
            )
            extra_items.append(
                ChangeItem(
                    file_path=target.path,
                    file_name=target.path.name,
                    operation_type=OperationType.SCRUB_GPS,
                    tag="Advanced remove-all format support",
                    current_value="metadata present",
                    proposed_value="(not removed)",
                    status=ChangeStatus.BLOCKED,
                    is_writable=target.is_writable,
                    note=extra_notes_by_path[target.path][-1],
                )
            )

        if _is_raw_file(target.path):
            for tag in _present_metadata_tags(target.metadata):
                group = tag.partition(":")[0]
                safe, reason = _safe_exact_tag(
                    tag,
                    preserve_raw_rendering=True,
                )
                if not safe and (
                    _is_maker_note_group(group)
                    or group.casefold() in _RAW_RENDERING_GROUPS
                    or _tag_name(tag).casefold() in _RAW_RENDERING_TAG_NAMES
                ):
                    extra_notes_by_path[target.path].append(f"Preserved {tag}: {reason}")
                elif not safe and group.casefold() not in _PROTECTED_GROUPS:
                    extra_unsupported_by_path[target.path].add(tag)

        for tag in _present_metadata_tags(target.metadata):
            safe, reason = _safe_exact_tag(
                tag,
                preserve_raw_rendering=_is_raw_file(target.path),
            )
            if not safe and tag not in extra_unsupported_by_path[target.path]:
                group = tag.partition(":")[0]
                if (
                    group.casefold() not in _PROTECTED_GROUPS
                    and not _is_maker_note_group(group)
                    and not (
                        _is_raw_file(target.path)
                        and (
                            group.casefold() in _RAW_RENDERING_GROUPS
                            or _tag_name(tag).casefold() in _RAW_RENDERING_TAG_NAMES
                        )
                    )
                ):
                    extra_unsupported_by_path[target.path].add(tag)
                    extra_notes_by_path[target.path].append(f"Could not schedule {tag}: {reason}")

        if target.path.suffix.casefold() == ".pdf":
            extra_unverified_by_path[target.path].add(
                "PDF historical/incremental metadata cannot be verified as erased"
            )

    if extra_items:
        plan = replace(plan, items=[*plan.items, *extra_items])

    audits = tuple(
        _audit_for_target(
            target,
            plan,
            config=effective_config,
            extra_unsupported=extra_unsupported_by_path[target.path],
            extra_unverified=extra_unverified_by_path[target.path],
            extra_notes=extra_notes_by_path[target.path],
        )
        for target in targets
    )

    if effective_config.remove_icc_profile:
        warnings.append(
            "Explicit ICC removal is format-limited to JPEG, TIFF, and PNG; unsupported or uninspected profiles are reported rather than assumed removed."
        )
    for audit in audits:
        if audit.unsupported_tags:
            warnings.append(
                f"{audit.file_path.name}: {len(audit.unsupported_tags)} metadata field(s) are unsupported or remain blocked."
            )
        if audit.cannot_be_verified:
            warnings.append(
                f"{audit.file_path.name}: {len(audit.cannot_be_verified)} metadata condition(s) cannot be verified from the current metadata snapshot."
            )

    plan = replace(
        plan,
        warnings=list(dict.fromkeys([*plan.warnings, *warnings])),
    )
    return AdvancedRemoveAllPlan(plan, effective_config, audits, tuple(dict.fromkeys(warnings)))


def execute_advanced_remove_all(
    preview: AdvancedRemoveAllPlan,
    *,
    confirmed: bool = False,
    exiftool_path: str | None = None,
) -> AdvancedRemoveAllExecution:
    """Execute through the existing ExifTool writer after both acknowledgement gates."""
    if not isinstance(preview, AdvancedRemoveAllPlan):
        raise TypeError("preview must be an AdvancedRemoveAllPlan instance.")
    if not preview.config.acknowledged or not confirmed:
        raise DestructiveAcknowledgementRequired(
            "Advanced remove-all requires the configuration acknowledgement and the final confirmation step."
        )

    has_write_commands = any(
        invocation
        for commands in preview.change_plan.command_invocations.values()
        for invocation in commands
    )
    if has_write_commands:
        report = execute_change_plan(
            preview.change_plan, exiftool_path=exiftool_path
        )
    else:
        # The shared writer resolves ExifTool before inspecting per-file work.
        # Avoid requiring the binary for a batch where every target is blocked
        # or no stored metadata needs removal.
        outcomes: dict[Path, tuple[ExecutionStatus, str, Path | None]] = {}
        audit_by_path = {audit.file_path: audit for audit in preview.audits}
        for target in preview.change_plan.targets:
            audit = audit_by_path[target.path]
            if audit.scheduled_for_removal:
                status = ExecutionStatus.FAILED
                detail = (
                    "The preview scheduled metadata removal but produced no write command; "
                    "no metadata was changed."
                )
            elif (
                audit.metadata_that_remains
                or audit.unsupported_tags
                or audit.cannot_be_verified
            ):
                status = ExecutionStatus.SKIPPED
                detail = (
                    "No supported metadata write was available for this file; "
                    "remaining, unsupported, or unverified fields are shown in the audit."
                )
            else:
                status = ExecutionStatus.UNCHANGED
                detail = "No stored metadata was available for the requested removal."
            outcomes[target.path] = (status, detail, None)
        report = reconcile_results(
            plan=preview.change_plan,
            per_file_outcomes=outcomes,
            invoked_files=set(),
            invocation_count=0,
            raw_stdout="",
            raw_stderr="",
        )

    final_audits: list[RemovalAudit] = []
    result_by_path = {result.file_path: result for result in report.results}

    for audit in preview.audits:
        result = result_by_path.get(audit.file_path)
        unverified = set(audit.cannot_be_verified)
        notes = list(audit.notes)
        if result is None:
            unverified.update(audit.scheduled_for_removal)
            notes.append("No execution result was returned for this selected file.")
        elif result.status in {
            ExecutionStatus.FAILED,
            ExecutionStatus.VERIFICATION_FAILED,
        }:
            unverified.update(audit.scheduled_for_removal)
            notes.append(
                "Scheduled metadata could not be confirmed as removed: "
                + (result.error_reason or result.summary)
            )
        elif result.status is ExecutionStatus.SKIPPED and audit.scheduled_for_removal:
            unverified.update(audit.scheduled_for_removal)
            notes.append("The file was skipped; scheduled metadata remains unverified.")
        if result is not None and result.backup_path is not None:
            notes.append(
                f"Original backup retained at {result.backup_path}; it may contain the removed metadata."
            )
        final_audits.append(
            replace(
                audit,
                cannot_be_verified=tuple(sorted(unverified)),
                notes=tuple(dict.fromkeys(notes)),
            )
        )

    return AdvancedRemoveAllExecution(report=report, audits=tuple(final_audits))
