"""Compatibility shim — canonical directory source lives in ``pymolplugins.dataset.sources.directory``."""

import sys as _sys
from pymolplugins.dataset.sources import directory as _canonical

_sys.modules[__name__] = _canonical
