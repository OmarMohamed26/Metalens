# Metalens

A cross-platform desktop interface for inspecting image metadata with ExifTool.
The initial project setup includes a minimal PySide6 window; metadata extraction
will be added in a later step.

## Requirements

- Python 3.10 or newer
- [uv](https://docs.astral.sh/uv/) for project setup and development

ExifTool is not required by this initial scaffold. The application will check
for it when ExifTool integration is added.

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
