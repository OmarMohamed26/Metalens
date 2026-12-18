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

## Extended metadata engine

The metadata engine now includes the feature-branch planning, execution, and verification
services in addition to the comparison interface:

- **Core metadata fields:** typed edits for creator/artist, rights, title, description,
  captions/comments, PDF text, keywords, date fields, and selective metadata copying.
  Format support is checked per field, and plans report unsupported or blocked files
  instead of silently skipping them.
- **GPS and image orientation:** manual decimal GPS coordinates (including optional
  altitude), EXIF orientation updates, and GPX track-based geotagging with timestamp
  matching and configurable offsets.
- **ICC profiles:** inspect, import, copy, replace, or explicitly remove embedded color
  profiles, with post-write verification.
- **Selective privacy removal:** independently plan removal of GPS, camera/lens serials,
  IPTC and XMP location fields, selected metadata groups, exact sensitive tags, and—only
  when explicitly selected—ICC profiles.
- **Advanced removal audit:** a conservative remove-all planner reports what will be
  removed, what is retained, unsupported fields, and anything that cannot be verified.
  It requires explicit acknowledgement and confirmation before execution.
- **File organization:** preview metadata-based renames and directory structures, with
  explicit policies for missing values, ambiguous time zones, and destination collisions.
  File moves are non-overwriting and require confirmation.

All of these services are included as tested Python engine modules. The current desktop
workflow keeps the existing `main` interface and its established copyright, date-shift,
and GPS-removal screens; the newer core-field editor, remove-all audit, and file
organization services are not yet exposed as additional desktop controls. They should
be connected through preview and confirmation screens rather than invoked directly
from a UI event.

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
