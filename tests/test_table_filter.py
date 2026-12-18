"""Tests for table sorting, header filters, and value selection."""

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QTableWidget
from pytestqt.qtbot import QtBot

from metalens.table_filter import FilterableHeaderView, MetadataValueFilterDialog


def test_value_filter_dialog_search_preserves_checked_values(qtbot: QtBot) -> None:
    dialog = MetadataValueFilterDialog(
        "Make",
        ["", "Canon", "Nikon"],
        {"", "Canon"},
    )
    qtbot.addWidget(dialog)

    assert dialog.value_list.item(0).text() == "(Blanks)"
    assert dialog.selected_values == {"", "Canon"}

    dialog.search_input.setText("nik")
    assert dialog.value_list.item(0).isHidden()
    assert not dialog.value_list.item(2).isHidden()
    dialog.value_list.item(2).setCheckState(Qt.CheckState.Checked)

    assert dialog.selected_values == {"", "Canon", "Nikon"}


def test_filter_header_emits_only_when_dropdown_area_is_clicked(
    qtbot: QtBot,
) -> None:
    table = QTableWidget()
    header = FilterableHeaderView(table)
    table.setHorizontalHeader(header)
    table.setColumnCount(1)
    table.setHorizontalHeaderLabels(["Make"])
    table.setColumnWidth(0, 180)
    qtbot.addWidget(table)
    table.resize(240, 120)
    table.show()
    qtbot.wait(10)
    requested: list[tuple[int, QPoint]] = []
    header.filter_requested.connect(
        lambda index, point: requested.append((index, point))
    )

    filter_x = header.sectionViewportPosition(0) + header.sectionSize(0) - 10
    qtbot.mouseClick(
        header.viewport(),
        Qt.MouseButton.LeftButton,
        pos=QPoint(filter_x, header.height() // 2),
    )

    assert len(requested) == 1
    assert requested[0][0] == 0

    original_width = header.sectionSize(0)
    resize_start = header.sectionViewportPosition(0) + original_width - 1
    resize_end = resize_start - 14
    qtbot.mousePress(
        header.viewport(),
        Qt.MouseButton.LeftButton,
        pos=QPoint(resize_start, header.height() // 2),
    )
    qtbot.mouseMove(
        header.viewport(),
        pos=QPoint(resize_end, header.height() // 2),
        delay=10,
    )
    qtbot.mouseRelease(
        header.viewport(),
        Qt.MouseButton.LeftButton,
        pos=QPoint(resize_end, header.height() // 2),
    )

    assert header.sectionSize(0) < original_width
    assert len(requested) == 1
