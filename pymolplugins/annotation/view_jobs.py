"""Compatibility shim forwarding to canonical ``pymolplugins.ui.view_jobs``."""

import sys

from pymolplugins.ui import view_jobs as _canonical

sys.modules[__name__] = _canonical
