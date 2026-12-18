from __future__ import annotations

from pathlib import Path

from metalens.core_metadata_operations import (
    DATE_FIELDS,
    FIELD_DEFINITIONS,
    DateShiftConfig,
    KeywordAction,
    KeywordConfig,
    MetadataCopyConfig,
    TextFieldEdit,
    TextFieldsConfig,
    WriteMode,
    build_core_metadata_invocations,
    core_metadata_warnings,
    core_operation,
    get_field_definition,
    plan_core_metadata_changes,
    shift_timestamp,
    validate_core_metadata_operation,
    verify_core_metadata_changes,
)
from metalens.operations import (
    ChangeStatus,
    FileTarget,
    Operation,
    OperationType,
)


def _t(name: str, metadata: dict | None = None, writable: bool = True) -> FileTarget:
    return FileTarget(Path("/photos") / name, metadata or {}, writable)


def _by_tag(items, tag):
    return [i for i in items if i.tag == tag]


def _plan_cmds(op, targets):
    items = plan_core_metadata_changes(op, targets)
    cmds = {t.path: build_core_metadata_invocations(op, t, items) for t in targets}
    return items, cmds


# ---------------------------------------------------------------- definitions


def test_definitions_use_distinct_namespaced_tags():
    artist = {t.tag for t in get_field_definition("artist").tags}
    creator = {t.tag for t in get_field_definition("creator").tags}
    assert artist == {"IFD0:Artist", "XMP-tiff:Artist"}
    assert "IFD0:Artist" not in creator  # EXIF Artist != IPTC By-line/dc:Creator
    assert {"IPTC:By-line", "XMP-dc:Creator"} == creator
    for definition in FIELD_DEFINITIONS.values():
        for tagdef in definition.tags:
            assert ":" in tagdef.tag and tagdef.standard in {
                "exif", "iptc", "xmp", "pdf", "file"
            }


def test_unknown_field_is_invalid():
    op = core_operation(TextFieldsConfig((TextFieldEdit("nope", "x"),)))
    errors = validate_core_metadata_operation(op, [_t("a.jpg")])
    assert any("Unknown metadata field" in e for e in errors)
    assert plan_core_metadata_changes(op, [_t("a.jpg")]) == []


def test_wrong_operation_type_and_missing_config():
    bad = Operation(op_type=OperationType.SET_COPYRIGHT)
    assert validate_core_metadata_operation(bad, [_t("a.jpg")])
    none_cfg = Operation(op_type=OperationType.CORE_METADATA)
    assert validate_core_metadata_operation(none_cfg, [_t("a.jpg")])
    assert plan_core_metadata_changes(none_cfg, [_t("a.jpg")]) == []
    assert build_core_metadata_invocations(none_cfg, _t("a.jpg"), []) == []


# ------------------------------------------------------------- text fields A-C


def test_artist_replace_states_absent_empty_existing_same():
    targets = [
        _t("absent.jpg"),
        _t("empty.jpg", {"IFD0:Artist": ""}),
        _t("existing.jpg", {"IFD0:Artist": "Old"}),
        _t("same.jpg", {"IFD0:Artist": "Jane"}),
    ]
    op = core_operation(
        TextFieldsConfig((TextFieldEdit("artist", "Jane", standards=("exif",)),))
    )
    items = plan_core_metadata_changes(op, targets)
    by_file = {i.file_name: i for i in items}
    assert by_file["absent.jpg"].current_value == "(absent)"
    assert by_file["absent.jpg"].status is ChangeStatus.MODIFIED
    assert by_file["empty.jpg"].current_value == "(empty)"
    assert by_file["empty.jpg"].status is ChangeStatus.MODIFIED
    assert "Fills empty" in by_file["empty.jpg"].note
    assert "Replaces" in by_file["existing.jpg"].note
    assert by_file["same.jpg"].status is ChangeStatus.UNCHANGED
    assert all(i.operation_type is OperationType.CORE_METADATA for i in items)


