"""Shared Qt UI foundation for Layer 2 workspaces.

Rules:
- May depend on Python stdlib, PyMOL/Qt, Layer 0 (``core``, ``scene``), and
  Layer 1 engines (``presentation``, ``dataset``, etc.).
- Must NEVER import any Layer 2 workspace (``annotation``, ``collections``,
  ``host``, ``rfd4``, ``targets``, ``tasks``).
"""

from .collapsible import CollapsibleSection, qt_enum
from .compare_scene import CompareScene
from .icons import set_tool_icon
from .panel_style import SCROLLBAR_STYLE, STYLE, apply_style, thin_scrollbars, workspace_style
from .view_controls import CavityControls, ViewLayers
from .view_jobs import CavityJobs, ViewJobs

__all__ = [
    "CavityControls",
    "CavityJobs",
    "CollapsibleSection",
    "CompareScene",
    "SCROLLBAR_STYLE",
    "STYLE",
    "ViewJobs",
    "ViewLayers",
    "apply_style",
    "qt_enum",
    "set_tool_icon",
    "thin_scrollbars",
    "workspace_style",
]
