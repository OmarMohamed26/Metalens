"""Settings window for application-wide preferences."""

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from metalens.metadata import GroupingPolicy
from metalens.theme import ThemeMode


class SettingsDialog(QDialog):
    """Edit application preferences in a scrollable settings window."""

    def __init__(
        self,
        grouping_policy: GroupingPolicy,
        parent: QWidget | None = None,
        *,
        theme_mode: ThemeMode = ThemeMode.SYSTEM,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(640, 480)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Customize the appearance and file grouping."))

        self.settings_content = QWidget()
        content_layout = QVBoxLayout(self.settings_content)
        appearance_box = QGroupBox("Appearance")
        appearance_layout = QFormLayout(appearance_box)
        self.theme_selector = QComboBox()
        self.theme_selector.addItem("System", ThemeMode.SYSTEM.value)
        self.theme_selector.addItem("Light", ThemeMode.LIGHT.value)
        self.theme_selector.addItem("Dark", ThemeMode.DARK.value)
        self.theme_selector.setCurrentIndex(
            self.theme_selector.findData(theme_mode.value)
        )
        self.theme_selector.setToolTip(
            "Use the system appearance or choose a light or dark theme."
        )
        appearance_layout.addRow("Color theme", self.theme_selector)
        content_layout.addWidget(appearance_box)

        grouping_box = QGroupBox("File grouping")
        grouping_layout = QVBoxLayout(grouping_box)

        self.file_type_option = QRadioButton("Group by file type")
        self.file_type_option.setToolTip(
            "Combine related extensions into categories such as Images and Documents."
        )
        self.file_type_option.setChecked(grouping_policy is GroupingPolicy.FILE_TYPE)
        grouping_layout.addWidget(self.file_type_option)
        grouping_layout.addWidget(
            QLabel("Use configured categories for related file extensions.")
        )

        self.extension_option = QRadioButton("Group by extension")
        self.extension_option.setToolTip(
            "Create a separate group for each filename extension."
        )
        self.extension_option.setChecked(grouping_policy is GroupingPolicy.EXTENSION)
        grouping_layout.addWidget(self.extension_option)
        grouping_layout.addWidget(
            QLabel("Keep each extension, such as .jpg or .png, in its own group.")
        )
        content_layout.addWidget(grouping_box)
        content_layout.addStretch()

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setWidget(self.settings_content)
        layout.addWidget(scroll_area)

        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

    @property
    def grouping_policy(self) -> GroupingPolicy:
        """Return the grouping policy selected in the dialog."""
        if self.extension_option.isChecked():
            return GroupingPolicy.EXTENSION
        return GroupingPolicy.FILE_TYPE

    @property
    def theme_mode(self) -> ThemeMode:
        """Return the selected application color theme."""
        selected = self.theme_selector.currentData()
        return ThemeMode(selected) if isinstance(selected, str) else ThemeMode.SYSTEM