def test_copyright_fill_empty_preserves_existing_and_guards_write():
    cfg = TextFieldsConfig(
        (TextFieldEdit("copyright", "(c) 2026 Jane", WriteMode.FILL_EMPTY, ("exif", "xmp")),)
    )
    op = core_operation(cfg)
    existing = _t("has.jpg", {"IFD0:Copyright": "Keep me"})
    empty = _t("none.jpg")
    items, cmds = _plan_cmds(op, [existing, empty])
    kept = _by_tag([i for i in items if i.file_name == "has.jpg"], "IFD0:Copyright")[0]
    assert kept.status is ChangeStatus.UNCHANGED and kept.proposed_value == "Keep me"
    assert "preserved" in kept.note
    # existing file still fills the *other* empty standard (XMP) only
    assert [i.tag for i in items if i.file_name == "has.jpg" and i.status is ChangeStatus.MODIFIED] == ["XMP-dc:Rights"]
    for argv in cmds[empty.path]:
        assert argv[0] == "exiftool" and argv[-2:] == ["--", str(empty.path)]
        assert "-if" in argv  # per-tag stale-data guard
        assert not any("<=" in a for a in argv)  # never the external-file syntax
    assert any("-IFD0:Copyright=(c) 2026 Jane" in c for c in cmds[empty.path])


def test_copyright_replace_bundles_into_one_command_and_iptc_utf8():
    op = core_operation(TextFieldsConfig((TextFieldEdit("copyright", "© Zoë"),)))
    tgt = _t("a.jpg", {"IFD0:Copyright": "old"})
    items, cmds = _plan_cmds(op, [tgt])
    assert len(cmds[tgt.path]) == 1
    argv = cmds[tgt.path][0]
    assert "-IPTC:CodedCharacterSet=UTF8" in argv
    assert "-IFD0:Copyright=© Zoë" in argv
    assert "-IPTC:CopyrightNotice=© Zoë" in argv
    assert "-XMP-dc:Rights=© Zoë" in argv


def test_unsupported_format_is_blocked_not_success():
    op = core_operation(TextFieldsConfig((TextFieldEdit("caption", "Cap"),)))
    png = _t("a.png")
    items, cmds = _plan_cmds(op, [png, _t("b.jpg")])
    png_item = [i for i in items if i.file_name == "a.png"][0]
    assert png_item.status is ChangeStatus.BLOCKED and "Unsupported" in png_item.note
    assert cmds[png.path] == []
    # PNG-only batch cannot succeed at all -> validation error
    assert validate_core_metadata_operation(op, [png])
    assert validate_core_metadata_operation(op, [png, _t("b.jpg")]) == []


def test_read_only_target_blocked_and_no_command():
    op = core_operation(TextFieldsConfig((TextFieldEdit("title", "T"),)))
    ro = _t("a.jpg", writable=False)
    items, cmds = _plan_cmds(op, [ro])
    assert all(i.status is ChangeStatus.BLOCKED for i in items)
    assert cmds[ro.path] == []


def test_clear_field_absent_vs_present():
    op = core_operation(TextFieldsConfig((TextFieldEdit("artist", clear=True, standards=("exif",)),)))
    items, cmds = _plan_cmds(op, [_t("a.jpg"), _t("b.jpg", {"IFD0:Artist": "X"})])
    assert [i.status for i in items] == [ChangeStatus.UNCHANGED, ChangeStatus.REMOVED]
    assert "Field is absent" in items[0].note
    assert cmds[Path("/photos/b.jpg")] == [["exiftool", "-IFD0:Artist=", "--", "/photos/b.jpg"]]


def test_validation_empty_value_control_chars_urls_and_conflicts():
    def errs(*edits):
        return validate_core_metadata_operation(core_operation(TextFieldsConfig(tuple(edits))), [_t("a.jpg")])

    assert any("empty" in e for e in errs(TextFieldEdit("title", "  ")))
    assert any("control" in e for e in errs(TextFieldEdit("title", "a\x01b")))
    assert any("single line" in e for e in errs(TextFieldEdit("title", "a\nb")))
    assert errs(TextFieldEdit("description", "a\nb")) == []
    assert any("URL" in e for e in errs(TextFieldEdit("license_url", "not a url")))
    assert errs(TextFieldEdit("license_url", "https://creativecommons.org/licenses/by/4.0/")) == []
    # photographer and creator share IPTC:By-line / XMP-dc:Creator
    assert any("both" in e for e in errs(TextFieldEdit("creator", "A"), TextFieldEdit("photographer", "B")))
    assert errs(TextFieldEdit("creator", "A"), TextFieldEdit("photographer", "A")) == []
    assert any("No metadata fields" in e for e in validate_core_metadata_operation(core_operation(TextFieldsConfig(())), [_t("a.jpg")]))


