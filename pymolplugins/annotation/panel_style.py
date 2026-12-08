"""Compatibility shim forwarding to canonical ``pymolplugins.ui.panel_style``."""

import sys

from pymolplugins.ui import panel_style as _canonical

sys.modules[__name__] = _canonical
