"""Compatibility shim forwarding to canonical ``pymolplugins.ui.icons``."""

import sys

from pymolplugins.ui import icons as _canonical

sys.modules[__name__] = _canonical
