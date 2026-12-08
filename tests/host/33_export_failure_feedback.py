"""Headless check: a failed annotation export is reported, not swallowed."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pymol.Qt import QtWidgets

from pymolplugins.annotation import plugin


app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

previous = plugin.STATE
plugin.STATE = plugin.AnnotatorState(
    source_mode="directory", dataset_dir=".", label_name="quality"
)
label = QtWidgets.QLabel()
stub = SimpleNamespace(
    _sync_to_state=lambda **kwargs: None,
    status_label=label,
    _show_error=mock.Mock(),
)
try:
    with mock.patch.object(plugin, "sa_export_csv", return_value=None), \
            mock.patch.object(
                QtWidgets.QFileDialog, "getSaveFileName",
                return_value=("C:/nowhere/annotations.csv", "CSV (*.csv)")):
        plugin.StructureAnnotatorPanel._export_csv(stub)
    stub._show_error.assert_called_once()
    assert "Could not export annotations" in stub._show_error.call_args[0][0]
    assert label.text() == ""
finally:
    plugin.STATE = previous

print("PASS: a failed annotation export surfaces a visible error")
