"""Headless Qt check: a selected review scope can open Batch on the Review task."""

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pymol.Qt import QtWidgets
from pymol.Qt import QtCore
from PyQt5.QtTest import QTest

from pymolplugins.targets.batch_sources import BatchConfig
from pymolplugins.targets.batch_widgets import BatchPage


app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
page = BatchPage(SimpleNamespace(get_names=lambda *_args, **_kwargs: ()), lambda *_args, **_kwargs: None)
try:
    source = BatchConfig(a="scores.csv", source="csv", mode="paired", a_column="structure_file")
    page.offer_review(source, {"Current review": (("a", "x"),)}, "Current review", activate=True)
    assert page.workflow.currentData() == "review"
    assert page.source.currentData() == "csv"
    assert page.a_edit.text() == "scores.csv"
    assert page.scope_choice.currentData() == "Current review"
finally:
    page.shutdown()
    page.close()

page = BatchPage(SimpleNamespace(get_names=lambda *_args, **_kwargs: ()), lambda *_args, **_kwargs: None)
try:
    source = BatchConfig(a="scores.csv", source="csv", mode="paired", a_column="structure_file")
    page.offer_review(source, {"Current review": (("a", "x"),)}, "Current review")
    assert page.workflow.currentData() == "process"
finally:
    page.shutdown()
    page.close()

page = BatchPage(SimpleNamespace(get_names=lambda *_args, **_kwargs: ()), lambda *_args, **_kwargs: None)
try:
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "results.json"
        target.write_text("old", encoding="utf-8")
        page.runner = SimpleNamespace(report=lambda: {"status": "ok"}, running=False)
        with mock.patch.object(
                QtWidgets.QFileDialog, "getSaveFileName",
                return_value=(str(target), "JSON (*.json)")):
            page.export_results()
        assert '"status": "ok"' in target.read_text(encoding="utf-8")
finally:
    page.shutdown()
    page.close()

page = BatchPage(SimpleNamespace(get_names=lambda *_args, **_kwargs: ()), lambda *_args, **_kwargs: None)
try:
    page.show()
    page.workflow.setCurrentIndex(page.workflow.findData("review"))
    app.processEvents()
    page.workflow.setFocus()
    app.processEvents()
    QTest.keyClick(page.workflow, QtCore.Qt.Key_Tab)
    assert app.focusWidget() == page.review_view, app.focusWidget()
    QTest.keyClick(page.review_view, QtCore.Qt.Key_Tab)
    assert app.focusWidget() == page.source, app.focusWidget()

    page.preview_button.setFocus()
    page._busy(True)
    app.processEvents()
    assert app.focusWidget() == page.stop_button
    page._busy(False)
    app.processEvents()
    assert app.focusWidget() == page.preview_button

    assert page.commands.tabChangesFocus()
finally:
    page.shutdown()
    page.close()

print("PASS: selected review scope preselects Task, source, and scope")
