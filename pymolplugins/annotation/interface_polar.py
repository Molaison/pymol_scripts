"""Compatibility alias — canonical implementation lives in ``pymolplugins.presentation.interface_polar``."""

import sys

from pymolplugins.presentation import interface_polar as _impl

sys.modules[__name__] = _impl
