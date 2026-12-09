"""Headless checks for filtered selection restore and residue palette targeting."""

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pymol.Qt import QtGui, QtWidgets

from pymol import cmd
from pymolplugins.annotation.review_controller import SelectionState
from pymolplugins.host.show_presets import ShowPresetsDialog
from pymolplugins.ui.appearance_page import AppearancePage


app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class EntryModel(QtGui.QStandardItemModel):
    def __init__(self, rows):
        super().__init__(len(rows), 3)
        self._rows = {entry_id: row for row, entry_id in enumerate(rows)}
        self._ids = {row: entry_id for entry_id, row in self._rows.items()}

    def row_for_entry(self, entry_id):
        return self._rows.get(entry_id, -1)

    def entry_id_at(self, row):
        return self._ids.get(row, "")


table = QtWidgets.QTableView()
model = EntryModel(("a", "c"))
table.setModel(model)
panel = SimpleNamespace(
    dataset_table=table,
    _table_mode="active",
    _dataset_model=model,
    _entry_id_to_active_index={"a": 0, "c": 1},
)
selection = SelectionState(panel, lambda: None)
selection.restore(("a", "b"), "b")
assert selection.ids == ("a",), selection.ids
assert table.currentIndex().row() == 0

page = AppearancePage(
    "color", lambda: "a", selection=lambda: 'model "a" or model "c"',
    targets=lambda: ["a", "c"],
)
page.preset.setCurrentIndex(page.preset.findData("residue_layers"))
page.refresh()
assert not page.apply_button.isEnabled()
assert not page.copy.isEnabled()
page.selection = lambda: 'model "a"'
page.targets = lambda: ["a"]
page.refresh()
assert page.apply_button.isEnabled()
page.close()
table.close()

dialog = ShowPresetsDialog()
try:
    assert dialog.height() >= 620
    dialog.preset.setCurrentIndex(dialog.preset.findData("mass"))
    form = dialog.options.layout()
    assert form.labelForField(dialog.first).text() == "Partner chain"
    assert form.labelForField(dialog.second).text() == "Target chain"
    cmd.fragment("ala", "viewObj")
    dialog.refresh_objects()
    dialog.objects.setCurrentText("viewObj")
    dialog.preset.setCurrentIndex(dialog.preset.findData("overview"))
    dialog.apply_preset()
    for _ in range(100):
        app.processEvents()
        if not dialog.jobs.timer.isActive() and dialog.jobs.job is None:
            break
        time.sleep(0.01)
    assert dialog.structure_undo.isEnabled()
    dialog._undo_view()
    assert not dialog.structure_undo.isEnabled()
finally:
    dialog.close()

cmd.reinitialize()
for name in ("objA", "objB", "objC"):
    cmd.fragment("ala", name)
dialog = ShowPresetsDialog()
try:
    dialog.tabs.setCurrentIndex(1)
    dialog.appearance_objects.set_objects(["objA", "objB", "objC"], ["objA", "objB", "objC"])
    dialog._appearance_changed()
    assert "3 objects" in dialog.scope_label.text()
    cmd.delete("objB")
    cmd.delete("objC")
    dialog.refresh_objects()
    assert dialog.appearance_objects.checked_objects() == ["objA"]
    assert "1 object" in dialog.scope_label.text()
    dialog.appearance_objects._clear()
    dialog._appearance_changed()
    assert not dialog.color_page.apply_button.isEnabled()
    dialog.refresh_objects()
    assert dialog.appearance_objects.checked_objects() == []
    assert not dialog.color_page.apply_button.isEnabled()
finally:
    dialog.close()
    cmd.reinitialize()

odd = AppearancePage(
    "color", lambda: "A or B", selection=lambda: 'model "A or B"', targets=lambda: ["A or B"]
)
odd.preset.setCurrentIndex(odd.preset.findData("residue_layers"))
odd.refresh()
assert odd.apply_button.isEnabled()
odd.close()

print("PASS: filtered selection, residue guard, refresh target, and MASS labels are consistent")