def test_iptc_length_limit_blocks_only_that_tag():
    op = core_operation(TextFieldsConfig((TextFieldEdit("title", "x" * 70),)))
    items = plan_core_metadata_changes(op, [_t("a.jpg")])
    iptc = _by_tag(items, "IPTC:ObjectName")[0]
    xmp = _by_tag(items, "XMP-dc:Title")[0]
    assert iptc.status is ChangeStatus.BLOCKED and "64" in iptc.note
    assert xmp.status is ChangeStatus.MODIFIED


def test_unicode_and_dash_values_and_dash_filename_use_argv_and_separator():
    op = core_operation(TextFieldsConfig((TextFieldEdit("description", "-rm -rf 日本語 $HOME 'q' \"d\"", standards=("exif",)),)))
    tgt = FileTarget(Path("/photos/-weird name é.jpg"), {})
    items = plan_core_metadata_changes(op, [tgt])
    argv = build_core_metadata_invocations(op, tgt, items)[0]
    assert argv[-2:] == ["--", "/photos/-weird name é.jpg"]
    assert "-IFD0:ImageDescription=-rm -rf 日本語 $HOME 'q' \"d\"" in argv


def test_comment_fields_respect_format_support():
    op = core_operation(TextFieldsConfig((TextFieldEdit("comment", "hi"),)))
    items = plan_core_metadata_changes(op, [_t("a.tif")])
    notes = {i.tag: i for i in items}
    assert notes["File:Comment"].status is ChangeStatus.BLOCKED
    assert notes["ExifIFD:UserComment"].status is ChangeStatus.MODIFIED


def test_verify_text_ok_missing_wrong_and_list_readback():
    op = core_operation(TextFieldsConfig((TextFieldEdit("creator", "Jane"),)))
    tgt = _t("a.jpg")
    items = plan_core_metadata_changes(op, [tgt])
    ok = {"IPTC:By-line": "Jane", "XMP-dc:Creator": ["Jane"]}
    assert verify_core_metadata_changes(op, tgt, items, ok) == []
    bad = verify_core_metadata_changes(op, tgt, items, {"IPTC:By-line": "Other"})
    assert any("read back as 'Other'" in p for p in bad)
    assert any("XMP-dc:Creator is missing" in p for p in bad)


def test_verify_removal_still_present():
    op = core_operation(TextFieldsConfig((TextFieldEdit("artist", clear=True, standards=("exif",)),)))
    tgt = _t("a.jpg", {"IFD0:Artist": "X"})
    items = plan_core_metadata_changes(op, [tgt])
    assert verify_core_metadata_changes(op, tgt, items, {"IFD0:Artist": "X"})
    assert verify_core_metadata_changes(op, tgt, items, {}) == []


# -------------------------------------------------------------------- keywords


