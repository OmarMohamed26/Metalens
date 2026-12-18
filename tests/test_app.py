"""Tests for the application window and ExifTool setup guidance."""

import pytest
from PySide6.QtCore import QPoint, QProcess, QSettings, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPalette, QPdfWriter
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QHeaderView,
    QMessageBox,
    QTableWidgetItem,
    QTableWidgetSelectionRange,
    QTabWidget,
)
from pytestqt.qtbot import QtBot

from metalens import app
from metalens.column_filter import ColumnFilterDialog
from metalens.exiftool import find_exiftool, installation_instructions
from metalens.metadata import GroupingPolicy, MetadataFile
from metalens.metadata_io import (
    load_metadata_export,
    serialize_metadata_csv,
    serialize_metadata_json,
)
from metalens.settings_dialog import SettingsDialog
from metalens.table_filter import FilterableHeaderView, MetadataValueFilterDialog
from metalens.theme import ThemeMode


def _required_item(item: QTableWidgetItem | None) -> QTableWidgetItem:
    assert item is not None
    return item


@pytest.fixture(autouse=True)
def isolate_settings(monkeypatch, tmp_path) -> None:
    def create_settings(*_args: object, **_kwargs: object) -> QSettings:
        return QSettings(
            str(tmp_path / "metalens.ini"),
            QSettings.Format.IniFormat,
        )

    monkeypatch.setattr(app, "QSettings", create_settings)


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
    assert not window.windowIcon().isNull()
    assert "not found" in window.status_label.text()
    assert not window.installation_button.isHidden()
    assert not window.column_filter_button.isEnabled()
    assert window.content_stack.currentWidget() is window.empty_state_widget
    assert not window.empty_choose_files_button.isEnabled()
    assert window.empty_import_button.isEnabled()
    assert window.tabs.tabPosition() == QTabWidget.TabPosition.West
    assert window.tabs.tabText(0) == ""
    assert window.tabs.tabToolTip(0) == "View & Compare"
    assert window.tabs.tabBar().isHidden()
    settings_item = window.activity_layout.itemAt(window.activity_layout.count() - 1)
    assert settings_item is not None
    assert settings_item.widget() is window.settings_button


def test_application_uses_metalens_identity_and_icon(qtbot: QtBot) -> None:
    application = QApplication.instance()
    assert isinstance(application, QApplication)

    app._configure_application(application)

    assert application.applicationName() == "Metalens"
    assert application.applicationDisplayName() == "Metalens"
    assert application.organizationName() == "Metalens"
    assert application.desktopFileName() == "metalens"
    assert not application.windowIcon().isNull()


def test_settings_dialog_edits_grouping_policy(qtbot: QtBot) -> None:
    dialog = SettingsDialog(GroupingPolicy.FILE_TYPE)
    qtbot.addWidget(dialog)

    assert dialog.windowTitle() == "Settings"
    assert dialog.file_type_option.isChecked()
    assert dialog.grouping_policy is GroupingPolicy.FILE_TYPE
    assert dialog.theme_mode is ThemeMode.SYSTEM

    dialog.extension_option.setChecked(True)
    dialog.theme_selector.setCurrentIndex(
        dialog.theme_selector.findData(ThemeMode.DARK.value)
    )

    assert dialog.grouping_policy is GroupingPolicy.EXTENSION
    assert dialog.theme_mode is ThemeMode.DARK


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


def test_main_window_hides_detected_exiftool_path(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)

    assert window.status_label.text() == "Choose files to compare."
    assert "/usr/bin/exiftool" not in window.status_label.text()
    assert window.installation_button.isHidden()


def test_empty_state_changes_to_comparison_table_when_records_load(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)

    assert window.content_stack.currentWidget() is window.empty_state_widget
    assert window.empty_choose_files_button.isEnabled()

    record = MetadataFile(path="/photos/image.jpg", tags={"EXIF:Make": "Canon"})
    window._populate_metadata_table([record])
    assert window.content_stack.currentWidget() is window.metadata_table

    window._populate_metadata_table([])
    assert window.content_stack.currentWidget() is window.empty_state_widget


