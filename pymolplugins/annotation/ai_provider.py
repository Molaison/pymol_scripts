"""Compatibility shim forwarding to canonical ``pymolplugins.remote.ai_provider``."""

from pathlib import Path
import runpy
import sys

if __name__ == "__main__":
    _target = Path(__file__).resolve().parents[1] / "remote" / "ai_provider.py"
    runpy.run_path(str(_target), run_name="__main__")
else:
    from pymolplugins.remote import ai_provider as _canonical

    sys.modules[__name__] = _canonical