def test_keyword_replace_append_remove_and_duplicates():
    cur = {"IPTC:Keywords": ["Cat", "dog"], "XMP-dc:Subject": "Cat"}
    tgt = _t("a.jpg", cur)

    rep = core_operation(KeywordConfig(KeywordAction.REPLACE, ("sun", "Sun", " sea ")))
    items, cmds = _plan_cmds(rep, [tgt])
    argv = cmds[tgt.path][0]
    assert argv.count("-IPTC:Keywords=") == 1 and "-IPTC:Keywords+=sun" in argv
    assert "-IPTC:Keywords+=Sun" not in argv and "-IPTC:Keywords+=sea" in argv
    assert "-IPTC:CodedCharacterSet=UTF8" in argv

    app = core_operation(KeywordConfig(KeywordAction.APPEND, ("CAT", "bird")))
    items, cmds = _plan_cmds(app, [tgt])
    argv = cmds[tgt.path][0]
    assert "-IPTC:Keywords+=bird" in argv and "-IPTC:Keywords+=CAT" not in argv
    assert _by_tag(items, "IPTC:Keywords")[0].proposed_value == "Cat; dog; bird"
    assert _by_tag(items, "XMP-dc:Subject")[0].proposed_value == "Cat; bird"

    rem = core_operation(KeywordConfig(KeywordAction.REMOVE, ("DOG", "none")))
    items, cmds = _plan_cmds(rem, [tgt])
    argv = cmds[tgt.path][0]
    assert "-IPTC:Keywords-=dog" in argv  # exact stored spelling is used
    xmp = _by_tag(items, "XMP-dc:Subject")[0]
    assert xmp.status is ChangeStatus.UNCHANGED


def test_keyword_noop_remove_all_and_validation():
    tgt = _t("a.jpg", {"IPTC:Keywords": "solo"})
    rem = core_operation(KeywordConfig(KeywordAction.REMOVE, ("solo",), ("iptc",)))
    items = plan_core_metadata_changes(rem, [tgt])
    assert items[0].status is ChangeStatus.REMOVED
    clear = core_operation(KeywordConfig(KeywordAction.REPLACE, (), ("iptc",)))
    assert validate_core_metadata_operation(clear, [tgt]) == []
    assert plan_core_metadata_changes(clear, [tgt])[0].status is ChangeStatus.REMOVED
    app = core_operation(KeywordConfig(KeywordAction.APPEND, ("  ",)))
    assert any("at least one keyword" in e for e in validate_core_metadata_operation(app, [tgt]))
    bad_std = core_operation(KeywordConfig(KeywordAction.APPEND, ("a",), ("exif",)))
    assert validate_core_metadata_operation(bad_std, [tgt])


def test_keyword_iptc_length_and_unicode_and_png_unsupported():
    long_kw = core_operation(KeywordConfig(KeywordAction.APPEND, ("k" * 65,)))
    items = plan_core_metadata_changes(long_kw, [_t("a.jpg")])
    assert _by_tag(items, "IPTC:Keywords")[0].status is ChangeStatus.BLOCKED
    assert _by_tag(items, "XMP-dc:Subject")[0].status is ChangeStatus.MODIFIED
    uni = core_operation(KeywordConfig(KeywordAction.APPEND, ("café", "日本"), ("xmp",)))
    tgt = _t("a.jpg")
    argv = build_core_metadata_invocations(uni, tgt, plan_core_metadata_changes(uni, [tgt]))[0]
    assert "-XMP-dc:Subject+=café" in argv and "-XMP-dc:Subject+=日本" in argv
    png = plan_core_metadata_changes(long_kw, [_t("a.png")])
    assert _by_tag(png, "IPTC:Keywords")[0].status is ChangeStatus.BLOCKED


def test_keyword_verify_detects_missing_and_duplicates():
    tgt = _t("a.jpg", {"IPTC:Keywords": ["a"]})
    op = core_operation(KeywordConfig(KeywordAction.APPEND, ("b",), ("iptc",)))
    items = plan_core_metadata_changes(op, [tgt])
    assert verify_core_metadata_changes(op, tgt, items, {"IPTC:Keywords": ["a", "b"]}) == []
    assert verify_core_metadata_changes(op, tgt, items, {"IPTC:Keywords": ["a"]})
    dup = verify_core_metadata_changes(op, tgt, items, {"IPTC:Keywords": ["a", "b", "B"]})
    assert dup


# ----------------------------------------------------------------------- dates


