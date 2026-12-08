"""Compatibility re-export shim for ``pymolplugins.presentation.colors``."""

from pymolplugins.presentation.colors import (
    StructureColorLayer,
    _COLOR_NAME,
    _HEX_COLOR,
    _REP_COLORS,
    _local_settings,
    _restore_settings,
    _tracked_settings,
    normalize_view_color,
    validate_view_colors,
)

__all__ = (
    "StructureColorLayer",
    "normalize_view_color",
    "validate_view_colors",
)
