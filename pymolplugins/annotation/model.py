"""Compatibility shim — canonical dataset model lives in ``pymolplugins.dataset.model``."""

import sys as _sys
from pymolplugins.dataset import model as _canonical

_sys.modules[__name__] = _canonical
