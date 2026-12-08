"""Compatibility shim — canonical mapping store lives in ``pymolplugins.dataset.mapping_store``."""

import sys as _sys
from pymolplugins.dataset import mapping_store as _canonical

_sys.modules[__name__] = _canonical
