# Metalens

A cross-platform desktop interface for inspecting image metadata with ExifTool.
The application currently checks for ExifTool when it starts and provides
operating-system-specific installation guidance if it is missing. Choose
multiple files to view and compare their metadata. Related formats are grouped
into separate tables (such as Images, Documents, and Spreadsheets) to avoid
sparse comparisons. File-type categories and extensions are configured in
[`file_categories.json`](./src/metalens/file_categories.json); unknown
extensions are grouped separately.
Choose more files to append them to the comparison. Select one or more table
rows and choose **Remove selected** to remove those files.
The **Highlight differences** option assigns colors to distinct values in
metadata columns that differ within the active file group. Matching values share
a color; turn it off to remove the colors.
Use **Import…** to append metadata from JSON or CSV exports. **Export…** opens a
save dialog where you can choose JSON or CSV for the full comparison. JSON
preserves value types; CSV imports values as text.
Selecting a row opens a resizable preview pane to the right of the table for supported
images, video, and PDFs; drag the divider to adjust its width, or use **Close preview**
to dismiss it. Video previews show the first frame before playback and
include click-to-seek and draggable timelines, elapsed and total time, 10-second skip
controls, and adjustable playback speed.
Unsupported formats, including PowerPoint files, show an explanatory message
while their metadata remains available.
Click the **Settings** gear at the bottom of the left activity bar to open the
settings window. Under **Appearance**, choose System, Light, or Dark; System
follows palette changes reported by the operating system, and the choice is saved
between launches. Under **File grouping**, choose broad file-type
categories or individual extensions. The selected grouping policy is saved too.
UI colors and component styles are centralized in
[`theme.py`](./src/metalens/theme.py); use its palette roles and shared component
styles when adding controls rather than introducing widget-specific colors.
The application and window are identified as **Metalens** and use the bundled
Metalens icon. The empty-state icon adapts to the active theme.

Each table automatically includes its available metadata tags while hiding the
duplicate filename, ExifTool version, file permissions, and extension-derived
file type. Use **Choose columns** to search and select the metadata fields
displayed in the table; new fields are selected by default. Click a header's
drop-down to sort or filter by its values; filters across columns combine and
can be cleared from the header menu. Click a header to sort, and drag any table
header to reorder columns.

## Extended metadata workflow

The **Review batch edits…** control on the comparison window opens the extended
metadata services in five focused configuration tabs while preserving the existing
MetaLens comparison screen and four-step batch flow:

- **Basic metadata:** edit supported creator, rights, title, description, caption,
  comment, PDF text, and keyword fields. Choose Replace, Fill Empty, or Clear
  where supported; apply signed date/time shifts; or selectively copy metadata
  categories and additional tags from another file. Field compatibility is
  validated per selected file, and overlapping logical fields are reported.
- **GPS & orientation:** assign signed decimal latitude/longitude and optional
  altitude in metres; match images to a selected GPX track with a configurable
  time offset; or set any of the eight EXIF orientation values. Orientation
  changes the metadata value only and does not rotate image pixels.
- **Color profile:** inspect an embedded ICC profile, import an ICC/ICM file, or
  copy a profile from another file. Profile parsing/validation and target format
  compatibility are checked before execution. ICC removal is an explicit
  privacy-removal choice and cannot be combined with profile replacement.
- **Privacy & removal:** selectively remove GPS, camera/lens serial numbers,
  IPTC/XMP location, approved metadata groups, exact sensitive tags, or an ICC
  profile. The separate advanced remove-all audit shows planned removal,
  retained information, unsupported/unverifiable fields, and limitations before
  a second final confirmation.
- **File organization:** preview metadata-based filename templates and
  date/tag-based directory structures. Choose policies for missing values,
  ambiguous time zones, and destination collisions. Existing destinations are
  never overwritten; blocked and skipped files are identified in the preview.

The batch wizard remains the safety boundary. Step 1 configures compatible
operations without writing files; Step 2 previews field-level changes, removal
scope/audits, and every proposed path; Step 3 summarizes the batch and requires
explicit confirmation; Step 4 reports changed, unchanged, skipped, failed, and
verification-failed files. Advanced remove-all additionally requires an initial
acknowledgement and its own final confirmation.

When metadata edits and path operations are combined, metadata is written and
verified first. Rename/move operations run only for files whose metadata stage
completed successfully; metadata failures, skipped writes, and verification
failures prevent the corresponding move. Filesystem operations are non-overwriting
and report final path mappings so the comparison table and previews can refresh.

### Destructive-removal and compatibility notes

Advanced remove-all is destructive and is not guaranteed secure sanitization.
ExifTool backups may retain the original sensitive metadata. Some PDF metadata
cannot be removed or verified in the same way as image metadata. RAW files may
retain important MakerNotes, rendering instructions, calibration data, or other
format-specific information. The audit describes the backend's actual plan and
limitations; review it before confirming. Removing an ICC profile can alter
color appearance, and not every format supports every metadata field or profile
operation. Unsupported fields are blocked or reported rather than silently
claimed as changed.

See **Backup & Recovery Behavior** below for the behavior of ExifTool's
`_original` backups. Those backups are exact pre-edit files and may still contain
metadata selected for removal.

## Requirements

- Python 3.10 or newer
- [uv](https://docs.astral.sh/uv/) for project setup and development

ExifTool is a separate command-line program. Install it and make sure the
`exiftool` command is available on your `PATH`; Metalens will display its path
when detected. If it is missing, choose **How to install ExifTool** in the app
for platform-specific guidance.

### Installing ExifTool

- **Windows:** Download the Windows executable from [exiftool.org](https://exiftool.org), rename `exiftool(-k).exe` to `exiftool.exe`, and add its folder to your system `PATH` (or configure the binary path in MetaLens Settings).
- **macOS:** `brew install exiftool`
- **Linux (Debian/Ubuntu):** `sudo apt install libimage-exiftool-perl`

### Backup & Recovery Behavior

- **Default Backups:** MetaLens does **not** pass `-overwrite_original`. ExifTool keeps the original as `<filename>_original` in the same directory. An existing backup is not overwritten, so it may be older than your latest edit.
- **No Built-in Undo:** To recover, copy the backup into a separate folder, rename that copy to the original filename, and check it before replacing anything. Keep both files until verified.
- **Privacy Note on Backups:** `_original` files are exact pre-edit copies. They still retain sensitive metadata (such as GPS coordinates or camera serial numbers) removed from the edited file. Store or delete backups according to your privacy needs after confirming the edited files.

## Set up

```shell
uv sync