def test_system_theme_recolors_differences_after_palette_change(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)
    window._populate_metadata_table(
        [
            MetadataFile(path="/photos/one.jpg", tags={"EXIF:Make": "Canon"}),
            MetadataFile(path="/photos/two.jpg", tags={"EXIF:Make": "Nikon"}),
        ]
    )
    make_column = window.displayed_metadata_columns.index("EXIF:Make")
    item = _required_item(window.metadata_table.item(0, make_column))
    dark_palette = QPalette(QApplication.palette())
    dark_palette.setColor(QPalette.ColorRole.Base, QColor("#17191f"))

    try:
        QApplication.setPalette(dark_palette)
        assert item.foreground().color() == QColor("#ffffff")
    finally:
        QApplication.setPalette(QPalette())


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
    assert [_required_item(table.horizontalHeaderItem(i)).text() for i in range(5)] == [
        "File",
        "File Type",
        "ISO",
        "Make",
        "Model",
    ]
    assert _required_item(table.item(0, 0)).text() == "first.jpg"
    assert _required_item(table.item(0, 2)).text() == "100"
    assert _required_item(table.item(1, 3)).text() == "Nikon"
    assert table.item(0, 4) is None
    assert (
        _required_item(table.item(0, 0)).textAlignment() & Qt.AlignmentFlag.AlignHCenter
    )
    assert (
        _required_item(table.item(0, 2)).textAlignment() & Qt.AlignmentFlag.AlignHCenter
    )
    assert table.horizontalHeader().sectionResizeMode(0) == (
        QHeaderView.ResizeMode.Interactive
    )
    assert table.horizontalHeader().sectionsMovable()
    assert table.horizontalHeader().isFirstSectionMovable()
    assert table.horizontalHeader().defaultAlignment() & Qt.AlignmentFlag.AlignHCenter
    assert window.column_filter_button.isEnabled()


def test_difference_highlighting_groups_matching_values_by_color(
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
                tags={"EXIF:Make": "Canon", "EXIF:ISO": 100},
            ),
            MetadataFile(
                path="/photos/second.jpg",
                tags={"EXIF:Make": "Canon", "EXIF:ISO": 200},
            ),
            MetadataFile(
                path="/photos/third.jpg",
                tags={"EXIF:Make": "Nikon", "EXIF:ISO": 100},
            ),
        ]
    )

    make_column = window.displayed_metadata_columns.index("EXIF:Make")
    iso_column = window.displayed_metadata_columns.index("EXIF:ISO")
    assert window.highlight_differences_checkbox.isChecked()
    assert window.highlight_differences_checkbox.isEnabled()
    make_colors = [
        _required_item(window.metadata_table.item(row, make_column))
        .background()
        .color()
        for row in range(3)
    ]
    iso_colors = [
        _required_item(window.metadata_table.item(row, iso_column)).background().color()
        for row in range(3)
    ]
    assert make_colors[0] == make_colors[1]
    assert make_colors[0] != make_colors[2]
    assert iso_colors[0] == iso_colors[2]
    assert iso_colors[0] != iso_colors[1]

    window.highlight_differences_checkbox.setChecked(False)

    for row in range(3):
        assert (
            _required_item(window.metadata_table.item(row, iso_column))
            .background()
            .style()
            == Qt.BrushStyle.NoBrush
        )


@pytest.mark.parametrize("suffix", [".json", ".csv"])
def test_import_button_appends_metadata_without_exiftool(
    qtbot: QtBot,
    monkeypatch,
    tmp_path,
    suffix: str,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: None)
    existing = MetadataFile(path="/photos/existing.jpg", tags={"EXIF:Make": "Canon"})
    imported = MetadataFile(path="/photos/imported.jpg", tags={"EXIF:Make": "Nikon"})
    import_path = tmp_path / f"metadata{suffix}"
    content = (
        serialize_metadata_json([imported])
        if suffix == ".json"
        else serialize_metadata_csv([imported])
    )
    import_path.write_text(content, encoding="utf-8")
    dialog_options = {}

    def choose_import(*args):
        dialog_options["title"] = args[1]
        dialog_options["filter"] = args[3]
        return [str(import_path)], ""

    monkeypatch.setattr(QFileDialog, "getOpenFileNames", choose_import)
    window = app.MainWindow()
    qtbot.addWidget(window)
    window._populate_metadata_table([existing])

    window.import_button.click()

    assert window.metadata_records == [existing, imported]
    assert window.status_label.text() == "Imported metadata for 1 files."
    assert dialog_options == {
        "title": "Import metadata",
        "filter": "Metadata exports (*.json *.csv);;JSON files (*.json);;CSV files (*.csv)",
    }
    assert window.export_button.isEnabled()


