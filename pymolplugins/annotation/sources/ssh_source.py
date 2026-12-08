"""Compatibility shim — canonical SSH source lives in ``pymolplugins.dataset.sources.ssh_source``."""

import sys as _sys
from pymolplugins.dataset.sources import ssh_source as _canonical

_sys.modules[__name__] = _canonical
