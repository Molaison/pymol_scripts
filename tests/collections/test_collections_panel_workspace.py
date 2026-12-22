"""Headless Qt verification for hosting Collections in PanelWindow with async I/O and safe edits."""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _ensure_qt_pymol_shim():
    """Install a minimal pymol.Qt / pymol.gui / pymol.cmd shim backed by PyQt5 when PyMOL is absent."""
    try:
        from pymol.Qt import QtCore, QtGui, QtWidgets  # noqa: F401
        return
    except Exception:
        pass

    from PyQt5 import QtCore, QtGui, QtWidgets

    if not hasattr(QtCore, "Signal"):
        QtCore.Signal = QtCore.pyqtSignal
    if not hasattr(QtCore, "Slot"):
        QtCore.Slot = QtCore.pyqtSlot

    pymol_mod = sys.modules.get("pymol") or types.ModuleType("pymol")
    qt_mod = types.ModuleType("pymol.Qt")
    qt_mod.QtCore = QtCore
    qt_mod.QtGui = QtGui
    qt_mod.QtWidgets = QtWidgets

    gui_mod = types.ModuleType("pymol.gui")
    gui_mod._main_window = None
    gui_mod.get_qtwindow = lambda: gui_mod._main_window

    cmd_mod = types.ModuleType("pymol.cmd")
    cmd_mod.get_names = lambda *_a, **_kw: []
    cmd_mod.get_view = lambda: [0.0] * 18
    cmd_mod.set_view = lambda *_a, **_kw: None
    cmd_mod.delete = lambda *_a, **_kw: None
    cmd_mod.disable = lambda *_a, **_kw: None
    cmd_mod.enable = lambda *_a, **_kw: None

    pymol_mod.Qt = qt_mod
    pymol_mod.gui = gui_mod
    pymol_mod.cmd = cmd_mod
    sys.modules["pymol"] = pymol_mod
    sys.modules["pymol.Qt"] = qt_mod
    sys.modules["pymol.gui"] = gui_mod
    sys.modules["pymol.cmd"] = cmd_mod


def _wait_until(app, predicate, timeout=10.0, step=0.01):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(step)
    app.processEvents()
    return bool(predicate())


def _write_png(path: Path, color_rgb=(64, 140, 210), width=180, height=135):
    from pymol.Qt import QtGui

    img = QtGui.QImage(width, height, QtGui.QImage.Format_ARGB32)
    img.fill(QtGui.QColor(*color_rgb))
    assert img.save(str(path), "PNG"), f"Failed to write PNG {path}"


def _sample_manifest(directory: Path, count: int = 24, with_images: bool = True):
    previews = directory / "previews"
    previews.mkdir(parents=True, exist_ok=True)
    samples = []
    for idx in range(count):
        image_name = f"sample_{idx:02d}.png"
        if with_images:
            _write_png(previews / image_name, color_rgb=(40 + idx * 8, 110, 200 - idx * 4))
        samples.append(
            {
                "id": f"binder_{idx:02d}",
                "path": str(directory / f"binder_{idx:02d}.pdb"),
                "image": image_name,
                "scores": {"plddt": 85.0 + idx * 0.2, "pae": 4.0 + idx * 0.1},
                "stratum": [idx % 3, idx % 2],
                "pinned": idx == 0,
            }
        )
    manifest = {
        "version": 1,
        "config": {
            "scores": str(directory / "scores.csv"),
            "root": str(directory),
            "path_column": "path",
            "metrics": [{"name": "plddt", "bins": 3}],
            "count": count,
            "seed": 0,
            "rmsd": 2.0,
            "coverage": 0.8,
            "diversity": "shape",
            "target": "chain A",
            "binder": "chain B",
            "orientation": "target",
            "width": 1600,
            "height": 1200,
            "workers": 2,
        },
        "bounds": [[-10.0, -10.0, -10.0], [10.0, 10.0, 10.0]],
        "samples": samples,
        "invalid_structures": [],
        "unverified_candidates": [],
    }
    manifest_path = directory / "01_collection.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path, manifest


class CollectionsWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_qt_pymol_shim()
        from pymol.Qt import QtWidgets

        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(prefix="pp-collections-test-")
        self.tmp = Path(self._tmpdir.name)
        self._settings_path = str(self.tmp / "ui.ini")
        self._env_patch = mock.patch.dict(
            os.environ, {"PYMOLPLUGINS_UI_SETTINGS": self._settings_path}
        )
        self._env_patch.start()

    def tearDown(self):
        from pymolplugins.collections import plugin

        if plugin._dialog is not None:
            plugin._dialog.close()
            self.app.processEvents()
        self._env_patch.stop()
        self._tmpdir.cleanup()

    def _make_main_window(self, width=1280, height=760):
        import pymol.gui
        from pymol.Qt import QtWidgets

        main_win = QtWidgets.QMainWindow()
        viewport = QtWidgets.QWidget(main_win)
        viewport.setObjectName("mockViewport")
        main_win.setCentralWidget(viewport)
        main_win.resize(width, height)
        main_win.show()
        self.app.processEvents()
        pymol.gui._main_window = main_win
        return main_win, viewport

    def test_docked_in_panel_window_and_responsive_orientation(self):
        from pymol.Qt import QtCore, QtWidgets
        from pymolplugins.collections import plugin
        from pymolplugins.host.workspace import PanelWindow

        main_win, viewport = self._make_main_window(1280, 760)
        try:
            panel = plugin.collections_panel()
            self.app.processEvents()

            self.assertIsInstance(panel, QtWidgets.QWidget)
            self.assertNotIsInstance(panel, QtWidgets.QDialog)
            self.assertIsNotNone(getattr(panel, "window_mode_button", None))
            host = getattr(panel, "workspace_window", None)
            self.assertIsInstance(host, PanelWindow)
            self.assertEqual(host.mode, "docked")
            self.assertGreaterEqual(viewport.width(), 320)

            # Docked width < 820px switches body splitter to Vertical
            self.assertLess(panel.width(), 820)
            self.assertEqual(panel.body.orientation(), QtCore.Qt.Vertical)
            self.assertEqual(panel.findChildren(QtWidgets.QTabWidget), [])

            # Switch to floating mode and widen >= 820px -> Horizontal
            host.set_mode("floating")
            host.resize(980, 720)
            self.app.processEvents()
            self.assertEqual(host.mode, "floating")
            self.assertEqual(panel.body.orientation(), QtCore.Qt.Horizontal)

            # Switch back to docked cleanly
            host.set_mode("docked")
            self.app.processEvents()
            self.assertEqual(host.mode, "docked")

            host.close()
            self.app.processEvents()
            self.assertIsNone(plugin._dialog)
        finally:
            main_win.close()
            main_win.deleteLater()
            self.app.processEvents()

    def test_async_5000_row_score_load_responsive_and_cancellable(self):
        from pymolplugins.collections import plugin

        scores_csv = self.tmp / "scores_5000.csv"
        with scores_csv.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["path", "plddt", "pae", "iptm", "rmsd"])
            for idx in range(5000):
                writer.writerow([f"design_{idx:05d}.pdb", 70 + (idx % 30), 2.5 + (idx % 10) * 0.3, 0.75, 1.2])

        panel = plugin.CollectionDialog()
        try:
            panel.show()
            panel.sampling.scores.setText(str(scores_csv))

            max_frame_ms = 0.0
            panel.load_columns()
            self.assertIsNotNone(panel.task.future)
            last = time.monotonic()
            while panel.task.future is not None:
                self.app.processEvents()
                now = time.monotonic()
                max_frame_ms = max(max_frame_ms, (now - last) * 1000.0)
                last = now
                time.sleep(0.005)

            self.assertLess(max_frame_ms, 100.0, f"Event loop stalled for {max_frame_ms:.1f} ms")
            self.assertEqual(panel.sampling.table.rowCount(), 4)
            self.assertEqual(panel.sampling.path_column.currentText(), "path")

            # Verify cancel support on slow read_scores
            entered = threading.Event()
            orig_read = plugin.core.read_scores

            def slow_read(path, control=None):
                entered.set()
                for _ in range(50):
                    if control is not None:
                        control.check()
                    time.sleep(0.02)
                return orig_read(path, control=control)

            with mock.patch.object(plugin.core, "read_scores", side_effect=slow_read):
                panel.load_columns()
                self.assertTrue(_wait_until(self.app, entered.is_set, timeout=3.0))
                panel.cancel_button.click()
                self.assertTrue(_wait_until(self.app, lambda: panel.task.future is None, timeout=3.0))
                self.assertIn("取消", panel.status.text())
        finally:
            panel.close()
            panel.task.executor.shutdown()

    def test_async_24_sample_thumbnail_loader_and_cancel_on_reload(self):
        from pymolplugins.collections import plugin

        manifest_path, manifest = _sample_manifest(self.tmp / "col24", count=24, with_images=True)
        images_map = {idx: {"ok": True} for idx in range(24)}

        panel = plugin.CollectionDialog()
        try:
            panel.show()
            with mock.patch.object(plugin.core, "current_images", return_value=images_map):
                t0 = time.monotonic()
                panel.load_manifest(manifest_path)
                populate_ms = (time.monotonic() - t0) * 1000.0
                self.assertLess(populate_ms, 100.0, f"populate() blocked main thread for {populate_ms:.1f} ms")
                self.assertEqual(panel.samples.count(), 24)
                # Placeholder icons assigned immediately
                self.assertTrue(all(not panel.samples.item(i).icon().isNull() for i in range(24)))

                # Wait for background decoder + main-thread batch drain to finish
                self.assertTrue(
                    _wait_until(
                        self.app,
                        lambda: panel.scene._thumb_timer is not None
                        and not panel.scene._thumb_timer.isActive()
                        and panel.scene._thumb_queue.empty(),
                        timeout=5.0,
                    )
                )
                # Real decoded icon is different from placeholder icon
                placeholder = panel.scene._get_placeholder_icon()
                self.assertNotEqual(
                    panel.samples.item(0).icon().cacheKey(),
                    placeholder.cacheKey(),
                )

                # Reloading cancels prior generation cleanly
                prev_gen = panel.scene._thumb_generation
                panel.load_manifest(manifest_path)
                self.assertGreater(panel.scene._thumb_generation, prev_gen)
        finally:
            panel.close()
            panel.task.executor.shutdown()

    def test_elapsed_time_and_busy_scroll_without_body_lock(self):
        from pymolplugins.collections import plugin

        panel = plugin.CollectionDialog()
        try:
            panel.show()
            release = threading.Event()

            def work(control):
                control.report("渲染预览", 3, 24)
                release.wait(5.0)
                return "done"

            panel.task.start(work, lambda _res: None, recover_on_failure=False)
            self.assertFalse(panel.sampling.isEnabled())
            self.assertFalse(panel.rendering.isEnabled())
            self.assertTrue(panel.body.isEnabled())
            self.assertTrue(panel.settings_scroll.isEnabled())
            self.assertTrue(panel.samples.isEnabled())
            self.assertTrue(all(not b.isEnabled() for b in panel.buttons))

            time.sleep(0.18)
            panel.task.poll()
            status_text = panel.status.text()
            self.assertIn("渲染预览：3 / 24", status_text)
            self.assertRegex(status_text, r"\d+\.\d+ s")

            release.set()
            self.assertTrue(_wait_until(self.app, lambda: panel.task.future is None, timeout=3.0))
            self.assertTrue(panel.sampling.isEnabled())
            self.assertTrue(all(b.isEnabled() for b in panel.buttons))
        finally:
            panel.close()
            panel.task.executor.shutdown()

    def test_inline_error_banner_delete_confirmation_and_button_roles(self):
        from pymol.Qt import QtWidgets
        from pymolplugins.collections import plugin

        manifest_path, _ = _sample_manifest(self.tmp / "col_edit", count=3, with_images=False)
        before_bytes = manifest_path.read_bytes()

        panel = plugin.CollectionDialog()
        try:
            panel.show()
            panel.load_manifest(manifest_path)
            self.app.processEvents()

            # Button hierarchy roles
            roles = {btn.text(): btn.property("role") for btn in panel.buttons}
            self.assertEqual(roles["生成 Collection"], "primary")
            self.assertEqual(roles["批量导出 PNG"], "primary")
            self.assertEqual(roles["删除"], "danger")
            self.assertEqual(roles["恢复原场景"], "quiet")
            for compact_label in (
                "打开 Collection",
                "应用朝向并刷新预览",
                "保存当前朝向",
                "重试失败 / 未完成项",
                "固定 / 解除固定",
                "替换",
                "打开展示页",
            ):
                self.assertEqual(roles[compact_label], "compact", compact_label)

            # Clicking 固定 / 解除固定 with no selection -> inline ErrorBanner, zero QMessageBox
            pin_btn = next(b for b in panel.buttons if b.text() == "固定 / 解除固定")
            panel.samples.clearSelection()
            with mock.patch.object(QtWidgets.QMessageBox, "warning") as warn_box:
                pin_btn.click()
            warn_box.assert_not_called()
            self.assertTrue(panel.error_banner.isVisible())
            self.assertIn("请先选中样本", panel.error_banner.label.text())

            # Selecting 2 samples and clicking 删除 -> QMessageBox.question naming count; No leaves file untouched
            panel.samples.item(0).setSelected(True)
            panel.samples.item(1).setSelected(True)
            del_btn = next(b for b in panel.buttons if b.text() == "删除")
            with mock.patch.object(
                QtWidgets.QMessageBox, "question", return_value=QtWidgets.QMessageBox.No
            ) as ask_box, mock.patch.object(plugin.core, "revise_external") as revise:
                del_btn.click()
            ask_box.assert_called_once()
            self.assertIn("2", ask_box.call_args.args[2])
            revise.assert_not_called()
            self.assertEqual(manifest_path.read_bytes(), before_bytes)
            self.assertIsNone(panel.task.future)
        finally:
            panel.close()
            panel.task.executor.shutdown()

    def test_close_during_active_task_waits_restores_scene_and_closes_workspace(self):
        from pymolplugins.collections import plugin

        main_win, _ = self._make_main_window(1280, 760)
        try:
            panel = plugin.collections_panel()
            host = panel.workspace_window
            panel.previous_scene = ([], [0.0] * 18)
            panel.scene.object_name = "collections_preview"

            entered = threading.Event()
            finish = threading.Event()

            def work(control):
                entered.set()
                while not control.cancelled.is_set() and not finish.is_set():
                    time.sleep(0.01)
                control.check()

            panel.task.start(work, lambda _r: None, recover_on_failure=False)
            self.assertTrue(_wait_until(self.app, entered.is_set, timeout=3.0))

            # Closing host while task active should be vetoed and trigger cancellation
            self.assertFalse(host.close())
            self.assertTrue(panel.task.control.cancelled.is_set())
            self.assertTrue(panel.task.close_pending)

            # Once task finishes, panel closes, previous_scene restores, and workspace_window detaches
            self.assertTrue(_wait_until(self.app, lambda: plugin._dialog is None, timeout=3.0))
            self.assertIsNone(panel.previous_scene)
            self.assertIsNone(getattr(panel, "workspace_window", None))
        finally:
            main_win.close()
            main_win.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)
