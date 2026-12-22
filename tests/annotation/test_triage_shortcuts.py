"""Pure-Python unit tests for candidate card triage controls, auto-advance on Later, and triage shortcuts."""

from __future__ import annotations

import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


class _FakeSignal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args, **kwargs):
        for slot in list(self._slots):
            slot(*args, **kwargs)


class _FakeObject:
    def __init__(self, parent=None):
        self._parent = parent
        self._props = {}
        self._enabled = True
        self._visible = True
        self._tooltip = ""
        self._accessible_name = ""

    def setParent(self, parent):
        self._parent = parent

    def parentWidget(self):
        return self._parent

    def setProperty(self, name, value):
        self._props[name] = value

    def property(self, name):
        return self._props.get(name)

    def setEnabled(self, enabled):
        self._enabled = bool(enabled)

    def isEnabled(self):
        return self._enabled

    def setVisible(self, visible):
        self._visible = bool(visible)

    def isVisible(self):
        return self._visible

    def hide(self):
        self._visible = False

    def show(self):
        self._visible = True

    def setToolTip(self, text):
        self._tooltip = str(text)

    def toolTip(self):
        return self._tooltip

    def setAccessibleName(self, name):
        self._accessible_name = str(name)

    def setFixedSize(self, *_args):
        pass

    def setMaximumWidth(self, *_args):
        pass

    def setCursor(self, *_args):
        pass


class _FakeWidget(_FakeObject):
    def window(self):
        return self

    def isAncestorOf(self, _other):
        return False


class _FakeButton(_FakeWidget):
    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = text
        self._checkable = False
        self._checked = False
        self.clicked = _FakeSignal()

    def text(self):
        return self._text

    def setCheckable(self, checkable):
        self._checkable = bool(checkable)

    def isCheckable(self):
        return self._checkable

    def setChecked(self, checked):
        self._checked = bool(checked)

    def isChecked(self):
        return self._checked

    def setAutoDefault(self, _auto_default):
        pass

    def click(self):
        if not self._enabled:
            return
        if self._checkable:
            self._checked = not self._checked
        self.clicked.emit()


class _FakeAction(_FakeObject):
    def __init__(self, text="", callback=None, parent=None):
        super().__init__(parent)
        self._text = text
        self._checkable = False
        self._checked = False
        self.triggered = _FakeSignal()
        self.toggled = _FakeSignal()
        if callback is not None:
            self.triggered.connect(callback)

    def text(self):
        return self._text

    def setCheckable(self, checkable):
        self._checkable = bool(checkable)

    def setChecked(self, checked):
        self._checked = bool(checked)

    def isChecked(self):
        return self._checked

    def trigger(self):
        if not self._enabled:
            return
        self.triggered.emit()


