"""Unit tests for CompareStructuresDialog lifecycle, inline status, styling, and cancel."""

from __future__ import annotations

import importlib
import inspect
import sys
import types
import unittest
from unittest import mock


class _Signal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in list(self._slots):
            try:
                sig = inspect.signature(slot)
                params = [
                    p for p in sig.parameters.values()
                    if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                ]
                has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
                call_args = args if has_varargs else args[: len(params)]
            except (TypeError, ValueError):
                call_args = args
            slot(*call_args)


class _FakeWidget:
    def __init__(self, parent=None):
        self._parent = parent
        self._visible = True
        self._enabled = True
        self._properties = {}
        self._tooltip = ""
        self._accessible_name = ""
        self._size_policy = _FakeSizePolicy()
        self.destroyed = _Signal()

    def setProperty(self, name, value):
        self._properties[name] = value

    def property(self, name):
        return self._properties.get(name)

    def setVisible(self, visible):
        self._visible = bool(visible)

    def isVisible(self):
        return self._visible

    def show(self):
        self._visible = True

    def hide(self):
        self._visible = False

    def setEnabled(self, enabled):
        self._enabled = bool(enabled)

    def isEnabled(self):
        return self._enabled

    def setToolTip(self, text):
        self._tooltip = text

    def toolTip(self):
        return self._tooltip

    def setAccessibleName(self, name):
        self._accessible_name = name

    def setMinimumHeight(self, _h):
        pass

    def sizePolicy(self):
        return self._size_policy

    def setSizePolicy(self, policy):
        self._size_policy = policy

    def setObjectName(self, _name):
        pass

    def setStyleSheet(self, _sheet):
        pass

    def findChildren(self, _cls):
        return []

    def installEventFilter(self, _filt):
        pass


class _FakeSizePolicy:
    def setRetainSizeWhenHidden(self, _retain):
        pass


class _FakeLayout:
    def __init__(self, _parent=None):
        self.items = []

    def setContentsMargins(self, *_args):
        pass

    def addWidget(self, widget, *_args):
        self.items.append(widget)

    def addLayout(self, layout, *_args):
        self.items.append(layout)

    def addRow(self, label, widget=None):
        self.items.append((label, widget))

    def addStretch(self, *_args):
        pass


class _FakeLabel(_FakeWidget):
    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = text

    def setText(self, text):
        self._text = text

    def text(self):
        return self._text

    def setTextFormat(self, _fmt):
        pass

    def setWordWrap(self, _wrap):
        pass


class _FakeButton(_FakeWidget):
    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = text
        self.clicked = _Signal()
        self.toggled = _Signal()

    def setText(self, text):
        self._text = text

    def text(self):
        return self._text

    def setCheckable(self, _flag):
        pass

    def setArrowType(self, _arrow):
        pass

    def setToolButtonStyle(self, _style):
        pass

    def click(self):
        if self._enabled:
            self.clicked.emit()


class _FakeLineEdit(_FakeWidget):
    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = text
        self.textChanged = _Signal()

    def setPlaceholderText(self, _text):
        pass

    def setText(self, text):
        self._text = text
        self.textChanged.emit(text)

    def text(self):
        return self._text


