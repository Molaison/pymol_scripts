"""Unit tests for Review scene-view sync, residue preview preservation, and persistent cavity strip."""

import importlib
import sys
import types
import unittest
from types import SimpleNamespace
from unittest import mock


class _FakeSignal:
    def __init__(self, *_args):
        self._slots = []

    def connect(self, slot, *_args):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in list(self._slots):
            try:
                slot(*args)
            except TypeError:
                slot()


class _SignalDescriptor:
    def __init__(self, *args):
        self._args = args
        self._name = None

    def __set_name__(self, _owner, name):
        self._name = "_sig_" + name

    def __get__(self, obj, _objtype=None):
        if obj is None:
            return self
        sig = obj.__dict__.get(self._name)
        if sig is None:
            sig = _FakeSignal(*self._args)
            obj.__dict__[self._name] = sig
        return sig


class _FakeWidget:
    def __init__(self, parent=None, *_args, **_kwargs):
        self._parent = parent
        self._visible = True
        self._enabled = True
        self._text = ""
        self._tooltip = ""
        self._object_name = ""
        self._props = {}
        self._layout = None
        self._blocked = False
        self.clicked = _FakeSignal(bool)
        self.toggled = _FakeSignal(bool)
        self.finished = _FakeSignal(int)

    def setParent(self, parent):
        self._parent = parent

    def parentWidget(self):
        return self._parent

    def setObjectName(self, name):
        self._object_name = name

    def objectName(self):
        return self._object_name

    def setAccessibleName(self, _name):
        pass

    def setProperty(self, key, value):
        self._props[key] = value

    def property(self, key):
        return self._props.get(key)

    def setToolTip(self, text):
        self._tooltip = text

    def toolTip(self):
        return self._tooltip

    def setVisible(self, visible):
        self._visible = bool(visible)

    def isVisible(self):
        return self._visible

    def isHidden(self):
        return not self._visible

    def show(self):
        self._visible = True

    def hide(self):
        self._visible = False

    def setEnabled(self, enabled):
        self._enabled = bool(enabled)

    def isEnabled(self):
        return self._enabled

    def setSizePolicy(self, *_args):
        pass

    def setMinimumWidth(self, _w):
        pass

    def setMinimumHeight(self, _h):
        pass

    def setMaximumHeight(self, _h):
        pass

    def setWindowTitle(self, _t):
        pass

    def setAttribute(self, *_args):
        pass

    def setModal(self, _m):
        pass

    def resize(self, *_args):
        pass

    def raise_(self):
        pass

    def activateWindow(self):
        pass

    def setStyleSheet(self, _s):
        pass

    def setLayout(self, layout):
        self._layout = layout

    def layout(self):
        return self._layout

    def blockSignals(self, block):
        self._blocked = bool(block)

    def hideEvent(self, _event):
        self._visible = False

    def installEventFilter(self, _f):
        pass


class _FakeLabel(_FakeWidget):
    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = text

    def setText(self, text):
        self._text = text

    def text(self):
        return self._text

    def clear(self):
        self._text = ""

    def setWordWrap(self, _w):
        pass

    def setTextFormat(self, _f):
        pass

    def setAlignment(self, _a):
        pass

    def setBuddy(self, _w):
        pass


class _FakeButton(_FakeWidget):
    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = text
        self._checked = False
        self._menu = None

    def setText(self, text):
        self._text = text

    def text(self):
        return self._text

    def setAutoDefault(self, _v):
        pass

    def setCheckable(self, _v):
        pass

    def setChecked(self, checked):
        changed = self._checked != bool(checked)
        self._checked = bool(checked)
        if changed and not self._blocked:
            self.toggled.emit(self._checked)

    def isChecked(self):
        return self._checked

    def setPopupMode(self, _m):
        pass

    def setToolButtonStyle(self, _s):
        pass

    def setArrowType(self, _a):
        pass

    def setMenu(self, menu):
        self._menu = menu

    def menu(self):
        return self._menu


