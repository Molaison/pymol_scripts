"""Qt tests for unified save guards, focus-aware Alt shortcuts, target banner, and tooltips."""

import os
import sys
import types
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _install_pymol_qt_shim():
    """Allow headless PyQt5 tests when full PyMOL is not installed."""
    if "pymol.Qt" in sys.modules:
        return
    try:
        import pymol.Qt  # noqa: F401
        return
    except ImportError:
        pass
    from PyQt5 import QtCore, QtGui, QtWidgets

    QtCore.Signal = QtCore.pyqtSignal
    QtCore.Slot = QtCore.pyqtSlot
    pymol_mod = sys.modules.setdefault("pymol", types.ModuleType("pymol"))
    qt_mod = types.ModuleType("pymol.Qt")
    qt_mod.QtCore = QtCore
    qt_mod.QtGui = QtGui
    qt_mod.QtWidgets = QtWidgets
    gui_mod = types.ModuleType("pymol.gui")
    gui_mod.get_qtwindow = lambda: None
    cmd_mod = types.ModuleType("pymol.cmd")
    pymol_mod.Qt = qt_mod
    pymol_mod.gui = gui_mod
    pymol_mod.cmd = cmd_mod
    sys.modules["pymol.Qt"] = qt_mod
    sys.modules["pymol.gui"] = gui_mod
    sys.modules["pymol.cmd"] = cmd_mod


_install_pymol_qt_shim()

from pymol.Qt import QtCore, QtGui, QtWidgets  # noqa: E402
from pymolplugins.annotation.qt_widgets import AnnotationShortcuts  # noqa: E402
from pymolplugins.annotation.review_controller import ReviewController  # noqa: E402
from pymolplugins.annotation.review_widgets import AnnotationForm  # noqa: E402