def test_shift_timestamp_formats_and_invalid():
    assert shift_timestamp("2024:01:01 10:00:00", 0, 1, 30, 0) == "2024:01:01 11:30:00"
    assert shift_timestamp("2024:01:01 00:10:00", 0, 0, -20, 0) == "2023:12:31 23:50:00"
    assert shift_timestamp("2024:02:28 23:00:00", 1, 2, 0, 0) == "2024:03:01 01:00:00"  # leap year
    assert shift_timestamp("2024:01:01 10:00:00.25+02:00", 0, 1, 0, 0) == "2024:01:01 11:00:00.25+02:00"
    assert shift_timestamp("2024:01:01 10:00:00Z", 0, -1, 0, 0) == "2024:01:01 09:00:00Z"
    assert shift_timestamp("0000:00:00 00:00:00", 0, 1, 0, 0) is None
    assert shift_timestamp("garbage", 0, 1, 0, 0) is None
    assert shift_timestamp("2024-01-01", 0, 1, 0, 0) is None
    assert shift_timestamp("0001:01:01 00:00:00", 0, -1, 0, 0) is None  # underflow


def test_date_plan_states_and_invocation_preserves_mtime():
    cfg = DateShiftConfig(("ExifIFD:DateTimeOriginal", "ExifIFD:CreateDate", "XMP-xmp:ModifyDate"), hours=-2, minutes=-30)
    op = core_operation(cfg)
    tgt = _t("a.jpg", {
        "ExifIFD:DateTimeOriginal": "2024:06:01 12:00:00",
        "ExifIFD:CreateDate": "bad value",
        "XMP-xmp:ModifyDate": "2024:06:01 12:00:00+02:00",
    })
    items, cmds = _plan_cmds(op, [tgt])
    by = {i.tag: i for i in items}
    assert by["ExifIFD:DateTimeOriginal"].proposed_value == "2024:06:01 09:30:00"
    assert by["ExifIFD:CreateDate"].status is ChangeStatus.BLOCKED
    assert by["XMP-xmp:ModifyDate"].proposed_value == "2024:06:01 09:30:00+02:00"
    argv = cmds[tgt.path][0]
    assert argv[:2] == ["exiftool", "-P"]
    assert "-ExifIFD:DateTimeOriginal=2024:06:01 09:30:00" in argv
    assert not any("FileModifyDate" in a or "ExifIFD:CreateDate" in a for a in argv)
    assert verify_core_metadata_changes(
        op, tgt, items,
        {"ExifIFD:DateTimeOriginal": "2024:06:01 09:30:00", "XMP-xmp:ModifyDate": "2024:06:01 09:30:00+02:00"},
    ) == []
    assert verify_core_metadata_changes(op, tgt, items, {"ExifIFD:DateTimeOriginal": "2024:06:01 12:00:00"})


def test_date_absent_unsupported_and_pdf_and_optional_mtime():
    cfg = DateShiftConfig(("ExifIFD:DateTimeOriginal", "XMP-xmp:CreateDate"), days=1, preserve_file_modify_date=False)
    op = core_operation(cfg)
    items, cmds = _plan_cmds(op, [_t("a.jpg"), _t("b.pdf", {"XMP-xmp:CreateDate": "2024:01:01 00:00:00"})])
    a = [i for i in items if i.file_name == "a.jpg"]
    assert all(i.status is ChangeStatus.UNCHANGED and "absent" in i.note for i in a)
    pdf = {i.tag: i for i in items if i.file_name == "b.pdf"}
    assert pdf["ExifIFD:DateTimeOriginal"].status is ChangeStatus.BLOCKED
    assert pdf["XMP-xmp:CreateDate"].proposed_value == "2024:01:02 00:00:00"
    assert "recoverable" in pdf["XMP-xmp:CreateDate"].note
    assert "-P" not in cmds[Path("/photos/b.pdf")][0]


def test_date_validation():
    tgt = [_t("a.jpg")]
    assert validate_core_metadata_operation(core_operation(DateShiftConfig(())), tgt)
    assert validate_core_metadata_operation(core_operation(DateShiftConfig(("IFD0:Nope",), hours=1)), tgt)
    assert any("zero" in e for e in validate_core_metadata_operation(core_operation(DateShiftConfig(("ExifIFD:CreateDate",))), tgt))
    assert any("10-year" in e for e in validate_core_metadata_operation(core_operation(DateShiftConfig(("ExifIFD:CreateDate",), days=4000)), tgt))
    assert set(DATE_FIELDS) >= {"ExifIFD:DateTimeOriginal", "ExifIFD:CreateDate", "IFD0:ModifyDate"}


