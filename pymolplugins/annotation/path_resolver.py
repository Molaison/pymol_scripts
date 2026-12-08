"""Compatibility shim — canonical path resolver lives in ``pymolplugins.dataset.path_resolver``."""

import sys as _sys
from pymolplugins.dataset import path_resolver as _canonical

_sys.modules[__name__] = _canonical
