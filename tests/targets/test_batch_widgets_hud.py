"""Unit tests for BatchPage draft preservation, live run HUD, errors, rerun recovery, and atomic export."""

from dataclasses import replace
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock


def _ensure_optional_stubs():
    """Install minimal stubs for pymol.Qt / numpy only when absent in headless test environments."""
    if "numpy" not in sys.modules:
        try:
            import numpy  # noqa: F401
        except ImportError:
            sys.modules["numpy"] = types.ModuleType("numpy")


def _install_fake_qt():
    """Install a lightweight Qt stub when pymol.Qt is unavailable (headless CI without Qt)."""

    class _SignalInstance:
        def __init__(self):
            self._slots = []

        def connect(self, slot):
            self._slots.append(slot)

        def emit(self, *args):
            for slot in list(self._slots):
                slot(*args)

    class _Signal:
        def __init__(self, *args):
            self._name = None

        def __set_name__(self, owner, name):
            self._name = f"__signal_{name}"

        def __get__(self, instance, owner):
            if instance is None:
                return self
            sig = instance.__dict__.get(self._name)
            if sig is None:
                sig = _SignalInstance()
                instance.__dict__[self._name] = sig
            return sig

    class _SizePolicy:
        Expanding = 1
        Fixed = 2
        Ignored = 3
        Preferred = 4

        def __init__(self, h=0, v=0):
            self._h, self._v = h, v
            self._retain = False

        def setRetainSizeWhenHidden(self, val):
            self._retain = bool(val)

        def retainSizeWhenHidden(self):
            return self._retain

    class _ModelIndex:
        def __init__(self, row=-1, col=-1):
            self._row = row
            self._col = col

        def isValid(self):
            return self._row >= 0 and self._col >= 0

        def row(self):
            return self._row

        def column(self):
            return self._col

    class _FontMetrics:
        def height(self):
            return 14

        def elidedText(self, text, _mode, _width):
            return text

    class _Size:
        def __init__(self, w=80, h=24):
            self._w, self._h = w, h

        def height(self):
            return self._h

        def width(self):
            return self._w

    class _Object:
        def __init__(self, parent=None):
            self._parent = parent
            self._children = []
            self._obj_name = ""
            self._props = {}
            self._blocked = False
            if parent is not None and hasattr(parent, "_children"):
                parent._children.append(self)

        def setObjectName(self, name):
            self._obj_name = name

        def objectName(self):
            return self._obj_name

        def setProperty(self, name, value):
            self._props[name] = value

        def property(self, name):
            return self._props.get(name)

        def blockSignals(self, block):
            prev = self._blocked
            self._blocked = bool(block)
            return prev

        def findChildren(self, cls):
            found = []

            def _walk(node):
                for child in getattr(node, "_children", ()):
                    if isinstance(child, cls):
                        found.append(child)
                    _walk(child)

            _walk(self)
            return found

        def isAncestorOf(self, other):
            cur = getattr(other, "_parent", None)
            while cur is not None:
                if cur is self:
                    return True
                cur = getattr(cur, "_parent", None)
            return False

        def installEventFilter(self, _flt):
            pass

    class _Widget(_Object):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._visible = True
            self._enabled = True
            self._min_h = 0
            self._max_h = 16777215
            self._fixed_h = None
            self._policy = _SizePolicy()
            self._tooltip = ""
            self._accessible = ""
            self._layout = None

        def layout(self):
            return self._layout

        def show(self):
            self._visible = True

        def hide(self):
            self._visible = False

        def setVisible(self, vis):
            self._visible = bool(vis)

        def isVisible(self):
            return self._visible

        def isHidden(self):
            return not self._visible

        def isVisibleTo(self, _other):
            return self._visible

        def isEnabledTo(self, _other):
            return self._enabled

        def window(self):
            return self

        def isActiveWindow(self):
            return True

        def setEnabled(self, enabled):
            self._enabled = bool(enabled)

        def isEnabled(self):
            return self._enabled

        def setAccessibleName(self, name):
            self._accessible = name

        def setAccessibleDescription(self, desc):
            self._accessible_desc = desc

        def accessibleDescription(self):
            return getattr(self, "_accessible_desc", "")

        def setToolTip(self, tip):
            self._tooltip = tip

        def toolTip(self):
            return self._tooltip

        def setFixedSize(self, _w, h):
            self.setFixedHeight(h)

        def setFixedHeight(self, h):
            self._fixed_h = h
            self._min_h = h
            self._max_h = h

        def height(self):
            return self._fixed_h if self._fixed_h is not None else self._min_h

        def setMinimumHeight(self, h):
            self._min_h = h

        def minimumHeight(self):
            return self._min_h

        def setMaximumHeight(self, h):
            self._max_h = h

        def setMinimumWidth(self, _w):
            pass

        def sizePolicy(self):
            return self._policy

        def setSizePolicy(self, *args):
            if len(args) == 1 and isinstance(args[0], _SizePolicy):
                self._policy = args[0]
            elif len(args) == 2:
                self._policy = _SizePolicy(args[0], args[1])

        def fontMetrics(self):
            return _FontMetrics()

        def sizeHint(self):
            return _Size(80, max(24, self._min_h))

        def setFocus(self):
            _Application._focus = self

        def setFocusPolicy(self, _policy):
            pass

        def setCursor(self, _cursor):
            pass

        def style(self):
            return types.SimpleNamespace(unpolish=lambda _w: None, polish=lambda _w: None)

        def update(self):
            pass

        def close(self):
            self._visible = False
            return True

        def deleteLater(self):
            pass

        @staticmethod
        def setTabOrder(_a, _b):
            pass

    class _Layout(_Object):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._parent_widget = parent
            if parent is not None:
                parent._layout = self

        def setContentsMargins(self, *args):
            pass

        def setSpacing(self, _s):
            pass

        def addWidget(self, w, *_args):
            if self._parent_widget is not None and hasattr(self._parent_widget, "_children"):
                if w not in self._parent_widget._children:
                    w._parent = self._parent_widget
                    self._parent_widget._children.append(w)

        def insertWidget(self, _idx, w, *_args):
            self.addWidget(w)

        def addLayout(self, lay, *_args):
            if self._parent_widget is not None:
                lay._parent_widget = self._parent_widget

        def addStretch(self, *_args):
            pass

        def addRow(self, *args):
            for arg in args:
                if isinstance(arg, _Widget):
                    self.addWidget(arg)

        def insertRow(self, _idx, *args):
            self.addRow(*args)

        def setFieldGrowthPolicy(self, _p):
            pass

    class _FormLayout(_Layout):
        AllNonFixedFieldsGrow = 1

    class _Label(_Widget):
        def __init__(self, text="", parent=None):
            super().__init__(parent)
            self._text = str(text)

        def setText(self, text):
            self._text = str(text)

        def text(self):
            return self._text

        def setWordWrap(self, _w):
            pass

        def setTextFormat(self, _f):
            pass

    class _Button(_Widget):
        clicked = _Signal()
        toggled = _Signal(bool)

        def __init__(self, text="", parent=None):
            super().__init__(parent)
            self._text = str(text)
            self._checked = False

        def setText(self, text):
            self._text = str(text)

        def text(self):
            return self._text

        def setAutoDefault(self, _v):
            pass

        def setCheckable(self, _v):
            pass

        def setChecked(self, val):
            self._checked = bool(val)
            if not self._blocked:
                self.toggled.emit(self._checked)

        def isChecked(self):
            return self._checked

        def setIcon(self, _icon):
            pass

        def setIconSize(self, _sz):
            pass

        def setToolButtonStyle(self, _st):
            pass

        def click(self):
            if self._enabled:
                self.clicked.emit()

    class _LineEdit(_Widget):
        textChanged = _Signal(str)

        def __init__(self, text="", parent=None):
            super().__init__(parent)
            self._text = str(text)

        def setText(self, text):
            new = str(text)
            if new != self._text:
                self._text = new
                if not self._blocked:
                    self.textChanged.emit(new)

        def text(self):
            return self._text

        def clear(self):
            self.setText("")

        def setPlaceholderText(self, _t):
            pass

    class _PlainTextEdit(_Widget):
        textChanged = _Signal()

        def __init__(self, text="", parent=None):
            super().__init__(parent)
            self._text = str(text)

        def setPlainText(self, text):
            new = str(text)
            if new != self._text:
                self._text = new
                if not self._blocked:
                    self.textChanged.emit()

        def toPlainText(self):
            return self._text

        def setReadOnly(self, _v):
            pass

        def setTabChangesFocus(self, _v):
            pass

        def tabChangesFocus(self):
            return True

    class _ComboItem:
        def __init__(self, text, data):
            self.text = text
            self.data = data
            self._enabled = True

        def setEnabled(self, val):
            self._enabled = bool(val)

        def isEnabled(self):
            return self._enabled

    class _ComboModel:
        def __init__(self, items):
            self._items = items

        def item(self, idx):
            return self._items[idx]

    class _ComboBox(_Widget):
        AdjustToMinimumContentsLengthWithIcon = 1
        currentIndexChanged = _Signal(int)
        currentTextChanged = _Signal(str)
        activated = _Signal(int)

        def __init__(self, parent=None):
            super().__init__(parent)
            self._items = []
            self._index = -1
            self._text = ""

        def addItem(self, text, data=None):
            self._items.append(_ComboItem(str(text), data))
            if self._index < 0:
                self._index = 0
                self._text = str(text)

        def addItems(self, texts):
            for t in texts:
                self.addItem(t, None)

        def clear(self):
            self._items.clear()
            self._index = -1
            self._text = ""

        def findData(self, data):
            for idx, item in enumerate(self._items):
                if item.data == data:
                    return idx
            return -1

        def setCurrentIndex(self, idx):
            if 0 <= idx < len(self._items):
                self._index = idx
                self._text = self._items[idx].text
                if not self._blocked:
                    self.currentIndexChanged.emit(idx)
                    self.currentTextChanged.emit(self._text)

        def currentIndex(self):
            return self._index

        def currentData(self):
            if 0 <= self._index < len(self._items):
                return self._items[self._index].data
            return None

        def currentText(self):
            return self._text

        def setCurrentText(self, text):
            new = str(text)
            for idx, item in enumerate(self._items):
                if item.text == new:
                    self._index = idx
                    break
            if new != self._text:
                self._text = new
                if not self._blocked:
                    self.currentTextChanged.emit(new)

        def itemText(self, idx):
            return self._items[idx].text

        def setItemText(self, idx, text):
            self._items[idx].text = str(text)
            if idx == self._index:
                self._text = str(text)

        def setItemData(self, _idx, _val, _role=None):
            pass

        def setEditable(self, _v):
            pass

        def setMinimumContentsLength(self, _n):
            pass

        def setSizeAdjustPolicy(self, _p):
            pass

        def model(self):
            return _ComboModel(self._items)

    class _ProgressBar(_Widget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._min = 0
            self._max = 100
            self._val = 0
            self._text_visible = True

        def setRange(self, lo, hi):
            self._min, self._max = lo, hi

        def setValue(self, val):
            self._val = val

        def value(self):
            return self._val

        def maximum(self):
            return self._max

        def setTextVisible(self, vis):
            self._text_visible = bool(vis)

        def isTextVisible(self):
            return self._text_visible

    class _StackedWidget(_Widget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._pages = []
            self._idx = 0

        def addWidget(self, w):
            self._pages.append(w)
            w._parent = self
            self._children.append(w)

        def setCurrentIndex(self, idx):
            self._idx = idx

    class _ScrollArea(_Widget):
        def setWidgetResizable(self, _v):
            pass

        def setFrameShape(self, _s):
            pass

        def setWidget(self, w):
            w._parent = self
            self._children.append(w)

        def ensureWidgetVisible(self, *_args):
            pass

    class _Splitter(_Widget):
        def __init__(self, _orient=None, parent=None):
            super().__init__(parent)

        def setChildrenCollapsible(self, _v):
            pass

        def addWidget(self, w):
            w._parent = self
            self._children.append(w)

        def setStretchFactor(self, _i, _f):
            pass

        def setSizes(self, _s):
            pass

    class _Header(_Widget):
        def setDefaultSectionSize(self, _n):
            pass

        def setDefaultAlignment(self, _a):
            pass

        def setStretchLastSection(self, _v):
            pass

    class _TableView(_Widget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._model = None
            self._vh = _Header(self)
            self._hh = _Header(self)
            self.scrolled_rows = []

        def setModel(self, model):
            self._model = model

        def setSelectionBehavior(self, _b):
            pass

        def setEditTriggers(self, _t):
            pass

        def setWordWrap(self, _v):
            pass

        def setShowGrid(self, _v):
            pass

        def setTextElideMode(self, _m):
            pass

        def verticalHeader(self):
            return self._vh

        def horizontalHeader(self):
            return self._hh

        def setColumnWidth(self, _i, _w):
            pass

        def setColumnHidden(self, _i, _h):
            pass

        def scrollTo(self, index):
            self.scrolled_rows.append(index.row())

    class _Timer(_Object):
        timeout = _Signal()

        def __init__(self, parent=None):
            super().__init__(parent)
            self._active = False

        def setInterval(self, _ms):
            pass

        def setSingleShot(self, _v):
            pass

        def start(self, *_args):
            self._active = True

        def stop(self):
            self._active = False

        @staticmethod
        def singleShot(_ms, fn):
            fn()

    class _AbstractTableModel(_Object):
        modelReset = _Signal()
        dataChanged = _Signal(object, object)
        headerDataChanged = _Signal(int, int, int)

        def beginResetModel(self):
            pass

        def endResetModel(self):
            self.modelReset.emit()

        def index(self, row, col):
            return _ModelIndex(row, col)

    class _Application:
        _focus = None

        @classmethod
        def focusWidget(cls):
            return cls._focus

    class _FileDialog:
        @staticmethod
        def getSaveFileName(*_args, **_kwargs):
            return ("", "")

        @staticmethod
        def getOpenFileName(*_args, **_kwargs):
            return ("", "")

        @staticmethod
        def getExistingDirectory(*_args, **_kwargs):
            return ""

    QtCore = types.SimpleNamespace(
        Qt=types.SimpleNamespace(
            DisplayRole=0,
            ToolTipRole=3,
            ForegroundRole=9,
            Horizontal=1,
            Vertical=2,
            AlignLeft=1,
            AlignVCenter=2,
            ElideMiddle=1,
            ElideRight=2,
            PlainText=0,
            StrongFocus=1,
            ToolButtonTextBesideIcon=1,
            PointingHandCursor=1,
            transparent=0,
            SolidLine=1,
            RoundCap=1,
            RoundJoin=1,
        ),
        QEvent=types.SimpleNamespace(FontChange=1, StyleChange=2, Wheel=3),
        QObject=_Object,
        QModelIndex=_ModelIndex,
        QAbstractTableModel=_AbstractTableModel,
        QTimer=_Timer,
        QSize=_Size,
        QPointF=lambda *a: a,
        Signal=_Signal,
    )
    class _Icon:
        Normal = 0
        Active = 1
        Selected = 2
        Disabled = 3
        On = 0
        Off = 1

        def __init__(self, *_a):
            pass

        def addPixmap(self, *_a):
            pass

    class _Pixmap:
        def __init__(self, *_a):
            pass

        def fill(self, *_a):
            pass

        def loadFromData(self, *_a):
            return True

        def setDevicePixelRatio(self, *_a):
            pass

    class _Painter:
        Antialiasing = 1

        def __init__(self, *_a):
            pass

        def setRenderHint(self, *_a):
            pass

        def scale(self, *_a):
            pass

        def setPen(self, *_a):
            pass

        def drawPolyline(self, *_a):
            pass

        def end(self):
            pass

    QtGui = types.SimpleNamespace(
        QBrush=lambda c: c,
        QColor=lambda c: c,
        QIcon=_Icon,
        QPainter=_Painter,
        QPen=lambda *_a: None,
        QPolygonF=lambda pts: pts,
        QPixmap=_Pixmap,
    )
    class _Frame(_Widget):
        NoFrame = 0

    class _QtWidgetsNS(types.SimpleNamespace):
        def __getattr__(self, name):
            if name.startswith("Q"):
                return _Widget
            raise AttributeError(name)

    QtWidgets = _QtWidgetsNS(
        QApplication=_Application,
        QWidget=_Widget,
        QFrame=_Frame,
        QVBoxLayout=_Layout,
        QHBoxLayout=_Layout,
        QFormLayout=_FormLayout,
        QLabel=_Label,
        QPushButton=_Button,
        QToolButton=_Button,
        QCheckBox=_Button,
        QLineEdit=_LineEdit,
        QPlainTextEdit=_PlainTextEdit,
        QComboBox=_ComboBox,
        QProgressBar=_ProgressBar,
        QStackedWidget=_StackedWidget,
        QScrollArea=_ScrollArea,
        QSplitter=_Splitter,
        QTableView=_TableView,
        QAbstractItemView=types.SimpleNamespace(SelectRows=1, NoEditTriggers=0),
        QToolTip=types.SimpleNamespace(showText=lambda *_a: None),
        QSizePolicy=_SizePolicy,
        QFileDialog=_FileDialog,
    )

    pymol_mod = types.ModuleType("pymol")
    qt_mod = types.ModuleType("pymol.Qt")
    qt_mod.QtCore = QtCore
    qt_mod.QtGui = QtGui
    qt_mod.QtWidgets = QtWidgets
    pymol_mod.Qt = qt_mod
    pymol_mod.cmd = types.SimpleNamespace()

    sys.modules["pymol"] = pymol_mod
    sys.modules["pymol.Qt"] = qt_mod


def _load_batch_widgets():
    _ensure_optional_stubs()
    try:
        import pymol.Qt  # noqa: F401
    except ImportError:
        _install_fake_qt()
    from pymolplugins.targets.batch_sources import BatchConfig, prepare_batch
    import pymolplugins.targets.batch_widgets as bw

    return bw, BatchConfig, prepare_batch


class FakeCmd:
    def __init__(self):
        self.objects = {}

    def get_names(self, selection="all"):
        return list(self.objects)

    def load(self, path, name, zoom=0, quiet=1):
        self.objects[name] = Path(path).read_text(encoding="utf-8")

    def create(self, name, source, source_state=0, target_state=0, zoom=0, quiet=1):
        self.objects[name] = self.objects[source]

    def enable(self, name):
        pass

    def disable(self, name):
        pass

    def count_atoms(self, name):
        return 10 if name in self.objects else 0

    def save(self, path, name, state=0, quiet=1):
        Path(path).write_text(self.objects[name], encoding="utf-8")

    def delete(self, name):
        self.objects.pop(name, None)


class BatchWidgetsHudTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bw, cls.BatchConfig, prepare_batch = _load_batch_widgets()
        cls.prepare_batch = staticmethod(prepare_batch)
        from pymol.Qt import QtWidgets

        cls.QtWidgets = QtWidgets

    def _make_page(self, cmd=None, execute=None):
        page = self.bw.BatchPage(cmd or FakeCmd(), execute or (lambda *_a: None))
        self.addCleanup(page.shutdown)
        return page

    def test_next_output_folder_and_error_formatting_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "out"
            base.mkdir()
            first = self.bw._next_output_folder(str(base))
            self.assertEqual(Path(first).name, "out_run2")
            Path(first).mkdir()
            second = self.bw._next_output_folder(str(base))
            self.assertEqual(Path(second).name, "out_run3")
            third = self.bw._next_output_folder(first)
            self.assertEqual(Path(third).name, "out_run3")

        report = {
            "error": "",
            "results": [
                {"id": "1", "status": "completed"},
                {"id": "3", "status": "failed", "failed_step": "Line 1: align", "error": "bad A"},
                {"id": "7", "status": "failed", "failed_step": "Save A", "error": "disk full"},
            ],
        }
        text = self.bw._format_batch_errors(report)
        self.assertIn("2 pairs failed", text)
        self.assertIn("ID 3: Line 1: align", text)
        self.assertIn("bad A", text)
        self.assertIn("ID 7: Save A", text)
        self.assertIn("disk full", text)

    def test_requirement_1_preserves_draft_on_reopen_and_allows_explicit_switch(self):
        page = self._make_page()
        source1 = self.BatchConfig(a="scores.csv", source="csv", mode="paired", a_column="structure_file")
        scopes1 = {"Current review": (("1", "a.pdb"), ("2", "b.pdb"))}

        # Fresh pristine page adopts review scope immediately.
        page.offer_review(source1, scopes1, "Current review", activate=True)
        self.assertEqual(page.workflow.currentData(), "review")
        self.assertEqual(page.a_edit.text(), "scores.csv")
        self.assertEqual(page.scope_choice.currentData(), "Current review")
        self.assertTrue(page.switch_review_scope_button.isHidden())

        # Switch to process mode, edit draft fields, and simulate an active preview plan.
        page.workflow.setCurrentIndex(page.workflow.findData("process"))
        page.ids.setText("1-2")
        page.output.setText("/tmp/custom_out")
        page.commands.setPlainText("super {A}, {B}")
        fake_plan = types.SimpleNamespace(items=[])
        page.plan = fake_plan
        page.model.set_rows([{"id": "1", "A": "a.pdb", "B": "ref.pdb", "status": "ready", "steps": [], "error": ""}])
        page.run_button.setEnabled(True)

        # Reopening from Annotator must preserve draft fields, preview rows, and Run batch state.
        source2 = self.BatchConfig(a="other.csv", source="csv", mode="paired", a_column="structure_file")
        scopes2 = {"Selected rows": (("9", "z.pdb"),)}
        page.offer_annotator_inputs(source2, 10)
        page.offer_review(source2, scopes2, "Selected rows", activate=True)

        self.assertIs(page.plan, fake_plan)
        self.assertEqual(page.ids.text(), "1-2")
        self.assertEqual(page.output.text(), "/tmp/custom_out")
        self.assertEqual(page.commands.toPlainText(), "super {A}, {B}")
        self.assertEqual(page.model.rowCount(), 1)
        self.assertTrue(page.run_button.isEnabled())
        self.assertIs(page.review_source, source1)
        self.assertIs(page.review_scopes, scopes1)
        self.assertEqual(page._pending_review, (source2, scopes2, "Selected rows"))
        self.assertFalse(page.switch_review_scope_button.isHidden())
        self.assertTrue(page.use_annotator_source.isHidden())
        self.assertIn("Draft preserved", page.source_scope_label.text())

        # Clicking "Switch to review scope" explicitly adopts the new review scope.
        page.switch_review_scope_button.click()
        self.assertTrue(page.switch_review_scope_button.isHidden())
        self.assertIs(page.review_source, source2)
        self.assertIs(page.review_scopes, scopes2)
        self.assertEqual(page.a_edit.text(), "other.csv")
        self.assertEqual(page.scope_choice.currentData(), "Selected rows")
        self.assertEqual(page.ids.text(), "")
        self.assertIsNone(page.plan)
        self.assertEqual(page.model.rowCount(), 0)

    def test_requirements_2_3_4_live_hud_multi_errors_and_rerun_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cand_dir = root / "cands"
            out_dir = root / "out"
            cand_dir.mkdir()
            ref_file = root / "ref.pdb"
            ref_file.write_text("ATOM ref\n", encoding="utf-8")
            for idx in range(1, 11):
                (cand_dir / f"cand_{idx:02d}.pdb").write_text(f"ATOM {idx}\n", encoding="utf-8")

            cmd = FakeCmd()

            def execute(_cmd, line):
                # Intentionally fail pairs 3 and 8.
                if "_3_A" in line or "_8_A" in line:
                    raise RuntimeError("synthetic failure on " + line)

            page = self._make_page(cmd=cmd, execute=execute)
            # Requirement 2: 16px progress bar with text visible.
            self.assertEqual(page.progress.height(), 16)
            self.assertTrue(page.progress.isTextVisible())
            self.assertEqual(page.progress.objectName(), "batchProgress")

            config = self.BatchConfig(
                a=str(cand_dir),
                b=str(ref_file),
                source="files",
                mode="reference",
                output=str(out_dir),
                commands="align {A}, {B}",
                on_error="continue",
            )
            page._set_initial(config)
            plan = self.prepare_batch(config)
            page.plan = plan
            page.run_button.setEnabled(True)

            # Start batch and advance step-by-step.
            page.run_batch()
            self.assertIsNotNone(page._run_started)
            self.assertTrue(page.runner.running)

            mid_summaries = []
            while page.runner.running:
                page._advance()
                if page.runner.running:
                    mid_summaries.append(page.summary.text())

            # Requirement 2: live HUD showed pair ID, step, elapsed seconds, and scrolled across rows.
            self.assertTrue(any("Pair " in s and " s" in s and ("Load A" in s or "Line 1:" in s) for s in mid_summaries))
            self.assertGreaterEqual(len(page.table.scrolled_rows), 10)
            self.assertEqual(page.table.scrolled_rows[0], 0)
            self.assertEqual(page.table.scrolled_rows[-1], 9)

            # Requirement 3: error_box reports "2 pairs failed" and both failed pair IDs.
            self.assertFalse(page.error_box.isHidden())
            err_text = page.error_box.toPlainText()
            self.assertIn("2 pairs failed", err_text)
            self.assertIn("ID 3:", err_text)
            self.assertIn("ID 8:", err_text)
            self.assertIn("Line 1:", err_text)

            # Requirement 4: run_button remains disabled, summary explains why, New output folder recovers.
            self.assertFalse(page.run_button.isEnabled())
            self.assertIn("Run batch disabled", page.summary.text())
            self.assertFalse(page.new_output_button.isHidden())

            page.new_output_button.click()
            self.assertEqual(Path(page.output.text()).name, "out_run2")
            self.assertIsNone(page.runner)
            self.assertTrue(page.new_output_button.isHidden())
            self.assertTrue(page.preview_button.isEnabled())

    def test_requirement_4_stop_mid_run_shows_rerun_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cand_dir = root / "cands"
            out_dir = root / "out"
            cand_dir.mkdir()
            ref_file = root / "ref.pdb"
            ref_file.write_text("ATOM ref\n", encoding="utf-8")
            for idx in range(1, 4):
                (cand_dir / f"cand_{idx}.pdb").write_text(f"ATOM {idx}\n", encoding="utf-8")

            page = self._make_page()
            config = self.BatchConfig(
                a=str(cand_dir),
                b=str(ref_file),
                source="files",
                mode="reference",
                output=str(out_dir),
                commands="align {A}, {B}",
            )
            page._set_initial(config)
            page.plan = self.prepare_batch(config)
            page.run_batch()
            page._advance()
            page.stop()
            page._advance()

            self.assertEqual(page.runner.status, "cancelled")
            self.assertFalse(page.run_button.isEnabled())
            self.assertIn("Run batch disabled", page.summary.text())
            self.assertFalse(page.new_output_button.isHidden())
            page.new_output_button.click()
            self.assertEqual(Path(page.output.text()).name, "out_run2")
            self.assertTrue(page.preview_button.isEnabled())

    def test_requirement_5_export_results_overwrites_atomically(self):
        page = self._make_page()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "results.json"
            target.write_text('{"old": true}\n', encoding="utf-8")
            page.runner = types.SimpleNamespace(report=lambda: {"status": "completed", "count": 2}, running=False)

            with mock.patch.object(
                self.QtWidgets.QFileDialog,
                "getSaveFileName",
                return_value=(str(target), "JSON (*.json)"),
            ):
                page.export_results()

            self.assertTrue(page.error_box.isHidden())
            saved = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(saved, {"status": "completed", "count": 2})
            # Ensure no stray temp files remain.
            self.assertEqual(list(Path(tmp).iterdir()), [target])

            # If serialization fails, existing target must remain intact and no temp file left behind.
            page.runner = types.SimpleNamespace(report=lambda: {"bad": object()}, running=False)
            with mock.patch.object(
                self.QtWidgets.QFileDialog,
                "getSaveFileName",
                return_value=(str(target), "JSON (*.json)"),
            ):
                page.export_results()

            self.assertFalse(page.error_box.isHidden())
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"status": "completed", "count": 2})
            self.assertEqual(list(Path(tmp).iterdir()), [target])


if __name__ == "__main__":
    unittest.main()
