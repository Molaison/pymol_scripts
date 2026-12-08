"""Headless Qt check: one Color apply reaches every checked object.

Run with the bundled PyMOL Python and QT_QPA_PLATFORM=offscreen.
"""

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pymol import cmd
from pymol.Qt import QtWidgets

from pymolplugins.host.show_presets import ShowPresetsDialog
from pymolplugins.styles import registry


def colors(selection):
    values = []
    cmd.iterate(selection, "values.append(color)", space={"values": values})
    return values


app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
cmd.reinitialize()
cmd.fragment("ala", "obj1")
cmd.fragment("ala", "obj2")
dialog = ShowPresetsDialog()
try:
    dialog.refresh_objects()
    dialog.appearance_objects.set_objects(["obj1", "obj2"], ["obj1", "obj2"])
    page = dialog.color_page
    page.preset.setCurrentIndex(page.preset.findData("macaron_palette"))
    before = {name: colors(name) for name in ("obj1", "obj2")}
    snapshots = len(registry._REGISTRY.snapshots)

    page._apply()
    app.processEvents()

    assert len(registry._REGISTRY.snapshots) == snapshots + 1
    assert len(page._owned_snapshots) == 1
    for name in ("obj1", "obj2"):
        assert colors(name) != before[name], name

    page._undo()
    app.processEvents()
    for name in ("obj1", "obj2"):
        assert colors(name) == before[name], name

    reps = ("lines", "sticks", "spheres", "cartoon", "ribbon", "surface")
    rep_counts = {rep: cmd.count_atoms(f"obj1 and rep {rep}") for rep in reps}
    color_by_index = {}
    cmd.iterate("obj1", "color_by_index[index]=color",
                space={"color_by_index": color_by_index})
    dialog.objects.setCurrentIndex(dialog.objects.findData("obj1"))
    dialog.preset.setCurrentIndex(dialog.preset.findData("overview"))
    dialog.apply_preset()

    deadline = time.time() + 5
    while time.time() < deadline and not dialog.structure_undo.isEnabled():
        app.processEvents()
        time.sleep(0.01)
    assert dialog.structure_undo.isEnabled()

    dialog.objects.setCurrentIndex(dialog.objects.findData("obj2"))
    assert not dialog.structure_undo.isEnabled()
    dialog.objects.setCurrentIndex(dialog.objects.findData("obj1"))
    assert dialog.structure_undo.isEnabled()

    dialog._undo_view()
    restored = {}
    cmd.iterate("obj1", "restored[index]=color", space={"restored": restored})
    assert restored == color_by_index
    for rep in reps:
        assert cmd.count_atoms(f"obj1 and rep {rep}") == rep_counts[rep], rep

    dialog.appearance_objects._toggle("obj1", False)
    dialog.appearance_objects._toggle("obj2", False)
    assert dialog.appearance_objects.checked_objects() == []
    dialog.refresh_objects()
    assert dialog.appearance_objects.checked_objects() == []
    assert dialog.appearance_objects.was_cleared()
    assert not page.apply_button.isEnabled()
finally:
    dialog.close()
    cmd.reinitialize()

print("PASS: Color batch, per-object Undo view, and manual clear all stay consistent")
