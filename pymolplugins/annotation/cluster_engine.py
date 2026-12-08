"""Compatibility shim — canonical standalone clustering engine lives in ``pymolplugins.dataset.clustering``."""

import sys as _sys
from pymolplugins.dataset import clustering as _canonical

_sys.modules[__name__] = _canonical
