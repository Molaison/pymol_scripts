"""Run via 21_hidden_desktop.py with --archive ZIP --output JSON."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent))
from annotator_workflow_smoke import fixture, wait_for
from workspace_helpers import isolate_workspace_settings


def install(archive, directory, window, output):
    from pymol import plugins
    from pymol.plugins import installation, legacysupport
    from pymol.Qt import QtCore, QtWidgets

    startup = directory / "startup"
    startup.mkdir()
    window.menudict["PluginQt"] = window.menudict["Plugin"]
    plugins.HAVE_QT = True
    plugins.startup.__path__ = [str(startup)]
    settings = QtCore.QSettings(os.environ["PYMOLPLUGINS_UI_SETTINGS"], QtCore.QSettings.IniFormat)
    settings.setValue("updates/auto_check", False)
    settings.setValue("updates/auto_install", False)
    settings.sync()
    with patch.object(legacysupport.tkMessageBox, "showinfo") as notice:
        installation.installPluginFromFile(str(archive), parent=window, plugdir=str(startup))
        assert notice.call_args.args[0] == "Success", notice.call_args
    import pymolplugins
    assert Path(pymolplugins.__file__).is_relative_to(startup)
    form = window.load_form("colors")
    assert form._dialog.findChild(QtWidgets.QComboBox, "ppColorAliasTarget") is not None
    assert form._dialog.findChild(QtWidgets.QPushButton, "ppApplyColorAlias")
    assert form._dialog.grab().save(str(output.with_suffix(".colors.png")))
    form._dialog.close()
    return {"plugin": pymolplugins.__version__, "source": pymolplugins.__file__,
            "colors": ["Target", "Apply to target"], "auto_update": False}


def launch(directory):
    from pymol import gui, invocation
    from pymol.Qt import QtWidgets
    from pmg_qt.pymol_qt_gui import PyMOLQtGUI

    for key, name in (("ANNOTATOR_HISTORY", "history.json"), ("ANNOTATOR_MAPPINGS", "map.json"),
                      ("STRUCTURE_CACHE_DIR", "cache"), ("UI_SETTINGS", "workspace.ini")):
        os.environ["PYMOLPLUGINS_" + key] = str(directory / name)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    invocation.parse_args(["pymol", "-k", "-q"])
    window = PyMOLQtGUI()
    gui.createlegacypmgapp = window.createlegacypmgapp
    window.add_lineedit()
    window.resize(1550, 850)
    isolate_workspace_settings(directory, window, mode="docked")
    window.show()
    app.processEvents()
    return app, window


class ReviewTimings:
    def __init__(self, app, window, panel):
        from pymol.Qt import QtCore
        self.app, self.window, self.panel = app, window, panel
        self.timer = QtCore.QTimer()
        self.timer.setTimerType(QtCore.Qt.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.gaps = []
        self.last = time.perf_counter()
        self.timer.start(10)

    def tick(self):
        now = time.perf_counter()
        self.gaps.append((now - self.last) * 1000)
        self.last = now

    def elapsed(self, action, ready):
        self.app.processEvents()
        self.gaps.clear()
        self.last = start = time.perf_counter()
        action()
        if not ready():
            wait_for(self.app, ready, timeout=90)
        self.window.pymolwidget._pymolProcess()
        self.window.pymolwidget.repaint()
        self.app.processEvents()
        self.tick()
        return {"ms": round((self.last - start) * 1000, 2),
                "max_heartbeat_gap_ms": round(max(self.gaps), 2)}

    def open(self, path):
        from pymolplugins.annotation import plugin
        self.panel.source_path_edit.setText(str(path))
        return self.elapsed(self.panel.source_open_button.click,
                            lambda: bool(plugin.STATE.files and not self.panel._csv_task_id))

    def navigate(self, count):
        from pymolplugins.annotation import plugin
        from pymol.Qt import QtCore
        from PyQt5.QtTest import QTest
        samples = []
        for _ in range(count):
            previous = plugin.STATE.index
            result = self.elapsed(
                lambda: QTest.keyClick(self.panel.next_btn, QtCore.Qt.Key_Space),
                lambda: not self.panel._pending_navigation and not self.panel._csv_task_id
                and plugin.STATE.index != previous)
            samples.append(result)
        times = sorted(row["ms"] for row in samples)
        return {"keys": count, "p50_ms": statistics.median(times),
                "p95_ms": times[int(0.95 * count + 0.999) - 1], "samples": samples}


def measure_navigation(timing, output):
    from pymol import cmd
    groups = {}
    for target in (1, 50, 500):
        for index in range(len(cmd.get_object_list("all")), target):
            cmd.pseudoatom(f"background_{index}", pos=[0, 0, 0], quiet=1)
        timing.app.processEvents()
        before = len(cmd.get_object_list("all"))
        assert before == target, cmd.get_names("objects")[:6]
        groups[str(target)] = {"objects": before, **timing.navigate(20)}
    output["navigation"] = groups
    cmd.delete("background_*")


def measure_views(timing, output):
    from pymolplugins.annotation import plugin
    panel = timing.panel
    panel.filter_button.click()
    panel.filter_mode_combo.setCurrentIndex(1)
    panel.filter_edit.setText("score_0 >= 10 and score_1 < 1991")
    output["filter"] = timing.elapsed(panel._apply_view, lambda: not panel._csv_task_id)
    assert len(plugin.STATE.entries) == 1980, len(plugin.STATE.entries)
    panel.sort_column_combo.setCurrentText("score_0")
    panel.sort_desc_cb.setChecked(True)
    output["sort"] = timing.elapsed(panel._apply_view, lambda: not panel._csv_task_id)
    assert float(plugin.STATE.entries[0].metadata["score_0"]) == 1989
    panel.filter_dialog.close()


def review_snapshot(panel):
    from pymol import cmd
    from pymolplugins.annotation import plugin
    state = plugin.STATE
    return {"position": state.current_entry_id(),
            "labels": plugin._annotations_for_index(state.index),
            "filter": state.filter_text, "sort": [state.sort_column, state.sort_descending],
            "selection": list(panel.review.selection.ids),
            "camera": [round(x, 4) for x in cmd.get_view()],
            "references": [name for name, _, _ in panel._fixed_reference_objects()]}


def measure_resume(timing):
    from pymol import cmd
    from pymolplugins.annotation import plugin
    from pymolplugins.annotation.persistence import flush_writes
    panel = timing.panel
    timing.navigate(1)
    panel.auto_advance_cb.setChecked(False)
    panel.review.form.primary_buttons[0].click()
    wait_for(timing.app, lambda: not panel._csv_task_id)
    if panel.review.form.dirty:
        panel.review.form.save_button.click()
    wait_for(timing.app, lambda: not panel._csv_task_id)
    cmd.turn("y", 37)
    flush_writes()
    before = review_snapshot(panel)
    assert panel.close()
    panel = timing.panel = plugin.show_structure_annotator_panel()
    timing.elapsed(panel._continue_last_review, lambda: not panel._csv_task_id)
    after = review_snapshot(panel)
    return {"before": before, "after": after,
            "matches": {key: value == after[key] for key, value in before.items() if value}}


def run(directory, args, report):
    from pymol import cmd
    app, window = launch(directory)
    report.update(install(args.archive.resolve(), directory, window, args.output))
    from pymolplugins.annotation import plugin
    from pymolplugins.annotation.persistence import flush_writes
    panel = plugin.show_structure_annotator_panel()
    panel.preload_enabled_cb.setChecked(False)
    timing = ReviewTimings(app, window, panel)
    rss = psutil.Process().memory_info
    report["open"] = {}
    try:
        for rows in (500, 2000):
            source = directory / str(rows)
            source.mkdir()
            path = fixture(source, rows, 8)
            for stage in ("first", "repeat"):
                data = timing.open(path)
                assert len(plugin.STATE.entries) == rows and cmd.count_atoms(plugin.STATE.current_object)
                data.update(rows=rows, rss_bytes=rss().rss, clicks=1)
                report["open"][f"{rows}_{stage}"] = data
        assert panel.grab().save(str(args.output.with_suffix(".png")))
        print("Open complete", flush=True)
        measure_navigation(timing, report)
        print("Navigation complete", flush=True)
        measure_views(timing, report)
        print("Filter and sort complete", flush=True)
        report["resume"] = measure_resume(timing)
    finally:
        timing.timer.stop()
        timing.panel.close()
        plugin._csv_async_pool().waitForDone(30000)
        flush_writes()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    options.output.parent.mkdir(parents=True, exist_ok=True)
    result = {"schema": "pymolplugins.review-benchmark.v1", "archive": str(options.archive)}
    with options.output.with_suffix(".log").open("w", encoding="utf-8") as log:
        import faulthandler
        faulthandler.dump_traceback_later(60, repeat=True, file=log)
        with redirect_stdout(log), redirect_stderr(log):
            try:
                with tempfile.TemporaryDirectory(prefix="review-benchmark-") as tmp:
                    run(Path(tmp), options, result)
                result["status"] = "passed"
            except Exception:
                result.update(status="failed", traceback=traceback.format_exc())
            options.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
        faulthandler.cancel_dump_traceback_later()
    from pymol import cmd
    cmd.quit(0 if result["status"] == "passed" else 1)
