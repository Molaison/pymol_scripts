"""Headless check: closing with an unsaved annotation draft asks once first."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pymol.Qt import QtWidgets

from pymolplugins.annotation import plugin
from pymolplugins.annotation.plugin import StructureAnnotatorPanel


app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class Event:
    def __init__(self):
        self.ignored = False

    def ignore(self):
        self.ignored = True

    def accept(self):
        self.ignored = False


class Stub(SimpleNamespace):
    pass


class Form:
    def __init__(self):
        self.dirty = {"estimate"}
        self.hint_label = label

    def updates(self):
        return {name: name for name in self.dirty}


label = QtWidgets.QLabel()
stub = Stub(
    _closed=False,
    _csv_task_kind=None,
    _batch_page=None,
    _discard_drafts_on_close=False,
    status_label=label,
    review=SimpleNamespace(
        form=Form(),
        drafts={},
    ),
)
stub._dirty_signature = lambda form, review: StructureAnnotatorPanel._dirty_signature(
    stub, form, review
)
event = Event()
assert StructureAnnotatorPanel._block_dirty_close(stub, event)
assert event.ignored
assert "close the window again" in label.text().lower()
assert not stub._closed

stub.review.form.dirty.clear()
event = Event()
assert not StructureAnnotatorPanel._block_dirty_close(stub, event)
assert not event.ignored

stub.review.form.dirty.add("note")
event = Event()
assert StructureAnnotatorPanel._block_dirty_close(stub, event)
assert event.ignored

event = Event()
assert not StructureAnnotatorPanel._block_dirty_close(stub, event)
assert not event.ignored

previous_step = plugin.STATE.step_cmd
plugin.STATE.step_cmd = "show cartoon"
stub.step_cmd_edit = SimpleNamespace(toPlainText=lambda: "show sticks")
stub._bucket_inputs = {}
stub.review.form.dirty.clear()
event = Event()
try:
    assert StructureAnnotatorPanel._block_dirty_close(stub, event)
    assert event.ignored
    event = Event()
    assert not StructureAnnotatorPanel._block_dirty_close(stub, event)
finally:
    plugin.STATE.step_cmd = previous_step

print("PASS: unsaved drafts block the first close; new edits need a fresh confirmation")
