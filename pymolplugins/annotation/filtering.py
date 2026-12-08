"""Compatibility shim — canonical filtering engine lives in ``pymolplugins.dataset.filtering``."""

import sys as _sys
from pymolplugins.dataset import filtering as _canonical

_sys.modules[__name__] = _canonical
