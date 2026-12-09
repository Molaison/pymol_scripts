"""Compatibility shim forwarding to canonical ``pymolplugins.interactions.interface_atoms``."""

import sys

from pymolplugins.interactions import interface_atoms as _canonical

sys.modules[__name__] = _canonical
