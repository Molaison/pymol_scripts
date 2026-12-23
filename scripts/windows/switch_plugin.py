"""Run from PyMOL or its bundled python.exe for offline recovery."""

from pathlib import Path
import runpy


def switch_plugin():
    """Use the repository copy even if an old installation cannot import."""
    path = Path(globals().get("__script__") or __file__).resolve()
    source = path.parents[2] / "pymolplugins/host/version_switch.py"
    runpy.run_path(str(source))["switch_plugin"]()


switch_plugin()
