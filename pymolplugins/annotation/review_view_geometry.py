"""Compatibility alias — canonical implementation lives in ``pymolplugins.presentation.view_geometry``."""

import sys

from pymolplugins.presentation import view_geometry as _impl

sys.modules[__name__] = _impl
