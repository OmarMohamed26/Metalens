"""Tests for the application window and ExifTool setup guidance."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHeaderView, QMessageBox, QTabWidget
from pytestqt.qtbot import QtBot

from metalens import app
from metalens.column_filter import ColumnFilterDialog
from metalens.exiftool import find_exiftool, installation_instructions
from metalens.metadata import MetadataFile


def test_finds_exiftool_on_path(monkeypatch) -> None:
    monkeypatch.setattr("metalens.exiftool.shutil.which", lambda _: "/usr/bin/exiftool")

    assert find_exiftool() == "/usr/bin/exiftool"


def test_returns_none_when_exiftool_is_missing(monkeypatch) -> None:
    monkeypatch.setattr("metalens.exiftool.shutil.which", lambda _: None)

    assert find_exiftool() is None


def test_installation_instructions_cover_supported_desktops() -> None:
    assert "exiftool(-k).exe" in installation_instructions("Windows")
    assert "brew install exiftool" in installation_instructions("Darwin")
    linux_instructions = installation_instructions("Linux")
    assert "libimage-exiftool-perl" in linux_instructions
    assert "dnf install perl-Image-ExifTool" in linux_instructions


def test_main_window_shows_install_help_when_exiftool_is_missing(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: None)
    window = app.MainWindow()
    qtbot.addWidget(window)

    assert window.windowTitle() == "Metalens"
    assert "not found" in window.status_label.text()
    assert not window.installation_button.isHidden()
    assert not window.column_filter_button.isEnabled()
    assert window.tabs.tabPosition() == QTabWidget.TabPosition.West
    assert window.tabs.tabText(0) == ""
    assert window.tabs.tabToolTip(0) == "View & Compare"


def test_install_help_button_displays_platform_guidance(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: None)
    monkeypatch.setattr(
        app,
        "installation_instructions",
        lambda: "Install using the package manager.",
    )
    shown_messages = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda *args: shown_messages.append(args),
    )
    window = app.MainWindow()
    qtbot.addWidget(window)

    window.installation_button.click()

    assert len(shown_messages) == 1
    assert "Install using the package manager." in shown_messages[0][2]


def test_main_window_shows_detected_exiftool_path(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)

    assert "/usr/bin/exiftool" in window.status_label.text()
    assert window.installation_button.isHidden()


def test_metadata_table_compares_tags_across_files(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)

    window._populate_metadata_table(
        [
            MetadataFile(
                path="/photos/first.jpg",
                tags={
                    "EXIF:Make": "Canon",
                    "EXIF:ISO": 100,
                    "File:FileName": "first.jpg",
                    "File:FileType": "JPEG",
                    "File:FileTypeExtension": "jpg",
                    "File:FilePermissions": "rw-r--r--",
                    "ExifTool:ExifToolVersion": "13.42",
                },
            ),
            MetadataFile(
                path="/photos/second.jpg",
                tags={"EXIF:Make": "Nikon", "EXIF:Model": "D750"},
            ),
        ]
    )
    table = window.metadata_table

    assert table.rowCount() == 2
    assert table.columnCount() == 5
    assert [table.horizontalHeaderItem(i).text() for i in range(5)] == [
        "File",
        "File Type",
        "ISO",
        "Make",
        "Model",
    ]
    assert table.item(0, 0).text() == "first.jpg"
    assert table.item(0, 2).text() == "100"
    assert table.item(1, 3).text() == "Nikon"
    assert table.item(0, 4) is None
    assert table.item(0, 0).textAlignment() & Qt.AlignmentFlag.AlignHCenter
    assert table.item(0, 2).textAlignment() & Qt.AlignmentFlag.AlignHCenter
    assert table.horizontalHeader().sectionResizeMode(0) == (
        QHeaderView.ResizeMode.Interactive
    )
    assert (
        table.horizontalHeader().defaultAlignment()
        & Qt.AlignmentFlag.AlignHCenter
    )
    assert window.column_filter_button.isEnabled()


def test_column_selection_is_preserved_and_new_tags_are_shown(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)
    window._populate_metadata_table(
        [
            MetadataFile(
                path="/photos/one.jpg",
                tags={"EXIF:Make": "Canon", "EXIF:Model": "EOS"},
            )
        ]
    )
    window.selected_metadata_columns.remove("EXIF:Model")
    window._render_metadata_table()

    window._populate_metadata_table(
        [
            MetadataFile(
                path="/photos/two.jpg",
                tags={
                    "EXIF:Make": "Nikon",
                    "EXIF:Model": "D750",
                    "EXIF:ISO": 100,
                },
            )
        ]
    )

    assert window.selected_metadata_columns == {"EXIF:Make", "EXIF:ISO"}
    assert [window.metadata_table.horizontalHeaderItem(i).text() for i in range(3)] == [
        "File",
        "Make",
        "ISO",
    ]


def test_column_order_is_preserved_after_filtering(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)
    window._populate_metadata_table(
        [
            MetadataFile(
                path="/photos/one.jpg",
                tags={
                    "EXIF:Make": "Canon",
                    "EXIF:Model": "EOS",
                    "EXIF:ISO": 100,
                },
            )
        ]
    )
    header = window.metadata_table.horizontalHeader()
    assert header.sectionsMovable()
    header.moveSection(1, 3)
    moved_order = [
        window.metadata_table.horizontalHeaderItem(
            header.logicalIndex(visual_index)
        ).text()
        for visual_index in range(header.count())
    ]

    window.selected_metadata_columns.remove("EXIF:Model")
    window._render_metadata_table()
    window.selected_metadata_columns.add("EXIF:Model")
    window._render_metadata_table()
    restored_order = [
        window.metadata_table.horizontalHeaderItem(
            window.metadata_table.horizontalHeader().logicalIndex(visual_index)
        ).text()
        for visual_index in range(window.metadata_table.columnCount())
    ]

    assert restored_order == moved_order


def test_column_filter_button_applies_accepted_selection(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)
    window._populate_metadata_table(
        [
            MetadataFile(
                path="/photos/one.jpg",
                tags={"EXIF:Make": "Canon", "EXIF:Model": "EOS"},
            )
        ]
    )

    def accept_make_only(dialog: ColumnFilterDialog) -> QDialog.DialogCode:
        for row in range(dialog.column_list.count()):
            item = dialog.column_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == "EXIF:Model":
                item.setCheckState(Qt.CheckState.Unchecked)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ColumnFilterDialog, "exec", accept_make_only)
    window.column_filter_button.click()

    assert window.selected_metadata_columns == {"EXIF:Make"}
    assert window.metadata_table.columnCount() == 2
    assert window.metadata_table.horizontalHeaderItem(1).text() == "Make"


def test_long_metadata_columns_fit_and_can_be_resized(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)
    window._populate_metadata_table(
        [
            MetadataFile(
                path="/photos/one.jpg",
                tags={
                    "XMP:DeliberatelyLongMetadataAttributeNameForColumnSizing": "value"
                },
            )
        ]
    )

    header = window.metadata_table.horizontalHeader()
    assert header.sectionResizeMode(1) == QHeaderView.ResizeMode.Interactive
    assert window.metadata_table.columnWidth(1) >= header.sectionSizeHint(1)
