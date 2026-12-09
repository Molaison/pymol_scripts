"""Shared Qt UI Foundation for all PymolPlugins workspaces.

Modules in this package may import Layer 0/1 packages and ``pymol.Qt``,
and must NEVER import Layer 2 workspaces (``annotation``, ``collections``,
``host``, ``rfd4``, ``targets``, ``tasks``).
"""

from .collapsible import CollapsibleSection, qt_enum
from .compare_scene import CompareScene
from .icons import set_tool_icon
from .interactions import (
    close_non_modal_info,
    install_wheel_guard,
    safe_restore_focus,
    show_non_modal_info,
)
from .panel_style import (
    ElidedLabel,
    ErrorBanner,
    InlineFeedbackBar,
    SCROLLBAR_STYLE,
    STYLE,
    ScopeBadge,
    StatusLabel,
    apply_style,
    card,
    scrollbar_style,
    shortcut_keycap,
    thin_scrollbars,
    workspace_style,
)
from .tokens import (
    DARK_THEME,
    FONT_SIZE_MAC_PX,
    FONT_SIZE_PT,
    HIT_TARGET,
    LIGHT_THEME,
    RADIUS,
    SPACING,
    ThemeTokens,
    contrast_ratio,
    get_theme,
    is_dark_palette,
)
from .view_controls import CavityControls, ViewLayers
from .view_jobs import CavityJobs, ViewJobs

__all__ = [
    "CavityControls",
    "CavityJobs",
    "CollapsibleSection",
    "CompareScene",
    "DARK_THEME",
    "ElidedLabel",
    "ErrorBanner",
    "FONT_SIZE_MAC_PX",
    "FONT_SIZE_PT",
    "HIT_TARGET",
    "InlineFeedbackBar",
    "LIGHT_THEME",
    "RADIUS",
    "SCROLLBAR_STYLE",
    "SPACING",
    "STYLE",
    "ScopeBadge",
    "StatusLabel",
    "ThemeTokens",
    "ViewJobs",
    "ViewLayers",
    "apply_style",
    "close_non_modal_info",
    "card",
    "contrast_ratio",
    "get_theme",
    "install_wheel_guard",
    "is_dark_palette",
    "qt_enum",
    "safe_restore_focus",
    "scrollbar_style",
    "set_tool_icon",
    "shortcut_keycap",
    "show_non_modal_info",
    "thin_scrollbars",
    "workspace_style",
]
