"""Compatibility shim — canonical materializer lives in ``pymolplugins.dataset.materializer``."""

import sys as _sys
from pymolplugins.dataset import materializer as _canonical

_sys.modules[__name__] = _canonical