class _FakeComboBox(_FakeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []
        self._index = -1
        self._blocked = False
        self.currentIndexChanged = _Signal()

    def blockSignals(self, blocked):
        self._blocked = bool(blocked)

    def clear(self):
        self._items.clear()
        self._index = -1

    def addItem(self, text, data=None):
        self._items.append((text, data))
        if self._index < 0:
            self._index = 0

    def addItems(self, texts):
        for text in texts:
            self.addItem(text, None)

    def count(self):
        return len(self._items)

    def currentIndex(self):
        return self._index

    def setCurrentIndex(self, idx):
        if not self._items:
            self._index = -1
            return
        self._index = max(0, min(idx, len(self._items) - 1))
        if not self._blocked:
            self.currentIndexChanged.emit(self._index)

    def currentText(self):
        if 0 <= self._index < len(self._items):
            return self._items[self._index][0]
        return ""

    def currentData(self):
        if 0 <= self._index < len(self._items):
            return self._items[self._index][1]
        return None

    def findText(self, text):
        for idx, (label, _data) in enumerate(self._items):
            if label == text:
                return idx
        return -1

    def findData(self, value):
        for idx, (_label, data) in enumerate(self._items):
            if data == value:
                return idx
        return -1


class _FakeListItem:
    def __init__(self, text, parent=None):
        self._text = text
        self._parent = parent
        self._check_state = 0
        self._data = {}
        self._icon = None
        self._tooltip = ""
        if parent is not None:
            parent._items.append(self)

    def text(self):
        return self._text

    def setText(self, text):
        self._text = text

    def setData(self, role, value):
        self._data[role] = value

    def data(self, role):
        return self._data.get(role)

    def checkState(self):
        return self._check_state

    def setCheckState(self, state):
        self._check_state = state
        if self._parent is not None and not self._parent._blocked:
            self._parent.itemChanged.emit(self)

    def setIcon(self, icon):
        self._icon = icon

    def icon(self):
        return self._icon

    def setToolTip(self, tip):
        self._tooltip = tip

    def toolTip(self):
        return self._tooltip


class _FakeListWidget(_FakeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []
        self._blocked = False
        self.itemChanged = _Signal()

    def blockSignals(self, blocked):
        self._blocked = bool(blocked)

    def clear(self):
        self._items.clear()

    def count(self):
        return len(self._items)

    def item(self, idx):
        return self._items[idx]


class _FakeDialog(_FakeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._title = ""
        self._attributes = set()
        self._size = (0, 0)
        self.finished = _Signal()
        self.raised = False
        self.activated = False

    def setWindowTitle(self, title):
        self._title = title

    def windowTitle(self):
        return self._title

    def setAttribute(self, attr, on=True):
        if on:
            self._attributes.add(attr)
        else:
            self._attributes.discard(attr)

    def testAttribute(self, attr):
        return attr in self._attributes

    def resize(self, w, h):
        self._size = (w, h)

    def raise_(self):
        self.raised = True

    def activateWindow(self):
        self.activated = True


class _FakeTimer:
    def __init__(self, _parent=None):
        self.timeout = _Signal()
        self._active = False
        self._interval = 0
        self._single_shot = False

    def setSingleShot(self, flag):
        self._single_shot = bool(flag)

    def setInterval(self, ms):
        self._interval = ms

    def interval(self):
        return self._interval

    def start(self, ms=None):
        if ms is not None:
            self._interval = ms
        self._active = True

    def stop(self):
        self._active = False

    def isActive(self):
        return self._active


class _FakeApplication:
    _instance = None

    def __init__(self):
        self.aboutToQuit = _Signal()

    @classmethod
    def instance(cls):
        return cls._instance


class _FakePixmap:
    def __init__(self, w, h):
        self.size = (w, h)
        self.color = None

    def fill(self, color):
        self.color = color


class _FakeIcon:
    def __init__(self, pixmap=None):
        self.pixmap = pixmap

    def isNull(self):
        return self.pixmap is None


class _FakeCloseEvent:
    def __init__(self):
        self.ignored = False
        self.accepted = False

    def ignore(self):
        self.ignored = True

    def accept(self):
        self.accepted = True


class _FakeCmd:
    """Minimal in-memory PyMOL cmd fake for CompareStructuresDialog tests."""

    def __init__(self, objects, chains=None, failing_align=None):
        self.objects = {name: {"enabled": True, "state": 1, "atoms": 12} for name in objects}
        self.chains = dict(chains or {})
        self.failing_align = dict(failing_align or {})
        self.settings = {}
        self.colors = {}
        self.zooms = []
        self.deleted = []

    def get_names(self, mode="all", enabled_only=0):
        if mode == "selections":
            return []
        names = list(self.objects.keys())
        if enabled_only:
            names = [n for n in names if self.objects[n]["enabled"]]
        return names

    def get_type(self, name):
        return "object:molecule" if name in self.objects else ""

    def get_object_state(self, name):
        return self.objects[name]["state"]

    def get_chains(self, sel):
        name = sel.lstrip("%")
        return list(self.chains.get(name, ["A"]))

    def count_atoms(self, sel):
        name = sel.split()[0].lstrip("%")
        return self.objects.get(name, {}).get("atoms", 0)

    def create(self, name, source_sel, **_kwargs):
        source = source_sel.lstrip("%")
        self.objects[name] = dict(self.objects[source])

    def delete(self, name):
        self.deleted.append(name)
        self.objects.pop(name, None)

    def enable(self, name):
        if name in self.objects:
            self.objects[name]["enabled"] = True

    def disable(self, name):
        if name in self.objects:
            self.objects[name]["enabled"] = False

    def get_vis(self):
        return {name: [1 if info["enabled"] else 0] for name, info in self.objects.items()}

    def hide(self, *_args):
        pass

    def show(self, *_args):
        pass

    def color(self, color_name, obj_name):
        self.colors[obj_name] = color_name

    def set(self, setting, value, obj_name="", **_kwargs):
        self.settings[(obj_name, setting)] = value

    def get(self, setting, *_args, **_kwargs):
        return self.settings.get(("", setting), 0)

    def get_color_tuple(self, _color):
        return (0.2, 0.5, 0.8)

    def zoom(self, sel, *_args, **_kwargs):
        self.zooms.append(sel)

    def get_coords(self, _sel, state=1):
        return [(0.0, 0.0, 0.0)]

    def matrix_reset(self, *_args, **_kwargs):
        pass

    def load_coords(self, *_args, **_kwargs):
        pass


def _build_fake_pymol_modules(fake_cmd):
    qt_core = types.SimpleNamespace(
        Qt=types.SimpleNamespace(
            WA_DeleteOnClose=55,
            Checked=2,
            Unchecked=0,
            UserRole=256,
            RightArrow=4,
            DownArrow=2,
            ToolButtonTextBesideIcon=2,
            AlignLeft=1,
            PlainText=0,
        ),
        QTimer=_FakeTimer,
        QObject=object,
    )
    qt_gui = types.SimpleNamespace(
        QIcon=_FakeIcon,
        QPixmap=_FakePixmap,
        QColor=types.SimpleNamespace(fromRgbF=lambda *rgb: rgb),
    )
    qt_widgets = types.SimpleNamespace(
        QApplication=_FakeApplication,
        QDialog=_FakeDialog,
        QWidget=_FakeWidget,
        QGroupBox=lambda title, parent=None: _FakeWidget(parent),
        QVBoxLayout=_FakeLayout,
        QHBoxLayout=_FakeLayout,
        QFormLayout=_FakeLayout,
        QLabel=_FakeLabel,
        QPushButton=_FakeButton,
        QToolButton=_FakeButton,
        QListWidget=_FakeListWidget,
        QListWidgetItem=_FakeListItem,
        QComboBox=_FakeComboBox,
        QLineEdit=_FakeLineEdit,
    )
    pymol_mod = types.ModuleType("pymol")
    pymol_mod.cmd = fake_cmd
    qt_mod = types.ModuleType("pymol.Qt")
    qt_mod.QtCore = qt_core
    qt_mod.QtGui = qt_gui
    qt_mod.QtWidgets = qt_widgets
    gui_mod = types.ModuleType("pymol.gui")
    gui_mod.get_qtwindow = lambda: None
    return {"pymol": pymol_mod, "pymol.Qt": qt_mod, "pymol.gui": gui_mod}


class _FakeComparisonAlignment:
    """Deterministic fake for ComparisonAlignmentSpec in unit tests."""

    def __init__(self, reference, method, mobile_filter, target_filter):
        self.reference = reference
        self.method = method
        self.mobile_filter = mobile_filter
        self.target_filter = target_filter

    def apply(self, overlay, *, api=None):
        if api is not None and overlay.label in api.failing_align:
            raise ValueError(api.failing_align[overlay.label])
        return 0.42


class CompareStructuresDialogTests(unittest.TestCase):
    def setUp(self):
        self.fake_cmd = _FakeCmd(
            ["ref", "mob_ok", "mob_bad"],
            chains={"ref": ["A"], "mob_ok": ["A"], "mob_bad": ["B"]},
            failing_align={"mob_bad": "Each selection needs at least three atoms."},
        )
        _FakeApplication._instance = _FakeApplication()
        self._saved_modules = {}
        fake_pymol = _build_fake_pymol_modules(self.fake_cmd)

        # Stub numpy-dependent or Qt-dependent sibling imports cleanly so tests run without numpy/PyQt.
        alignment_stub = types.ModuleType("pymolplugins.alignment")
        alignment_stub.COMPARISON_METHODS = (("Align", "align"), ("Super", "super"))
        alignment_stub.OVERLAY_COLORS = ("marine", "orange", "forest", "violet")
        alignment_stub.ComparisonAlignmentSpec = _FakeComparisonAlignment

        class _Overlay:
            def __init__(self, label, color, name=""):
                self.label = label
                self.color = color
                self.name = name

        alignment_stub.ComparisonOverlay = _Overlay
        alignment_stub.bake_object_pose = lambda api, name: None

        def _real_style_comparison_overlay(api, name, color, is_reference=False):
            api.hide("everything", name)
            api.show("cartoon", f"%{name} and polymer")
            api.show("sticks", f"%{name} and not polymer and not solvent")
            api.color(color, name)
            api.set("cartoon_transparency", 0.0 if is_reference else 0.45, name)

        alignment_stub.style_comparison_overlay = _real_style_comparison_overlay

        compare_scene_stub = types.ModuleType("pymolplugins.ui.compare_scene")

        class _FakeCompareScene:
            def __init__(self, parent, changed, leave):
                self.changed = changed
                self.leave = leave
                self.active = False
                self.timer = _FakeTimer(parent)
                self._scan = None

            def start(self):
                self.active = True
                self.timer.start(250)

            def stop(self):
                self.active = False
                self.timer.stop()

        compare_scene_stub.CompareScene = _FakeCompareScene

        interactions_stub = types.ModuleType("pymolplugins.ui.interactions")
        interactions_stub.install_wheel_guard = lambda _widget: None

        panel_style_stub = types.ModuleType("pymolplugins.ui.panel_style")
        panel_style_stub.apply_style = lambda _widget, _name: None

        presets_stub = types.ModuleType("pymolplugins.presentation.presets")
        presets_stub.loaded_molecules = lambda api: [
            name for name in api.get_names("objects") if api.get_type(name) == "object:molecule"
        ]

        scene_stub = types.ModuleType("pymolplugins.scene")
        scene_stub.molecule_identity = lambda api, name: (name, api.objects[name]["atoms"])

        ui_pkg = types.ModuleType("pymolplugins.ui")
        ui_pkg.__path__ = []
        pres_pkg = types.ModuleType("pymolplugins.presentation")
        pres_pkg.__path__ = []

        stubs = {
            **fake_pymol,
            "pymolplugins.alignment": alignment_stub,
            "pymolplugins.ui": ui_pkg,
            "pymolplugins.ui.compare_scene": compare_scene_stub,
            "pymolplugins.ui.interactions": interactions_stub,
            "pymolplugins.ui.panel_style": panel_style_stub,
            "pymolplugins.presentation": pres_pkg,
            "pymolplugins.presentation.presets": presets_stub,
            "pymolplugins.scene": scene_stub,
        }
        for name, mod in stubs.items():
            self._saved_modules[name] = sys.modules.get(name)
            sys.modules[name] = mod

        # Force fresh import of compare_structures against stubs
        self._saved_cs = sys.modules.pop("pymolplugins.host.compare_structures", None)
        self.cs = importlib.import_module("pymolplugins.host.compare_structures")

    def tearDown(self):
        sys.modules.pop("pymolplugins.host.compare_structures", None)
        if self._saved_cs is not None:
            sys.modules["pymolplugins.host.compare_structures"] = self._saved_cs
        for name, prev in self._saved_modules.items():
            if prev is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = prev
        _FakeApplication._instance = None

    def _check_all(self, dialog):
        for i in range(dialog.objects.count()):
            dialog.objects.item(i).setCheckState(self.cs.QtCore.Qt.Checked)

    def _run_pending_to_completion(self, dialog):
        guard = 0
        while dialog._pending_comparison is not None:
            dialog._advance_comparison()
            guard += 1
            self.assertLess(guard, 20)

    def test_non_destructive_hide_reopen_and_about_to_quit_cleanup(self):
        dialog = self.cs.show_compare()
        self.assertEqual(dialog.windowTitle(), "Compare structures · Default mode")
        self.assertFalse(dialog.testAttribute(self.cs.QtCore.Qt.WA_DeleteOnClose))

        self._check_all(dialog)
        dialog.reference.setCurrentIndex(dialog.reference.findText("ref"))
        dialog.method.setCurrentIndex(1)  # Super
        dialog.mobile_range.residues.setText("10-50")
        dialog.reference_range.residues.setText("12-52")

        dialog.apply(True)
        self._run_pending_to_completion(dialog)

        self.assertEqual(dialog.windowTitle(), "Compare structures · Compare mode")
        active_overlays = {ov.name for ov in dialog.overlays.values()}
        self.assertEqual(len(active_overlays), 2)  # ref + mob_ok (mob_bad skipped)

        # Titlebar close button (closeEvent) hides without deleting overlays or releasing _dialog
        ev = _FakeCloseEvent()
        dialog.closeEvent(ev)
        self.assertTrue(ev.ignored)
        self.assertFalse(dialog.isVisible())
        self.assertIs(self.cs._dialog, dialog)
        for ov_name in active_overlays:
            self.assertIn(ov_name, self.fake_cmd.objects)

        # Esc (reject) hides without deleting overlays or releasing _dialog
        dialog.show()
        dialog.reject()
        self.assertFalse(dialog.isVisible())
        self.assertIs(self.cs._dialog, dialog)
        for ov_name in active_overlays:
            self.assertIn(ov_name, self.fake_cmd.objects)

        # Reopening restores exact instance, selections, inputs, and inline decorations
        reopened = self.cs.show_compare()
        self.assertIs(reopened, dialog)
        self.assertTrue(reopened.isVisible())
        self.assertTrue(reopened.raised)
        self.assertTrue(reopened.activated)
        self.assertEqual(reopened.selected(), ["ref", "mob_ok", "mob_bad"])
        self.assertEqual(reopened.reference.currentText(), "ref")
        self.assertEqual(reopened.method.currentData(), "super")
        self.assertEqual(reopened.mobile_range.residues.text(), "10-50")
        self.assertEqual(reopened.reference_range.residues.text(), "12-52")
        self.assertEqual(reopened.objects.item(0).text(), "ref · Ref")

        # Application quit cleans up overlays cleanly
        _FakeApplication.instance().aboutToQuit.emit()
        self.assertEqual(dialog.overlays, {})
        self.assertEqual(dialog.windowTitle(), "Compare structures · Default mode")
        for ov_name in active_overlays:
            self.assertNotIn(ov_name, self.fake_cmd.objects)

    def test_inline_row_status_user_role_and_reference_transparency(self):
        dialog = self.cs.show_compare()
        self._check_all(dialog)
        dialog.reference.setCurrentIndex(dialog.reference.findText("ref"))

        dialog.apply(True)
        self._run_pending_to_completion(dialog)

        self.assertEqual(dialog.windowTitle(), "Compare structures · Compare mode")
        row_texts = {
            dialog._item_name(dialog.objects.item(i)): dialog.objects.item(i).text()
            for i in range(dialog.objects.count())
        }
        self.assertEqual(row_texts["ref"], "ref · Ref")
        self.assertEqual(row_texts["mob_ok"], "mob_ok · 0.420 Å")
        self.assertEqual(row_texts["mob_bad"], "mob_bad · Skipped: Each selection needs at least three atoms.")

        # UserRole preserves raw object names for selected() and refresh_objects()
        self.assertEqual(dialog.selected(), ["ref", "mob_ok", "mob_bad"])
        self.assertFalse(dialog.pending_settings.isVisible())

        # Status text includes summary count and failure detail inline (no tooltip required)
        self.assertIn("Aligned 1 to ref", dialog.status.text())
        self.assertIn("1 skipped", dialog.status.text())
        self.assertIn("mob_bad: Each selection needs at least three atoms.", dialog.status.text())

        # Reference overlay is opaque (0.0), mobile overlay is translucent (0.45)
        ref_ov = dialog.overlays["ref"].name
        mob_ov = dialog.overlays["mob_ok"].name
        self.assertEqual(self.fake_cmd.settings[(ref_ov, "cartoon_transparency")], 0.0)
        self.assertEqual(self.fake_cmd.settings[(mob_ov, "cartoon_transparency")], 0.45)

        # Explicit Return to Default mode clears overlays and restores raw row labels
        dialog.clear_button.click()
        self.assertEqual(dialog.windowTitle(), "Compare structures · Default mode")
        self.assertEqual(dialog.overlays, {})
        self.assertFalse(dialog.clear_button.isEnabled())
        self.assertEqual(dialog.objects.item(0).text(), "ref")
        self.assertTrue(dialog.objects.item(0).icon().isNull())
        self.assertTrue(self.fake_cmd.objects["ref"]["enabled"])
        self.assertTrue(self.fake_cmd.objects["mob_ok"]["enabled"])

    def test_non_destructive_cancel_keeps_prior_overlays(self):
        dialog = self.cs.show_compare()
        self._check_all(dialog)
        dialog.reference.setCurrentIndex(dialog.reference.findText("ref"))

        # Idle: cancel button hidden & disabled
        self.assertFalse(dialog.cancel_button.isVisible())
        self.assertFalse(dialog.cancel_button.isEnabled())

        # Complete initial comparison
        dialog.apply(True)
        self._run_pending_to_completion(dialog)
        prior_overlays = {src: ov.name for src, ov in dialog.overlays.items()}

        # Start a second comparison while Compare mode is active
        dialog.apply(True)
        self.assertIsNotNone(dialog._pending_comparison)
        self.assertTrue(dialog.cancel_button.isVisible())
        self.assertTrue(dialog.cancel_button.isEnabled())
        self.assertFalse(dialog.clear_button.isEnabled())
        self.assertFalse(dialog.align_button.isEnabled())

        # Advance one slice, then click Cancel alignment
        with mock.patch.object(self.cs, "_COMPARISON_SLICE_SECONDS", -1.0):
            dialog._advance_comparison()
        self.assertIsNotNone(dialog._pending_comparison)
        dialog.cancel_button.click()

        self.assertIsNone(dialog._pending_comparison)
        self.assertFalse(dialog.cancel_button.isVisible())
        self.assertFalse(dialog.cancel_button.isEnabled())
        self.assertTrue(dialog.clear_button.isEnabled())
        self.assertTrue(dialog.align_button.isEnabled())
        self.assertEqual(dialog.status.text(), "Alignment cancelled · Previous comparison kept")
        self.assertEqual(dialog.windowTitle(), "Compare structures · Compare mode")
        # Prior overlays untouched and still present in PyMOL
        self.assertEqual({src: ov.name for src, ov in dialog.overlays.items()}, prior_overlays)
        for ov_name in prior_overlays.values():
            self.assertIn(ov_name, self.fake_cmd.objects)

    def test_cancel_during_initial_alignment_restores_default_status(self):
        dialog = self.cs.show_compare()
        self._check_all(dialog)
        dialog.apply(True)
        self.assertTrue(dialog.cancel_button.isEnabled())
        self.assertFalse(dialog.clear_button.isEnabled())

        dialog.cancel_button.click()
        self.assertIsNone(dialog._pending_comparison)
        self.assertFalse(dialog.cancel_button.isVisible())
        self.assertFalse(dialog.clear_button.isEnabled())
        self.assertEqual(dialog.status.text(), "Check at least two objects.")
        self.assertEqual(dialog.windowTitle(), "Compare structures · Default mode")

    def test_stage_comparison_three_tuple_compat(self):
        staged, alignment, notes = self.cs._stage_comparison(
            ["ref", "mob_ok"], "ref", "align", "name CA", "name CA", True
        )
        self.assertEqual(set(staged.keys()), {"ref", "mob_ok"})
        self.assertIsNotNone(alignment)
        self.assertIn("mob_ok", notes)
        self.assertEqual(self.fake_cmd.settings[(staged["ref"].name, "cartoon_transparency")], 0.0)
        self.assertEqual(self.fake_cmd.settings[(staged["mob_ok"].name, "cartoon_transparency")], 0.45)

    def test_scene_changed_preserves_user_role_and_updates_inline_rows(self):
        dialog = self.cs.show_compare()
        self._check_all(dialog)
        dialog.reference.setCurrentIndex(dialog.reference.findText("ref"))
        dialog.apply(True)
        self._run_pending_to_completion(dialog)

        # Remove failed object and add a new object to the scene
        self.fake_cmd.delete("mob_bad")
        self.fake_cmd.objects["mob_new"] = {"enabled": True, "state": 1, "atoms": 12}
        self.fake_cmd.chains["mob_new"] = ["A"]

        dialog._scene_changed(["mob_new"], {"mob_bad"})
        self.assertNotIn("mob_bad", dialog.failures)
        self.assertIn("mob_new", dialog.overlays)
        self.assertEqual(dialog.selected(), ["ref", "mob_ok", "mob_new"])
        row_texts = {
            dialog._item_name(dialog.objects.item(i)): dialog.objects.item(i).text()
            for i in range(dialog.objects.count())
        }
        self.assertEqual(row_texts["ref"], "ref · Ref")
        self.assertEqual(row_texts["mob_ok"], "mob_ok · 0.420 Å")
        self.assertEqual(row_texts["mob_new"], "mob_new · 0.420 Å")
        # Newly joined mobile overlay must remain translucent (0.45)
        self.assertEqual(self.fake_cmd.settings[(dialog.overlays["mob_new"].name, "cartoon_transparency")], 0.45)


if __name__ == "__main__":
    unittest.main()