@pytest.mark.parametrize(
    "suffix",
    [".json", ".csv"],
)
def test_export_button_saves_all_comparison_groups(
    qtbot: QtBot,
    monkeypatch,
    tmp_path,
    suffix: str,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    records = [
        MetadataFile(path="/photos/image.jpg", tags={"EXIF:Make": "Canon"}),
        MetadataFile(path="/documents/report.pdf", tags={"PDF:Title": "Report"}),
    ]
    output_base = tmp_path / "comparison"
    dialog_options = {}

    def choose_export(*args):
        dialog_options["title"] = args[1]
        dialog_options["filter"] = args[3]
        dialog_options["selected_filter"] = args[4]
        selected_filter = (
            "CSV files (*.csv)" if suffix == ".csv" else "JSON files (*.json)"
        )
        return str(output_base), selected_filter

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose_export)
    window = app.MainWindow()
    qtbot.addWidget(window)
    window._populate_metadata_table(records)

    window.export_button.click()

    exported_path = tmp_path / f"comparison{suffix}"
    assert load_metadata_export(exported_path) == records
    assert dialog_options == {
        "title": "Export metadata comparison",
        "filter": "JSON files (*.json);;CSV files (*.csv)",
        "selected_filter": "JSON files (*.json)",
    }
    assert "Exported metadata for 2 files" in window.status_label.text()