# ------------------------------------------------------------------------- PDF


def test_pdf_native_vs_xmp_fields_and_warnings():
    cfg = TextFieldsConfig((TextFieldEdit("pdf_title", "Report"), TextFieldEdit("pdf_keywords", "a, b", standards=("pdf",))))
    op = core_operation(cfg)
    pdf = _t("a.pdf", {"PDF:Title": "Old", "XMP-dc:Title": "Old"})
    items, cmds = _plan_cmds(op, [pdf])
    tags = {i.tag: i for i in items}
    assert set(tags) == {"PDF:Title", "XMP-dc:Title", "PDF:Keywords"}
    assert "recoverable" in tags["PDF:Title"].note and "not secure sanitization" in tags["PDF:Title"].note
    assert any("-PDF:Title=Report" in c for c in cmds[pdf.path][0])
    assert any("incremental" in w for w in core_metadata_warnings(op, [pdf]))
    assert not any("incremental" in w for w in core_metadata_warnings(op, [_t("a.jpg")]))
    # PDF fields do not apply to JPEG native fields
    jpg_items = plan_core_metadata_changes(op, [_t("a.jpg")])
    assert _by_tag(jpg_items, "PDF:Title")[0].status is ChangeStatus.BLOCKED
    assert _by_tag(jpg_items, "XMP-dc:Title")[0].status is ChangeStatus.MODIFIED


def test_password_protected_pdf_is_blocked():
    op = core_operation(TextFieldsConfig((TextFieldEdit("pdf_author", "Me"),)))
    enc = _t("secret.pdf", {"PDF:Encryption": "Standard V4.4 (128-bit)"})
    items, cmds = _plan_cmds(op, [enc])
    assert all(i.status is ChangeStatus.BLOCKED and "encrypted" in i.note for i in items)
    assert cmds[enc.path] == []
    assert validate_core_metadata_operation(op, [enc])
    ok = _t("plain.pdf", {"PDF:Encryption": "None"})
    assert validate_core_metadata_operation(op, [ok]) == []


def test_pdf_info_title_unicode():
    op = core_operation(TextFieldsConfig((TextFieldEdit("pdf_title", "Résumé 日本", standards=("pdf",)),)))
    tgt = _t("a.pdf")
    argv = build_core_metadata_invocations(op, tgt, plan_core_metadata_changes(op, [tgt]))[0]
    assert "-PDF:Title=Résumé 日本" in argv


# ------------------------------------------------------------------------ copy

SRC = Path("/src/source.jpg")


def _copy_cfg(**kw):
    meta = {
        "IFD0:Artist": "Jane",
        "IFD0:Copyright": "(c) Jane",
        "IPTC:Keywords": ["a", "b"],
        "XMP-dc:Title": "",
        "GPS:GPSLatitude": 1.5,
        "ExifIFD:SerialNumber": "123",
    }
    base = dict(source_path=SRC, source_metadata=meta, categories=("creator_rights",))
    base.update(kw)
    return MetadataCopyConfig(**base)


def test_copy_builds_tagsfromfile_with_preserve_mode_and_no_gps_by_default():
    op = core_operation(_copy_cfg(categories=("creator_rights", "keywords")))
    dest = _t("dest.jpg", {"IFD0:Copyright": "Existing"})
    items, cmds = _plan_cmds(op, [dest])
    argv = cmds[dest.path][0]
    assert argv[:5] == ["exiftool", "-wm", "cg", "-TagsFromFile", "/src/source.jpg"]
    assert argv[-2:] == ["--", "/photos/dest.jpg"]
    assert "-IFD0:Artist" in argv and "-IPTC:Keywords" in argv
    assert "-IFD0:Copyright" not in argv  # destination value preserved
    assert not any(a.startswith("-GPS") for a in argv)
    assert not any(a in ("-all:all", "-all=", "-FileName", "-FileModifyDate") for a in argv)
    cp = _by_tag(items, "IFD0:Copyright")[0]
    assert cp.status is ChangeStatus.UNCHANGED and "preserved" in cp.note