class _FakeAction(_FakeWidget):
    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = text
        self._checked = False
        self._data = None
        self.triggered = _FakeSignal(bool)

    def setCheckable(self, _v):
        pass

    def setChecked(self, v):
        self._checked = bool(v)

    def isChecked(self):
        return self._checked

    def setData(self, data):
        self._data = data

    def data(self):
        return self._data

    def text(self):
        return self._text


class _FakeMenu(_FakeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._actions = []
        self.triggered = _FakeSignal(object)
        self.aboutToShow = _FakeSignal()

    def clear(self):
        self._actions.clear()

    def addAction(self, text):
        action = text if isinstance(text, _FakeAction) else _FakeAction(text, self)
        self._actions.append(action)
        return action

    def addSeparator(self):
        pass

    def addMenu(self, _m):
        pass

    def setToolTipsVisible(self, _v):
        pass

    def setTitle(self, _t):
        pass

    def title(self):
        return ""


class _FakeComboBox(_FakeWidget):
    AdjustToMinimumContentsLengthWithIcon = 0

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []
        self._index = -1
        self.currentIndexChanged = _FakeSignal(int)
        self.activated = _FakeSignal(int)

    def setMinimumContentsLength(self, _n):
        pass

    def setSizeAdjustPolicy(self, _p):
        pass

    def clear(self):
        self._items.clear()
        self._index = -1

    def addItem(self, text, data=None):
        self._items.append((text, data))
        if self._index < 0:
            self._index = 0

    def findData(self, value):
        for i, (_t, d) in enumerate(self._items):
            if d == value:
                return i
        return -1

    def setCurrentIndex(self, index):
        if -1 <= index < len(self._items):
            changed = self._index != index
            self._index = index
            if changed and not self._blocked:
                self.currentIndexChanged.emit(index)

    def currentData(self):
        if 0 <= self._index < len(self._items):
            return self._items[self._index][1]
        return None

    def currentText(self):
        if 0 <= self._index < len(self._items):
            return self._items[self._index][0]
        return ""

    def count(self):
        return len(self._items)


class _FakeSpinBox(_FakeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._value = 0
        self.valueChanged = _FakeSignal(float)

    def setRange(self, _lo, _hi):
        pass

    def setDecimals(self, _d):
        pass

    def setSingleStep(self, _s):
        pass

    def setSuffix(self, _s):
        pass

    def setSpecialValueText(self, _t):
        pass

    def setMaximum(self, _m):
        pass

    def setValue(self, value):
        changed = self._value != value
        self._value = value
        if changed and not self._blocked:
            self.valueChanged.emit(value)

    def value(self):
        return self._value


class _FakeTableItem:
    def __init__(self, text=""):
        self._roles = {0: text}

    def setData(self, role, value):
        self._roles[role] = value

    def data(self, role):
        return self._roles.get(role)


class _FakeTableWidget(_FakeWidget):
    def __init__(self, rows=0, cols=0, parent=None):
        super().__init__(parent)
        self._rows = rows
        self._cols = cols
        self._cells = {}
        self.cellDoubleClicked = _FakeSignal(int, int)

    def setHorizontalHeaderLabels(self, _labels):
        pass

    def setEditTriggers(self, _t):
        pass

    def setSelectionBehavior(self, _b):
        pass

    def horizontalHeader(self):
        return SimpleNamespace(setSectionResizeMode=lambda _m: None)

    def setUpdatesEnabled(self, _v):
        pass

    def setSortingEnabled(self, _v):
        pass

    def setRowCount(self, count):
        self._rows = count
        if count == 0:
            self._cells.clear()

    def rowCount(self):
        return self._rows

    def setItem(self, row, col, item):
        self._cells[(row, col)] = item

    def item(self, row, col):
        return self._cells.get((row, col))

    def resizeColumnsToContents(self):
        pass


class _FakeLayout:
    def __init__(self, parent=None):
        self.items = []
        self.grid_positions = {}
        self._labels = {}
        if parent is not None:
            parent.setLayout(self)

    def setContentsMargins(self, *_args):
        pass

    def setSpacing(self, _s):
        pass

    def setHorizontalSpacing(self, _s):
        pass

    def setVerticalSpacing(self, _s):
        pass

    def setColumnStretch(self, *_args):
        pass

    def addWidget(self, widget, *args):
        self.items.append(widget)
        if len(args) >= 2 and isinstance(args[0], int) and isinstance(args[1], int):
            self.grid_positions[widget] = (args[0], args[1])

    def addLayout(self, layout, *_args):
        self.items.append(layout)

    def addStretch(self, *_args):
        pass

    def addRow(self, label, field=None):
        if field is None:
            self.items.append(label)
        else:
            lbl = _FakeLabel(label) if isinstance(label, str) else label
            self._labels[field] = lbl
            self.items.append((lbl, field))

    def labelForField(self, field):
        return self._labels.setdefault(field, _FakeLabel(""))


class _FakeStackedWidget(_FakeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._widgets = []
        self._index = 0

    def addWidget(self, w):
        self._widgets.append(w)

    def count(self):
        return len(self._widgets)

    def setCurrentIndex(self, idx):
        self._index = idx

    def currentIndex(self):
        return self._index


class _FakeTabWidget(_FakeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._tabs = []
        self._index = 0
        self.currentChanged = _FakeSignal(int)

    def addTab(self, widget, title):
        self._tabs.append((widget, title))

    def currentIndex(self):
        return self._index

    def setCurrentIndex(self, idx):
        self._index = idx
        self.currentChanged.emit(idx)


class _FakeTimer:
    def __init__(self, _parent=None):
        self.active = False
        self.interval = None
        self.timeout = _FakeSignal()

    def setSingleShot(self, _v):
        pass

    def start(self, interval=0):
        self.active = True
        self.interval = interval

    def stop(self):
        self.active = False

    def isActive(self):
        return self.active


class _FakeActionGroup:
    def __init__(self, _parent=None):
        self._actions = []

    def addAction(self, action):
        self._actions.append(action)

    def checkedAction(self):
        for action in self._actions:
            if action.isChecked():
                return action
        return self._actions[0]


class _FakeApplication:
    _instance = None

    @classmethod
    def instance(cls):
        return cls._instance

    @classmethod
    def clipboard(cls):
        return SimpleNamespace(setText=lambda _t: None)


def _build_fake_qt():
    qt_core = types.ModuleType("pymol.Qt.QtCore")
    qt_core.Qt = SimpleNamespace(
        Horizontal=1,
        PlainText=0,
        AlignRight=2,
        AlignVCenter=4,
        WA_DeleteOnClose=55,
        ToolButtonTextOnly=0,
        ToolButtonTextBesideIcon=2,
        RightArrow=4,
        DownArrow=2,
        DisplayRole=0,
        UserRole=256,
        QueuedConnection=2,
    )
    qt_core.QObject = _FakeWidget
    qt_core.QTimer = _FakeTimer
    qt_core.pyqtSignal = _SignalDescriptor
    qt_core.Signal = _SignalDescriptor

    qt_gui = types.ModuleType("pymol.Qt.QtGui")
    qt_gui.QActionGroup = _FakeActionGroup

    qt_widgets = types.ModuleType("pymol.Qt.QtWidgets")
    qt_widgets.QWidget = _FakeWidget
    qt_widgets.QDialog = _FakeWidget
    qt_widgets.QLabel = _FakeLabel
    qt_widgets.QPushButton = _FakeButton
    qt_widgets.QCheckBox = _FakeButton
    qt_widgets.QToolButton = type(
        "QToolButton",
        (_FakeButton,),
        {"InstantPopup": 2, "MenuButtonPopup": 1},
    )
    qt_widgets.QMenu = _FakeMenu
    qt_widgets.QWidgetAction = type("QWidgetAction", (_FakeAction,), {"setDefaultWidget": lambda self, w: None})
    qt_widgets.QComboBox = _FakeComboBox
    qt_widgets.QSpinBox = _FakeSpinBox
    qt_widgets.QDoubleSpinBox = _FakeSpinBox
    qt_widgets.QSlider = _FakeSpinBox
    qt_widgets.QTableWidget = _FakeTableWidget
    qt_widgets.QTableWidgetItem = _FakeTableItem
    qt_widgets.QAbstractItemView = SimpleNamespace(NoEditTriggers=0, SelectRows=1)
    qt_widgets.QHeaderView = SimpleNamespace(Interactive=0)
    qt_widgets.QVBoxLayout = _FakeLayout
    qt_widgets.QHBoxLayout = _FakeLayout
    qt_widgets.QFormLayout = _FakeLayout
    qt_widgets.QGridLayout = _FakeLayout
    qt_widgets.QStackedWidget = _FakeStackedWidget
    qt_widgets.QTabWidget = _FakeTabWidget
    qt_widgets.QApplication = _FakeApplication
    qt_widgets.QActionGroup = _FakeActionGroup
    qt_widgets.QSizePolicy = SimpleNamespace(Expanding=7, Fixed=0, Preferred=5, Ignored=13)
    qt_widgets.QFileDialog = SimpleNamespace(getSaveFileName=lambda *_a: ("", ""))

    qt_mod = types.ModuleType("pymol.Qt")
    qt_mod.QtCore = qt_core
    qt_mod.QtGui = qt_gui
    qt_mod.QtWidgets = qt_widgets
    return qt_mod, qt_core, qt_gui, qt_widgets


class _FakeCmd:
    def __init__(self, objects=(), enabled=None):
        self.objects = list(objects)
        self.enabled = set(objects if enabled is None else enabled)
        self.enabled_calls = []
        self.disabled_calls = []

    def get_names(self, kind="objects", enabled_only=0):
        if enabled_only:
            return [name for name in self.objects if name in self.enabled]
        return list(self.objects)

    def get_type(self, _name):
        return "object:molecule"

    def get_object_list(self, expr):
        target = expr.lstrip("%")
        return [target] if target in self.objects else []

    def get_chains(self, _expr):
        return ["A"]

    def enable(self, name):
        self.enabled.add(name)
        self.enabled_calls.append(name)

    def disable(self, name):
        self.enabled.discard(name)
        self.disabled_calls.append(name)


def _install_stubs(fake_cmd):
    qt_mod, qt_core, qt_gui, qt_widgets = _build_fake_qt()
    pymol_mod = types.ModuleType("pymol")
    pymol_mod.cmd = fake_cmd
    pymol_mod.Qt = qt_mod
    gui_mod = types.ModuleType("pymol.gui")
    gui_mod.get_qtwindow = lambda: None

    # Stub presentation & styles & residues.presentation to avoid numpy/PyMOL imports.
    pres_mod = types.ModuleType("pymolplugins.presentation")
    pres_mod.SHOW_PRESETS = {"overview": "Structure overview", "interface": "Interface & pocket"}
    pres_mod.CandidateCavity = type("CandidateCavity", (), {})
    pres_mod.MembraneNotice = type("MembraneNotice", (), {})
    pres_mod.SceneReconciler = lambda scene: SimpleNamespace(
        has_snapshot=lambda _t: False,
        restore_object=lambda *_a, **_k: None,
        reconcile_object=lambda *_a, **_k: None,
        track_derived=lambda *_a, **_k: None,
    )
    pres_mod.draw_review_view = lambda *_a, **_k: None
    pres_mod.loaded_molecules = lambda api, exclude=(): [
        n for n in api.get_names("objects") if n not in set(exclude)
    ]
    pres_mod.prepare_review_command = lambda *_a, **_k: None
    pres_mod.register_builtin_view_handlers = lambda r: r
    pres_mod.register_cavity_renderer = lambda *_a, **_k: None
    pres_mod.review_view_undoable = lambda *_a, **_k: False
    pres_mod.show_preset_command = lambda *_a, **_k: "pp_view"
    pres_mod.undo_review_view = lambda *_a, **_k: None

    bundle_view_mod = types.ModuleType("pymolplugins.presentation.bundle_view")
    bundle_view_mod.draw_candidate_cavity = lambda *_a, **_k: None
    bundle_view_mod.prepare_candidate_cavity = lambda *_a, **_k: None

    scene_mod = types.ModuleType("pymolplugins.scene")
    scene_mod.ObjectPresentationState = lambda **kw: SimpleNamespace(**kw)
    scene_mod.SceneObject = lambda *a, **kw: SimpleNamespace(args=a, kwargs=kw)
    scene_mod.SceneRegistry = lambda: SimpleNamespace(
        by_role=lambda _r: (),
        prune_missing=lambda _api: None,
        register=lambda *_a, **_k: None,
        __contains__=lambda self, _k: False,
    )
    scene_mod.SceneRole = SimpleNamespace(DERIVED="derived", PRIMARY="primary")
    scene_mod.molecule_identity = lambda _api, name, create=True: f"id:{name}"

    ui_pkg = types.ModuleType("pymolplugins.ui")
    ui_pkg.__path__ = ["pymolplugins/ui"]

    ui_interactions = types.ModuleType("pymolplugins.ui.interactions")
    ui_interactions.install_wheel_guard = lambda _w: None

    ui_panel_style = types.ModuleType("pymolplugins.ui.panel_style")

    class _ScopeBadge(_FakeLabel):
        def __init__(self, text="", tone="object", parent=None):
            super().__init__(text, parent)
            self._tone = tone

        def set_scope(self, text, tone):
            self._text = text
            self._tone = tone

    ui_panel_style.ScopeBadge = _ScopeBadge
    ui_panel_style.apply_style = lambda *_a, **_k: None

    ui_tokens = types.ModuleType("pymolplugins.ui.tokens")
    ui_tokens.get_theme = lambda: SimpleNamespace(
        viz_cavity_recess="#00bcd4",
        viz_cavity_enclosed="#9c27b0",
    )
    ui_tokens.is_dark_palette = lambda: False

    styles_pkg = types.ModuleType("pymolplugins.styles")
    styles_presets = types.ModuleType("pymolplugins.styles.presets")
    styles_presets.COLOR_CHOICES = (("Macaron", "macaron_palette"),)
    styles_presets.LIGHTING_CHOICES = (("RFD2 lighting", "rfd2_lighting"),)
    styles_presets.MACARON_VARIANTS = ("pastel",)
    styles_registry = types.ModuleType("pymolplugins.styles.registry")
    styles_registry.cmd = fake_cmd
    styles_registry.applied = []
    styles_registry._REGISTRY = SimpleNamespace(snapshots=[])

    def _pp_style_apply(preset, selection, variant=""):
        styles_registry.applied.append((preset, selection, variant))
        return len(styles_registry.applied)

    styles_registry.pp_style_apply = _pp_style_apply
    styles_registry.pp_style_revert = lambda _v: None
    styles_pkg.presets = styles_presets
    styles_pkg.registry = styles_registry

    residues_pkg = types.ModuleType("pymolplugins.residues")
    residues_pkg.__path__ = ["pymolplugins/residues"]
    residues_pres = types.ModuleType("pymolplugins.residues.presentation")
    residues_pres.MODES = ("layers", "rsa", "hydropathy", "exposed", "contacts")
    residues_pres.can_preview_result = True
    residues_pres.colored_calls = []
    residues_pres.can_preview = lambda _sid: residues_pres.can_preview_result
    residues_pres.apply_colors = lambda report, mode, *_a, **_k: 42
    residues_pres.color_report = lambda report, mode, *_a, **_k: residues_pres.colored_calls.append((report, mode))
    residues_pres.residue_expression = lambda *_a, **_k: "none"
    residues_pres.format_layers = lambda *_a, **_k: ("", [])
    residues_pres.create_selections = lambda *_a, **_k: []
    residues_pres.write_csv = lambda *_a, **_k: "out.csv"

    residues_analysis = types.ModuleType("pymolplugins.residues.analysis")
    residues_analysis.quoted = lambda s: f'"{s}"'
    residues_core = types.ModuleType("pymolplugins.residues._coretosurf")
    residues_core.DEFAULT_CUTOFFS = {"abs": [20.0, 40.0], "rel": [20.0, 40.0]}
    residues_cmds = types.ModuleType("pymolplugins.residues.commands")
    residues_cmds.pp_residues = lambda sel, **_k: {
        "residues": [
            {
                "object": sel.replace('model "', "").rstrip('"'),
                "segi": "",
                "chain": "A",
                "resi": "1",
                "resn": "ALA",
                "sasa": 12.3,
                "rsa": 10.0,
                "layer": "core",
                "hydropathy": 1.8,
                "contacts": 5,
                "indices": [1],
            }
        ],
        "counts": {"core": 1, "boundary": 0, "surface": 0, "unclassified": 0},
        "pairs": [],
        "warnings": [],
    }
    residues_pkg.presentation = residues_pres

    return {
        "pymol": pymol_mod,
        "pymol.Qt": qt_mod,
        "pymol.Qt.QtCore": qt_core,
        "pymol.Qt.QtGui": qt_gui,
        "pymol.Qt.QtWidgets": qt_widgets,
        "pymol.gui": gui_mod,
        "pymolplugins.presentation": pres_mod,
        "pymolplugins.presentation.bundle_view": bundle_view_mod,
        "pymolplugins.scene": scene_mod,
        "pymolplugins.ui": ui_pkg,
        "pymolplugins.ui.interactions": ui_interactions,
        "pymolplugins.ui.panel_style": ui_panel_style,
        "pymolplugins.ui.tokens": ui_tokens,
        "pymolplugins.styles": styles_pkg,
        "pymolplugins.styles.presets": styles_presets,
        "pymolplugins.styles.registry": styles_registry,
        "pymolplugins.residues": residues_pkg,
        "pymolplugins.residues.presentation": residues_pres,
        "pymolplugins.residues.analysis": residues_analysis,
        "pymolplugins.residues._coretosurf": residues_core,
        "pymolplugins.residues.commands": residues_cmds,
    }


class SceneViewSyncAndCavityStripTests(unittest.TestCase):
    def _load_modules(self, fake_cmd):
        stubs = _install_stubs(fake_cmd)
        to_reload = (
            "pymolplugins.ui.view_controls",
            "pymolplugins.ui.view_jobs",
            "pymolplugins.residues.panel",
            "pymolplugins.ui.appearance_page",
            "pymolplugins.host.show_presets",
            "pymolplugins.annotation.view_popup",
        )
        patcher = mock.patch.dict(sys.modules, stubs)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in to_reload:
            sys.modules.pop(name, None)
        mods = {name.split(".")[-1]: importlib.import_module(name) for name in to_reload}
        self.addCleanup(lambda: [sys.modules.pop(name, None) for name in to_reload])
        return mods, stubs

    def test_review_sync_and_reference_filtering(self):
        fake_cmd = _FakeCmd(
            objects=["sa_reference_track_1", "cand_1"],
            enabled={"sa_reference_track_1", "cand_1"},
        )
        mods, _ = self._load_modules(fake_cmd)
        show_presets_mod = mods["show_presets"]
        dialog = show_presets_mod.ShowPresetsDialog()
        self.assertFalse(dialog.follow_review.isChecked())
        # Refresh never picks sa_reference_* when another molecule exists.
        self.assertEqual(dialog.objects.currentData(), "cand_1")
        self.assertEqual(dialog.appearance_objects.checked_objects(), ["cand_1"])

        # Enable Follow Review candidate and switch to cand_2 (cand_1 removed).
        dialog.follow_review.setChecked(True)
        fake_cmd.objects = ["sa_reference_track_1", "cand_2"]
        fake_cmd.enabled = {"sa_reference_track_1", "cand_2"}
        self.assertTrue(dialog.sync_review_candidate("cand_2"))
        self.assertEqual(dialog.objects.currentData(), "cand_2")
        self.assertEqual(dialog.appearance_objects.checked_objects(), ["cand_2"])
        self.assertIn("cand_2", dialog.scope_label.text())

        # Unchecking Follow Review candidate prevents forced retargeting.
        dialog.follow_review.setChecked(False)
        fake_cmd.objects = ["sa_reference_track_1", "cand_2", "cand_3"]
        fake_cmd.enabled = {"sa_reference_track_1", "cand_2", "cand_3"}
        self.assertFalse(dialog.sync_review_candidate("cand_3"))
        self.assertEqual(dialog.objects.currentData(), "cand_2")

        # Refresh after cand_2 removal excludes sa_reference_track_1 and picks cand_3.
        fake_cmd.objects = ["sa_reference_track_1", "cand_3"]
        fake_cmd.enabled = {"sa_reference_track_1", "cand_3"}
        dialog.refresh_objects()
        self.assertEqual(dialog.objects.currentData(), "cand_3")
        self.assertEqual(dialog.appearance_objects.checked_objects(), ["cand_3"])

        # Standalone Clear + Refresh preserves empty appearance_objects when follow_review is off.
        dialog.appearance_objects._clear()
        dialog.refresh_objects()
        self.assertEqual(dialog.appearance_objects.checked_objects(), [])
        self.assertFalse(dialog.color_page.apply_button.isEnabled())

        # Re-enabling Follow Review candidate and syncing retargets appearance_objects again.
        dialog.follow_review.setChecked(True)
        self.assertTrue(dialog.sync_review_candidate("cand_3"))
        self.assertEqual(dialog.appearance_objects.checked_objects(), ["cand_3"])
        self.assertTrue(dialog.color_page.apply_button.isEnabled())

    def test_open_review_colors_checks_follow_review_by_default(self):
        fake_cmd = _FakeCmd(objects=["cand_1"])
        mods, _ = self._load_modules(fake_cmd)
        fake_plugin = types.ModuleType("pymolplugins.annotation.plugin")
        fake_plugin.STATE = SimpleNamespace(current_object="cand_1")
        panel = SimpleNamespace(review_view_dialog=mock.Mock())
        with mock.patch.dict(sys.modules, {"pymolplugins.annotation.plugin": fake_plugin}), \
                mock.patch.object(mods["show_presets"], "show_presets", return_value="dlg") as sp:
            result = mods["view_popup"]._open_review_colors(panel)
        self.assertEqual(result, "dlg")
        panel.review_view_dialog.hide.assert_called_once()
        sp.assert_called_once_with(tab="color", source="cand_1", follow_review=True)

    def test_no_swallowed_apply_clicks_on_stale_target(self):
        fake_cmd = _FakeCmd(objects=["sa_reference_track_1", "cand_1"])
        mods, stubs = self._load_modules(fake_cmd)
        dialog = mods["show_presets"].ShowPresetsDialog()
        dialog.jobs = mock.Mock()
        dialog.follow_review.setChecked(True)
        dialog._review_candidate = "cand_2"

        # cand_1 removed, cand_2 loaded without prior sync -> apply_preset auto-retargets and applies!
        fake_cmd.objects = ["sa_reference_track_1", "cand_2"]
        fake_cmd.enabled = {"sa_reference_track_1", "cand_2"}
        dialog.apply_preset()
        self.assertEqual(dialog.objects.currentData(), "cand_2")
        dialog.jobs.start.assert_called_once()

        # AppearancePage._apply on stale target with follow_review=True applies immediately on cand_3.
        dialog.tabs.setCurrentIndex(1)
        dialog._review_candidate = "cand_3"
        fake_cmd.objects = ["sa_reference_track_1", "cand_3"]
        fake_cmd.enabled = {"sa_reference_track_1", "cand_3"}
        dialog.color_page._apply()
        self.assertEqual(dialog.appearance_objects.checked_objects(), ["cand_3"])
        self.assertEqual(len(stubs["pymolplugins.styles.registry"].applied), 1)
        self.assertIn("cand_3", stubs["pymolplugins.styles.registry"].applied[0][1])

        # With follow_review=False, stale apply refreshes and shows explicit retarget notice without erroring.
        dialog.follow_review.setChecked(False)
        fake_cmd.objects = ["sa_reference_track_1", "cand_4"]
        fake_cmd.enabled = {"sa_reference_track_1", "cand_4"}
        dialog.color_page._apply()
        self.assertEqual(dialog.appearance_objects.checked_objects(), ["cand_4"])
        self.assertIn("Retargeted to cand_4", dialog.color_page.status.text())
        self.assertEqual(len(stubs["pymolplugins.styles.registry"].applied), 1)

        # Same for apply_preset with follow_review=False.
        dialog.jobs.reset_mock()
        fake_cmd.objects = ["sa_reference_track_1", "cand_5"]
        fake_cmd.enabled = {"sa_reference_track_1", "cand_5"}
        dialog.apply_preset()
        self.assertEqual(dialog.objects.currentData(), "cand_5")
        self.assertIn("Retargeted to cand_5", dialog.quick_view_status.text())
        dialog.jobs.start.assert_not_called()

    def test_residue_controls_preserve_preview_across_tab_hide_and_keep_table(self):
        fake_cmd = _FakeCmd(objects=["cand_1"])
        mods, stubs = self._load_modules(fake_cmd)
        controls = mods["panel"].ResidueColorControls(lambda: "cand_1")
        controls.show()
        self.assertEqual(controls.apply(), 42)
        self.assertTrue(controls.preview_active)
        self.assertEqual(controls.table.rowCount(), 1)

        # Switching to Lighting calls hideEvent -> stops timer only, keeps preview_active True.
        controls.timer.start(100)
        controls.hideEvent(None)
        self.assertFalse(controls.timer.isActive())
        self.assertTrue(controls.preview_active)

        # Returning to Color and moving slider schedules live preview and preserves table.
        controls.show()
        controls.core.setValue(25)
        self.assertTrue(controls.timer.isActive())
        self.assertEqual(controls.table.rowCount(), 1)
        controls._preview()
        self.assertEqual(len(stubs["pymolplugins.residues.presentation"].colored_calls), 1)
        self.assertEqual(controls.table.rowCount(), 1)

        # Unchecking Live thresholds keeps table rows and shows clear reapply prompt.
        controls.live.setChecked(False)
        controls.core.setValue(30)
        self.assertFalse(controls.timer.isActive())
        self.assertEqual(controls.table.rowCount(), 1)
        self.assertEqual(
            controls.status.text(),
            "Thresholds changed · Click Apply object color to update",
        )

        # When can_preview() is False (e.g., Lighting changed), _preview prompts cleanly.
        controls.live.setChecked(True)
        stubs["pymolplugins.residues.presentation"].can_preview_result = False
        messages = []
        controls.message.connect(messages.append)
        controls._preview()
        self.assertFalse(controls.preview_active)
        self.assertTrue(any("Apply again" in m for m in messages))

    def test_compact_cavity_controls_single_row_and_visibility(self):
        fake_cmd = _FakeCmd(objects=["cand_1", "cav_recess", "cav_enclosed"])
        mods, _ = self._load_modules(fake_cmd)
        controls = mods["view_controls"].CavityControls(compact=True)
        self.assertTrue(controls.isHidden())
        grid = controls.layout()
        # Both layers sit on row 0 in compact mode.
        rows = {pos[0] for pos in grid.grid_positions.values()}
        self.assertEqual(rows, {0})

        rendered = SimpleNamespace(
            objects={"recesses": "cav_recess", "enclosed": "cav_enclosed"},
            volumes={"recesses": 142.5, "enclosed": 38.2},
            tooltip="Pocket cavities",
        )
        controls.show_result(rendered)
        self.assertTrue(controls.isVisible())
        self.assertEqual(controls.volumes["recesses"].text(), "142.5 Å³")
        self.assertEqual(controls.volumes["enclosed"].text(), "38.2 Å³")

        controls.reset(False)
        self.assertTrue(controls.isHidden())
        self.assertEqual(controls.volumes["recesses"].text(), "—")

    def test_panel_layout_places_cavity_strip_below_quick_view_status(self):
        from pathlib import Path

        source = Path("pymolplugins/annotation/panel_layout.py").read_text(encoding="utf-8")
        # _interface_cavity_controls must not be added to view_layout (ReviewViewPopup)
        self.assertNotIn("view_layout.addWidget(_interface_cavity_controls(panel))", source)
        # It must be added to the main Review page layout directly after quick_view_status.
        status_idx = source.index("layout.addWidget(panel.quick_view_status)")
        cavity_idx = source.index("layout.addWidget(_interface_cavity_controls(panel))")
        ref_idx = source.index("layout.addWidget(panel.reference_track_status)")
        self.assertLess(status_idx, cavity_idx)
        self.assertLess(cavity_idx, ref_idx)


if __name__ == "__main__":
    unittest.main()
