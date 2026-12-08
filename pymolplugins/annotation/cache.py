"""Compatibility shim — canonical structure cache lives in ``pymolplugins.dataset.cache``."""

import sys as _sys
from pymolplugins.dataset import cache as _canonical

_sys.modules[__name__] = _canonical
