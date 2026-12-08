"""Compatibility shim forwarding to canonical ``pymolplugins.ui.view_controls``."""

import sys

from pymolplugins.ui import view_controls as _canonical

sys.modules[__name__] = _canonical
