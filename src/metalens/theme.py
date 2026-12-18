"""System-aware theme tokens and shared widget styling for Metalens.

Use palette roles and the object names in ``APPLICATION_STYLESHEET`` when adding
widgets; keep literal colors and component styling centralized here.
"""

from enum import Enum
from importlib.resources import files

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication


class ThemeMode(Enum):
    """Available application color themes."""

    SYSTEM = "system"
    LIGHT = "light"
    DARK = "dark"


APPLICATION_STYLESHEET = """
QMainWindow, QDialog {
    background-color: palette(window);
    color: palette(window-text);
}
QFrame#controlTray, QFrame#previewPanel {
    background-color: palette(alternate-base);
    border: 1px solid palette(mid);
    border-radius: 12px;
}
QPushButton, QComboBox {
    background-color: palette(button);
    border: 1px solid palette(mid);
    border-radius: 8px;
    color: palette(button-text);
    padding: 7px 12px;
}
QPushButton:hover, QComboBox:hover {
    border-color: palette(highlight);
}
QPushButton:pressed {
    background-color: palette(mid);
}
QPushButton:disabled {
    color: palette(placeholder-text);
}
QPushButton#primaryAction {
    background-color: palette(highlight);
    border-color: palette(highlight);
    color: palette(highlighted-text);
    font-weight: 600;
}
QPushButton#primaryAction:hover {
    border-color: palette(highlight);
}
QPushButton#primaryAction:disabled {
    background-color: palette(button);
    border-color: palette(mid);
    color: palette(placeholder-text);
}
QToolButton {
    border: 0;
    border-radius: 6px;
    padding: 5px;
}
QToolButton:hover {
    background-color: palette(alternate-base);
}
QComboBox::drop-down {
    border: 0;
    width: 24px;
}
QTableWidget {
    background-color: palette(base);
    border: 1px solid palette(mid);
    border-radius: 10px;
    gridline-color: palette(mid);
    selection-background-color: palette(highlight);
    selection-color: palette(highlighted-text);
}
QHeaderView::section {
    background-color: palette(alternate-base);
    border: 0;
    border-bottom: 1px solid palette(mid);
    padding: 8px 10px;
}
QProgressBar {
    background-color: palette(alternate-base);
    border: 0;
    border-radius: 4px;
    height: 8px;
}
QProgressBar::chunk {
    background-color: palette(highlight);
    border-radius: 4px;
}
QScrollBar:vertical {
    background: transparent;
    margin: 4px 2px;
    width: 10px;
}
QScrollBar::handle:vertical {
    background: palette(mid);
    border-radius: 4px;
    min-height: 24px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
"""

_LIGHT_COLORS = {
    QPalette.ColorRole.Window: "#f4f6fb",
    QPalette.ColorRole.WindowText: "#1b2430",
    QPalette.ColorRole.Base: "#ffffff",
    QPalette.ColorRole.AlternateBase: "#eef2f8",
    QPalette.ColorRole.ToolTipBase: "#ffffff",
    QPalette.ColorRole.ToolTipText: "#1b2430",
    QPalette.ColorRole.Text: "#1b2430",
    QPalette.ColorRole.Button: "#e8edf5",
    QPalette.ColorRole.ButtonText: "#1b2430",
    QPalette.ColorRole.BrightText: "#c92f49",
    QPalette.ColorRole.Highlight: "#456cf5",
    QPalette.ColorRole.HighlightedText: "#ffffff",
    QPalette.ColorRole.Link: "#315bd6",
    QPalette.ColorRole.LinkVisited: "#7447b8",
    QPalette.ColorRole.PlaceholderText: "#657184",
    QPalette.ColorRole.Light: "#ffffff",
    QPalette.ColorRole.Midlight: "#e6eaf1",
    QPalette.ColorRole.Dark: "#b9c1cf",
    QPalette.ColorRole.Mid: "#c9d0dc",
    QPalette.ColorRole.Shadow: "#7b8492",
}

