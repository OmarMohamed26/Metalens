"""Reusable table header, value filter dialog, and sortable metadata items."""

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPalette, QPolygon
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class FilterableHeaderView(QHeaderView):
    """Draw filter controls into each section and expose their click positions."""

    filter_requested = Signal(int, QPoint)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.active_filter_sections: set[int] = set()
        self.sort_section: int | None = None
        self.sort_order = Qt.SortOrder.AscendingOrder

    def set_active_filters(self, sections: set[int]) -> None:
        """Update which section filter icons should be highlighted."""
        self.active_filter_sections = sections
        self.viewport().update()

    def set_sort_state(
        self,
        section: int | None,
        order: Qt.SortOrder,
    ) -> None:
        """Update the section and direction indicated as currently sorted."""
        self.sort_section = section
        self.sort_order = order
        self.viewport().update()

    def paintSection(
        self,
        painter: QPainter,
        rect: QRect,
        logical_index: int,
    ) -> None:
        super().paintSection(painter, rect, logical_index)
        if logical_index < 0 or rect.width() < 24:
            return

        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        filter_color = self.palette().color(
            QPalette.ColorRole.Highlight
            if logical_index in self.active_filter_sections
            else QPalette.ColorRole.ButtonText
        )
        self._draw_triangle(
            painter,
            QPoint(rect.right() - 16, rect.center().y()),
            downward=True,
            color=filter_color,
        )
        if logical_index == self.sort_section:
            sort_color = self.palette().color(QPalette.ColorRole.Highlight)
            self._draw_triangle(
                painter,
                QPoint(rect.right() - 36, rect.center().y()),
                downward=self.sort_order == Qt.SortOrder.DescendingOrder,
                color=sort_color,
            )
        painter.restore()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            position = event.position().toPoint()
            logical_index = self.logicalIndexAt(position)
            if logical_index >= 0:
                section_start = self.sectionViewportPosition(logical_index)
                section_width = self.sectionSize(logical_index)
                filter_left = section_start + section_width - 25
                resize_edge = section_start + section_width - 7
                if filter_left <= position.x() < resize_edge:
                    global_position = self.viewport().mapToGlobal(position)
                    self.filter_requested.emit(logical_index, global_position)
                    event.accept()
                    return
        super().mousePressEvent(event)

    @staticmethod
    def _draw_triangle(
        painter: QPainter,
        center: QPoint,
        *,
        downward: bool,
        color: QColor,
    ) -> None:
        offset = 2 if downward else -2
        painter.setBrush(color)
        painter.drawPolygon(
            QPolygon(
                [
                    QPoint(center.x() - 4, center.y() - offset),
                    QPoint(center.x() + 4, center.y() - offset),
                    QPoint(center.x(), center.y() + offset),
                ]
            )
        )


class MetadataValueFilterDialog(QDialog):
    """Choose which distinct displayed values remain visible in a column."""

    def __init__(
        self,
        column_label: str,
        values: list[str],
        selected_values: set[str] | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Filter {column_label}")
        self.resize(400, 480)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search values")
        self.value_list = QListWidget()
        initial_selection = set(values) if selected_values is None else selected_values
        for value in values:
            item = QListWidgetItem("(Blanks)" if value == "" else value)
            item.setData(Qt.ItemDataRole.UserRole, value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if value in initial_selection
                else Qt.CheckState.Unchecked
            )
            self.value_list.addItem(item)

        self.search_input.textChanged.connect(self._filter_values)
        selection_buttons = QHBoxLayout()
        self.select_all_button = QPushButton("Select all")
        self.select_all_button.clicked.connect(self._select_all)
        self.select_none_button = QPushButton("Select none")
        self.select_none_button.clicked.connect(self._select_none)
        selection_buttons.addWidget(self.select_all_button)
        selection_buttons.addWidget(self.select_none_button)
        selection_buttons.addStretch()

        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Show rows whose values are selected."))
        layout.addWidget(self.search_input)
        layout.addWidget(self.value_list)
        layout.addLayout(selection_buttons)
        layout.addWidget(button_box)

    @property
    def selected_values(self) -> set[str]:
        """Return the raw values currently checked in the list."""
        return {
            self.value_list.item(row).data(Qt.ItemDataRole.UserRole)
            for row in range(self.value_list.count())
            if self.value_list.item(row).checkState() == Qt.CheckState.Checked
        }

    def _filter_values(self, query: str) -> None:
        normalized_query = query.casefold()
        for row in range(self.value_list.count()):
            item = self.value_list.item(row)
            item.setHidden(normalized_query not in item.text().casefold())

    def _select_all(self, _checked: bool = False) -> None:
        for row in range(self.value_list.count()):
            self.value_list.item(row).setCheckState(Qt.CheckState.Checked)

    def _select_none(self, _checked: bool = False) -> None:
        for row in range(self.value_list.count()):
            self.value_list.item(row).setCheckState(Qt.CheckState.Unchecked)


class SortableMetadataItem(QTableWidgetItem):
    """Sort numeric metadata numerically and other values case-insensitively."""

    def __init__(
        self,
        text: str,
        sort_value: object,
        record_id: int | None = None,
    ) -> None:
        super().__init__(text)
        self._sort_value = sort_value
        if record_id is not None:
            self.setData(Qt.ItemDataRole.UserRole, record_id)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if not isinstance(other, SortableMetadataItem):
            return super().__lt__(other)

        left_number = self._numeric_value(self._sort_value)
        right_number = self._numeric_value(other._sort_value)
        if left_number is not None and right_number is not None:
            return left_number < right_number
        if left_number is not None:
            return True
        if right_number is not None:
            return False
        return str(self._sort_value).casefold() < str(other._sort_value).casefold()

    @staticmethod
    def _numeric_value(value: object) -> float | None:
        if isinstance(value, bool):
            return float(value)
        if isinstance(value, (int, float)):
            return float(value)
        return None