def test_header_sorting_orders_numeric_values_and_keeps_file_actions_correct(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    records = [
        MetadataFile(path="/photos/hundred.jpg", tags={"EXIF:ISO": 100}),
        MetadataFile(path="/photos/twenty.jpg", tags={"EXIF:ISO": 20}),
        MetadataFile(path="/photos/three.jpg", tags={"EXIF:ISO": 3}),
    ]
    window = app.MainWindow()
    qtbot.addWidget(window)
    window.show()
    window._populate_metadata_table(records)
    iso_column = window.displayed_metadata_columns.index("EXIF:ISO")
    file_column = window.displayed_metadata_columns.index(None)
    header = window.metadata_table.horizontalHeader()
    click_x = header.sectionViewportPosition(iso_column) + 35
    click_y = header.height() // 2

    qtbot.mouseClick(
        header.viewport(),
        Qt.MouseButton.LeftButton,
        pos=QPoint(click_x, click_y),
    )

    assert [
        _required_item(window.metadata_table.item(row, file_column)).text()
        for row in range(window.metadata_table.rowCount())
    ] == ["three.jpg", "twenty.jpg", "hundred.jpg"]
    assert window.metadata_groups["Images"].sort_order is Qt.SortOrder.AscendingOrder

    qtbot.mouseClick(
        header.viewport(),
        Qt.MouseButton.LeftButton,
        pos=QPoint(click_x, click_y),
    )
    assert [
        _required_item(window.metadata_table.item(row, file_column)).text()
        for row in range(window.metadata_table.rowCount())
    ] == ["hundred.jpg", "twenty.jpg", "three.jpg"]

    qtbot.mouseClick(
        header.viewport(),
        Qt.MouseButton.LeftButton,
        pos=QPoint(click_x, click_y),
    )
    window.metadata_table.selectRow(0)

    assert window.preview_widget.current_path == "/photos/three.jpg"
    window.remove_selected_button.click()

    assert [record.path for record in window.metadata_records] == [
        "/photos/hundred.jpg",
        "/photos/twenty.jpg",
    ]


def test_column_value_filters_combine_and_can_be_cleared(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    choices = [{"Canon"}, {"100"}]

    def accept_values(dialog: MetadataValueFilterDialog) -> QDialog.DialogCode:
        selected = choices.pop(0)
        for row in range(dialog.value_list.count()):
            item = dialog.value_list.item(row)
            item.setCheckState(
                Qt.CheckState.Checked
                if item.data(Qt.ItemDataRole.UserRole) in selected
                else Qt.CheckState.Unchecked
            )
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(MetadataValueFilterDialog, "exec", accept_values)
    window = app.MainWindow()
    qtbot.addWidget(window)
    window._populate_metadata_table(
        [
            MetadataFile(
                path="/photos/one.jpg",
                tags={"EXIF:Make": "Canon", "EXIF:ISO": 100},
            ),
            MetadataFile(
                path="/photos/two.jpg",
                tags={"EXIF:Make": "Canon", "EXIF:ISO": 200},
            ),
            MetadataFile(
                path="/photos/three.jpg",
                tags={"EXIF:Make": "Nikon", "EXIF:ISO": 100},
            ),
        ]
    )
    window._edit_column_filter("EXIF:Make", "Make")
    window._edit_column_filter("EXIF:ISO", "ISO")
    file_column = window.displayed_metadata_columns.index(None)
    window._sort_metadata_column(
        window.displayed_metadata_columns.index("EXIF:ISO"),
        Qt.SortOrder.DescendingOrder,
    )

    visible_names = [
        _required_item(window.metadata_table.item(row, file_column)).text()
        for row in range(window.metadata_table.rowCount())
        if not window.metadata_table.isRowHidden(row)
    ]
    assert visible_names == ["one.jpg"]
    filter_header = window.metadata_table.horizontalHeader()
    assert isinstance(filter_header, FilterableHeaderView)
    assert filter_header.active_filter_sections == {
        window.displayed_metadata_columns.index("EXIF:Make"),
        window.displayed_metadata_columns.index("EXIF:ISO"),
    }

    window._clear_column_filter("EXIF:Make")
    assert [
        _required_item(window.metadata_table.item(row, file_column)).text()
        for row in range(window.metadata_table.rowCount())
        if not window.metadata_table.isRowHidden(row)
    ] == ["one.jpg", "three.jpg"]

    window._clear_all_column_filters()
    assert all(
        not window.metadata_table.isRowHidden(row)
        for row in range(window.metadata_table.rowCount())
    )


def test_selecting_a_table_row_displays_its_image_preview(
    qtbot: QtBot,
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    image_path = tmp_path / "selected.png"
    image = QImage(32, 24, QImage.Format.Format_RGB32)
    image.fill(QColor("blue"))
    assert image.save(str(image_path))

    window = app.MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(20)
    window._populate_metadata_table(
        [MetadataFile(path=str(image_path), tags={"PNG:ColorType": "RGB"})]
    )
    assert window.preview_container.isHidden()
    assert window.comparison_splitter.orientation() == Qt.Orientation.Horizontal
    splitter_height = window.comparison_splitter.height()

    window.metadata_table.selectRow(0)

    assert window.preview_widget.current_path == str(image_path)
    assert window.preview_widget.preview_type == "image"
    assert not window.preview_container.isHidden()
    assert window.preview_container.height() == splitter_height

    original_pixmap = window.preview_widget._source_pixmap
    window.metadata_table.setCurrentCell(0, 1)

    assert window.preview_widget._source_pixmap is original_pixmap
    window.close_preview_button.click()
    assert window.preview_container.isHidden()
    assert window.preview_widget.current_path is None
    assert not window.metadata_table.selectionModel().selectedRows()

    window.metadata_table.selectRow(0)
    assert not window.preview_container.isHidden()


def test_preview_pane_can_be_expanded_beyond_default_width(
    qtbot: QtBot,
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    image_path = tmp_path / "selected.png"
    image = QImage(32, 24, QImage.Format.Format_RGB32)
    image.fill(QColor("blue"))
    assert image.save(str(image_path))

    window = app.MainWindow()
    qtbot.addWidget(window)
    window.resize(1500, 650)
    window.show()
    qtbot.wait(20)
    window._populate_metadata_table(
        [MetadataFile(path=str(image_path), tags={"PNG:ColorType": "RGB"})]
    )
    window.metadata_table.selectRow(0)
    qtbot.wait(20)

    window.comparison_splitter.setSizes([300, 900])
    qtbot.wait(20)

    assert window.preview_container.width() > 420


def test_pdf_preview_pane_keeps_stable_geometry(
    qtbot: QtBot,
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    pdf_path = tmp_path / "selected.pdf"
    writer = QPdfWriter(str(pdf_path))
    painter = QPainter(writer)
    painter.drawText(100, 100, "Preview")
    painter.end()

    window = app.MainWindow()
    qtbot.addWidget(window)
    window.resize(1100, 650)
    window.show()
    qtbot.wait(20)
    window._populate_metadata_table(
        [MetadataFile(path=str(pdf_path), tags={"PDF:Pages": 1})]
    )
    window.metadata_table.selectRow(0)

    assert window.preview_widget.preview_type == "pdf"
    assert window.preview_widget.pdf_view.pageMode() == (QPdfView.PageMode.MultiPage)
    assert window.preview_container.height() == window.comparison_splitter.height()


def test_new_files_append_and_selected_files_can_be_removed(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)
    window._populate_metadata_table(
        [MetadataFile(path="/photos/one.jpg", tags={"EXIF:Make": "Canon"})]
    )
    window._append_metadata_records(
        [
            MetadataFile(path="/photos/two.jpg", tags={"EXIF:Model": "EOS"}),
            MetadataFile(path="/documents/report.pdf", tags={"PDF:Pages": 5}),
        ]
    )

    assert len(window.metadata_records) == 3
    window.category_selector.setCurrentIndex(
        window.category_selector.findData("Images")
    )
    table = window.metadata_table
    assert table.rowCount() == 2
    assert not window.remove_selected_button.isEnabled()

    table.setRangeSelected(
        QTableWidgetSelectionRange(0, 0, 1, table.columnCount() - 1),
        True,
    )
    assert window.remove_selected_button.isEnabled()
    window.remove_selected_button.click()

    assert [record.path for record in window.metadata_records] == [
        "/documents/report.pdf"
    ]
    assert window.category_selector.count() == 1
    assert window.active_metadata_group == "Documents"
    assert window.metadata_table.rowCount() == 1

    window.metadata_table.selectRow(0)
    window.remove_selected_button.click()

    assert window.metadata_records == []
    assert window.metadata_groups == {}
    assert window.category_selector.count() == 0
    assert window.metadata_table.rowCount() == 0
    assert not window.remove_selected_button.isEnabled()


def test_failed_add_keeps_existing_files_and_restores_controls(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)
    original = MetadataFile(path="/photos/one.jpg", tags={"EXIF:Make": "Canon"})
    window._populate_metadata_table([original])
    window._extraction_running = True
    window.progress_bar.show()
    window.category_selector.setEnabled(False)
    window.column_filter_button.setEnabled(False)
    window.select_files_button.setEnabled(False)

    window._on_process_finished(1, QProcess.ExitStatus.CrashExit)

    assert window.metadata_records == [original]
    assert window.metadata_table.rowCount() == 1
    assert window.category_selector.isEnabled()
    assert window.select_files_button.isEnabled()
    assert not window.progress_bar.isVisible()


def test_mixed_file_types_get_separate_metadata_groups(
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
                tags={"EXIF:Make": "Canon"},
            ),
            MetadataFile(
                path="/photos/two.png",
                tags={"PNG:BitDepth": 8},
            ),
            MetadataFile(
                path="/documents/report.pdf",
                tags={"PDF:PageCount": 4},
            ),
            MetadataFile(
                path="/sheets/data.xlsx",
                tags={"XLSX:SheetNames": ["Data"]},
            ),
            MetadataFile(
                path="/misc/sample.custom",
                tags={"XMP:Title": "Sample"},
            ),
        ]
    )

    categories = [
        window.category_selector.itemData(index)
        for index in range(window.category_selector.count())
    ]
    assert categories == [
        "Documents",
        "Images",
        "Other (.custom)",
        "Spreadsheets",
    ]

    window.category_selector.setCurrentIndex(
        window.category_selector.findData("Images")
    )
    assert window.metadata_table.rowCount() == 2
    image_headers = [
        _required_item(window.metadata_table.horizontalHeaderItem(index)).text()
        for index in range(window.metadata_table.columnCount())
    ]
    assert image_headers == ["File", "Bit Depth", "Make"]

    window.category_selector.setCurrentIndex(
        window.category_selector.findData("Documents")
    )
    assert window.metadata_table.rowCount() == 1
    assert window.metadata_table.columnCount() == 2
    assert (
        _required_item(window.metadata_table.horizontalHeaderItem(1)).text()
        == "Page Count"
    )


def test_grouping_policy_persists_and_regroups_loaded_files(
    qtbot: QtBot,
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    settings_path = tmp_path / "preferences.ini"
    settings = QSettings(str(settings_path), QSettings.Format.IniFormat)
    window = app.MainWindow(settings=settings)
    qtbot.addWidget(window)
    records = [
        MetadataFile(path="/photos/one.jpg", tags={"EXIF:Make": "Canon"}),
        MetadataFile(path="/photos/two.png", tags={"PNG:BitDepth": 8}),
        MetadataFile(path="/documents/README", tags={"TXT:Title": "Read me"}),
    ]

    window._populate_metadata_table(records)
    assert set(window.metadata_groups) == {"Images", "Other (no extension)"}

    def select_extension(dialog: SettingsDialog) -> QDialog.DialogCode:
        dialog.extension_option.setChecked(True)
        dialog.theme_selector.setCurrentIndex(
            dialog.theme_selector.findData(ThemeMode.DARK.value)
        )
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(SettingsDialog, "exec", select_extension)
    window.settings_button.click()

    assert set(window.metadata_groups) == {".jpg", ".png", "No extension"}
    assert window.grouping_policy is GroupingPolicy.EXTENSION
    assert settings.value("grouping_policy") == GroupingPolicy.EXTENSION.value
    assert window.theme_mode is ThemeMode.DARK
    assert settings.value("theme_mode") == ThemeMode.DARK.value

    reopened = app.MainWindow(
        settings=QSettings(str(settings_path), QSettings.Format.IniFormat)
    )
    qtbot.addWidget(reopened)
    assert reopened.grouping_policy is GroupingPolicy.EXTENSION
    assert reopened.theme_mode is ThemeMode.DARK
    assert reopened.settings_button.accessibleName() == "Settings"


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
    window.metadata_groups["Images"].selected_columns.remove("EXIF:Model")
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

    assert window.metadata_groups["Images"].selected_columns == {
        "EXIF:Make",
        "EXIF:ISO",
    }
    assert [
        _required_item(window.metadata_table.horizontalHeaderItem(i)).text()
        for i in range(3)
    ] == ["File", "Make", "ISO"]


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
    header.moveSection(0, 3)
    moved_order = [
        _required_item(
            window.metadata_table.horizontalHeaderItem(
                header.logicalIndex(visual_index)
            )
        ).text()
        for visual_index in range(header.count())
    ]

    group = window.metadata_groups["Images"]
    group.selected_columns.remove("EXIF:Model")
    window._render_metadata_table()
    group.selected_columns.add("EXIF:Model")
    window._render_metadata_table()
    restored_order = [
        _required_item(
            window.metadata_table.horizontalHeaderItem(
                window.metadata_table.horizontalHeader().logicalIndex(visual_index)
            )
        ).text()
        for visual_index in range(window.metadata_table.columnCount())
    ]

    assert restored_order == moved_order


def test_category_selector_sizes_to_its_category_labels(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)
    window._populate_metadata_table(
        [
            MetadataFile(
                path="/slides/lecture.pptx",
                tags={"PPTX:SlideCount": 12},
            )
        ]
    )

    assert window.category_selector.sizeAdjustPolicy() == (
        QComboBox.SizeAdjustPolicy.AdjustToContents
    )
    assert window.category_selector.currentText() == "Presentations (1)"
    label_width = window.category_selector.fontMetrics().horizontalAdvance(
        window.category_selector.currentText()
    )
    assert window.category_selector.minimumWidth() >= label_width
    assert window.category_selector.view().minimumWidth() >= label_width


def test_file_name_column_width_is_preserved_between_groups(
    qtbot: QtBot,
    monkeypatch,
) -> None:
    monkeypatch.setattr(app, "find_exiftool", lambda: "/usr/bin/exiftool")
    window = app.MainWindow()
    qtbot.addWidget(window)
    window._populate_metadata_table(
        [
            MetadataFile(path="/documents/report.pdf", tags={"PDF:Pages": 5}),
            MetadataFile(path="/photos/image.jpg", tags={"EXIF:Make": "Canon"}),
        ]
    )
    file_column = window.displayed_metadata_columns.index(None)
    window.metadata_table.setColumnWidth(file_column, 320)

    window.category_selector.setCurrentIndex(
        window.category_selector.findData("Images")
    )

    file_column = window.displayed_metadata_columns.index(None)
    assert window.metadata_table.columnWidth(file_column) == 320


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

    assert window.metadata_groups["Images"].selected_columns == {"EXIF:Make"}
    assert window.metadata_table.columnCount() == 2
    assert (
        _required_item(window.metadata_table.horizontalHeaderItem(1)).text() == "Make"
    )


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
