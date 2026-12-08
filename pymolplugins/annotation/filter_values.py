"""Compatibility shim — canonical filter value catalog lives in ``pymolplugins.dataset.filter_values``."""

import sys as _sys
from pymolplugins.dataset import filter_values as _canonical

_sys.modules[__name__] = _canonical
