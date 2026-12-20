"""Standalone adapter for the shared SUG theme, matching Karaoke Studio's ui_accent."""

import re
from functools import lru_cache

from PyQt6.QtGui import QColor, QPalette
from qfluentwidgets import qconfig

from .theme import ThemeMode, theme

DEFAULT_UI_ACCENT = "classic"
UI_ACCENTS = ("classic", "red", "blue", "violet", "mint", "amber")


def normalize_ui_accent(value: object) -> str:
    if isinstance(value, str) and (value in UI_ACCENTS or re.fullmatch(r"#[0-9a-fA-F]{6}", value)):
        return value.lower()
    return DEFAULT_UI_ACCENT


# Base hues. Karaoke Studio red is tuned separately in both modes.
_ACCENT_SEEDS = {"blue": "#2463D4", "violet": "#834AD6", "mint": "#008462", "amber": "#B96008"}


def relative_luminance(color: QColor) -> float:
    """Linear sRGB luminance for choosing contrasting text on an accent."""
    def linear(channel: float) -> float:
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4

    r, g, b, _ = color.getRgbF()
    return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)


def _derive_accent(seed: QColor, dark: bool) -> str:
    """Keep the chosen hue and limit brightness so buttons remain legible."""
    hue, saturation, lightness, _ = seed.getHslF()
    saturation = min(0.90, saturation)

    def shade(level: float) -> str:
        return QColor.fromHslF(hue, saturation, level).name()

    # Bound even saturated yellows and blues against the actual button text.
    # Do this once per cached scheme, never while painting.
    low, high = 0.0, 1.0
    for _ in range(10):
        level = (low + high) / 2
        brightness = relative_luminance(QColor(shade(level)))
        if brightness < (0.23 if dark else 0.18):
            low = level
        else:
            high = level
    if dark:
        level = max(high + 0.08, min(0.78, max(0.70, lightness)))
    else:
        level = max(low - 0.06, min(low, lightness))
    return shade(level)


@lru_cache(maxsize=32)
def accent_color(key: str, dark: bool) -> str:
    if key == "classic":
        # Preserve the original Fluent seed in both modes.
        return "#FF6B6B"
    if key == "red":
        return "#FF8296" if dark else "#CF3357"
    return _derive_accent(QColor(_ACCENT_SEEDS.get(key, key)), dark)


_accent: str | None = None


def _apply_roles(palette: QPalette, dark: bool) -> None:
    color = QColor(accent_color(_accent or DEFAULT_UI_ACCENT, dark))
    qconfig.set(qconfig.themeColor, color, save=False)
    role = QPalette.ColorRole
    for target in (role.Highlight, role.Link, role.Accent):
        palette.setColor(target, color)


def apply_appearance(settings) -> None:
    """Only the standalone application owns the palette. Refresh once per change."""
    global _accent
    key = normalize_ui_accent(settings.get("ui.accent"))
    mode = {"light": ThemeMode.LIGHT, "dark": ThemeMode.DARK}.get(
        settings.get("ui.theme"), ThemeMode.AUTO
    )
    changed = key != _accent
    _accent = key
    was_dark = theme.is_dark
    theme.set_palette_customizer(_apply_roles)
    theme.mode = mode
    if changed and theme.is_dark == was_dark:
        theme.refresh_accent()
