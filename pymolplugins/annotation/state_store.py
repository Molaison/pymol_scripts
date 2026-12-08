"""Compatibility shim — canonical state store lives in ``pymolplugins.dataset.state_store``."""

import sys as _sys
from pymolplugins.dataset import state_store as _canonical

_sys.modules[__name__] = _canonical
