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

## Requirements

- Python 3.10 or newer
- [uv](https://docs.astral.sh/uv/) for project setup and development

ExifTool is a separate command-line program. Install it and make sure the
`exiftool` command is available on your `PATH`; Metalens will display its path
when detected. If it is missing, choose **How to install ExifTool** in the app
for platform-specific guidance.

## Set up

```shell
uv sync
```

## Run

```shell
uv run metalens
```

## Test

```shell
uv run pytest
```

On headless Linux machines, run Qt tests with the offscreen platform:

```shell
QT_QPA_PLATFORM=offscreen uv run pytest
```

## Code quality

```shell
uv run ruff check .
uv run ruff format --check .
uv run pyright
```