class _FakeMenu(_FakeObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.actions = []

    def addSection(self, title):
        self.actions.append(("section", title))

    def addSeparator(self):
        self.actions.append(("separator", None))

    def addAction(self, text_or_action, callback=None):
        if isinstance(text_or_action, _FakeAction):
            self.actions.append(("action", text_or_action))
            return text_or_action
        action = _FakeAction(text_or_action, callback, self)
        self.actions.append(("action", action))
        return action


class _FakeFrame(_FakeWidget):
    NoFrame = 0
    StyledPanel = 1
    HLine = 2
    VLine = 3
    Sunken = 4


class _FakeSpinBox(_FakeWidget):
    def setRange(self, *_args):
        pass


class _FakeLineEdit(_FakeWidget):
    pass


class _FakeTextEdit(_FakeWidget):
    pass


class _FakePlainTextEdit(_FakeWidget):
    pass


class _FakeAbstractSpinBox(_FakeWidget):
    pass


class _FakeComboBox(_FakeWidget):
    pass


class _FakeSlider(_FakeWidget):
    pass


class _FakeAbstractItemView(_FakeWidget):
    pass


class _FakeKeySequence:
    Save = "Ctrl+S"
    _KEY_NAMES = {
        1: "Right",
        2: "Left",
        ord("Z"): "Z",
        ord("L"): "L",
        ord("U"): "U",
        **{ord("0") + d: str(d) for d in range(1, 10)},
    }

    def __init__(self, key):
        self._key = key

    def toString(self):
        if isinstance(self._key, str):
            return self._key
        return self._KEY_NAMES.get(self._key, str(self._key))


class _FakeShortcut:
    def __init__(self, key_seq, parent=None):
        self._key_seq = key_seq
        self._parent = parent
        self._enabled = True
        self._context = None
        self.activated = _FakeSignal()

    def key(self):
        return self._key_seq

    def setContext(self, context):
        self._context = context

    def setAutoRepeat(self, _repeat):
        pass

    def setEnabled(self, enabled):
        self._enabled = bool(enabled)


class _FakeApp:
    def __init__(self):
        self._popup = None
        self._modal = None
        self._focus = None
        self._filters = []

    def activePopupWidget(self):
        return self._popup

    def activeModalWidget(self):
        return self._modal

    def focusWidget(self):
        return self._focus

    def installEventFilter(self, flt):
        self._filters.append(flt)

    def removeEventFilter(self, flt):
        if flt in self._filters:
            self._filters.remove(flt)


def _install_fake_pymol_qt():
    fake_app = _FakeApp()
    qt_core = types.ModuleType("QtCore")
    qt_core.QObject = _FakeObject
    qt_core.QAbstractTableModel = _FakeObject
    qt_core.QSortFilterProxyModel = _FakeObject
    qt_core.QRunnable = _FakeObject
    qt_core.QTimer = _FakeObject
    qt_core.QThreadPool = _FakeObject
    qt_core.QSettings = _FakeObject
    qt_core.Signal = lambda *_args, **_kwargs: _FakeSignal()
    qt_core.pyqtSignal = qt_core.Signal
    qt_core.QEvent = SimpleNamespace(KeyPress=1, ShortcutOverride=2)
    qt_core.Qt = SimpleNamespace(
        Key_Right=1,
        Key_Left=2,
        Key_Up=3,
        Key_Down=4,
        Key_PageUp=5,
        Key_PageDown=6,
        Key_Home=7,
        Key_End=8,
        Key_Return=9,
        Key_Enter=10,
        Key_Escape=11,
        Key_Tab=12,
        Key_Space=13,
        Key_Z=ord("Z"),
        Key_L=ord("L"),
        Key_U=ord("U"),
        Key_0=ord("0"),
        Key_Question=ord("?"),
        AltModifier=0x08,
        ShiftModifier=0x02,
        ControlModifier=0x04,
        MetaModifier=0x10,
        NoModifier=0x00,
        ShortcutContext=SimpleNamespace(
            ApplicationShortcut="App",
            WidgetWithChildrenShortcut="WidgetWithChildren",
        ),
        ApplicationShortcut="App",
        WidgetWithChildrenShortcut="WidgetWithChildren",
    )

    qt_gui = types.ModuleType("QtGui")
    qt_gui.QKeySequence = _FakeKeySequence
    qt_gui.QShortcut = _FakeShortcut

    qt_widgets = types.ModuleType("QtWidgets")
    qt_widgets.QWidget = _FakeWidget
    qt_widgets.QPushButton = _FakeButton
    qt_widgets.QToolButton = _FakeButton
    qt_widgets.QAction = _FakeAction
    qt_widgets.QMenu = _FakeMenu
    qt_widgets.QSpinBox = _FakeSpinBox
    qt_widgets.QLineEdit = _FakeLineEdit
    qt_widgets.QTextEdit = _FakeTextEdit
    qt_widgets.QPlainTextEdit = _FakePlainTextEdit
    qt_widgets.QAbstractSpinBox = _FakeAbstractSpinBox
    qt_widgets.QComboBox = _FakeComboBox
    qt_widgets.QSlider = _FakeSlider
    qt_widgets.QAbstractItemView = _FakeAbstractItemView
    qt_widgets.QShortcut = _FakeShortcut
    qt_widgets.QApplication = SimpleNamespace(instance=lambda: fake_app)
    qt_widgets.QDialog = _FakeWidget
    qt_widgets.QLabel = _FakeWidget
    qt_widgets.QCheckBox = _FakeButton
    qt_widgets.QFrame = _FakeFrame
    qt_widgets.QStyledItemDelegate = _FakeObject
    qt_widgets.QTableView = _FakeAbstractItemView
    qt_widgets.QScrollArea = _FakeWidget
    qt_widgets.QHeaderView = _FakeWidget
    qt_widgets.QGroupBox = _FakeWidget
    qt_widgets.QSplitter = _FakeWidget
    qt_widgets.QStackedWidget = _FakeWidget
    qt_widgets.QTabWidget = _FakeWidget
    qt_widgets.QProgressBar = _FakeWidget
    qt_widgets.QTreeWidget = _FakeWidget
    qt_widgets.QListWidget = _FakeWidget
    qt_widgets.QStatusBar = _FakeWidget
    qt_widgets.QTextBrowser = _FakeWidget
    qt_widgets.QAbstractButton = _FakeButton
    qt_widgets.QStyleOptionViewItem = _FakeObject
    qt_widgets.QSizePolicy = SimpleNamespace(Expanding=1, Fixed=2, Minimum=3, Preferred=4)

    pymol_qt = types.ModuleType("pymol.Qt")
    pymol_qt.QtCore = qt_core
    pymol_qt.QtGui = qt_gui
    pymol_qt.QtWidgets = qt_widgets

    pymol_mod = types.ModuleType("pymol")
    pymol_mod.cmd = SimpleNamespace(extend=lambda *a, **kw: None)
    pymol_mod.Qt = pymol_qt
    pymol_gui = types.ModuleType("pymol.gui")
    pymol_gui.get_qtwindow = lambda: None
    pymol_mod.gui = pymol_gui

    modules = [
        ("pymol", pymol_mod),
        ("pymol.Qt", pymol_qt),
        ("pymol.gui", pymol_gui),
    ]
    try:
        import numpy  # noqa: F401
    except ImportError:
        fake_np = types.ModuleType("numpy")
        fake_np.ndarray = object
        modules.append(("numpy", fake_np))

    saved = {}
    for name, mod in modules:
        saved[name] = sys.modules.get(name)
        sys.modules[name] = mod
    return fake_app, saved


def _restore_modules(saved, loaded_prefixes):
    for name in list(sys.modules):
        if any(name == prefix or name.startswith(prefix + ".") for prefix in loaded_prefixes):
            sys.modules.pop(name, None)
    for name, mod in saved.items():
        if mod is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = mod


class TriageShortcutsTests(unittest.TestCase):
    def setUp(self):
        self.fake_app, self._saved = _install_fake_pymol_qt()
        self._cleanup_prefixes = (
            "pymolplugins.annotation.qt_widgets",
            "pymolplugins.annotation.panel_layout",
            "pymolplugins.annotation.plugin",
            "pymolplugins.navigation.qt_keys",
            "pymolplugins.ui.ux_widgets",
        )
        for name in list(sys.modules):
            if any(name == p or name.startswith(p + ".") for p in self._cleanup_prefixes):
                sys.modules.pop(name, None)

    def tearDown(self):
        _restore_modules(self._saved, self._cleanup_prefixes)

    def test_navigation_exposes_triage_buttons_and_shortcut_cues(self):
        panel_layout = importlib.import_module("pymolplugins.annotation.panel_layout")
        plugin = importlib.import_module("pymolplugins.annotation.plugin")
        plugin.STATE = plugin.AnnotatorState()

        added = []
        layout = SimpleNamespace(
            addWidget=lambda w: added.append(w),
            addStretch=lambda: added.append("stretch"),
        )
        more_menu = _FakeMenu()
        table_menu = _FakeMenu()
        panel = SimpleNamespace(
            _prev=mock.Mock(),
            _next=mock.Mock(),
            _reload=mock.Mock(),
            _goto=mock.Mock(),
            _undo=mock.Mock(),
            _next_unannotated=mock.Mock(),
            _next_marked_for_later=mock.Mock(),
            _mark_current_for_later=mock.Mock(),
            _clear_current_review_status=mock.Mock(),
            _toggle_current_review_status=mock.Mock(),
            _choose_position=mock.Mock(),
            _edit_review_steps=mock.Mock(),
            _show_shortcut_cheatsheet=mock.Mock(),
            _display_source_columns=mock.Mock(),
            _schedule_state_save=mock.Mock(),
            _jump_to_candidate_position=mock.Mock(),
            more_button=SimpleNamespace(menu=lambda: more_menu),
            table_options_button=SimpleNamespace(menu=lambda: table_menu),
            details_cb=SimpleNamespace(setChecked=mock.Mock()),
            export_action=_FakeAction("Export"),
            review=SimpleNamespace(scores=SimpleNamespace(configure=mock.Mock())),
        )
        fake_jump_badge = _FakeWidget()
        fake_jump_badge.jumpRequested = _FakeSignal()

        with mock.patch.object(panel_layout, "set_tool_icon"), \
                mock.patch.object(panel_layout, "InlineJumpBadge", return_value=fake_jump_badge):
            panel_layout._navigation(panel, layout)

        # Inline visible controls on candidate card
        for widget in (panel.next_unann_btn, panel.mark_later_btn, panel.undo_btn, panel.prev_btn, panel.next_btn):
            self.assertIn(widget, added)
            self.assertTrue(widget.isVisible())
        self.assertIs(panel.later_btn, panel.mark_later_btn)
        self.assertTrue(panel.later_btn.isCheckable())

        # Tools menu shortcut hints
        self.assertEqual(panel.undo_action.text(), "Undo last save (Alt+Z)")
        self.assertEqual(panel.next_unann_action.text(), "Next unreviewed (Alt+U)")
        self.assertEqual(panel.next_later_action.text(), "Next marked for later (Alt+Shift+L)")
        self.assertEqual(panel.mark_later_action.text(), "Mark current for later (Alt+L)")
        self.assertEqual(panel.clear_later_action.text(), "Clear later mark (Alt+L)")

        # Button tooltips include shortcut cues
        self.assertIn("Alt+Z", panel.undo_btn.toolTip())
        self.assertIn("Alt+U", panel.next_unann_btn.toolTip())
        self.assertIn("Alt+L", panel.mark_later_btn.toolTip())

    def test_mark_current_for_later_auto_advances_without_modifying_quality_labels(self):
        plugin = importlib.import_module("pymolplugins.annotation.plugin")
        from pymolplugins.annotation.annotation_store import AnnotationStore

        with tempfile.TemporaryDirectory() as tmpdir:
            store = AnnotationStore(Path(tmpdir) / "annotations.jsonl")
            store.set("e1", "quality", "Good")
            entries = [
                SimpleNamespace(id="e1", display_name="s1.pdb"),
                SimpleNamespace(id="e2", display_name="s2.pdb"),
            ]
            plugin.STATE = plugin.AnnotatorState(
                source_mode="csv",
                files=["s1.pdb", "s2.pdb"],
                entries=entries,
                index=0,
            )
            plugin.STATE.row_annotation_store = store

            panel = SimpleNamespace(
                status_label=SimpleNamespace(clear=mock.Mock(), set_transient=mock.Mock()),
                auto_advance_cb=SimpleNamespace(isChecked=lambda: True),
                _refresh_status=mock.Mock(),
                _next=mock.Mock(),
                _show_error=mock.Mock(),
            )

            # Auto-advance enabled and next candidate exists -> advances
            plugin.StructureAnnotatorPanel._mark_current_for_later(panel)
            panel._next.assert_called_once_with()
            self.assertEqual(store.annotations_for("e1").get("quality"), "Good")
            self.assertEqual(
                store.annotations_for("e1").get(plugin.REVIEW_STATUS_LABEL),
                plugin.REVIEW_STATUS_LATER,
            )

            # Clear later mark stays on current candidate
            panel._next.reset_mock()
            plugin.StructureAnnotatorPanel._clear_current_review_status(panel)
            panel._next.assert_not_called()
            self.assertEqual(store.annotations_for("e1").get("quality"), "Good")
            self.assertNotIn(plugin.REVIEW_STATUS_LABEL, store.annotations_for("e1"))

            # Auto-advance disabled -> stays on current candidate
            panel.auto_advance_cb = SimpleNamespace(isChecked=lambda: False)
            panel._next.reset_mock()
            plugin.StructureAnnotatorPanel._mark_current_for_later(panel)
            panel._next.assert_not_called()

            # Last candidate with auto-advance enabled -> does not wrap around
            plugin.STATE.index = 1
            panel.auto_advance_cb = SimpleNamespace(isChecked=lambda: True)
            panel._next.reset_mock()
            plugin.StructureAnnotatorPanel._mark_current_for_later(panel)
            panel._next.assert_not_called()
            self.assertEqual(
                store.annotations_for("e2").get(plugin.REVIEW_STATUS_LABEL),
                plugin.REVIEW_STATUS_LATER,
            )

    def test_refresh_candidate_controls_syncs_later_and_tooltips(self):
        plugin = importlib.import_module("pymolplugins.annotation.plugin")
        entries = [SimpleNamespace(id="e1", display_name="s1.pdb")]
        plugin.STATE = plugin.AnnotatorState(
            source_mode="csv",
            files=["s1.pdb"],
            entries=entries,
            index=0,
        )
        plugin.STATE.row_annotation_store = SimpleNamespace()

        panel = SimpleNamespace(
            _csv_task_id=None,
            _pending_navigation=None,
            _batch_is_busy=lambda: False,
            _filter_empty=False,
            _table_mode="active",
            position_label=_FakeButton(),
            position_jump_badge=_FakeWidget(),
            next_unann_action=_FakeAction("Next unreviewed (Alt+U)"),
            next_unann_btn=_FakeButton("Next unreviewed"),
            undo_action=_FakeAction("Undo last save (Alt+Z)"),
            undo_btn=_FakeButton("Undo"),
            mark_later_action=_FakeAction("Mark current for later (Alt+L)"),
            clear_later_action=_FakeAction("Clear later mark (Alt+L)"),
            next_later_action=_FakeAction("Next marked for later (Alt+Shift+L)"),
            mark_later_btn=_FakeButton("Mark for later"),
            review_status_label=_FakeWidget(),
        )
        panel.mark_later_btn.setCheckable(True)

        # Not marked for later, no undo history
        plugin.StructureAnnotatorPanel._refresh_candidate_controls(panel, frozenset())
        self.assertFalse(panel.mark_later_btn.isChecked())
        self.assertTrue(panel.mark_later_btn.isEnabled())
        self.assertIn("Alt+L", panel.mark_later_btn.toolTip())
        self.assertFalse(panel.undo_btn.isEnabled())
        self.assertIn("Alt+Z", panel.undo_btn.toolTip())
        self.assertFalse(panel.next_later_action.isEnabled())

        # Marked for later, with undo history
        plugin.STATE.undo_history.append({"seq": 1})
        plugin.StructureAnnotatorPanel._refresh_candidate_controls(panel, frozenset({"e1"}))
        self.assertTrue(panel.mark_later_btn.isChecked())
        self.assertTrue(panel.mark_later_btn.isEnabled())
        self.assertIn("Alt+L", panel.mark_later_btn.toolTip())
        self.assertTrue(panel.undo_btn.isEnabled())
        self.assertEqual(panel.undo_btn.toolTip(), "Undo last save (Alt+Z)")
        self.assertTrue(panel.next_later_action.isEnabled())

    def test_annotation_shortcuts_bind_triage_keys_and_respect_editor_focus(self):
        fake_nav = types.ModuleType("pymolplugins.navigation.qt_keys")
        fake_nav.install_qt_navigation_keys = lambda: None
        fake_nav.scene_key_target = lambda *_a: False
        sys.modules["pymolplugins.navigation.qt_keys"] = fake_nav

        qt_widgets = importlib.import_module("pymolplugins.annotation.qt_widgets")
        Qt = sys.modules["pymol.Qt"].QtCore.Qt

        panel = _FakeWidget()
        panel._next = mock.Mock()
        panel._prev = mock.Mock()
        panel._undo = mock.Mock()
        panel._annotate_digit = mock.Mock()
        panel._toggle_later = mock.Mock()
        panel._next_unannotated = mock.Mock()
        panel._next_marked_for_later = mock.Mock()
        panel.prev_btn = _FakeButton("Prev", panel)
        panel.next_btn = _FakeButton("Next", panel)
        panel.mark_later_btn = _FakeButton("Mark for later", panel)
        panel.next_unann_btn = _FakeButton("Next unreviewed", panel)
        panel.next_later_action = _FakeAction("Next marked for later", panel._next_marked_for_later, panel)
        panel.prev_btn.clicked.connect(panel._prev)
        panel.next_btn.clicked.connect(panel._next)
        panel.mark_later_btn.clicked.connect(panel._toggle_later)
        panel.next_unann_btn.clicked.connect(panel._next_unannotated)
        panel.review = SimpleNamespace(save=mock.Mock(), form=None)

        shortcuts = qt_widgets.AnnotationShortcuts(panel)
        by_key = {sc.key().toString(): sc for sc in shortcuts.shortcuts}

        for expected in ("Alt+L", "Alt+U", "Alt+Shift+L", "Alt+Z"):
            self.assertIn(expected, by_key)

        # Outside text input -> triggers cleanly
        self.fake_app._focus = panel.next_btn
        by_key["Alt+L"].activated.emit()
        by_key["Alt+U"].activated.emit()
        by_key["Alt+Shift+L"].activated.emit()
        by_key["Alt+Z"].activated.emit()
        panel._toggle_later.assert_called_once()
        panel._next_unannotated.assert_called_once()
        panel._next_marked_for_later.assert_called_once()
        panel._undo.assert_called_once()

        # Inside text input (+ Add note / QPlainTextEdit or QLineEdit) -> blocked
        for editor in (_FakeLineEdit(panel), _FakePlainTextEdit(panel)):
            self.fake_app._focus = editor
            for fn in (panel._toggle_later, panel._next_unannotated, panel._next_marked_for_later, panel._undo):
                fn.reset_mock()
            by_key["Alt+L"].activated.emit()
            by_key["Alt+U"].activated.emit()
            by_key["Alt+Shift+L"].activated.emit()
            by_key["Alt+Z"].activated.emit()
            panel._toggle_later.assert_not_called()
            panel._next_unannotated.assert_not_called()
            panel._next_marked_for_later.assert_not_called()
            panel._undo.assert_not_called()

        # _review_action routes Alt+L, Alt+U, Alt+Shift+L for eventFilter
        ev_alt_l = SimpleNamespace(key=lambda: Qt.Key_L, modifiers=lambda: Qt.AltModifier)
        ev_alt_u = SimpleNamespace(key=lambda: Qt.Key_U, modifiers=lambda: Qt.AltModifier)
        ev_alt_shift_l = SimpleNamespace(
            key=lambda: Qt.Key_L, modifiers=lambda: Qt.AltModifier | Qt.ShiftModifier
        )
        self.assertEqual(shortcuts._review_action(ev_alt_l), panel.mark_later_btn.click)
        self.assertEqual(shortcuts._review_action(ev_alt_u), panel.next_unann_btn.click)
        self.assertEqual(shortcuts._review_action(ev_alt_shift_l), panel.next_later_action.trigger)


if __name__ == "__main__":
    unittest.main()