def test_copy_absent_vs_empty_source_distinguished():
    op = core_operation(_copy_cfg(categories=("title_description",)))
    items = plan_core_metadata_changes(op, [_t("dest.jpg")])
    title = _by_tag(items, "XMP-dc:Title")[0]
    desc = _by_tag(items, "XMP-dc:Description")[0]
    assert "intentionally empty" in title.note
    assert "absent" in desc.note
    assert title.status is desc.status is ChangeStatus.UNCHANGED


def test_copy_overwrite_mode_omits_wm_and_marks_overwrite():
    op = core_operation(_copy_cfg(overwrite_existing=True))
    dest = _t("dest.jpg", {"IFD0:Artist": "Other"})
    items, cmds = _plan_cmds(op, [dest])
    assert "-wm" not in cmds[dest.path][0]
    assert "Overwrites" in _by_tag(items, "IFD0:Artist")[0].note


def test_copy_gps_requires_double_opt_in_and_extra_tag_denylist():
    tgt = [_t("d.jpg")]
    only_cat = core_operation(_copy_cfg(categories=("gps",)))
    assert any("opt-in" in e for e in validate_core_metadata_operation(only_cat, tgt))
    only_flag = core_operation(_copy_cfg(include_gps=True))
    assert any("not selected" in e for e in validate_core_metadata_operation(only_flag, tgt))
    both = core_operation(_copy_cfg(categories=("gps",), include_gps=True))
    assert validate_core_metadata_operation(both, tgt) == []
    items, cmds = _plan_cmds(both, [_t("d.jpg")])
    assert "-GPS:GPSLatitude" in cmds[Path("/photos/d.jpg")][0]
    assert any("GPS" in w for w in core_metadata_warnings(both, tgt))
    for bad in ("File:FileName", "System:FileModifyDate", "Composite:ImageSize",
                "ExifIFD:SerialNumber", "ExifIFD:ExifImageWidth", "GPS:GPSLatitude", "bad tag", "MakerNotes:Foo"):
        op = core_operation(_copy_cfg(categories=(), extra_tags=(bad,)))
        assert validate_core_metadata_operation(op, tgt), bad
    good = core_operation(_copy_cfg(categories=(), extra_tags=("IFD0:ImageDescription",)))
    assert validate_core_metadata_operation(good, tgt) == []


def test_copy_cross_format_and_same_file_and_relative_source():
    op = core_operation(_copy_cfg(categories=("creator_rights", "keywords")))
    png = _t("d.png")
    items = plan_core_metadata_changes(op, [png])
    assert _by_tag(items, "IPTC:Keywords")[0].status is ChangeStatus.BLOCKED
    assert _by_tag(items, "IFD0:Artist")[0].status is ChangeStatus.MODIFIED
    same = plan_core_metadata_changes(op, [FileTarget(SRC, {})])
    assert all(i.status is ChangeStatus.BLOCKED and "same file" in i.note for i in same)
    rel = core_operation(_copy_cfg(source_path=Path("-evil.jpg")))
    assert any("absolute" in e for e in validate_core_metadata_operation(rel, [_t("d.jpg")]))
    assert validate_core_metadata_operation(core_operation(_copy_cfg(categories=())), [_t("d.jpg")])
    assert validate_core_metadata_operation(core_operation(_copy_cfg(categories=("zzz",))), [_t("d.jpg")])


def test_copy_verify_against_source_values():
    op = core_operation(_copy_cfg())
    dest = _t("d.jpg")
    items = plan_core_metadata_changes(op, [dest])
    good = {"IFD0:Artist": "Jane", "IFD0:Copyright": "(c) Jane"}
    assert verify_core_metadata_changes(op, dest, items, good) == []
    assert verify_core_metadata_changes(op, dest, items, {"IFD0:Artist": "Jane"})


# ----------------------------------------------------------------- mixed batch


