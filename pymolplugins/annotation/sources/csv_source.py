"""Compatibility shim — canonical CSV source lives in ``pymolplugins.dataset.sources.csv_source``."""

import sys as _sys
from pymolplugins.dataset.sources import csv_source as _canonical

_sys.modules[__name__] = _canonical
