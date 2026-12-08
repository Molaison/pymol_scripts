"""Compatibility shim — canonical path formats live in ``pymolplugins.dataset.path_formats``."""

import sys as _sys
from pymolplugins.dataset import path_formats as _canonical

_sys.modules[__name__] = _canonical
