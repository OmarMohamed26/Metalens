"""Tests for metadata column selection and search."""

from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from metalens.column_filter import ColumnFilterDialog


def test_dialog_returns_selected_metadata_tags(qtbot: QtBot) -> None:
    dialog = ColumnFilterDialog(
        {"EXIF:Make": "Make", "EXIF:Model": "Model"},
        {"EXIF:Make"},
    )
    qtbot.addWidget(dialog)

    assert dialog.selected_columns == {"EXIF:Make"}

    dialog.column_list.item(1).setCheckState(Qt.CheckState.Checked)
    assert dialog.selected_columns == {"EXIF:Make", "EXIF:Model"}


def test_search_filters_column_choices_without_changing_selection(
    qtbot: QtBot,
) -> None:
    dialog = ColumnFilterDialog(
        {"EXIF:Make": "Make", "EXIF:Model": "Camera Model"},
        {"EXIF:Make", "EXIF:Model"},
    )
    qtbot.addWidget(dialog)

    dialog.search_input.setText("camera")

    assert dialog.column_list.item(0).isHidden()
    assert not dialog.column_list.item(1).isHidden()
    assert dialog.selected_columns == {"EXIF:Make", "EXIF:Model"}
