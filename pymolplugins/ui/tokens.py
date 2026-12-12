"""Primitive and Semantic Design Tokens for all PymolPlugins Qt UIs.

Pure Python (zero Qt dependency) so themes, spacing scales, typography scales,
hit-target ergonomics, and WCAG contrast invariants are statically testable in
both WSL Python and Windows/macOS PyMOL.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple


# ---------------------------------------------------------------------------
# Primitive Tokens (4px spatial grid, radii, type scale, Fitts's Law targets)
# ---------------------------------------------------------------------------

SPACING: Dict[str, int] = {
    "xs": 4,
    "sm": 8,
    "md": 12,
    "lg": 16,
    "xl": 20,
}

RADIUS: Dict[str, int] = {
    "sm": 3,
    "md": 4,
    "lg": 6,
    "pill": 10,
}

FONT_SIZE_PT: Dict[str, int] = {
    "caption": 9,
    "body": 10,
    "section": 12,
    "metric": 13,
    "title": 15,
}

# Logical pixel heights matching Windows 96 DPI without relying on Cocoa point DPI.
FONT_SIZE_MAC_PX: Dict[int, int] = {
    9: 12,
    10: 13,
    12: 16,
    13: 17,
    15: 20,
}

HIT_TARGET: Dict[str, int] = {
    "compact_min_height": 24,
    "control_min_height": 28,
    "primary_min_height": 32,
    "icon_button": 34,
    "splitter_handle": 8,
    "feedback_bar_min_height": 28,
}


# ---------------------------------------------------------------------------
# Semantic Theme Tokens
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ThemeTokens:
    """Complete semantic color contract shared across light and dark palettes."""

    name: str

    # Surfaces
    surface_canvas: str
    surface_subtle: str
    surface_control: str
    surface_control_hover: str
    surface_control_disabled: str
    surface_input_disabled: str
    surface_gutter: str
    surface_table_alt: str
    surface_table_hover: str
    surface_selected: str
    surface_selection_bg: str
    surface_hover_quiet: str
    surface_hover_view: str
    surface_hover_icon: str
    surface_menu: str

    # Typography / Foregrounds
    text_primary: str
    text_secondary: str
    text_muted: str
    text_quiet: str
    text_view: str
    text_disabled: str
    text_accent: str
    text_accent_hover: str
    text_selected: str
    text_selection_fg: str
    text_on_accent: str
    text_on_accent_disabled: str

    # Borders & Dividers
    border_default: str
    border_subtle: str
    border_row: str
    border_hover: str
    border_disabled: str
    border_selected: str
    border_menu: str
    splitter_grip: str
    splitter_hover: str

    # Interactive Accent & Focus
    accent_primary: str
    accent_hover: str
    accent_focus: str
    accent_focus_primary: str
    accent_focus_input: str
    accent_disabled_bg: str
    accent_progress_track: str
    accent_progress_fill: str

    # Semantic Status & Destructive
    status_good_bg: str
    status_good_fg: str
    status_warn_bg: str
    status_warn_fg: str
    status_bad_bg: str
    status_bad_fg: str
    status_neutral_bg: str
    status_neutral_fg: str
    status_error_bg: str
    status_error_fg: str
    status_error_hover: str
    status_info_fg: str
    status_caution_fg: str
    danger_bg: str
    danger_fg: str
    danger_border: str
    danger_hover_bg: str

    # Scope Badges (anti-Mode-Error indicators)
    scope_object_bg: str
    scope_object_fg: str
    scope_multi_bg: str
    scope_multi_fg: str
    scope_scene_bg: str
    scope_scene_fg: str

    # Data Viz & Chrome
    viz_histogram_bar: str
    viz_histogram_brush: str
    viz_cavity_recess: str
    viz_cavity_enclosed: str
    viz_group_tones: Tuple[Tuple[str, str], ...]
    # Solid track fills also serve as foregrounds on the canvas.
    contig_fixed: str
    contig_backbone: str
    contig_keep_seq: str
    contig_free: str
    contig_hotspot: str
    contig_segment: str
    contig_ligand: str
    icon_default: str
    icon_disabled: str
    scrollbar_thumb: str
    scrollbar_thumb_hover: str

    # Dark OpenGL viewport native overlay controls
    overlay_text: str
    overlay_text_disabled: str


LIGHT_THEME = ThemeTokens(
    name="light",
    surface_canvas="#ffffff",
    surface_subtle="#f6f7f8",
    surface_control="#ffffff",
    surface_control_hover="#f0f4fc",
    surface_control_disabled="#f5f6f7",
    surface_input_disabled="#f5f7fa",
    surface_gutter="#f1f3f5",
    surface_table_alt="#f7f8f9",
    surface_table_hover="#f3f6fc",
    surface_selected="#eaf0ff",
    surface_selection_bg="#dbe6fc",
    surface_hover_quiet="#eaf0fa",
    surface_hover_view="#edf2fa",
    surface_hover_icon="#eef1f4",
    surface_menu="#ffffff",
    text_primary="#292d32",
    text_secondary="#46515c",
    text_muted="#5b636c",
    text_quiet="#57606a",
    text_view="#465260",
    text_disabled="#8b939c",
    text_accent="#2854ab",
    text_accent_hover="#1f4287",
    text_selected="#23488d",
    text_selection_fg="#203456",
    text_on_accent="#ffffff",
    text_on_accent_disabled="#5d739e",
    border_default="#d8dce0",
    border_subtle="#e3e6e8",
    border_row="#eaedef",
    border_hover="#aabddd",
    border_disabled="#e5e7e9",
    border_selected="#9db4e5",
    border_menu="#dce3ee",
    splitter_grip="#cfd6de",
    splitter_hover="#8ea7cf",
    accent_primary="#2f63db",
    accent_hover="#2450ba",
    accent_focus="#2450ba",
    accent_focus_primary="#17326b",
    accent_focus_input="#2f63db",
    accent_disabled_bg="#dce5f7",
    accent_progress_track="#e8edf7",
    accent_progress_fill="#2f63db",
    status_good_bg="#dcefdc",
    status_good_fg="#195724",
    status_warn_bg="#fff0ce",
    status_warn_fg="#71520b",
    status_bad_bg="#fbe1de",
    status_bad_fg="#8d2424",
    status_neutral_bg="#eceff2",
    status_neutral_fg="#46515c",
    status_error_bg="#fff0f1",
    status_error_fg="#982e36",
    status_error_hover="#fbe1de",
    status_info_fg="#2854ab",
    status_caution_fg="#9a4122",
    danger_bg="#fff5f5",
    danger_fg="#9e222c",
    danger_border="#e3a8ad",
    danger_hover_bg="#fbe1de",
    scope_object_bg="#eaf0ff",
    scope_object_fg="#23488d",
    scope_multi_bg="#dcefdc",
    scope_multi_fg="#195724",
    scope_scene_bg="#fff0ce",
    scope_scene_fg="#71520b",
    viz_histogram_bar="#2f63db",
    viz_histogram_brush="#dbe6fc",
    viz_cavity_recess="#0385cc",
    viz_cavity_enclosed="#a84dd1",
    viz_group_tones=(
        ("#eaf0ff", "#2854ab"),
        ("#dcefdc", "#195724"),
        ("#fff0ce", "#71520b"),
        ("#fbe1de", "#8d2424"),
        ("#eceff2", "#46515c"),
    ),
    contig_fixed="#305bb8",
    contig_backbone="#00746b",
    contig_keep_seq="#8044a8",
    contig_free="#616c7a",
    contig_hotspot="#c51d43",
    contig_segment="#a14a08",
    contig_ligand="#426e28",
    icon_default="#4d6e96",
    icon_disabled="#8894a0",
    scrollbar_thumb="#9ba5af",
    scrollbar_thumb_hover="#637280",
    overlay_text="#cecece",
    overlay_text_disabled="#a6a6a6",
)


DARK_THEME = ThemeTokens(
    name="dark",
    surface_canvas="#25272a",
    surface_subtle="#2f3237",
    surface_control="#2e3034",
    surface_control_hover="#3b465a",
    surface_control_disabled="#2c2e32",
    surface_input_disabled="#2c2e32",
    surface_gutter="#31343a",
    surface_table_alt="#2b2d31",
    surface_table_hover="#363d48",
    surface_selected="#2e3f5c",
    surface_selection_bg="#365180",
    surface_hover_quiet="#33435c",
    surface_hover_view="#353c47",
    surface_hover_icon="#363940",
    surface_menu="#2a2d32",
    text_primary="#ecedf0",
    text_secondary="#c6ced8",
    text_muted="#b4bcc6",
    text_quiet="#bfc5ce",
    text_view="#c9d0db",
    text_disabled="#8e959e",
    text_accent="#aec8ff",
    text_accent_hover="#c7d8ff",
    text_selected="#d0e0ff",
    text_selection_fg="#f0f4ff",
    text_on_accent="#ffffff",
    text_on_accent_disabled="#b0c0de",
    border_default="#5b616b",
    border_subtle="#454952",
    border_row="#3f434b",
    border_hover="#7b91b8",
    border_disabled="#454950",
    border_selected="#7d99c7",
    border_menu="#535b68",
    splitter_grip="#4d535e",
    splitter_hover="#7896c7",
    accent_primary="#2f63db",
    accent_hover="#2450ba",
    accent_focus="#7da8ff",
    accent_focus_primary="#c5d9ff",
    accent_focus_input="#8aaafb",
    accent_disabled_bg="#35415a",
    accent_progress_track="#343e52",
    accent_progress_fill="#6d98f5",
    status_good_bg="#254437",
    status_good_fg="#a7e5bd",
    status_warn_bg="#4d3e27",
    status_warn_fg="#f2d085",
    status_bad_bg="#512f33",
    status_bad_fg="#ffc0bc",
    status_neutral_bg="#3a3f47",
    status_neutral_fg="#c6ced8",
    status_error_bg="#4e2a2f",
    status_error_fg="#ffb9bd",
    status_error_hover="#64363c",
    status_info_fg="#aec8ff",
    status_caution_fg="#f3aa7e",
    danger_bg="#47262a",
    danger_fg="#ffb8be",
    danger_border="#8c474f",
    danger_hover_bg="#5e3036",
    scope_object_bg="#2e3f5c",
    scope_object_fg="#d0e0ff",
    scope_multi_bg="#254437",
    scope_multi_fg="#a7e5bd",
    scope_scene_bg="#4d3e27",
    scope_scene_fg="#f2d085",
    viz_histogram_bar="#6d98f5",
    viz_histogram_brush="#365180",
    viz_cavity_recess="#4ec3ff",
    viz_cavity_enclosed="#d58aff",
    viz_group_tones=(
        ("#2e3f5c", "#d0e0ff"),
        ("#254437", "#a7e5bd"),
        ("#4d3e27", "#f2d085"),
        ("#512f33", "#ffc0bc"),
        ("#3a3f47", "#c6ced8"),
    ),
    contig_fixed="#8eb4ff",
    contig_backbone="#57d6bd",
    contig_keep_seq="#d2a2ff",
    contig_free="#b4bfcc",
    contig_hotspot="#ff7f97",
    contig_segment="#ffba69",
    contig_ligand="#a4d77e",
    icon_default="#9bbce0",
    icon_disabled="#6d747e",
    scrollbar_thumb="#68707a",
    scrollbar_thumb_hover="#8d97a4",
    overlay_text="#cecece",
    overlay_text_disabled="#a6a6a6",
)


def is_dark_palette() -> bool:
    """Detect whether the active Qt application uses a dark window palette."""
    try:
        from pymol.Qt import QtGui, QtWidgets

        app = QtWidgets.QApplication.instance()
        if app is None:
            return False
        return app.palette().color(QtGui.QPalette.Window).lightness() < 128
    except Exception:
        return False


def get_theme(dark: Optional[bool] = None) -> ThemeTokens:
    """Return the active Semantic Design Token bundle."""
    use_dark = is_dark_palette() if dark is None else bool(dark)
    return DARK_THEME if use_dark else LIGHT_THEME


def _linear_channel(channel_8bit: int) -> float:
    srgb = channel_8bit / 255.0
    if srgb <= 0.03928:
        return srgb / 12.92
    return ((srgb + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    """Compute WCAG 2.1 relative luminance for a ``#rrggbb`` hex color."""
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(ch * 2 for ch in cleaned)
    if len(cleaned) != 6:
        raise ValueError(f"Expected #rrggbb hex color, got {hex_color!r}")
    r = _linear_channel(int(cleaned[0:2], 16))
    g = _linear_channel(int(cleaned[2:4], 16))
    b = _linear_channel(int(cleaned[4:6], 16))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    """Compute WCAG 2.1 contrast ratio between two hex colors (1.0 .. 21.0)."""
    l1 = relative_luminance(fg_hex)
    l2 = relative_luminance(bg_hex)
    lighter, darker = (l1, l2) if l1 >= l2 else (l2, l1)
    return (lighter + 0.05) / (darker + 0.05)


__all__ = [
    "DARK_THEME",
    "FONT_SIZE_MAC_PX",
    "FONT_SIZE_PT",
    "HIT_TARGET",
    "LIGHT_THEME",
    "RADIUS",
    "SPACING",
    "ThemeTokens",
    "contrast_ratio",
    "get_theme",
    "is_dark_palette",
    "relative_luminance",
]
