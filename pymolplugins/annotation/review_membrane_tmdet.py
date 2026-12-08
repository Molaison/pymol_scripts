"""Compatibility alias — canonical implementation lives in ``pymolplugins.presentation.membrane_tmdet``."""

import sys

from pymolplugins.presentation import membrane_tmdet as _impl

sys.modules[__name__] = _impl
