"""Dialog for choosing which metadata columns appear in the comparison table."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class ColumnFilterDialog(QDialog):
    """Search and select the metadata columns to display."""

    def __init__(
        self,
        column_labels: dict[str, str],
        selected_columns: set[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Choose metadata columns")
        self.resize(420, 520)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search columns")
        self.column_list = QListWidget()

        for tag, label in column_labels.items():
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, tag)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if tag in selected_columns
                else Qt.CheckState.Unchecked
            )
            self.column_list.addItem(item)

        self.search_input.textChanged.connect(self._filter_columns)
        self.select_all_button = QPushButton("Select all")
        self.select_all_button.clicked.connect(self._select_all)
        self.clear_button = QPushButton("Clear")
        self.clear_button.clicked.connect(self._clear_selection)

        selection_buttons = QHBoxLayout()
        selection_buttons.addWidget(self.select_all_button)
        selection_buttons.addWidget(self.clear_button)
        selection_buttons.addStretch()

        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)

        layout = QVBoxLayout()
        layout.addWidget(QLabel("Select the metadata columns to display."))
        layout.addWidget(self.search_input)
        layout.addWidget(self.column_list)
        layout.addLayout(selection_buttons)
        layout.addWidget(button_box)
        self.setLayout(layout)

    @property
    def selected_columns(self) -> set[str]:
        """Return the raw metadata tags currently checked in the list."""
        return {
            self.column_list.item(row).data(Qt.ItemDataRole.UserRole)
            for row in range(self.column_list.count())
            if self.column_list.item(row).checkState() == Qt.CheckState.Checked
        }

    def _filter_columns(self, query: str) -> None:
        """Show only column labels matching the search text."""
        normalized_query = query.casefold()
        for row in range(self.column_list.count()):
            item = self.column_list.item(row)
            item.setHidden(normalized_query not in item.text().casefold())

    def _select_all(self, _checked: bool = False) -> None:
        """Check every available metadata column."""
        for row in range(self.column_list.count()):
            self.column_list.item(row).setCheckState(Qt.CheckState.Checked)

    def _clear_selection(self, _checked: bool = False) -> None:
        """Uncheck every available metadata column."""
        for row in range(self.column_list.count()):
            self.column_list.item(row).setCheckState(Qt.CheckState.Unchecked)
