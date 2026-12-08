"""Compatibility alias — canonical implementation lives in ``pymolplugins.presentation.presets``."""

import sys

from pymolplugins.presentation import presets as _impl

sys.modules[__name__] = _impl