_DARK_COLORS = {
    QPalette.ColorRole.Window: "#1a1c22",
    QPalette.ColorRole.WindowText: "#e7eaf0",
    QPalette.ColorRole.Base: "#17191f",
    QPalette.ColorRole.AlternateBase: "#242730",
    QPalette.ColorRole.ToolTipBase: "#2b303a",
    QPalette.ColorRole.ToolTipText: "#e7eaf0",
    QPalette.ColorRole.Text: "#e7eaf0",
    QPalette.ColorRole.Button: "#2c303a",
    QPalette.ColorRole.ButtonText: "#e7eaf0",
    QPalette.ColorRole.BrightText: "#ff667e",
    QPalette.ColorRole.Highlight: "#66e3c4",
    QPalette.ColorRole.HighlightedText: "#10221e",
    QPalette.ColorRole.Link: "#81aaff",
    QPalette.ColorRole.LinkVisited: "#c5a3ff",
    QPalette.ColorRole.PlaceholderText: "#9ba3b4",
    QPalette.ColorRole.Light: "#363b47",
    QPalette.ColorRole.Midlight: "#303540",
    QPalette.ColorRole.Dark: "#111318",
    QPalette.ColorRole.Mid: "#3b414d",
    QPalette.ColorRole.Shadow: "#090a0d",
}


def application_icon() -> QIcon:
    """Load the bundled Metalens application icon."""
    icon_path = files("metalens").joinpath("assets").joinpath("metalens.svg")
    icon = QIcon(str(icon_path))
    if icon.isNull():
        raise RuntimeError(f"Unable to load application icon: {icon_path}")
    return icon


def palette_for_mode(mode: ThemeMode, base_palette: QPalette) -> QPalette:
    """Build a theme palette; an empty palette lets Qt track system changes."""
    if mode is ThemeMode.SYSTEM:
        return QPalette()

    colors = _LIGHT_COLORS if mode is ThemeMode.LIGHT else _DARK_COLORS
    palette = QPalette(base_palette)
    for role, color in colors.items():
        palette.setColor(role, QColor(color))

    disabled_text = "#8b93a1" if mode is ThemeMode.LIGHT else "#767e8c"
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
        QPalette.ColorRole.PlaceholderText,
    ):
        palette.setColor(
            QPalette.ColorGroup.Disabled,
            role,
            QColor(disabled_text),
        )
    return palette


def difference_value_brushes(
    palette: QPalette,
    values: list[str],
) -> dict[str, tuple[QBrush, QBrush]]:
    """Return matching background/foreground brushes for each distinct value."""
    distinct_values = list(dict.fromkeys(values))
    if len(distinct_values) < 2:
        return {}

    light_theme = palette.color(QPalette.ColorRole.Base).lightness() >= 128
    saturation, brightness, text_color = (
        (55, 255, "#202020") if light_theme else (180, 110, "#ffffff")
    )
    return {
        value: (
            QBrush(
                QColor.fromHsv(
                    round(index * 137.508) % 360,
                    saturation,
                    brightness,
                )
            ),
            QBrush(QColor(text_color)),
        )
        for index, value in enumerate(distinct_values)
    }


def metadata_icon(palette: QPalette, size: int = 56) -> QPixmap:
    """Draw a small palette-aware metadata icon for the empty state."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(
        QPen(
            palette.color(QPalette.ColorRole.Mid),
            max(1.0, size / 56),
        )
    )
    painter.setBrush(palette.color(QPalette.ColorRole.AlternateBase))
    margin = size * 0.08
    painter.drawRoundedRect(
        QRectF(margin, margin, size - 2 * margin, size - 2 * margin),
        size * 0.2,
        size * 0.2,
    )

    painter.setPen(
        QPen(
            palette.color(QPalette.ColorRole.Highlight),
            max(1.5, size / 28),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
        )
    )
    for line_position in (0.38, 0.5, 0.62):
        y = size * line_position
        painter.drawLine(
            QPointF(size * 0.3, y),
            QPointF(size * 0.7, y),
        )
    painter.end()
    return pixmap


def apply_theme(application: QApplication, mode: ThemeMode) -> None:
    """Apply a theme palette and shared rounded, palette-aware widget styling."""
    application.setPalette(palette_for_mode(mode, application.palette()))
    application.setStyleSheet(APPLICATION_STYLESHEET)
