"""Compatibility shim — canonical sampling engine lives in ``pymolplugins.dataset.sampling``."""

import sys as _sys
from pymolplugins.dataset import sampling as _canonical

_sys.modules[__name__] = _canonical
