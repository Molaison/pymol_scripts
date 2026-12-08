"""Compatibility alias — canonical implementation lives in ``pymolplugins.presentation.membrane``."""

import sys

from pymolplugins.presentation import membrane as _impl

sys.modules[__name__] = _impl