def test_mixed_batch_reports_each_target_state_independently():
    op = core_operation(TextFieldsConfig((TextFieldEdit("copyright", "(c) X"),)))
    targets = [
        _t("ok.jpg"),
        _t("ro.jpg", writable=False),
        _t("img.png"),
        _t("doc.pdf", {"PDF:Encryption": "Standard V2"}),
        _t("fine.pdf"),
    ]
    items, cmds = _plan_cmds(op, targets)
    status = {}
    for i in items:
        status.setdefault(i.file_name, set()).add(i.status)
    assert ChangeStatus.MODIFIED in status["ok.jpg"]
    assert status["ro.jpg"] == {ChangeStatus.BLOCKED}
    assert ChangeStatus.MODIFIED in status["img.png"]  # EXIF+XMP are writable in PNG
    assert ChangeStatus.BLOCKED in status["img.png"]  # IPTC is not
    assert status["doc.pdf"] == {ChangeStatus.BLOCKED}
    assert ChangeStatus.MODIFIED in status["fine.pdf"]
    assert cmds[Path("/photos/ro.jpg")] == [] and cmds[Path("/photos/doc.pdf")] == []
    assert cmds[Path("/photos/fine.pdf")] != []
    assert validate_core_metadata_operation(op, targets) == []


# ------------------------------------------- shared writer round trip (stub binary)

_STUB = """#!{python}
import json, sys
args = sys.argv[1:]
state_path = {state!r}
log_path = {log!r}
state = json.load(open(state_path, encoding="utf-8"))
if "-json" in args:
    target = args[args.index("--") + 1]
    if target.endswith("fail.jpg"):
        sys.stderr.write("Error: simulated read failure\\n"); sys.exit(1)
    rec = dict(state.get(target, {{}})); rec["SourceFile"] = target
    print(json.dumps([rec], ensure_ascii=False)); sys.exit(0)
with open(log_path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args, ensure_ascii=False) + "\\n")
target = args[args.index("--") + 1]
if target.endswith("fail.jpg"):
    sys.stderr.write("Error: simulated write failure\\n"); sys.exit(1)
rec = state.setdefault(target, {{}})
for a in args[: args.index("--")]:
    if a.startswith("-IFD0:Artist="):
        rec["IFD0:Artist"] = a.split("=", 1)[1]
json.dump(state, open(state_path, "w", encoding="utf-8"), ensure_ascii=False)
"""


def test_shared_writer_runs_feature_argv_and_reports_per_file_failure(tmp_path):
    import json
    import os
    import stat
    import sys

    if os.name == "nt":
        return  # stub is a POSIX shebang script
    from metalens.exiftool_writer import execute_change_plan
    from metalens.operations import ChangePlan

    good = tmp_path / "-é 写真.jpg"
    bad = tmp_path / "fail.jpg"
    for p in (good, bad):
        p.write_bytes(b"x")
    state = tmp_path / "state.json"
    log = tmp_path / "log.jsonl"
    state.write_text("{}", encoding="utf-8")
    stub = tmp_path / "fake-exiftool"
    stub.write_text(
        _STUB.format(python=sys.executable, state=str(state), log=str(log)),
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

    targets = [FileTarget(good, {}), FileTarget(bad, {})]
    op = core_operation(
        TextFieldsConfig((TextFieldEdit("artist", "Zoë 日本", standards=("exif",)),))
    )
    items = plan_core_metadata_changes(op, targets)
    invocations = {t.path: build_core_metadata_invocations(op, t, items) for t in targets}
    plan = ChangePlan(
        targets=targets, operations=[op], items=items, removal_scope=[],
        command_invocations=invocations, command_display="", warnings=[],
    )
    report = execute_change_plan(plan, exiftool_path=str(stub))

    logged = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    first = logged[0]
    assert "-IFD0:Artist=Zoë 日本" in first
    assert first[-2:] == ["--", str(good)]
    by_name = {r.file_name: r for r in report.results}
    assert by_name[good.name].status.value == "CHANGED"
    assert by_name[bad.name].status.value == "FAILED"  # one failure does not stop others
    assert report.changed_count == 1 and report.failed_count == 1
    readback = json.loads(state.read_text(encoding="utf-8"))[str(good)]
    assert verify_core_metadata_changes(op, targets[0], items, readback) == []
    assert verify_core_metadata_changes(op, targets[0], items, {"IFD0:Artist": "wrong"})
