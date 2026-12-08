"""Compatibility shim — canonical column profiler lives in ``pymolplugins.dataset.column_profiles``."""

import sys as _sys
from pymolplugins.dataset import column_profiles as _canonical

_sys.modules[__name__] = _canonical
