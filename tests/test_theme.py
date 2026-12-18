"""Tests for system, light, and dark theme palettes."""

from PySide6.QtGui import QColor, QPalette

from metalens.theme import ThemeMode, difference_value_brushes, palette_for_mode


def test_system_theme_leaves_palette_roles_to_qt() -> None:
    palette = palette_for_mode(ThemeMode.SYSTEM, QPalette())

    assert palette.resolveMask() == 0


def test_light_and_dark_themes_have_contrasting_surfaces_and_accents() -> None:
    system_palette = QPalette()
    light = palette_for_mode(ThemeMode.LIGHT, system_palette)
    dark = palette_for_mode(ThemeMode.DARK, system_palette)

    assert (
        light.color(QPalette.ColorRole.Window).lightness()
        > light.color(QPalette.ColorRole.WindowText).lightness()
    )
    assert (
        dark.color(QPalette.ColorRole.Window).lightness()
        < dark.color(QPalette.ColorRole.WindowText).lightness()
    )
    assert dark.color(QPalette.ColorRole.Highlight) == QColor("#66e3c4")


def test_difference_colors_group_matches_and_separate_distinct_values() -> None:
    palette = palette_for_mode(ThemeMode.DARK, QPalette())

    colors = difference_value_brushes(palette, ["Canon", "Nikon", "Canon"])

    assert colors["Canon"][0] != colors["Nikon"][0]
    assert colors["Canon"][1] == colors["Nikon"][1]
    assert difference_value_brushes(palette, ["Canon", "Canon"]) == {}