def _app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class TargetBannerAndTooltipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def _make_controller(self, *, targets, current="e1", save_on_click=True):
        fields = [
            {"name": "quality", "type": "single", "values": ["Good", "Maybe", "Bad"], "required": True},
            {"name": "notes", "type": "text", "values": [], "required": False},
        ]
        form = AnnotationForm(fields)
        entries = [
            SimpleNamespace(id="e1", display_name="Candidate 1", row_number=1),
            SimpleNamespace(id="e2", display_name="Candidate 2", row_number=2),
            SimpleNamespace(id="e3", display_name="Candidate 3", row_number=3),
        ]
        state = SimpleNamespace(
            entries=entries,
            all_entries=entries,
            row_annotation_store=SimpleNamespace(annotations_for=lambda _eid, refresh=False: {}),
            dataset_generation=1,
            annotation_generation=1,
            cluster_scope={},
            current_entry_id=lambda: current,
        )
        panel = SimpleNamespace(
            _csv_task_kind=None,
            _csv_task_id=None,
            _filter_empty=False,
            _pending_navigation=None,
            _entry_id_to_active_index={"e1": 0, "e2": 1, "e3": 2},
            _entries_by_id={entry.id: entry for entry in entries},
            _dataset_model=SimpleNamespace(set_draft_entries=mock.Mock()),
            save_on_label_click_cb=SimpleNamespace(isChecked=lambda: save_on_click),
            auto_advance_cb=SimpleNamespace(isChecked=lambda: True),
            draft_label=QtWidgets.QLabel(),
            selection_label=QtWidgets.QLabel(),
            comparison=SimpleNamespace(update_selection=mock.Mock()),
        )
        selection = SimpleNamespace(
            revision=1,
            ids=targets,
            select_entry=mock.Mock(),
        )
        controller = SimpleNamespace(
            panel=panel,
            owner=SimpleNamespace(STATE=state),
            form=form,
            form_signature=None,
            form_targets=(),
            draft_store=state.row_annotation_store,
            drafts={},
            selection=selection,
            scores=SimpleNamespace(refresh=mock.Mock()),
            labeled_action=SimpleNamespace(setChecked=mock.Mock(), setEnabled=mock.Mock()),
            install_labeled_review_action=mock.Mock(),
        )
        controller.targets = lambda: selection.ids
        controller.draft_count = lambda: ReviewController.draft_count(controller)
        controller._target_display_name = lambda eid: ReviewController._target_display_name(controller, eid)
        controller._refresh_target_banner = lambda t, c: ReviewController._refresh_target_banner(controller, t, c)
        controller._refresh_actions = lambda t=None: ReviewController._refresh_actions(controller, t)
        controller.refresh = lambda: ReviewController.refresh(controller)
        controller._use_displayed_target = lambda: ReviewController._use_displayed_target(controller)
        form.useDisplayedRequested.connect(controller._use_displayed_target)
        return controller, form, selection

    def test_banner_hidden_during_normal_single_candidate_review(self):
        controller, form, _selection = self._make_controller(targets=("e1",), current="e1", save_on_click=True)
        form.show()
        self.app.processEvents()
        controller.refresh()
        self.assertFalse(form.target_banner.isVisible())
        self.assertIn("Click to save", form.primary_buttons[0].toolTip())
        form.close()

    def test_banner_shown_for_offscreen_candidate_and_use_displayed_restores_selection(self):
        controller, form, selection = self._make_controller(targets=("e3",), current="e1", save_on_click=True)
        form.show()
        self.app.processEvents()
        controller.refresh()
        self.assertTrue(form.target_banner.isVisible())
        self.assertIn("Candidate 3", form.target_label.text())
        self.assertTrue(form.use_displayed_button.isVisible())
        self.assertIn("stage draft", form.primary_buttons[0].toolTip())

        def _select(entry_id):
            selection.ids = (entry_id,)
            selection.revision += 1

        selection.select_entry.side_effect = _select
        form.use_displayed_button.click()
        self.app.processEvents()
        selection.select_entry.assert_called_once_with("e1")
        self.assertFalse(form.target_banner.isVisible())
        self.assertIn("Click to save", form.primary_buttons[0].toolTip())
        form.close()

    def test_banner_shown_for_batch_selection_and_tooltips_reflect_draft_staging(self):
        controller, form, _selection = self._make_controller(targets=("e1", "e2", "e3"), current="e1", save_on_click=True)
        form.show()
        self.app.processEvents()
        controller.refresh()
        self.assertTrue(form.target_banner.isVisible())
        self.assertIn("3 selected candidates", form.target_label.text())
        self.assertIn("stage draft", form.primary_buttons[0].toolTip())
        self.assertEqual(form.save_button.text(), "Save 3 candidates")
        form.close()

    def test_tooltips_reflect_draft_staging_when_save_on_click_unchecked(self):
        controller, form, _selection = self._make_controller(targets=("e1",), current="e1", save_on_click=False)
        form.show()
        self.app.processEvents()
        controller.refresh()
        self.assertFalse(form.target_banner.isVisible())
        self.assertIn("stage draft", form.primary_buttons[0].toolTip())
        form.close()


class AnnotationShortcutsFocusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def _build_panel(self):
        panel = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(panel)
        panel._next = mock.Mock()
        panel._prev = mock.Mock()
        panel._undo = mock.Mock()
        panel._annotate_digit = mock.Mock()
        panel._csv_task_id = None
        panel._pending_navigation = None
        panel.prev_btn = QtWidgets.QPushButton("Prev", panel)
        panel.next_btn = QtWidgets.QPushButton("Next", panel)
        panel.prev_btn.clicked.connect(panel._prev)
        panel.next_btn.clicked.connect(panel._next)
        panel.dataset_table = QtWidgets.QTableView(panel)
        panel.review = SimpleNamespace(
            save=mock.Mock(),
            form=SimpleNamespace(isEnabled=lambda: True, choice_keys={}),
        )
        layout.addWidget(panel.prev_btn)
        layout.addWidget(panel.next_btn)
        layout.addWidget(panel.dataset_table)
        return panel

    def _shortcut(self, shortcuts, text):
        return next(item for item in shortcuts.shortcuts if item.key().toString() == text)

    def test_alt_shortcuts_blocked_in_editors_hidden_panel_modal_popup_and_nonempty_cli(self):
        panel = self._build_panel()
        shortcuts = AnnotationShortcuts(panel)
        fake_state = SimpleNamespace(entries=[SimpleNamespace(id="e1")], cluster_scope={})
        fake_plugin_mod = types.ModuleType("pymolplugins.annotation.plugin")
        fake_plugin_mod.STATE = fake_state

        main_win = QtWidgets.QWidget()
        main_win.pymolwidget = QtWidgets.QWidget(main_win)
        main_win.lineedit = QtWidgets.QLineEdit(main_win)
        main_win._pp_navigation_keys = SimpleNamespace(scene_clicked=True)

        with mock.patch.dict(sys.modules, {"pymolplugins.annotation.plugin": fake_plugin_mod}), \
                mock.patch("pymol.gui.get_qtwindow", return_value=main_win):
            try:
                # 1. Hidden panel blocks Alt+1 and Alt+Right
                panel.hide()
                self.app.processEvents()
                alt_1 = QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_1, QtCore.Qt.AltModifier)
                alt_right = QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_Right, QtCore.Qt.AltModifier)
                self.assertFalse(shortcuts.eventFilter(main_win.pymolwidget, alt_1))
                self.assertFalse(shortcuts.eventFilter(main_win.pymolwidget, alt_right))
                self._shortcut(shortcuts, "Alt+1").activated.emit()
                panel._annotate_digit.assert_not_called()
                panel._next.assert_not_called()

                # 2. Visible panel with focus on non-editor widget allows Alt+1 and Alt+Z
                panel.show()
                panel.prev_btn.setFocus()
                self.app.processEvents()
                self._shortcut(shortcuts, "Alt+1").activated.emit()
                self._shortcut(shortcuts, "Alt+Z").activated.emit()
                panel._annotate_digit.assert_called_once_with(1)
                panel._undo.assert_called_once_with()

                # 3. Text editors, combobox, spinbox, slider block Alt+1 and Alt+Z
                for editor in (
                    QtWidgets.QLineEdit(panel),
                    QtWidgets.QTextEdit(panel),
                    QtWidgets.QPlainTextEdit(panel),
                    QtWidgets.QComboBox(panel),
                    QtWidgets.QSpinBox(panel),
                    QtWidgets.QSlider(panel),
                ):
                    panel.layout().addWidget(editor)
                    editor.show()
                    editor.setFocus()
                    self.app.processEvents()
                    panel._annotate_digit.reset_mock()
                    panel._undo.reset_mock()
                    self._shortcut(shortcuts, "Alt+1").activated.emit()
                    self._shortcut(shortcuts, "Alt+Z").activated.emit()
                    self.assertFalse(shortcuts.eventFilter(editor, alt_1))
                    panel._annotate_digit.assert_not_called()
                    panel._undo.assert_not_called()

                # 4. Modal dialog blocks Alt+1
                panel.prev_btn.setFocus()
                self.app.processEvents()
                panel._annotate_digit.reset_mock()
                modal = QtWidgets.QDialog(panel)
                with mock.patch.object(shortcuts.app, "activeModalWidget", return_value=modal):
                    self._shortcut(shortcuts, "Alt+1").activated.emit()
                    self.assertFalse(shortcuts.eventFilter(panel.prev_btn, alt_1))
                panel._annotate_digit.assert_not_called()

                # 5. Popup menu blocks Alt+Z
                panel._undo.reset_mock()
                popup = QtWidgets.QMenu(panel)
                with mock.patch.object(shortcuts.app, "activePopupWidget", return_value=popup):
                    self._shortcut(shortcuts, "Alt+Z").activated.emit()
                panel._undo.assert_not_called()

                # 6. Non-empty PyMOL CLI lineedit blocks Alt+1 and Alt+Z even if scene_clicked=True
                main_win.show()
                main_win.lineedit.setText("select ligand")
                main_win.lineedit.setFocus()
                self.app.processEvents()
                panel._annotate_digit.reset_mock()
                panel._undo.reset_mock()
                alt_z = QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_Z, QtCore.Qt.AltModifier)
                self.assertFalse(shortcuts.eventFilter(main_win.lineedit, alt_1))
                self.assertFalse(shortcuts.eventFilter(main_win.lineedit, alt_z))
                panel._annotate_digit.assert_not_called()
                panel._undo.assert_not_called()

                # 7. Unmodified Left/Right from 3D viewport still works
                panel._next.reset_mock()
                right = QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_Right, QtCore.Qt.NoModifier)
                self.assertTrue(shortcuts.eventFilter(main_win.pymolwidget, right))
                panel._next.assert_called_once()
            finally:
                shortcuts.set_enabled(False)
                main_win.close()
                panel.close()


if __name__ == "__main__":
    unittest.main()
